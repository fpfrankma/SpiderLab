"""Spider Lab with simulated providers: a clean installation's end-to-end check without any login, account or token use.
Claude is the tests' fake SDK client (tests/fake_claude.py), Codex the tests' fake app-server (tests/fake_codex.py).

    MC_HOME=<a new folder> python tools/simlab.py serve [--port 8774] [--providers both|claude|codex]

It serves the home in MC_HOME and refuses the default one (~/.mission-control): a simulated server never touches a
real installation. It points the home's Codex at the fake app-server and turns off the provider left out, through the
config's own edit (so with a backup, as any change), which gives the three set-ups: both providers, Claude only, Codex
only. The simulated agents only talk: what an agent would write (a steward's registry, a result file) the caller
writes, as the tests do. A check is answered with a verdict (the fake Codex gives one already); a brief containing
HOLD keeps its Claude turn going until interrupted (a minute at most), for stopping Spider Lab mid-step.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fake_claude import FakeClaude  # noqa: E402

HOLD = "[simlab: hold this turn]"
# the fake client's test triggers, which real briefs contain as ordinary words ("edit", "limits"): kept quiet here
TRIGGERS = re.compile(r"edit|slow|limit|background", re.I)


class SimClaude(FakeClaude):
    """The tests' fake Claude client, without its test triggers, giving checks a verdict."""

    async def _turn(self, text):
        if HOLD in text:
            for _ in range(600):
                if self.interrupted:
                    break
                await asyncio.sleep(0.1)
        await super()._turn(TRIGGERS.sub(lambda m: m.group(0)[0] + "-" + m.group(0)[1:], text))

    def reply(self, text: str) -> str:
        out = super().reply(text)
        return out + "\n\nAll claims re-checked.\nVERDICT: confirmed" if "VERDICT" in text else out


def fake_codex(home: Path) -> str:
    """The fake app-server, runnable as the `codex` CLI from the home (wrapped like npm wraps codex)."""
    d = home / "simulated"
    d.mkdir(parents=True, exist_ok=True)
    script = d / "fake_codex.py"
    shutil.copy(ROOT / "tests" / "fake_codex.py", script)
    if os.name == "nt":
        cli = d / "codex.cmd"
        cli.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        cli = d / "codex"
        cli.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        cli.chmod(0o755)
    return str(cli)


def setup(providers: str, port: int):
    from mc.config import Config, home
    if home().resolve() == (Path.home() / ".mission-control").resolve():
        sys.exit("refused: set MC_HOME to a new folder (simulated providers never run on a real installation's home)")
    cfg = Config()
    cli = fake_codex(cfg.dir)

    def apply(raw):
        p = raw.setdefault("providers", {})
        p.setdefault("codex", {}).update(cli_path=cli, enabled=providers in ("both", "codex"))
        p.setdefault("claude", {})["enabled"] = providers in ("both", "claude")
        raw.setdefault("server", {}).update(host="127.0.0.1", port=port)
        raw.setdefault("pace", {})["claude_poll_minutes"] = 0  # no `/usage` reading: that would run the real Claude CLI
    cfg.edit(apply, f"simulated providers: {providers}")
    return cfg


def main(argv=None):
    ap = argparse.ArgumentParser(prog="simlab", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="serve MC_HOME with simulated providers")
    s.add_argument("--port", type=int, default=8774)
    s.add_argument("--providers", choices=["both", "claude", "codex"], default="both")
    a = ap.parse_args(argv)
    setup(a.providers, a.port)
    from mc.__main__ import serve
    print(f"Simulated providers: {a.providers}", flush=True)
    serve("127.0.0.1", a.port, claude_factory=SimClaude)


if __name__ == "__main__":
    main()
