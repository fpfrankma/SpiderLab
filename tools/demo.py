"""A demo Spider Lab for working on the dashboard: a snapshot of the real sessions, stand-in agents.

    python tools/demo.py [port]      (default 8771; data in ~/.mission-control-demo)

It copies the live database and config into its own home, so the real sessions show up with their
history, but every agent is a stand-in: Codex is tests/fake_codex.py and Claude is the tests' FakeClaude.
Nothing it does reaches a real Claude Code session, Codex thread, repository remote, or this PC's processes, and it
runs no background loops (no autopilot, wake-ups or repository refresh).

It shows your real sessions and research: don't share a recording, screenshot or the demo's database without
checking what's on screen. (Public screenshots come from synthetic data, never from this.)
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
LIVE = Path.home() / ".mission-control"
HOME = Path.home() / ".mission-control-demo"


def snapshot():
    HOME.mkdir(exist_ok=True)
    src = sqlite3.connect(LIVE / "mc.db")
    dst = sqlite3.connect(HOME / "mc.db")
    src.backup(dst)
    src.close()
    dst.close()
    cfg = json.loads((LIVE / "config.json").read_text(encoding="utf-8"))
    fake = HOME / "fake_codex.cmd"
    fake.write_text(f'@"{sys.executable}" "{ROOT / "tests" / "fake_codex.py"}" %*\r\n')
    cfg["providers"]["codex"]["cli_path"] = str(fake if os.name == "nt" else ROOT / "tests" / "fake_codex.py")
    for name, r in cfg.get("repos", {}).items():  # clone from the live clones, never from GitHub
        if (LIVE / "repos" / name / ".git").exists():
            r["url"] = str(LIVE / "repos" / name)
    cfg["farm"] = {"server": None}
    (HOME / "config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    if not (HOME / "projects").exists():
        shutil.copytree(LIVE / "projects", HOME / "projects")


def main():
    snapshot()
    os.environ["MC_HOME"] = str(HOME)
    from aiohttp import web

    from mc.__main__ import build
    from mc.web import make_app
    from tests.test_mc import FakeClaude

    class Sessions:  # no real Claude Code chats to adopt in the demo
        def list_sessions(self, limit=300):
            return []

        def get_session_info(self, ref):
            return None

    ctx = build(claude_factory=FakeClaude, claude_sessions=Sessions())
    ctx.manager.recover()

    # This PC is real: the demo never sets the farm worker's cores, starts or stops it, or stops a math job. And no
    # background loops: they would dispatch and nudge the snapshot's sessions, and the repository refresh would fetch
    # the live clones' stale local branches over the lab data (refresh those from the live clones by hand).
    def refuse(*_a, **_k):
        raise ValueError("the demo never touches this PC's processes")
    ctx.compute.apply, ctx.compute.act = (lambda: None), refuse
    app = make_app(ctx)
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8771
    print(f"Demo Spider Lab on http://127.0.0.1:{port}/  (data: {HOME})")
    web.run_app(app, host="127.0.0.1", port=port, print=None)


if __name__ == "__main__":
    main()
