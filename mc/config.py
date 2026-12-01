"""Where Spider Lab keeps things, its settings, and the rules that keep agent sessions on the
director's subscriptions.

    ~/.mission-control/            (MC_HOME to move it)
        config.json                projects, repositories, provider settings (from seed/ on first run)
        projects/<id>/PROJECT.md   what the project is and where it stands
        projects/<id>/MEMORY.md    the project's shared memory: findings, decisions, conventions
        projects/.git              history of every memory change
        mc.db                      SQLite: sessions, their events, approvals, usage snapshots
        repos/  worktrees/         Spider Lab's own clones, and one worktree per session
        token                      the dashboard's access token

No provider credential is ever read, stored or passed on here. Claude sessions run the director's
own logged-in Claude Code; Codex sessions run the director's own logged-in Codex. API-key variables
are removed from their environment, so neither can silently switch to API billing.
"""
from __future__ import annotations

import copy
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "seed"

# Variables that would make a CLI bill an API account instead of using the subscription login.
BILLING_ENV = ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL",
               "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
               "OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"]

DEFAULTS = {
    "server": {"host": "127.0.0.1", "port": 8770},
    "providers": {
        "claude": {"enabled": True, "cli_path": None, "models": ["default", "opus", "sonnet", "haiku", "claude-fable-5-2"],
                   # a retired model and the one that runs in its place (Manager.current_model)
                   "replaced": {"claude-fable-5-1": "claude-fable-5-2"}, "permission_mode": "auto"},
        "codex": {"enabled": True, "cli_path": "codex", "model": None, "sandbox": "workspace-write",
                  "approval_policy": "on-request", "approvals_reviewer": "auto_review", "allow_credits": False},
        "manual": {"enabled": True, "targets": ["ChatGPT app", "Claude app"]},
    },
    "farm": {"server": None, "token_from": "~/.farm.json", "poll_seconds": 120},
    # Who checks by default, per verification mode: a different family from the labs' GPT-6.2 researchers.
    "lab_checks": {"audit": {"provider": "claude", "model": "claude-fable-5-2"},
                   "derivation": {"provider": "claude", "model": "claude-fable-5-2"},
                   "reproduction": {"provider": "claude", "model": None}},
    "repo_fetch_minutes": 15,
    "context_chars": 12000,
}


def home() -> Path:
    return Path(os.environ.get("MC_HOME") or Path.home() / ".mission-control").expanduser()


def _merge(base: dict, over: dict) -> dict:
    out = json.loads(json.dumps(base))
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Config:
    BACKUPS_KEPT = 200  # dated copies of config.json kept in config-backups/ (oldest removed first)

    def __init__(self, path: Path | None = None):
        self.dir = path or home()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / "config.json"
        self._lock = threading.RLock()
        self.init()
        self.reload()

    def edit(self, change, why: str = "") -> dict:
        """The one way Spider Lab changes its own config while running (lab onboarding and settings, the limits): read
        the file as written (defaults stay out of it), apply `change(raw)` to a copy, let it raise to refuse, keep a dated
        backup of the file as it was, write a temporary file and swap it in (os.replace), then update the config in
        memory, all under one lock. Nothing restarts: everything reads `data` live. Returns the new raw config."""
        with self._lock:
            raw = json.loads(self.file.read_text(encoding="utf-8"))
            new = copy.deepcopy(raw)
            change(new)
            if new == raw:
                return raw
            text = json.dumps(new, indent=2, ensure_ascii=False) + "\n"
            json.loads(text)  # what's written must read back
            bdir = self.dir / "config-backups"
            bdir.mkdir(exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
            shutil.copy2(self.file, bdir / f"config-{stamp}.json")
            (bdir / f"config-{stamp}.why").write_text(why or "edit", encoding="utf-8")
            tmp = self.file.with_name("config.json.tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self.file)
            self.data = _merge(DEFAULTS, new)
            olds = sorted(bdir.glob("config-*.json"))
            for f in olds[:-self.BACKUPS_KEPT]:
                f.unlink(missing_ok=True)
                f.with_suffix(".why").unlink(missing_ok=True)
            return new

    def raw(self) -> dict:
        """config.json as written (without the defaults merged in)."""
        with self._lock:
            return json.loads(self.file.read_text(encoding="utf-8"))

    def init(self):
        """First run: copy the seed configuration (no labs: they're added from the page; seed/examples/ has a configured
        one) and any seed projects, and start the projects' history."""
        if not self.file.exists():
            shutil.copy(SEED / "config.json", self.file)
        pdir = self.dir / "projects"
        if not pdir.exists():
            if (SEED / "projects").is_dir():
                shutil.copytree(SEED / "projects", pdir)
            else:
                pdir.mkdir(parents=True)
            git(pdir, "init", "-q", "-b", "main")
            commit(pdir, "Projects seeded")

    def reload(self):
        with self._lock:
            self.data = _merge(DEFAULTS, json.loads(self.file.read_text(encoding="utf-8")))

    def __getitem__(self, k):
        return self.data[k]

    def get(self, k, default=None):
        return self.data.get(k, default)

    def provider(self, name: str) -> dict:
        return self.data["providers"].get(name, {})

    @property
    def projects(self) -> dict:
        return self.data.get("projects", {})

    @property
    def repos(self) -> dict:
        return self.data.get("repos", {})

    def token(self) -> str:
        f = self.dir / "token"
        if not f.exists():
            f.write_text(secrets.token_urlsafe(24) + "\n")
            if os.name != "nt":
                os.chmod(f, 0o600)
        return f.read_text().strip()

    def director_secret(self) -> str:
        """The director's browser session secret, which is not the token. Scripts, the CLI and agents authenticate with
        the token (`<home>/token`), which agents can read. The browser logs in with the token once and then holds this
        secret instead, so the director-only actions (publishing, the research dataset, the real machines' controls)
        need something no agent process has. It lives in `<home>/private/`, which Codex's sandbox accounts are
        denied (improve.ensure_private) and Claude's tool guard refuses (providers/claude.py PRIVATE_RE)."""
        f = self.dir / "private" / "director-session"
        f.parent.mkdir(parents=True, exist_ok=True)
        if not f.exists():
            f.write_text(secrets.token_urlsafe(32) + "\n")
            if os.name != "nt":
                os.chmod(f, 0o600)
        return f.read_text().strip()

    def path(self, *parts) -> Path:
        p = self.dir.joinpath(*parts)
        p.mkdir(parents=True, exist_ok=True)
        return p


def agent_env() -> tuple[dict, list[str]]:
    """The environment for agent CLIs: this process's, minus anything that would bill an API."""
    env = dict(os.environ)
    removed = [k for k in BILLING_ENV if env.pop(k, None) is not None]
    return env, removed


def scrub_process_env() -> list[str]:
    """Remove billing variables from this process too, so libraries that inherit os.environ
    (the Claude Agent SDK spawns its CLI with it) can't pick them up."""
    removed = [k for k in BILLING_ENV if os.environ.pop(k, None) is not None]
    return removed


def git(cwd, *args, check=True, timeout=600, env=None) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace", env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {(r.stderr or r.stdout).strip()}")
    return r


def commit(cwd, message: str):
    git(cwd, "add", "-A")
    if git(cwd, "diff", "--cached", "--quiet", check=False).returncode:
        ident = [] if git(cwd, "config", "user.email", check=False).stdout.strip() else \
            ["-c", "user.name=Spider Lab", "-c", "user.email=mission-control@localhost"]
        git(cwd, *ident, "commit", "-q", "-m", message)


def commit_paths(cwd, paths: list[str], message: str, ident: dict | None = None) -> bool:
    """Commit exactly these paths (files or folders, relative to cwd) and refuse if anything else ends up staged: what
    goes public is what was named, never a leftover. `ident` ({name, email}) is the author and committer, over anything
    the environment or git config says (a public commit never carries the machine's git email). Returns whether there
    was anything to commit."""
    present = [p for p in paths if (Path(cwd) / p).exists()]  # a removed path's deletion is already staged (git rm)
    if present:
        git(cwd, "add", "-A", "--", *present)
    staged =[x for x in git(cwd, "diff", "--cached", "--name-only").stdout.splitlines() if x.strip()]
    roots = [p.strip("/").replace("\\", "/") for p in paths]
    stray = [x for x in staged if not any(x == r or x.startswith(r + "/") for r in roots)]
    if stray:
        raise RuntimeError("refusing to commit files nobody named: " + ", ".join(stray[:10]))
    if not staged:
        return False
    if ident and ident.get("name") and ident.get("email"):
        who = {f"GIT_{r}_{k}": str(ident[k.lower()]) for r in ("AUTHOR", "COMMITTER") for k in ("NAME", "EMAIL")}
        git(cwd, "commit", "-q", "-m", message, env={**os.environ, **who})
        return True
    flags = [] if git(cwd, "config", "user.email", check=False).stdout.strip() else \
        ["-c", "user.name=Spider Lab", "-c", "user.email=mission-control@localhost"]
    git(cwd, *flags, "commit", "-q", "-m", message)
    return True
