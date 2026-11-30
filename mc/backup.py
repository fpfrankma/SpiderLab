"""Daily backups of Spider Lab's databases: mc.db (sessions, their transcripts, the work queue, the scorecard and every
other piece of state) and private/research.db (the research layer's records); the research itself is in git. Added
2026-11-29, before months of unattended running.

Once a day (hourly check, `backup.every_hours`), from the running server, for each database:
  1. a consistent snapshot with SQLite's online backup (safe while sessions write), `integrity_check`ed, gzipped into
     <data folder>/private/backups/ (private/: research.db's records stay out of the agents' reach; the newest
     `keep_local` of each kept, default 3);
  2. when `backup.remote` is set ("user@host:/absolute/dir"), the same file over SSH (key only, BatchMode: never a
     password), written under a temporary name, its SHA-256 checked on the far side, then renamed into place; there
     the newest `keep_daily` (14) stay, plus the newest of each of the last `keep_weekly` (8) weeks.
A failed backup is retried after `retry_hours` (3) and pushed to the director as an issue (once a day).

Restore: stop Spider Lab, keep the current file aside, gunzip a backup in its place (mc-*.db.gz to mc.db,
research-*.db.gz to private/research.db), delete that file's -wal and -shm, start Spider Lab.
"""
from __future__ import annotations

import gzip
import hashlib
import re
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path

DEFAULTS = {"enabled": True, "every_hours": 24, "retry_hours": 3, "keep_local": 3, "keep_daily": 14, "keep_weekly": 8,
            "remote": None, "ssh": None}
DATABASES = {"mc": "mc.db", "research": "private/research.db"}  # backup name prefix: file in the data folder
NAME = re.compile(r"^(mc|research)-(\d{8})-(\d{4})\.db\.gz$")
REMOTE = re.compile(r"^([\w.-]+@)?[\w.-]+:(/[\w./-]+)$")


def conf(cfg) -> dict:
    return {**DEFAULTS, **(cfg.get("backup") or {})}


def keep(names, daily: int, weekly: int) -> set[str]:
    """Which backups to keep, for each database: the newest `daily`, plus the newest of each of the `weekly` most recent
    ISO weeks."""
    kept = set()
    for prefix in {NAME.match(n).group(1) for n in names if NAME.match(n)}:
        ours = sorted((n for n in names if NAME.match(n) and NAME.match(n).group(1) == prefix), reverse=True)  # by time
        kept |= set(ours[:daily])
        weeks = []
        for n in ours:
            y, w, _ = datetime.strptime(NAME.match(n).group(2), "%Y%m%d").isocalendar()
            if (y, w) not in weeks:
                weeks.append((y, w))
                if len(weeks) <= weekly:
                    kept.add(n)
    return kept


def snapshot(db_file: Path, out_dir: Path, now: float, prefix: str = "mc") -> tuple[Path, str]:
    """A consistent, checked, gzipped copy of a database; (its path, its SHA-256)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{prefix}-" + time.strftime("%Y%m%d-%H%M.db.gz", time.localtime(now))
    raw = out_dir / ".snapshot.db"
    raw.unlink(missing_ok=True)
    src, dst = sqlite3.connect(db_file, timeout=60), sqlite3.connect(raw)
    try:
        src.backup(dst, pages=4096, sleep=0.01)  # in steps: the server's writes aren't held up for the whole copy
        ok = dst.execute("pragma integrity_check").fetchone()[0]
    finally:
        src.close()
        dst.close()
    if ok != "ok":
        raw.unlink(missing_ok=True)
        raise RuntimeError(f"the snapshot failed its integrity check: {ok}")
    out, h = out_dir / name, hashlib.sha256()
    tmp = out.with_name(out.name + ".part")
    with open(raw, "rb") as f, gzip.open(tmp, "wb", compresslevel=6) as g:
        shutil.copyfileobj(f, g, 1 << 20)
    with open(tmp, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    tmp.replace(out)
    raw.unlink(missing_ok=True)
    return out, h.hexdigest()


class SSHRemote:
    """A backup folder on another machine, over SSH with a key (BatchMode: it fails rather than ask for a password)."""

    def __init__(self, spec: str, ssh: str | None = None):
        m = REMOTE.match(spec or "")
        if not m:
            raise ValueError(f"backup.remote must look like user@host:/absolute/dir, not {spec!r}")
        self.host, self.dir = spec.split(":", 1)[0], m.group(2).rstrip("/")
        self.ssh = ssh or shutil.which("ssh") or r"C:\Program Files\Git\usr\bin\ssh.exe"

    def _run(self, command: str, data: bytes | None = None, timeout: int = 600) -> str:
        r = subprocess.run([self.ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30",
                            self.host, command], input=data, capture_output=True, timeout=timeout,
                           stdin=None if data is not None else subprocess.DEVNULL)
        if r.returncode != 0:
            raise RuntimeError(f"ssh {self.host}: {(r.stderr or r.stdout).decode('utf-8', 'replace').strip()[-300:] or r.returncode}")
        return r.stdout.decode("utf-8", "replace")

    def put(self, path: Path, sha: str):
        name = path.name
        assert NAME.match(name)
        self._run(f"mkdir -p '{self.dir}' && cat > '{self.dir}/.incoming-{name}'", path.read_bytes())
        self._run(f"cd '{self.dir}' && if echo '{sha}  .incoming-{name}' | sha256sum -c --quiet; then mv -f '.incoming-{name}' "
                  f"'{name}'; else rm -f '.incoming-{name}'; exit 1; fi")

    def list(self) -> list[str]:
        return [n for n in self._run(f"ls -1 '{self.dir}'").split() if NAME.match(n)]

    def remove(self, names):
        names = [n for n in names if NAME.match(n)]  # only ever Spider Lab's own backup files
        if names:
            self._run(f"cd '{self.dir}' && rm -f -- " + " ".join(f"'{n}'" for n in names))


def run(cfg, now: float | None = None, remote=None) -> dict:
    """One backup of each database now. Returns what was done; raises when any part fails (local copies are kept)."""
    c, now, t0 = conf(cfg), now or time.time(), time.monotonic()
    local = cfg.dir / "private" / "backups"
    made = []
    for prefix, rel in DATABASES.items():
        if (cfg.dir / rel).exists():
            made.append(snapshot(cfg.dir / rel, local, now, prefix))
            olds = sorted((p for p in local.glob(f"{prefix}-*.db.gz") if NAME.match(p.name)), reverse=True)
            for p in olds[max(1, int(c["keep_local"])):]:
                p.unlink(missing_ok=True)
    if not made:
        raise RuntimeError("no database to back up")
    out = {"ts": now, "ok": True, "files": {p.name: {"bytes": p.stat().st_size, "sha256": sha} for p, sha in made},
           "remote": None}
    if remote is None and c.get("remote"):
        remote = SSHRemote(c["remote"], c.get("ssh"))
    if remote is not None:
        for p, sha in made:
            remote.put(p, sha)
        names = remote.list()
        missing = [p.name for p, _ in made if p.name not in names]
        if missing:
            raise RuntimeError(f"{', '.join(missing)} isn't in the remote folder after the upload")
        gone = sorted(set(names) - keep(names, int(c["keep_daily"]), int(c["keep_weekly"])))
        remote.remove(gone)
        out["remote"] = {"kept": len(names) - len(gone), "removed": len(gone)}
    out["seconds"] = round(time.monotonic() - t0, 1)
    return out


def tick(cfg, db, notifier=None, now: float | None = None, remote=None) -> dict | None:
    """The hourly check: back up when the last good backup is `every_hours` old (and the last failure `retry_hours`)."""
    c, now = conf(cfg), now or time.time()
    if not c.get("enabled", True):
        return None
    last, tried = db.get_state("backup_last", {}) or {}, db.get_state("backup_status", {}) or {}
    if now - float(last.get("ts") or 0) < float(c["every_hours"]) * 3600 - 900:
        return None
    if not tried.get("ok", True) and now - float(tried.get("ts") or 0) < float(c["retry_hours"]) * 3600:
        return None
    try:
        res = run(cfg, now, remote)
        db.set_state("backup_last", res)
    except Exception as e:  # noqa: BLE001 - reported to the director, retried later
        res = {"ts": now, "ok": False, "error": f"{type(e).__name__}: {e}"[:400]}
        if notifier is not None:
            notifier.add("issue", "Spider Lab's daily database backup failed: " + res["error"][:160], "/#view=usage",
                         key="backup:" + time.strftime("%Y-%m-%d", time.localtime(now)))
    db.set_state("backup_status", res)
    return res
