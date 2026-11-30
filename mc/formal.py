"""Formal verification for the labs: Lean 4 + Mathlib, pinned, and checked by code rather than by a model's say-so.

A lab repository's `lean/` Lake project pins Lean (`lean-toolchain`) and Mathlib with its dependencies
(`lake-manifest.json`). Mathlib's prebuilt packages live once in Spider Lab's store, `<home>/lean/<pins>/packages`
(keyed by every package's pinned commit), and each session worktree gets `lean/.lake/packages` linked to it (a directory
junction on Windows), so no session downloads, rebuilds or edits Mathlib.

What is formalized is listed in `lean/formal-claims.json`:

    [{"claim": "Q-012:C2", "part": "the n = 7 instance", "scope": "part",
      "theorem": "Lab.Q012.instance7", "module": "Lab.Q012.Instance7"}]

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

import collections
import contextlib
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
FORBIDDEN = [
    (re.compile(r"\bsorry\b"), "sorry"),
    (re.compile(r"\badmit\b"), "admit"),
    (re.compile(r"\bnative_decide\b"), "native_decide (trusts compiled code: adds Lean.ofReduceBool)"),
    (re.compile(r"(?m)^\s*(?:@\[[^\]]*\]\s*)?(?:(?:private|protected|noncomputable)\s+)*axiom\b"), "an axiom declaration"),
    (re.compile(r"(?m)^\s*(?:@\[[^\]]*\]\s*)?(?:(?:private|protected|noncomputable|partial)\s+)*(?:unsafe|opaque)\b"), "an unsafe or opaque declaration"),
    (re.compile(r"\bimplemented_by\b|@\[\s*extern\b|\bextern\s+\""), "implemented_by or extern (code the kernel doesn't check)"),
    (re.compile(r"set_option\s+(?:«?debug»?\.\S+|maxRecDepth\s+0|«?trust»?\b)"), "an option that weakens checking"),
    # (2026-11-29 review) the kernel-skipping option by any spelling (an option set from a metaprogram), declarations
    # added without the kernel, and `decide +native` (native_decide's newer spelling)
    (re.compile(r"skipKernelTC|addDeclWithoutChecking"), "a way to skip the kernel's check"),
    (re.compile(r"\bdecide\s*\+\s*native\b|\bnative\s*:=\s*true\b"), "native_decide (trusts compiled code: adds Lean.ofReduceBool)"),
]
# Options in the Lake project's own file that weaken checking (leanOptions, moreLeanArgs, -D flags)
LAKEFILE_FORBIDDEN = re.compile(r"skipKernelTC|addDeclWithoutChecking|«?debug»?\.|-D\s*«?trust»?\b|\btrust\s*=", re.I)
# A build that stopped for want of memory or time says nothing about the proofs (2026-11-28: Lean couldn't map Mathlib's
# .olean files while several builds ran at once, and the same commit passed and failed by turns)
RESOURCE_RE = re.compile(r"failed to allocate|out of memory|std::bad_alloc|Stack overflow detected|timed out after \d+ s|cannot allocate memory", re.I)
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
    if dst.exists() or dst.is_symlink():  # it must be the shared store itself: a copy of its own could be anything
        try:
            same = Path(os.path.realpath(dst)) == Path(os.path.realpath(src))
        except OSError:
            same = False
        return None if same else (f"lean/.lake/packages isn't the shared, pinned Mathlib ({src}): the check can't vouch for "
                                  "the dependencies it would build against")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], capture_output=True, text=True)
        return None if r.returncode == 0 else f"junction failed: {(r.stderr or r.stdout).strip()}"
    os.symlink(src, dst, target_is_directory=True)
    return None


CHAR_LIT = re.compile(r"'(?:\\(?:x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)|[^\\'\n])'")
RAW_OPEN = re.compile(r'r(#*)"')


def _ident_char(c: str) -> bool:
    return c.isalnum() or c in "_'!?.»"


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
        elif src[i] == "'" and (i == 0 or not _ident_char(src[i - 1])) and (m := CHAR_LIT.match(src, i)):
            out.append("' '")  # a char literal ('"' among them: until 2026-11-29 it opened a "string" that hid code)
            i = m.end()
        elif src[i] == "r" and (i == 0 or not _ident_char(src[i - 1])) and (m := RAW_OPEN.match(src, i)):
            close = '"' + m.group(1)  # r"..." or r#"..."#: no escapes inside
            j = src.find(close, m.end())
            out.append('""')
            i = n if j < 0 else j + len(close)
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
        for line in re.findall(r"(?m)^\s*(?:(?:public|private|meta)\s+)*import\s+(.*)$", f.read_text(encoding="utf-8", errors="replace")):
            todo += [t.replace("«", "").replace("»", "") for t in line.split("--")[0].split() if t != "all" and re.fullmatch(r"[\w.«»']+", t)]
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


class _Log:
    """Where a kernel check's whole output goes as it arrives: a log file (gzip-compressed when its name ends in .gz),
    or nowhere. A write that fails (a full disk) ends the log, never the check. `n` counts the output written."""

    def __init__(self, path: Path | None, header: str):
        self.f, self.path, self.n = None, None, 0
        if path:
            try:
                lf = Path(path)
                lf.parent.mkdir(parents=True, exist_ok=True)
                self.f = (gzip.open(lf, "wt", encoding="utf-8", newline="\n", compresslevel=6) if lf.suffix == ".gz"
                          else lf.open("w", encoding="utf-8"))
                self.f.write(header)
                self.path = lf
            except OSError:
                self.f = None

    def write(self, text: str):
        self.n += len(text)
        if self.f:
            try:
                self.f.write(text)
            except OSError:
                self.close(failed=True)

    def close(self, failed: bool = False):
        if self.f:
            try:
                self.f.close()
            except OSError:
                failed = True
            self.f = None
        if failed:
            self.path = None


TAIL = 20000  # characters of a streamed command's output kept in memory


def _kill_tree(p: subprocess.Popen):
    with contextlib.suppress(OSError):
        if os.name == "nt":  # lake's lean children too
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=60)
        else:
            p.kill()


def _run(args: list[str], cwd: Path, timeout: int, sink: "_Log | None" = None) -> tuple[int, str]:
    """Run a command; its exit code and output. With a `sink`, the output streams into it line by line and only its
    last TAIL characters come back, after any memory/time failure lines that scrolled out of the tail (2026-11-29: a
    Q-041 build printed 1.45 GB, which, held whole, took Spider Lab's process to ~10 GB and grew the pagefile by ~30 GB)."""
    env = dict(os.environ)
    env["PATH"] = str(Path.home() / ".elan" / "bin") + os.pathsep + env.get("PATH", "")
    if sink is not None:
        try:
            p = subprocess.Popen(args, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 encoding="utf-8", errors="replace", env=env)
        except OSError as e:
            return 127, str(e)
        expired: list[bool] = []
        timer = threading.Timer(timeout, lambda: (expired.append(True), _kill_tree(p)))
        timer.daemon = True
        timer.start()
        tail: collections.deque[str] = collections.deque()
        size, flagged = 0, []
        try:
            for line in p.stdout:
                sink.write(line)
                tail.append(line)
                size += len(line)
                while size > TAIL and len(tail) > 1:
                    size -= len(tail.popleft())
                if len(flagged) < 20 and RESOURCE_RE.search(line):
                    flagged.append(line)
            code = p.wait()
        finally:
            timer.cancel()
            with contextlib.suppress(OSError):
                p.stdout.close()
        out = "".join(line for line in flagged if line not in tail) + "".join(tail)
        if expired:
            sink.write(f"timed out after {timeout} s\n")
            return 124, f"timed out after {timeout} s\n{out[-2000:]}"
        return code, out
    try:
        r = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as e:
        return 124, f"timed out after {timeout} s\n{(e.stdout or '')[-2000:] if isinstance(e.stdout, str) else ''}"
    except OSError as e:
        return 127, str(e)


def commit_lean(wt: Path) -> str | None:
    """Commit the worktree's lean/ files (its own build output aside) before a kernel check, so the check describes a
    commit and the work it vouches for is what Spider Lab pushes (2026-11-29 review: a check could pass on files no
    commit held). The new commit's id, or None when there was nothing to commit or it couldn't be made."""
    if not (wt / "lean").is_dir() or not (wt / ".git").exists():
        return None
    try:
        def g(*a):
            return subprocess.run(["git", *a], cwd=str(wt), capture_output=True, text=True, timeout=120)
        g("add", "-A", "--", "lean", ":(exclude)lean/.lake")
        if g("diff", "--cached", "--quiet", "--", "lean").returncode == 0:
            return None
        ident = [] if g("config", "user.email").stdout.strip() else ["-c", "user.name=Spider Lab", "-c", "user.email=mission-control@localhost"]
        r = g(*ident, "commit", "-q", "-m", "Spider Lab: commit the formalization's lean/ files before its kernel check", "--", "lean")
        return g("rev-parse", "--short", "HEAD").stdout.strip() or None if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def prune_logs(folder: Path, keep_days: float = 14) -> list[str]:
    """Kernel-check logs older than keep_days go, except each session's newest (2026-11-29: about 500 MB a day, never
    removed). A check's summary, axioms and commit stay in its session's record either way. The names removed."""
    if not folder.is_dir():
        return []
    logs = sorted(folder.glob("*.log*"), key=lambda p: p.stat().st_mtime, reverse=True)
    newest, cut, gone = set(), time.time() - keep_days * 86400, []
    for p in logs:
        sess = re.match(r"(\d{4}-[0-9a-f]{6})-", p.name)
        key = sess.group(1) if sess else p.name
        if key not in newest:
            newest.add(key)
            continue
        if p.stat().st_mtime < cut:
            p.unlink(missing_ok=True)
            gone.append(p.name)
    return gone


def _head(wt: Path) -> tuple[str | None, bool]:
    """The worktree's commit and whether what a kernel check builds differs from it: a tracked file changed, or a file
    under lean/ that git doesn't track (ignored ones such as .lake aside). Until 2026-11-29 untracked files didn't count,
    so a proof file never `git add`ed built and passed with the check reading "Checked commit X", a commit without it."""
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(wt), capture_output=True, text=True, timeout=30)
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=str(wt), capture_output=True, text=True, timeout=60)
        loose = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "--", "lean", ":(exclude)lean/.lake"],
                               cwd=str(wt), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None, False
    return ((sha.stdout.strip() or None) if sha.returncode == 0 else None,
            bool(dirty.returncode == 0 and dirty.stdout.strip()) or bool(loose.returncode == 0 and loose.stdout.strip()))


def _lean_dirty(wt: Path) -> bool:
    """Whether lean/ (its build output aside) has changes no commit holds: changed tracked files or untracked ones."""
    try:
        r = subprocess.run(["git", "status", "--porcelain", "--", "lean", ":(exclude)lean/.lake"], cwd=str(wt),
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


def check(home: Path, wt: Path, pinned: dict[str, bytes], only: list[str] | None = None, timeout: int = 3600,
          log_file: Path | None = None) -> dict:
    """Kernel-check a worktree's registered formalizations. `pinned` maps 'lean-toolchain' and 'lake-manifest.json' to
    the lab's pinned bytes. Returns {ok, entries: [{claim, part, scope, theorem, module, ok, axioms, problems}],
    problems, log, commit, dirty, resource, log_file}; `ok` only when at least one entry was checked and every checked
    entry passed. `commit` is the worktree's HEAD and `dirty` whether tracked files differ from it; `resource` marks a
    build that stopped for want of memory or time, which says nothing about the proofs; the whole build and axiom output
    goes to `log_file` when one is given (the result keeps only its tail)."""
    lean = Path(wt) / "lean"
    res: dict = {"ok": False, "entries": [], "problems": [], "log": "", "resource": False, "log_file": None}
    res["commit"], res["dirty"] = _head(Path(wt)) if (Path(wt) / ".git").exists() else (None, False)
    res["lean_dirty"] = _lean_dirty(Path(wt)) if (Path(wt) / ".git").exists() else False
    if not (lean / "lakefile.toml").exists() and not (lean / "lakefile.lean").exists():
        res["problems"].append("no lean/ Lake project in this worktree")
        return res
    for name, want in pinned.items():
        have = (lean / name).read_bytes() if (lean / name).exists() else b""
        if _norm(have) != _norm(want):
            res["problems"].append(f"lean/{name} differs from the lab's pinned one: the toolchain and Mathlib may not change in a formalization")
    for name in ("lakefile.lean", "lakefile.toml"):
        if (lean / name).exists() and (m := LAKEFILE_FORBIDDEN.search(strip_comments((lean / name).read_text(encoding="utf-8", errors="replace"))
                                                                         if name.endswith(".lean") else (lean / name).read_text(encoding="utf-8", errors="replace"))):
            res["problems"].append(f"lean/{name} sets an option that weakens checking ({m.group(0)})")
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
        log = _Log(log_file, f"commit {res['commit']}{' (with uncommitted changes)' if res['dirty'] else ''}\n")
        shutil.rmtree(lean / ".lake" / "build", ignore_errors=True)  # a clean build of the project's own files
        code, out = _run([lake(), "build", *("+" + m for m in mods)], lean, timeout, sink=log)  # "+M": the module M
        if not log.n:  # a runner that returned its output instead of streaming it
            log.write(out)
        res["log"] = out[-6000:]
        if code != 0:
            res["resource"] = bool(RESOURCE_RE.search(out))
            why = (f"the build stopped for want of memory or time (exit {code}), not because of a proof; see the log" if res["resource"]
                   else f"the build failed (exit {code}); see the log")
            for e in res["entries"]:
                if e["module"] in mods:
                    e["problems"].append(why)
        else:
            probe = lean / ".lake" / "mc-axioms.lean"
            probe.write_text("".join(f"import {m}\n" for m in mods)
                             + "".join(f"#print axioms {e['theorem']}\n" for e in res["entries"] if e["module"] in mods), encoding="utf-8")
            code, out = _run([lake(), "env", "lean", str(probe.relative_to(lean))], lean, timeout)
            res["log"] += "\n--- axioms ---\n" + out[-4000:]
            log.write("\n--- axioms ---\n" + out)
            if code != 0 and RESOURCE_RE.search(out):
                res["resource"] = True
                for e in res["entries"]:  # (it said nothing about the proofs, but it didn't finish: not passed)
                    if e["module"] in mods:
                        e["problems"].append(f"the axiom check stopped for want of memory or time (exit {code}); see the log")
            elif code != 0:  # Lean reported an error: the axioms it did print don't make the check pass
                for e in res["entries"]:
                    if e["module"] in mods:
                        e["problems"].append(f"the axiom check exited {code}: see the log")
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
        # 2026-11-29: the log streams in as the build runs, gzip-compressed for a ".gz" name (a Q-041 build's 1.45 GB of
        # near-identical axiom lines, ~40 builds a day, is 11 MB compressed)
        log.close()
        if log.path and log.n:
            res["log_file"] = str(log.path)
    for e in res["entries"]:
        e["ok"] = not e["problems"]
    res["ok"] = bool(res["entries"]) and all(e["ok"] for e in res["entries"])
    return res


def summary(res: dict) -> str:
    """The kernel check in a few lines, for the steward and the report: which commit, the verdict, each entry that
    didn't pass, and the passing ones counted per claim when there are many (a manifest of hundreds of parts was hundreds
    of lines in every hand-back). A build that ran out of memory or time is said to be that, not a proof failure."""
    head = ("Kernel check: passed." if res["ok"] else
            "Kernel check: NOT COMPLETED (the build ran out of memory or time; this says nothing about the proofs)." if res.get("resource")
            else "Kernel check: FAILED.")
    lines = [head]
    if res.get("commit"):
        lines.append(f"- Checked commit {res['commit'][:12]}"
                     + (" with UNCOMMITTED changes (changed or untracked files): the verdict covers the working tree, not the commit" if res.get("dirty") else "") + ".")
    lines += [f"- {p}" for p in res["problems"]]
    passed: dict[str, list] = {}
    failed: dict[str, list] = {}
    for e in res["entries"]:
        (passed.setdefault(str(e.get("claim") or "?"), []) if e["ok"] else failed.setdefault("; ".join(e["problems"]), [])).append(e)
    for why, es in failed.items():  # a failed build fails every entry alike: one line for them, not hundreds
        if len(es) <= 5:
            for e in es:
                what = f"{e.get('claim') or '?'}{' (part: ' + str(e.get('part')) + ')' if e.get('scope') == 'part' else ''}"
                lines.append(f"- {what}: `{e.get('theorem')}` in {e.get('module')}: {why}")
        else:
            claims = sorted({str(e.get("claim") or "?") for e in es})
            lines.append(f"- {len(es)} entries ({', '.join(claims)}), in {len({e.get('module') for e in es})} modules: {why}")
    for claim, es in passed.items():
        if len(es) <= 5:
            for e in es:
                what = f"{claim}{' (part: ' + str(e.get('part')) + ')' if e.get('scope') == 'part' else ''}"
                lines.append(f"- {what}: `{e.get('theorem')}` in {e.get('module')}: kernel-checked, axioms " + (", ".join(e["axioms"]) or "none"))
        else:
            whole = sum(1 for e in es if e.get("scope") != "part")
            axioms = sorted({a for e in es for a in (e.get("axioms") or [])})
            lines.append(f"- {claim}: {len(es)} entries kernel-checked ({whole} stating the whole claim, {len(es) - whole} stating a part), "
                         f"axioms only {', '.join(axioms) or 'none'}.")
    if res.get("log_file"):
        lines.append(f"- Full build log: {res['log_file']}")
    return "\n".join(lines)
