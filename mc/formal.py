"""Formal verification for the labs: Lean 4 + Mathlib, pinned, and checked by code rather than by a model's say-so.

A lab repository's `lean/` Lake project pins Lean (`lean-toolchain`) and Mathlib with its dependencies
(`lake-manifest.json`). Mathlib's prebuilt packages live once in Spider Lab's store, `<home>/lean/<pins>/packages`
(keyed by every package's pinned commit), and each session worktree gets `lean/.lake/packages` linked to it (a directory
junction on Windows), so no session downloads, rebuilds or edits Mathlib.

What is formalized is listed in `lean/formal-claims.json`:

    [{"claim": "Q-048:C5", "part": "the 218-vertex instance: chi_f(B_2) = 285/88", "scope": "part",
      "theorem": "PrivateMath.Q048.B2.chiF_eq", "module": "PrivateMath.Q048.Example218"}]

`scope` is "full" when the theorem is the whole claim and "part" when it is a named part of it (`part` says which).

The kernel check (`check`) passes an entry only if:
  - `lean-toolchain` and `lake-manifest.json` are the lab's pinned ones (no silent Lean or Mathlib change);
  - its module and the project files it imports contain no sorry or admit, no axiom, opaque or unsafe declarations, no
    native_decide (it trusts the compiler, adding `Lean.ofReduceBool`), implemented_by or extern, and no option that
    weakens checking;
  - a clean build of the project's own modules succeeds (Mathlib comes prebuilt at the pinned commit);
  - `#print axioms` for its theorem lists only propext, Classical.choice and Quot.sound.
It says nothing about whether a statement means what its claim means: that is the statement audit's job, done by a
different model family. "Formalized" in a registry needs both (labs.audit checks it).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
FORBIDDEN = [
    (re.compile(r"\bsorry\b"), "sorry"),
    (re.compile(r"\badmit\b"), "admit"),
    (re.compile(r"\bnative_decide\b"), "native_decide (trusts compiled code: adds Lean.ofReduceBool)"),
    (re.compile(r"(?m)^\s*(?:@\[[^\]]*\]\s*)?(?:(?:private|protected|noncomputable)\s+)*axiom\b"), "an axiom declaration"),
    (re.compile(r"(?m)^\s*(?:@\[[^\]]*\]\s*)?(?:(?:private|protected|noncomputable|partial)\s+)*(?:unsafe|opaque)\b"), "an unsafe or opaque declaration"),
    (re.compile(r"\bimplemented_by\b|@\[\s*extern\b|\bextern\s+\""), "implemented_by or extern (code the kernel doesn't check)"),
    (re.compile(r"set_option\s+(?:debug\.\S+|maxRecDepth\s+0|trust\b)"), "an option that weakens checking"),
]
AXIOMS_RE = re.compile(r"'([^']+)' depends on axioms: \[([^\]]*)\]")
NO_AXIOMS_RE = re.compile(r"'([^']+)' does not depend on any axioms")


def _norm(b: bytes) -> bytes:
    return b.replace(b"\r\n", b"\n").strip()


def pins_key(manifest: dict) -> str:
    """The store key for a manifest: every package's name and pinned commit (not the file's bytes or line endings)."""
    return hashlib.sha256("\n".join(sorted(f"{p.get('name')}@{p.get('rev')}" for p in manifest.get("packages") or [])).encode()).hexdigest()[:12]


def store(home: Path, manifest: dict) -> Path:
    return Path(home) / "lean" / pins_key(manifest) / "packages"


def lake() -> str:
    found = shutil.which("lake")
    if found:
        return found
    exe = Path.home() / ".elan" / "bin" / ("lake.exe" if os.name == "nt" else "lake")
    return str(exe)


def link_packages(home: Path, wt: Path) -> str | None:
    """Give a worktree's `lean/` project the shared Mathlib packages for its pins. None when linked (or nothing to do);
    otherwise why not. Never replaces a packages directory that is already there."""
    lean = Path(wt) / "lean"
    if not (lean / "lake-manifest.json").exists():
        return None
    try:
        src = store(home, json.loads((lean / "lake-manifest.json").read_text(encoding="utf-8")))
    except (OSError, ValueError) as e:
        return f"unreadable lake-manifest.json: {e}"
    if not src.is_dir():
        return f"no shared Mathlib for these pins in {src}"
    dst = lean / ".lake" / "packages"
    if dst.exists() or dst.is_symlink():
        return None
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], capture_output=True, text=True)
        return None if r.returncode == 0 else f"junction failed: {(r.stderr or r.stdout).strip()}"
    os.symlink(src, dst, target_is_directory=True)
    return None


def strip_comments(src: str) -> str:
    """Lean source without comments (block comments nest) and string literals, so a word in prose isn't flagged."""
    out, i, depth, n = [], 0, 0, len(src)
    while i < n:
        if src.startswith("/-", i):
            depth += 1
            i += 2
        elif depth and src.startswith("-/", i):
            depth -= 1
            i += 2
        elif depth:
            i += 1
        elif src.startswith("--", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src[i] == '"':
            j = i + 1
            while j < n and src[j] != '"':
                j += 2 if src[j] == "\\" else 1
            out.append('""')
            i = j + 1
        else:
            out.append(src[i])
            i += 1
    return "".join(out)


def module_file(lean: Path, module: str) -> Path:
    return lean / (module.replace(".", "/") + ".lean")


def project_files(lean: Path, module: str) -> list[Path]:
    """The module's file and every file of this project it imports, transitively."""
    seen, todo, out = set(), [module], []
    while todo:
        m = todo.pop()
        f = module_file(lean, m)
        if m in seen or not f.exists():
            continue
        seen.add(m)
        out.append(f)
        todo += re.findall(r"(?m)^\s*import\s+([\w.]+)", f.read_text(encoding="utf-8", errors="replace"))
    return out


def scan(text: str) -> list[str]:
    body = strip_comments(text)
    return [label for rx, label in FORBIDDEN if rx.search(body)]


def entries(lean: Path) -> list[dict]:
    f = lean / "formal-claims.json"
    if not f.exists():
        return []
    data = json.loads(f.read_text(encoding="utf-8"))
    return [e for e in (data if isinstance(data, list) else data.get("claims") or []) if isinstance(e, dict)]


def _run(args: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
    env = dict(os.environ)
    env["PATH"] = str(Path.home() / ".elan" / "bin") + os.pathsep + env.get("PATH", "")
    try:
        r = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as e:
        return 124, f"timed out after {timeout} s\n{(e.stdout or '')[-2000:] if isinstance(e.stdout, str) else ''}"
    except OSError as e:
        return 127, str(e)


def check(home: Path, wt: Path, pinned: dict[str, bytes], only: list[str] | None = None, timeout: int = 3600) -> dict:
    """Kernel-check a worktree's registered formalizations. `pinned` maps 'lean-toolchain' and 'lake-manifest.json' to
    the lab's pinned bytes. Returns {ok, entries: [{claim, part, scope, theorem, module, ok, axioms, problems}],
    problems, log}; `ok` only when at least one entry was checked and every checked entry passed."""
    lean = Path(wt) / "lean"
    res: dict = {"ok": False, "entries": [], "problems": [], "log": ""}
    if not (lean / "lakefile.toml").exists() and not (lean / "lakefile.lean").exists():
        res["problems"].append("no lean/ Lake project in this worktree")
        return res
    for name, want in pinned.items():
        have = (lean / name).read_bytes() if (lean / name).exists() else b""
        if _norm(have) != _norm(want):
            res["problems"].append(f"lean/{name} differs from the lab's pinned one: the toolchain and Mathlib may not change in a formalization")
    why = link_packages(home, wt)
    if why:
        res["problems"].append(why)
    try:
        todo = [e for e in entries(lean) if not only or e.get("claim") in only or e.get("theorem") in only]
    except ValueError as e:
        res["problems"].append(f"lean/formal-claims.json doesn't parse: {e}")
        todo = []
    if not todo:
        res["problems"].append("nothing registered in lean/formal-claims.json" + (f" for {', '.join(only)}" if only else ""))
    if res["problems"]:
        return res
    for e in todo:
        e = {k: e.get(k) for k in ("claim", "part", "scope", "theorem", "module")}
        e.update(ok=False, axioms=None, problems=[])
        if not e["theorem"] or not e["module"] or not re.fullmatch(r"[\w.']+", str(e["theorem"])) or not re.fullmatch(r"[\w.]+", str(e["module"])):
            e["problems"].append("needs a theorem name and a module")
        elif not module_file(lean, e["module"]).exists():
            e["problems"].append(f"module {e['module']} has no file")
        else:
            for f in project_files(lean, e["module"]):
                for label in scan(f.read_text(encoding="utf-8", errors="replace")):
                    e["problems"].append(f"{f.relative_to(lean).as_posix()} contains {label}")
        res["entries"].append(e)
    mods = sorted({e["module"] for e in res["entries"] if not e["problems"]})
    if mods:
        shutil.rmtree(lean / ".lake" / "build", ignore_errors=True)  # a clean build of the project's own files
        code, out = _run([lake(), "build", *("+" + m for m in mods)], lean, timeout)  # "+M": the module M
        res["log"] = out[-6000:]
        if code != 0:
            for e in res["entries"]:
                if e["module"] in mods:
                    e["problems"].append(f"the build failed (exit {code}); see the log")
        else:
            probe = lean / ".lake" / "mc-axioms.lean"
            probe.write_text("".join(f"import {m}\n" for m in mods)
                             + "".join(f"#print axioms {e['theorem']}\n" for e in res["entries"] if e["module"] in mods), encoding="utf-8")
            code, out = _run([lake(), "env", "lean", str(probe.relative_to(lean))], lean, timeout)
            res["log"] += "\n--- axioms ---\n" + out[-4000:]
            found = {m.group(1): [a.strip() for a in m.group(2).split(",") if a.strip()] for m in AXIOMS_RE.finditer(out)}
            found.update({m.group(1): [] for m in NO_AXIOMS_RE.finditer(out)})
            for e in res["entries"]:
                if e["module"] not in mods:
                    continue
                ax = found.get(e["theorem"])
                if ax is None:
                    e["problems"].append("#print axioms didn't report it (unknown name?)")
                    continue
                e["axioms"] = ax
                extra = [a for a in ax if a not in ALLOWED_AXIOMS]
                if extra:
                    e["problems"].append("uses axioms beyond propext, Classical.choice and Quot.sound: " + ", ".join(extra))
    for e in res["entries"]:
        e["ok"] = not e["problems"]
    res["ok"] = bool(res["entries"]) and all(e["ok"] for e in res["entries"])
    return res


def summary(res: dict) -> str:
    """The kernel check in a few lines, for the steward and the report."""
    lines = [f"Kernel check: {'passed' if res['ok'] else 'FAILED'}."] + [f"- {p}" for p in res["problems"]]
    for e in res["entries"]:
        what = f"{e.get('claim') or '?'}{' (part: ' + str(e.get('part')) + ')' if e.get('scope') == 'part' else ''}"
        lines.append(f"- {what}: `{e.get('theorem')}` in {e.get('module')}: "
                     + ("kernel-checked, axioms " + (", ".join(e["axioms"]) or "none") if e["ok"] else "; ".join(e["problems"])))
    return "\n".join(lines)
