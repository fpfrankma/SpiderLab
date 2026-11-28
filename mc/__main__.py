"""python -m mc serve | token | doctor"""
from __future__ import annotations

import argparse
import asyncio
import shutil
import subprocess
import sys
from types import SimpleNamespace

from .config import BILLING_ENV, Config, scrub_process_env


def build(cfg: Config | None = None, claude_factory=None, claude_sessions=None) -> SimpleNamespace:
    from .core import Hub, Manager
    from .db import DB
    from .monitor import Monitor
    from .projects import Projects
    from .providers.claude import ClaudeProvider
    from .providers.codex import CodexProvider
    from .providers.manual import ManualProvider
    cfg = cfg or Config()
    db = DB(cfg.dir / "mc.db")
    projects = Projects(cfg)
    monitor = Monitor(cfg, db)
    hub = Hub()
    mgr = Manager(cfg, db, hub, projects, monitor)
    mgr.register(ClaudeProvider(cfg, projects, client_factory=claude_factory, sessions_api=claude_sessions))
    mgr.register(CodexProvider(cfg, projects))
    mgr.register(ManualProvider(cfg, projects))
    from .compute import Compute
    from .labs import Labs
    labs = Labs(cfg, projects)
    mgr.labs = labs  # the stewards' launch tools need the registry
    mgr.compute = compute = Compute(cfg, db)  # CPU-heavy steps start only when cores are free
    return SimpleNamespace(cfg=cfg, db=db, projects=projects, monitor=monitor, hub=hub, manager=mgr, labs=labs,
                           compute=compute)


async def background(ctx):
    """Slow refreshes, all read-only toward everything Spider Lab doesn't own."""
    from . import scorecard
    async def every(seconds, fn, name):
        while True:
            try:
                await fn()
            except Exception as e:  # noqa: BLE001
                print(f"[{name}] {e}", file=sys.stderr)
            await asyncio.sleep(seconds)
    async def codex_hello():
        """Read the Codex account, its models and the plan's limits at startup (no model call)."""
        codex = ctx.manager.providers["codex"]
        if codex.exe() and ctx.cfg.provider("codex").get("enabled", True):
            try:
                await codex.ensure()
            except Exception as e:  # noqa: BLE001 - shown on the dashboard as the provider's status
                print(f"[codex] {e}", file=sys.stderr)
    farm = ctx.cfg["farm"]
    tasks = [asyncio.create_task(codex_hello()),asyncio.create_task(every(60 * max(5, int(ctx.cfg.get("repo_fetch_minutes", 15))),
                                       lambda: asyncio.to_thread(ctx.projects.repo_activity, ctx.db, True), "repos")),
             asyncio.create_task(every(600, ctx.manager.providers["codex"].refresh_limits, "codex-limits")),
             asyncio.create_task(every(30, ctx.manager.check_wakes, "wake")),
             asyncio.create_task(every(30, ctx.manager.flush_queues, "queued messages")),
             asyncio.create_task(every(600, lambda: ctx.manager.check_autopilot(ctx.labs), "autopilot")),
             asyncio.create_task(every(120, lambda: ctx.manager.dispatch(ctx.labs), "dispatch")),
             asyncio.create_task(every(60, lambda: asyncio.to_thread(ctx.compute.apply), "compute")),
             asyncio.create_task(every(3600, lambda: asyncio.to_thread(scorecard.snapshot_daily, ctx.db, ctx.labs, ctx.cfg), "scorecard"))]
    if ctx.monitor.farm_endpoint():
        tasks.append(asyncio.create_task(every(max(30, int(farm.get("poll_seconds", 120))),
                                               lambda: asyncio.to_thread(ctx.monitor.poll_farm), "farm")))
    return tasks


def serve(host: str | None, port: int | None):
    from aiohttp import web
    from .web import make_app
    removed = scrub_process_env()
    ctx = build()
    ctx.manager.recover()
    cfg = ctx.cfg
    host = host or cfg["server"]["host"]
    port = port or int(cfg["server"]["port"])

    async def on_start(app):
        app["bg"] = await background(ctx)

    async def on_stop(app):
        for t in app.get("bg", []):
            t.cancel()
        for p in ctx.manager.providers.values():
            for sid in list(getattr(p, "live", {})):
                await p.close({"id": sid})
        codex = ctx.manager.providers["codex"]
        if codex.server:
            await codex.server.stop()

    app = make_app(ctx)
    app.on_startup.append(on_start)
    app.on_shutdown.append(on_stop)
    print(f"Spider Lab on http://{host}:{port}/  (data: {cfg.dir})")
    if removed:
        print(f"Removed {', '.join(removed)} from the environment: agents run on your subscription logins only.")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("Listening beyond this machine: keep it on your tailnet; never port-forward it.")
    web.run_app(app, host=host, port=port, print=None)


def doctor():
    cfg = Config()
    print(f"data          {cfg.dir}")
    set_vars = [k for k in BILLING_ENV if k in __import__("os").environ]
    print("billing vars  " + (f"SET: {', '.join(set_vars)} (Spider Lab removes them for agents)" if set_vars else "none set"))
    try:
        import claude_agent_sdk
        print(f"claude sdk    claude-agent-sdk {claude_agent_sdk.__version__}")
    except ImportError:
        print("claude sdk    NOT INSTALLED: pip install -r requirements.txt")
    claude = cfg.provider("claude").get("cli_path") or shutil.which("claude")
    if claude:
        r = subprocess.run([claude, "auth", "status", "--text"], capture_output=True, text=True, timeout=30)
        print("claude login  " + (r.stdout.strip().replace("\n", "\n              ") or r.stderr.strip()))
    else:
        print("claude login  no `claude` on PATH (the SDK's bundled CLI is used; log in once with it)")
    codex = shutil.which(cfg.provider("codex").get("cli_path") or "codex")
    if codex:
        r = subprocess.run([codex, "login", "status"], capture_output=True, text=True, timeout=30)
        print("codex login   " + ((r.stdout or r.stderr).strip() or "unknown"))
    else:
        print("codex         not installed (npm install -g @openai/codex, then `codex login`)")
    print(f"projects      {', '.join(cfg.projects) or 'none'}")
    print(f"token         `python -m mc token`")


def local_api(path: str, body: dict | None = None) -> dict:
    """Call the running server on this machine with its own token (the same token `mc token` prints)."""
    import json
    import urllib.request
    cfg = Config()
    req = urllib.request.Request(f"http://127.0.0.1:{cfg['server']['port']}{path}", method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {cfg.token()}", "X-MC": "1", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def status():
    """What the orchestrator (and the director) need at a glance, read from the running server."""
    st = local_api("/api/state")
    u = st.get("usage") or {}
    cl, cx = (u.get("claude") or {}).get("info") or {}, u.get("codex") or {}
    print(f"plans: claude {cl.get('rate_limit_type', '')} {round(100 * cl['utilization']) if cl.get('utilization') is not None else '?'}% | "
          + " | ".join(f"chatgpt {w.get('label')} {w.get('usedPercent')}%" for w in cx.get("windows") or []))
    for lab in local_api("/api/labs")["labs"]:
        d = local_api(f"/api/labs/{lab['id']}")
        qs = d.get("questions") or []
        focus = [f"{q['id']} ({q.get('priority')}, {q.get('standing')})" for q in qs if str(q.get("priority")).lower() in ("primary", "secondary")]
        inbox = [i["title"] for i in d.get("inbox") or [] if i["status"] == "open"]
        today = (d.get("usage") or {}).get("today") or {}
        print(f"\n[{lab['id']}] {'registry ' + d['sha'] if d.get('available') else d.get('reason')}")
        print(f"  focus: {', '.join(focus) or '-'}; open decisions: {len(inbox)}; registry checks: {len(d.get('audit') or [])} issues")
        print("  tokens today: " + (", ".join(f"{p} {v['in']}in/{v['out']}out" for p, v in today.items()) or "none"))
        for t in inbox:
            print(f"  - decide: {t}")
    print("\nsessions:")
    for s in sorted(st["sessions"], key=lambda s: -s["updated"]):
        bg = f" bg:{len(s['bg'])}" if s.get("bg") else ""
        wk = f" wake:{len(s['wake'])}" if s.get("wake") else ""
        print(f"  {s['id']} {s['status']:<8}{bg}{wk} [{s.get('project') or '-'}] {s['title'][:70]}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="mc", description="Spider Lab: the director's AI command center")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the server")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    sub.add_parser("token", help="print the dashboard token")
    sub.add_parser("doctor", help="check logins, SDK and settings on this machine")
    st = sub.add_parser("steward", help="start a lab's steward on the running server")
    st.add_argument("lab", help="project id, e.g. math")
    st.add_argument("--provider", default="claude", choices=["claude", "codex"])
    st.add_argument("--model")
    sub.add_parser("status", help="labs, sessions, inbox, registry checks and usage, from the running server")
    au = sub.add_parser("audit", help="a lab's registry checks (rules checked by code)")
    au.add_argument("lab")
    ck = sub.add_parser("check", help="start an independent check of a lab question")
    ck.add_argument("lab")
    ck.add_argument("question")
    ck.add_argument("mode", choices=["derivation", "audit", "reproduction", "formalization", "statement"])
    ck.add_argument("--focus", default="")
    la = sub.add_parser("launch", help="a lab steward queues a planned step (Spider Lab starts it in the director's order)")
    la.add_argument("session")
    la.add_argument("kind", choices=["task", "check", "resolve"], help="queue a task or a check, or resolve a handed-back step")
    la.add_argument("question", help="the question id (for resolve: the step id)")
    la.add_argument("mode", nargs="?", default="audit",
                    help="for a check: derivation, audit, reproduction, formalization or statement; for resolve: done, failed, blocked, superseded or reopen")
    la.add_argument("--provider", default=None)
    la.add_argument("--brief", default="", help="the task, or what the check should focus on")
    la.add_argument("--focus", default="")
    la.add_argument("--load", default="tokens", choices=["tokens", "cpu", "both"],
                    help="what the step mostly uses: model tokens, this PC's CPU, or both")
    la.add_argument("--why", default="", help="the milestone or obligation the step advances")
    la.add_argument("--done-when", default="", help="what counts as done")
    la.add_argument("--after", default="", help="step ids this one needs done first")
    la.add_argument("--decision", default="", help="the open inbox item it waits on (for resolve: what a blocked step waits on)")
    la.add_argument("--evidence", default="", help="for resolve done: the commit, branch or file that shows it")
    la.add_argument("--note", default="", help="for resolve: what it showed, or why")
    w = sub.add_parser("wake", help="set a wake-up rule for a session (agents use this to wait on long jobs)")
    w.add_argument("session")
    w.add_argument("--file", help="wake when this file exists")
    w.add_argument("--after", type=float, help="wake after this many minutes")
    w.add_argument("--every", type=float, help="wake every this many minutes (at least 5)")
    w.add_argument("--message", default="", help="what to tell the session then")
    w.add_argument("--list", action="store_true", help="list the session's rules instead")
    a = p.parse_args(argv)
    if a.cmd == "serve":
        serve(a.host, a.port)
    elif a.cmd == "token":
        print(Config().token())
    elif a.cmd == "doctor":
        doctor()
    elif a.cmd == "launch" and a.kind == "resolve":
        r = local_api(f"/api/sessions/{a.session}/resolve", {"step": a.question, "outcome": a.mode, "evidence": a.evidence,
                                                             "note": a.note, "decision": a.decision})
        print(r.get("error") or f"step {r.get('id')} is {r.get('status')}"
              + (f"; steps waiting on it: {', '.join(r['dependents'])}" if r.get("dependents") else ""))
    elif a.cmd == "launch":
        r = local_api(f"/api/sessions/{a.session}/launch", {"kind": a.kind, "question": a.question, "mode": a.mode,
                                                            "provider": a.provider, "text": a.brief or a.focus, "load": a.load,
                                                            "why": a.why, "done_when": a.done_when, "after": a.after,
                                                            "decision": a.decision})
        it = r.get("queued") or {}
        print(r.get("error") or f"queued as step {it.get('id')}" + (f", number {r['position']} in line" if r.get("position") else "")
              + ": Spider Lab starts it in the director's order when the limits allow, and tells you when it hands back")
    elif a.cmd == "wake":
        if a.list:
            s = local_api(f"/api/sessions/{a.session}")["session"]
            print("\n".join(f"{r['id']}: {r.get('path') or r.get('every') or r.get('at')}: {r['text']}" for r in s.get("wake") or [])
                  or "No wake-up rules.")
        else:
            r = local_api(f"/api/sessions/{a.session}/wake", {"path": a.file, "minutes": a.after, "every": a.every,
                                                               "text": a.message})["rule"]
            print(f"Wake-up rule {r['id']} set. End your turn; Spider Lab will message you.")
    elif a.cmd == "status":
        status()
    elif a.cmd == "audit":
        issues = local_api(f"/api/labs/{a.lab}").get("audit") or []
        print("\n".join(f"{x['where']}: {x['text']}" for x in issues) or "registry checks pass")
    elif a.cmd == "check":
        print(local_api(f"/api/labs/{a.lab}/check", {"question": a.question, "kind": a.mode, "focus": a.focus}))
    elif a.cmd == "steward":
        print(local_api(f"/api/labs/{a.lab}/steward", {"provider": a.provider, "model": a.model}))


if __name__ == "__main__":
    main()
