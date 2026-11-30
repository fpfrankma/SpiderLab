"""Lab management: creating or importing a lab (transactional), a lab's own settings, pausing and resuming it,
archiving it, and the platform's limits. All of it is the director's, from his browser only (mc/web.py, like
publishing), and all of it goes through Config.edit: validated first, then an atomic write with a dated backup, and the
config in memory updated under a lock, so nothing needs a restart.

What a lab is stays what it was: `projects.<id>` (name, repos, default_repo, `lab`: {branch, ...}) plus `repos.<name>`
(url, base); the registry on the lab's own branch, kept by its steward (Spider Lab never writes it); the work queue,
checks, telemetry and notifications as for every lab. A lab created here starts paused (`lab.paused`): nothing
dispatches, nudges or wakes for it until the director resumes it. Its steward starts only from his click, and proposes
the initial plan as an inbox decision.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from .config import commit, git

PROVIDERS = ("claude", "codex")
MODES = ("derivation", "audit", "reproduction", "formalization", "statement")
MODE_NAMES = {"derivation": "Blind derivation", "audit": "Adversarial audit", "reproduction": "Evidence reproduction",
              "formalization": "Formalization (Lean)", "statement": "Statement audit (Lean)"}
DEFAULT_METHODS = ["derivation", "audit", "reproduction"]  # a new lab's verification: no Lean unless it asks for it
DEFAULT_STAGES = ["discovery", "screening", "investigation", "construction", "verification", "novelty", "publication"]
ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,23}$")
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$")
STAGE_RE = re.compile(r"^[a-z][a-z0-9 -]{0,29}$")


class Invalid(ValueError):
    """A refused change: `fields` names each bad field and why; nothing was written."""

    def __init__(self, fields: dict):
        self.fields = fields
        super().__init__("; ".join(f"{v}" for v in fields.values()))


def _get(data: dict, path: str, default=None):
    cur = data
    for k in path.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


def _set(data: dict, path: str, value):
    """Set a dotted path; None removes it (back to the default). A per-plan key under a section that holds one number
    for every plan (pace.hard_stop = 80) becomes a dict that keeps that number for the other plans."""
    keys = path.split(".")
    cur = data
    for i, k in enumerate(keys[:-1]):
        nxt = cur.get(k)
        if not isinstance(nxt, dict):
            if isinstance(nxt, (int, float)) and i == len(keys) - 2 and keys[-1] in PROVIDERS:
                nxt = {p: nxt for p in PROVIDERS}
            else:
                nxt = {}
            cur[k] = nxt
        cur = nxt
    if value is None:
        cur.pop(keys[-1], None)
    else:
        cur[keys[-1]] = value


# ---- the platform's limits --------------------------------------------------------------------------------------
# (key, label, kind, low, high, default, help, group). Only settings that exist in config already (or the launch gates
# and start-trouble hold, constants until now), each with a range that keeps its safeguard meaningful.
LIMITS = [
    ("pace.hard_stop.claude", "Claude: hard stop", "pct", 50, 100, 80, "Percent of any Claude window at which no step starts.", "simple"),
    ("pace.hard_stop.codex", "ChatGPT: hard stop", "pct", 50, 100, 80, "Percent of any ChatGPT window at which no step starts.", "simple"),
    ("pace.ahead_allowed.claude", "Claude: tolerance for running ahead", "pts", 0, 50, 2,
     "Points the plan may run ahead of its even weekly line before its token steps wait.", "simple"),
    ("pace.ahead_allowed.codex", "ChatGPT: tolerance for running ahead", "pts", 0, 50, 2,
     "Points the plan may run ahead of its even weekly line before its token steps wait.", "simple"),
    ("autopilot.max_concurrent", "Steps running at once, per lab", "int", 1, 10, 2,
     "Queued steps Spider Lab keeps running at once in each lab (a lab may set its own).", "simple"),
    ("autopilot.max_per_day", "Launches a day, per lab", "int", 0, 10000, 4,
     "Steps Spider Lab starts by itself in a lab each day (0: no cap). Your Start now doesn't count.", "advanced"),
    ("autopilot.direction_budget", "Steps a week, per direction", "int", 0, 500, 15,
     "Started steps per direction per week before its next milestone review (0: no cap).", "advanced"),
    ("autopilot.every_hours", "Steward check-in interval", "hours", 0.5, 48, 4,
     "How often a steward with idle directions is asked to queue next steps.", "advanced"),
    ("autopilot.fable_per_day", "Fable runs a day", "int", 0, 20, 1, "Steps on Fable a day, across labs (0: no cap).", "advanced"),
    ("pace.unknown_daily", "Launches a day on an unreported plan", "int", 0, 50, 1,
     "For a plan that doesn't report its weekly use, launches a day across labs (0: no cap).", "advanced"),
    ("gates.disk_gb", "Disk free below which nothing starts", "gb", 1, 1000, 20, "Each step gets its own worktree.", "advanced"),
    ("gates.free_cores", "Free cores a CPU step waits for", "int", 0, 128, 2, "For steps marked cpu or both.", "advanced"),
    ("start_trouble.fails", "Failed starts before a provider is held", "int", 1, 10, 2,
     "Sessions that fail to open on one provider within the window before its new steps wait.", "advanced"),
    ("start_trouble.window_minutes", "Failed-start window", "minutes", 1, 240, 15, "", "advanced"),
    ("start_trouble.hold_minutes", "Hold after failed starts", "minutes", 1, 240, 10, "", "advanced"),
    ("start_trouble.restart_gap_minutes", "Least time between connection restarts", "minutes", 1, 1440, 30, "", "advanced"),
    ("advisor.provider", "Advisor's provider", "provider", None, None, "claude",
     "Claude by default; with only Codex set up it runs there, read-only, with the same tools.", "advanced"),
    ("advisor.model", "Advisor's model", "model", None, None, "opus", "The model the advisor runs on (one of its provider's).", "advanced"),
] + [(f"lab_checks.{m}.{f}", f"{MODE_NAMES[m]}: {'checker' if f == 'provider' else 'model'}", "provider" if f == "provider" else "model",
      None, None, d, "The default checker for this mode; a lab may name its own.", "advanced")
     for m, defaults in (("audit", ("claude", "claude-fable-5-2")), ("derivation", ("claude", "claude-fable-5-2")),
                         ("reproduction", ("claude", None)), ("formalization", ("codex", None)))
     for f, d in zip(("provider", "model"), defaults)]
LIMIT = {x[0]: x for x in LIMITS}


def _check_value(label: str, kind: str, lo, hi, value):
    """A value for one setting, or raise with a plain reason. None means back to the default."""
    if value is None or value == "":
        return None
    if kind == "provider":
        if value not in PROVIDERS:
            raise ValueError(f"{label}: claude or codex")
        return value
    if kind == "model":
        v = str(value).strip()
        if not MODEL_RE.match(v):
            raise ValueError(f"{label}: a model name like opus or gpt-6.2-astra")
        return v
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}: a number") from None
    if kind in ("int", "pct") and num != int(num):
        raise ValueError(f"{label}: a whole number")
    if (lo is not None and num < lo) or (hi is not None and num > hi):
        raise ValueError(f"{label}: between {lo:g} and {hi:g}")
    return int(num) if kind in ("int", "pct") or num == int(num) else num


def limits_view(manager) -> dict:
    """The Limits panel: each setting with its range, default and value, and each plan's use beside its limits."""
    cfg, data = manager.cfg, manager.cfg.data
    pace = manager.pace()
    rows = []
    for key, label, kind, lo, hi, default, help_, group in LIMITS:
        if key.startswith(("pace.hard_stop.", "pace.ahead_allowed.")):
            sect = _get(data, key.rsplit(".", 1)[0])
            plan = key.rsplit(".", 1)[1]
            value = sect.get(plan) if isinstance(sect, dict) else sect
            explicit = value is not None
            value = default if value is None else value
        elif key == "autopilot.every_hours":
            value = _get(data, key)
            explicit = value is not None
            value = value if explicit else (data.get("afk") or {}).get("every_hours", default)
        else:
            value = _get(data, key)
            explicit = value is not None
            value = default if value is None else value
        rows.append({"key": key, "label": label, "kind": kind, "lo": lo, "hi": hi, "default": default, "value": value,
                     "set": explicit, "help": help_, "group": group})
    use = {}
    for p in PROVIDERS:
        pp = pace.get(p) or {}
        conf = (data.get("pace") or {}).get("ahead_allowed")  # the tolerance as set, also while the plan's use is unreported
        from .core import PACE_SLACK
        allowed = pp.get("allowed") if pp.get("allowed") is not None else float((conf.get(p) if isinstance(conf, dict) else conf) or PACE_SLACK)
        use[p] = {"state": pp.get("state"), "used": pp.get("used"), "target": pp.get("target"), "ahead": pp.get("ahead"),
                  "allowed": allowed, "peak": plan_peak(manager, p), "hard_stop": manager.hard_stop(p)}
    return {"limits": rows, "use": use, "providers": providers_view(manager), "models": {p: manager.models(p) for p in PROVIDERS}, "labs": {pid: {k: v for k, v in (p.get("lab") or {}).items() if k in ("max_concurrent", "max_per_day")}
                                                 for pid, p in cfg.projects.items() if isinstance(p.get("lab"), dict)}}


def providers_view(manager) -> dict:
    """Which providers are set up here, and what that means: both recommended (independent cross-checks across model
    families, and the load spread over two plans), either one enough."""
    on = manager.providers_on()
    st = {p: (manager.providers[p].status() if p in manager.providers else {"ok": False}) for p in PROVIDERS}
    text = ("Both Claude and Codex are set up: checks run across model families." if len(on) == 2 else
            f"Only {'Claude' if on == ['claude'] else 'Codex (ChatGPT)'} is set up. That works: every step runs on it, and the "
            "independent checks are same-family audits, marked as such. Setting up the other too is recommended." if on else
            "No model provider is set up yet: sign in to Claude Code or Codex on this machine (python -m mc doctor).")
    return {"on": on, "text": text, "detail": {p: {"ok": bool(st[p].get("ok")), "detail": st[p].get("detail") or ""} for p in PROVIDERS}}


def _publish_dest(value) -> dict | None:
    """A lab's own publication destination from its settings: a GitHub `owner/name`, or a git URL or local path (a
    bare repository, e.g. for a dry run), optionally `#branch`. Empty: the platform's."""
    v = str(value or "").strip()
    if not v:
        return None
    v, _, branch = v.partition("#")
    branch = branch.strip() or "main"
    if not _branch_ok(branch):
        raise ValueError("Publishes to: the branch after # isn't a valid branch name")
    if re.match(r"^[\w.-]+/[\w.-]+$", v) and not os.path.isabs(v):
        return {"repo": v, "branch": branch}
    if re.match(r"^(https://|ssh://|git@|file://)", v) or os.path.isabs(os.path.expanduser(v)):
        return {"url": v, "branch": branch}
    raise ValueError("Publishes to: a GitHub owner/name, a git URL, or a folder on this computer")


def plan_peak(manager, provider: str) -> float | None:
    """A plan's fullest live window, in percent: what its hard stop is measured against."""
    u, now = manager.db.usage(), time.time()
    if provider == "claude":
        info = (u.get("claude") or {}).get("info") or {}
        vals = [w.get("utilization") for w in (info.get("windows") or {}).values() if not w.get("resets_at") or w["resets_at"] > now]
        vals = [float(x) for x in vals + [info.get("utilization")] if x is not None]
        return round(100 * max(vals), 1) if vals else None
    wins = (u.get("codex") or {}).get("windows") or []
    return round(max(float(w.get("usedPercent") or 0) for w in wins), 1) if wins else None


def set_limits(manager, changes: dict) -> dict:
    """Validate every change, then apply them in one edit. Refused as a whole on any bad value."""
    if not isinstance(changes, dict) or not changes:
        raise Invalid({"_": "nothing to change"})
    errors, clean = {}, {}
    for key, value in changes.items():
        spec = LIMIT.get(key)
        if not spec:
            errors[key] = f"{key}: not a setting Spider Lab lets you change here"
            continue
        try:
            clean[key] = _check_value(spec[1], spec[2], spec[3], spec[4], value)
        except ValueError as e:
            errors[key] = str(e)
    if errors:
        raise Invalid(errors)

    def apply(raw):
        for key, value in clean.items():
            _set(raw, key, value)
    manager.cfg.edit(apply, "limits: " + ", ".join(f"{k}={v}" for k, v in clean.items()))
    _context(manager)
    return limits_view(manager)


def _context(manager):
    """A policy change shows in the research records at once, not on the next five-minute tick (improve.capture_context
    adds a context row when anything in it, the config included, changed)."""
    try:
        from . import improve
        improve.capture_context(manager)
    except Exception:  # noqa: BLE001 - the change stands; the next tick captures it
        pass


# ---- a lab's own settings ----------------------------------------------------------------------------------------
def lab_view(manager, pid: str) -> dict:
    """A lab's own settings next to the platform's shared ones (read-only here: they're changed on Compute)."""
    cfg = manager.cfg
    p = cfg.projects.get(pid)
    if not p:
        raise ValueError(f"no lab {pid}")
    own = p.get("lab") if isinstance(p.get("lab"), dict) else {}
    ap = cfg.get("autopilot") or {}
    state = "archived" if own.get("archived") else "paused" if own.get("paused") else "autonomous" if pid in (ap.get("labs") or []) else "manual"
    plat = limits_view(manager)
    return {"id": pid, "name": p.get("name", pid), "state": state,
            "own": {"discipline": own.get("discipline") or "", "max_concurrent": own.get("max_concurrent"), "max_per_day": own.get("max_per_day"),
                    "methods": manager.lab_methods(pid), "methods_set": bool(own.get("methods")),
                    "checks": {m: (own.get("checks") or {}).get(m) for m in MODES if (own.get("checks") or {}).get(m)},
                    "require_formal": bool(own.get("require_formal")), "branch": own.get("branch"),
                    "publish": own.get("publish"),
                    "repos": p.get("repos") or [], "default_repo": p.get("default_repo"), "onboarded": own.get("onboarded")},
            "platform": {"max_concurrent": int(ap.get("max_concurrent", 2)), "max_per_day": int(ap.get("max_per_day", 4)),
                         "checks": {m: (cfg.get("lab_checks") or {}).get(m) or {} for m in MODES},
                         "use": plat["use"], "gates": {"disk_gb": manager.gate_value("disk_gb"), "free_cores": manager.gate_value("free_cores")}},
            "publish": bool((cfg.get("publish") or {}).get("repo") or (cfg.get("publish") or {}).get("url")),
            "platform_publish": (cfg.get("publish") or {}).get("repo") or ("a configured repository" if (cfg.get("publish") or {}).get("url") else None),
            "providers": providers_view(manager), "models": plat["models"]}


def set_lab(manager, pid: str, changes: dict) -> dict:
    """Change a lab's own settings (its name, discipline, verification methods and checkers, Lean before publishing, steps
    at once and launches a day). None for a value means: use the platform's."""
    cfg = manager.cfg
    if pid not in cfg.projects:
        raise ValueError(f"no lab {pid}")
    errors, ops = {}, []
    for key, value in (changes or {}).items():
        try:
            if key == "name":
                v = str(value or "").strip()
                if not 1 <= len(v) <= 80:
                    raise ValueError("Name: 1 to 80 characters")
                ops.append((f"projects.{pid}.name", v))
            elif key == "discipline":
                v = str(value or "").strip()
                if len(v) > 60:
                    raise ValueError("Discipline: at most 60 characters")
                ops.append((f"projects.{pid}.lab.discipline", v or None))
            elif key in ("max_concurrent", "max_per_day"):
                lo, hi = (1, 10) if key == "max_concurrent" else (0, 10000)  # launches a day: 0 is no cap
                ops.append((f"projects.{pid}.lab.{key}", _check_value("Steps at once" if key == "max_concurrent" else "Launches a day", "int", lo, hi, value)))
            elif key == "methods":
                ms = _methods(value)
                ops.append((f"projects.{pid}.lab.methods", ms))
            elif key == "require_formal":
                ops.append((f"projects.{pid}.lab.require_formal", True if value else None))
            elif key == "publish":
                dest = _publish_dest(value)
                if dest and any(_norm_url(dest.get("url") or "") == _norm_url(r.get("url")) for r in cfg.repos.values()):
                    raise ValueError("Publishes to: that is one of the labs' research repositories")
                ops.append((f"projects.{pid}.lab.publish", dest))
            elif key == "checks":
                if not isinstance(value, dict):
                    raise ValueError("Checkers: one per mode")
                for m, c in value.items():
                    if m not in MODES:
                        raise ValueError(f"Checkers: no mode {m}")
                    if not c:
                        ops.append((f"projects.{pid}.lab.checks.{m}", None))
                        continue
                    prov = _check_value(f"{MODE_NAMES[m]}: checker", "provider", None, None, c.get("provider"))
                    model = _check_value(f"{MODE_NAMES[m]}: model", "model", None, None, c.get("model"))
                    ops.append((f"projects.{pid}.lab.checks.{m}", {"provider": prov, "model": model} if prov else None))
            else:
                raise ValueError(f"{key}: not a lab setting")
        except ValueError as e:
            errors[key] = str(e)
    if errors:
        raise Invalid(errors)
    if not ops:
        raise Invalid({"_": "nothing to change"})

    def apply(raw):
        if pid not in raw.get("projects", {}):
            raise ValueError(f"no lab {pid}")
        if not isinstance(raw["projects"][pid].get("lab"), dict):
            raw["projects"][pid]["lab"] = {}
        for path, value in ops:
            _set(raw, path, value)
        meth = raw["projects"][pid]["lab"].get("methods")
        if raw["projects"][pid]["lab"].get("require_formal") and meth and "formalization" not in meth:
            raise Invalid({"require_formal": "Lean before publishing needs Formalization among the verification methods"})
    cfg.edit(apply, f"lab {pid}: " + ", ".join(p.rsplit(".", 1)[-1] for p, _ in ops))
    _context(manager)
    return lab_view(manager, pid)


def _methods(value) -> list[str] | None:
    if value is None:
        return None
    ms = [m for m in MODES if m in (value or [])]
    if not ms:
        raise ValueError("Verification: choose at least one method")
    bad = [m for m in value if m not in MODES]
    if bad:
        raise ValueError(f"Verification: no method {', '.join(map(str, bad))}")
    if "statement" in ms and "formalization" not in ms:
        raise ValueError("Verification: a statement audit checks formalizations: add Formalization, or drop it")
    return ms


def set_running(manager, pid: str, on: bool) -> dict:
    """Pause or resume a lab. Resuming is the director's explicit authorization of autonomous operation: the lab joins
    `autopilot.labs` (Spider Lab starts its queued steps, its steward is asked to keep the queue moving, its research
    sessions are nudged, its steward's weekly update wakes). Pausing stops all of that; nothing running is stopped."""
    cfg = manager.cfg
    p = cfg.projects.get(pid)
    if not p or not manager.labs.spec(pid):
        raise ValueError(f"no lab {pid}")
    if (p.get("lab") or {}).get("archived"):
        raise ValueError("an archived lab doesn't run: unarchive it first")

    def apply(raw):
        proj = raw["projects"][pid]
        if not isinstance(proj.get("lab"), dict):
            proj["lab"] = {}
        lab = proj["lab"]
        labs = raw.setdefault("autopilot", {}).setdefault("labs", [])
        if on:
            lab.pop("paused", None)
            if pid not in labs:
                labs.append(pid)
        else:
            lab["paused"] = True
            if pid in labs:
                labs.remove(pid)
    cfg.edit(apply, f"lab {pid}: {'resumed (autonomous)' if on else 'paused'}")
    _context(manager)
    return lab_view(manager, pid)


def set_archived(manager, pid: str, archived: bool) -> dict:
    """Archive a lab (it leaves the active lists and nothing runs for it; its repository, registry, worktrees,
    transcripts, research records and claim history are kept) or bring it back (paused). Nothing is deleted."""
    cfg = manager.cfg
    if pid not in cfg.projects:
        raise ValueError(f"no lab {pid}")

    def apply(raw):
        proj = raw["projects"][pid]
        if not isinstance(proj.get("lab"), dict):
            proj["lab"] = {}
        lab = proj["lab"]
        labs = (raw.get("autopilot") or {}).get("labs") if isinstance(raw.get("autopilot"), dict) else None
        labs = labs if isinstance(labs, list) else []
        if archived:
            lab["archived"], lab["paused"] = True, True
            if pid in labs:
                labs.remove(pid)
        else:
            lab.pop("archived", None)
            lab["paused"] = True
    cfg.edit(apply, f"lab {pid}: {'archived' if archived else 'unarchived'}")
    _context(manager)
    return lab_view(manager, pid)


# ---- onboarding ------------------------------------------------------------------------------------------------
def _rmtree(path: Path):
    def clear(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if path.exists():
        shutil.rmtree(path, onerror=clear)


def _quiet_env() -> dict:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def _remote_head(url: str) -> tuple[str | None, str | None]:
    """(the remote's default branch, an error) for a URL or a local path, through the director's own git credentials."""
    try:
        r = subprocess.run(["git", "ls-remote", "--symref", url, "HEAD"], capture_output=True, text=True, timeout=90,
                           env=_quiet_env(), encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return None, "the repository didn't answer within 90 seconds"
    except OSError as e:
        return None, f"git isn't available: {e}"
    if r.returncode != 0:
        return None, (r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else "git couldn't read it"
    m = re.search(r"ref:\s*refs/heads/(\S+)\s+HEAD", r.stdout)
    return (m.group(1) if m else None), None


def _branch_ok(name: str) -> bool:
    try:
        return subprocess.run(["git", "check-ref-format", "--branch", name], capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return bool(re.match(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,60}$", name))


def _norm_url(u: str) -> str:
    u = str(u or "").strip().rstrip("/")
    return re.sub(r"\.git$", "", u.replace("\\", "/")).lower()


def plan(manager, data: dict, probe: bool = True) -> dict:
    """Check everything a new lab needs before anything is created, and return the normalized plan. Raises Invalid with
    one plain message per field. `probe` reads the repository to import (git ls-remote), read-only."""
    cfg, errors = manager.cfg, {}
    ident, repo, meth, res = (data.get(k) or {} for k in ("identity", "repository", "methodology", "resources"))
    name = str(ident.get("name") or "").strip()
    if not 1 <= len(name) <= 80:
        errors["name"] = "Name the lab (up to 80 characters)"
    pid = str(ident.get("id") or "").strip().lower() or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24]
    if not ID_RE.match(pid or ""):
        errors["id"] = "Short name: 2 to 24 lowercase letters, digits or dashes, starting with a letter"
    elif pid in cfg.projects:
        errors["id"] = f"There is already a project called {pid}"
    elif (cfg.dir / "projects" / pid).exists():
        errors["id"] = f"{pid} was used before (its project folder still exists): choose another short name"
    discipline = str(ident.get("discipline") or "").strip()
    if not 2 <= len(discipline) <= 60:
        errors["discipline"] = "Name the discipline (e.g. computational ecology)"
    objective = str(ident.get("objective") or "").strip()
    if not 10 <= len(objective) <= 400:
        errors["objective"] = "One sentence: what the lab exists to produce (10 to 400 characters)"
    description = str(ident.get("description") or "").strip()[:2000]
    directions = [x.strip(" -*\t") for x in str(ident.get("directions") or "").splitlines() if x.strip(" -*\t")][:12]
    mode = repo.get("mode") or "new"
    out_repo: dict = {"mode": mode}
    if mode == "import":
        url = str(repo.get("url") or "").strip()
        if not url:
            errors["url"] = "The repository's URL, or a folder on this computer"
        else:
            if re.match(r"^[A-Za-z]:[\\/]|^/|^~", url):
                path = Path(os.path.expanduser(url))
                if not path.exists():
                    errors["url"] = f"No folder {url} on this computer"
                url = str(path)
            same = next((k for k, r in cfg.repos.items() if _norm_url(r.get("url")) == _norm_url(url)), None)
            key = same or str(repo.get("name") or "").strip() or re.sub(r"\.git$", "", re.split(r"[\\/:]", url.rstrip("/\\"))[-1])
            if not REPO_RE.match(key or ""):
                errors["repo_name"] = "Repository name: letters, digits, dots, dashes or underscores"
            elif not same and (key in cfg.repos or (cfg.dir / "repos" / key).exists()):
                errors["repo_name"] = f"A repository called {key} is already in Spider Lab: name this one differently"
            base = str(repo.get("base") or "").strip() or None
            if probe and "url" not in errors:
                head, err = _remote_head(url)
                if err:
                    errors["url"] = f"Spider Lab couldn't read it: {err}"
                base = base or head
            if same:
                base = base or cfg.repos[same].get("base", "main")
            out_repo.update(url=url, key=key, base=base or "main", existing=bool(same))
    elif mode == "new":
        key = str(repo.get("name") or "").strip() or f"{pid}-research"
        if not REPO_RE.match(key):
            errors["repo_name"] = "Repository name: letters, digits, dots, dashes or underscores"
        elif key in cfg.repos or (cfg.dir / "repos" / key).exists() or (cfg.dir / "origins" / f"{key}.git").exists():
            errors["repo_name"] = f"A repository called {key} is already in Spider Lab: name this one differently"
        out_repo.update(key=key, base="main", existing=False)
    else:
        errors["mode"] = "Create a new repository or import one"
    branch = str(repo.get("branch") or "lab").strip()
    if not _branch_ok(branch):
        errors["branch"] = "Registry branch: a valid git branch name"
    elif branch == out_repo.get("base"):
        errors["branch"] = "The registry gets its own branch: Spider Lab never writes the research branch"
    elif out_repo.get("existing"):
        clash = next((p for p, x in cfg.projects.items() if out_repo["key"] in (x.get("repos") or [])
                      and ((x.get("lab") or {}).get("branch") if isinstance(x.get("lab"), dict) else None) in (branch, None)), None)
        if clash:
            errors["branch"] = f"{clash} keeps its registry on that branch of this repository: choose another branch name"
    out_repo["branch"] = branch
    stages = [s.strip().lower() for s in (meth.get("stages") if isinstance(meth.get("stages"), list) else str(meth.get("stages") or "").split(",")) if s.strip()]
    stages = stages or list(DEFAULT_STAGES)
    if not 3 <= len(stages) <= 12 or not all(STAGE_RE.match(s) for s in stages) or len(set(stages)) != len(stages):
        errors["stages"] = "Stages: 3 to 12 distinct short names, in order, comma-separated"
    try:
        methods = _methods(meth.get("methods") if meth.get("methods") is not None else list(DEFAULT_METHODS))
    except ValueError as e:
        errors["methods"], methods = str(e), []
    require_formal = bool(meth.get("require_formal"))
    if require_formal and "formalization" not in (methods or []):
        errors["require_formal"] = "Lean before publishing needs Formalization among the verification methods"
    evidence = str(meth.get("evidence") or "").strip()[:2000]
    criteria = str(meth.get("publication") or "").strip()[:2000]
    caps = {}
    for key, label, lo, hi in (("max_concurrent", "Steps at once", 1, 10), ("max_per_day", "Launches a day", 0, 10000)):
        try:
            caps[key] = _check_value(label, "int", lo, hi, res.get(key))
        except ValueError as e:
            errors[key] = str(e)
    if errors:
        raise Invalid(errors)
    return {"providers": manager.providers_on(),
            "id": pid, "name": name, "discipline": discipline, "objective": objective, "description": description,
            "directions": directions, "repo": out_repo, "stages": stages, "methods": methods, "require_formal": require_formal,
            "evidence": evidence, "publication": criteria, **{k: v for k, v in caps.items() if v is not None}}


def charter(pl: dict) -> str:
    """The lab's charter (PROJECT.md): what every session in the lab starts with, and the steward builds LAB.md from."""
    dirs = "\n".join(f"- {d}" for d in pl["directions"]) or "- (none yet: the steward proposes them)"
    meth = ", ".join(MODE_NAMES[m] for m in pl["methods"])
    return (f"---\nphase: new lab\ndiscipline: {pl['discipline']}\ncreated: {time.strftime('%Y-%m-%d')}\n---\n"
            f"{pl['description'] or pl['objective']}\n\n"
            f"## Charter\n\n**Discipline:** {pl['discipline']}\n\n**Objective:** {pl['objective']}\n\n"
            f"**Initial research directions:**\n{dirs}\n\n"
            f"## Methodology\n\n**Pipeline stages:** {', '.join(pl['stages'])}\n\n"
            f"**Evidence requirements:** {pl['evidence'] or 'every claim linked to the data, code and runs behind it; agent reports marked as such until independently checked'}\n\n"
            f"**Verification methods:** {meth}\n\n"
            f"**Publication criteria:** {pl['publication'] or 'every published claim reviewed or better by an independent checker, with a dated novelty check'}"
            + (" Lean formalization of every published claim is required before publishing." if pl["require_formal"] else "") + "\n")


def onboard(ctx, data: dict) -> dict:
    """Create or import a lab, all or nothing. Everything is checked first (plan); then the repository is prepared (a
    new one: a local repository with a local bare origin under Spider Lab's home; an import: a clone, never written to);
    then the project's charter and memory; and only then the config, as the last step. Any failure removes what this
    attempt created and leaves no lab behind, so the director can retry or discard. The lab starts paused; its steward
    is a separate step (start_steward), retried as often as needed."""
    manager, cfg = ctx.manager, ctx.cfg
    pl = plan(manager, data)
    pid, r = pl["id"], pl["repo"]
    created: list[Path] = []
    pdir = cfg.dir / "projects" / pid
    clone = cfg.path("repos") / r["key"]
    step = "preparing the repository"
    try:
        if r["mode"] == "new":
            origin = cfg.path("origins") / f"{r['key']}.git"
            created.append(origin)
            git(origin.parent, "init", "-q", "--bare", "-b", "main", str(origin))
            seed = Path(tempfile.mkdtemp(prefix="spiderlab-seed-"))
            try:
                git(seed, "init", "-q", "-b", "main")
                (seed / "README.md").write_text(f"# {pl['name']}\n\n{pl['description'] or pl['objective']}\n\nResearch repository for "
                                                f"{pl['name']} ({pl['discipline']}), created by Spider Lab on {time.strftime('%Y-%m-%d')}. "
                                                f"The lab's registry lives on the `{r['branch']}` branch.\n", encoding="utf-8")
                commit(seed, f"{pl['name']}: research repository")
                git(seed, "push", "-q", str(origin), "HEAD:main")
            finally:
                _rmtree(seed)
            url = str(origin)
        else:
            url = r["url"]
        if not (clone / ".git").exists():
            created.append(clone)
            git(clone.parent, "clone", "--quiet", "--no-checkout", url, r["key"], timeout=3600)
        if git(clone, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{r['base']}", check=False).returncode != 0:
            raise ValueError(f"the repository has no `{r['base']}` branch: name the research branch")
        step = "writing the charter"
        created.append(pdir)
        pdir.mkdir(parents=True)
        (pdir / "PROJECT.md").write_text(charter(pl), encoding="utf-8")
        (pdir / "MEMORY.md").write_text(f"# {pl['name']}: shared memory\n", encoding="utf-8")
        step = "saving the lab's settings"
        lab = {"branch": r["branch"], "discipline": pl["discipline"], "paused": True, "onboarded": time.strftime("%Y-%m-%d"),
               "methods": pl["methods"], **({"require_formal": True} if pl["require_formal"] else {}),
               **{k: pl[k] for k in ("max_concurrent", "max_per_day") if pl.get(k) is not None}}

        def apply(raw):
            if pid in raw.get("projects", {}):
                raise ValueError(f"there is already a project called {pid}")
            if not r.get("existing"):
                if r["key"] in raw.get("repos", {}):
                    raise ValueError(f"a repository called {r['key']} appeared meanwhile")
                raw.setdefault("repos", {})[r["key"]] = {"url": url, "base": r["base"]}
            raw.setdefault("projects", {})[pid] = {"name": pl["name"], "repos": [r["key"]], "default_repo": r["key"], "lab": lab}
        cfg.edit(apply, f"lab {pid} created ({r['mode']})")
    except Exception as e:
        for path in reversed(created):
            try:
                _rmtree(path)
            except OSError:
                pass
        if isinstance(e, Invalid):
            raise
        raise RuntimeError(f"creating the lab stopped while {step}: {e}. Nothing was kept; you can try again.") from e
    try:  # the lab exists from here on; the history of its charter is a nicety
        commit(cfg.dir / "projects", f"{pid}: lab created in Spider Lab")
    except Exception:  # noqa: BLE001
        pass
    _context(manager)
    return {"lab": pid, "repo": r["key"], "url": url, "base": r["base"], "branch": r["branch"], "mode": r["mode"]}
