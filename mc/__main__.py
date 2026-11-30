"""python -m mc serve | token | doctor"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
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
    from .notify import Notifier
    mgr.notifier = notifier = Notifier(cfg, db)  # pushes to the director's phone: decisions, discoveries, issues
    return SimpleNamespace(cfg=cfg, db=db, projects=projects, monitor=monitor, hub=hub, manager=mgr, labs=labs,
                           compute=compute, notifier=notifier)


def watchdog_note(ctx) -> str | None:
    """The external health monitor (C:\\Users\\user\\Tools\\mc-watchdog.ps1) restarted Spider Lab: tell the director's phone
    once it's back up (while it was down, nothing could), then clear the note. Returns the text pushed, if any."""
    import json
    f = ctx.cfg.dir / "watchdog-restart.json"
    if not f.exists():
        return None
    try:
        d = json.loads(f.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        d = {}
    text = (("Spider Lab started after the PC was restarted" if d.get("at_logon") else
             f"Spider Lab stopped answering (from {str(d.get('down_since') or '?')[11:16]}) and the health monitor restarted it")
            + f" at {str(d.get('restarted') or '?')[11:16]}")
    try:
        ctx.notifier.add("issue", text, "/#view=usage", key=f"watchdog:{d.get('restarted')}")
    finally:
        f.unlink(missing_ok=True)
    return text


async def background(ctx):
    """Slow refreshes, all read-only toward everything Spider Lab doesn't own."""
    from . import backup, improve, scorecard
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
    async def claude_week():
        """Between the sessions' own reports, read the Claude plan's weekly use with `/usage` (no model call), at most
        every pace.claude_poll_minutes (default 30; 0 turns it off)."""
        mins = int((ctx.cfg.get("pace") or {}).get("claude_poll_minutes", 30) or 0)
        claude = ctx.manager.providers["claude"]
        if not mins or not ctx.cfg.provider("claude").get("enabled", True) or claude.usage_off:
            return
        if time.time() - ctx.monitor.claude_week_read() < mins * 60:
            return
        week = await claude.plan_usage()
        if week is not None:
            ctx.monitor.claude_week(week)
        elif claude.usage_off:
            print(f"[claude-usage] off: {claude.usage_off}", file=sys.stderr)
    farm = ctx.cfg["farm"]
    watchdog_note(ctx)
    resumed = ctx.manager.resume_kernel_checks()  # checks the last restart cut off
    if resumed:
        print(f"Running again the kernel checks a restart cut off: {', '.join(resumed)}")
    tasks = [asyncio.create_task(codex_hello()),
             asyncio.create_task(every(300, claude_week, "claude-usage")),
             asyncio.create_task(every(60, lambda: asyncio.to_thread(ctx.notifier.tick, ctx.labs, ctx.manager), "notify")),
             asyncio.create_task(every(300, lambda: asyncio.to_thread(improve.tick, ctx.manager), "research records")),
             asyncio.create_task(every(60 * max(5, int(ctx.cfg.get("repo_fetch_minutes", 15))),
                                       lambda: asyncio.to_thread(ctx.projects.repo_activity, ctx.db, True), "repos")),
             asyncio.create_task(every(600, ctx.manager.providers["codex"].refresh_limits, "codex-limits")),
             asyncio.create_task(every(30, ctx.manager.check_wakes, "wake")),
             asyncio.create_task(every(30, ctx.manager.flush_queues, "queued messages")),
             asyncio.create_task(every(600, lambda: ctx.manager.check_autopilot(ctx.labs), "autopilot")),
             asyncio.create_task(every(120, lambda: ctx.manager.dispatch(ctx.labs), "dispatch")),
             asyncio.create_task(every(60, lambda: asyncio.to_thread(ctx.compute.apply), "compute")),
             asyncio.create_task(every(3600, lambda: asyncio.to_thread(scorecard.snapshot_daily, ctx.db, ctx.labs, ctx.cfg), "scorecard")),
             asyncio.create_task(every(3600, lambda: asyncio.to_thread(backup.tick, ctx.cfg, ctx.db, ctx.notifier), "backup"))]
    if ctx.monitor.farm_endpoint():
        tasks.append(asyncio.create_task(every(max(30, int(farm.get("poll_seconds", 120))),
                                               lambda: asyncio.to_thread(ctx.monitor.poll_farm), "farm")))
    return tasks


_INSTANCE = None  # the open lock file: held for the life of the server process


def single_instance(home: Path):
    """Hold this data folder's server lock, or exit: one server per data folder. Startup recovery marks every running
    session idle, interrupts its steps and cancels its approvals, so a second copy started beside a running one (by
    hand, or a restart whose kill didn't land) would wreck the first one's state before failing to take the port. The
    operating system releases the lock when the process ends, however it ends."""
    global _INSTANCE
    try:
        home.mkdir(parents=True, exist_ok=True)
        f = open(home / "server.lock", "a+b")
    except OSError as e:  # can't even open it: run unguarded rather than not at all
        print(f"Couldn't open {home / 'server.lock'} ({e}): starting without the one-server guard.")
        return
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        sys.exit(f"Spider Lab is already running on {home} (its server.lock is held): not starting a second copy.")
    _INSTANCE = f


def serve(host: str | None, port: int | None, claude_factory=None):
    """Run the server (`claude_factory`: a stand-in for the Claude SDK client, for tools/simlab.py; None is the SDK)."""
    from aiohttp import web
    from .web import make_app
    from .config import home
    removed = scrub_process_env()
    single_instance(home())  # before anything touches the state: recover() below rewrites it
    ctx = build(claude_factory=claude_factory)
    ctx.manager.recover()
    cfg = ctx.cfg
    from . import improve
    improve.ensure_private(cfg.dir)  # the research data stays out of any git repository around it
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
    """This installation at a glance: where its data is, the packages, each provider's login, and what that means. A
    Claude and a Codex (ChatGPT) subscription are both recommended (independent cross-checks across model families, the
    load spread over two plans); either one is enough."""
    import importlib.metadata as md
    import os
    cfg = Config()
    print(f"data          {cfg.dir}")
    print(f"python        {sys.version.split()[0]} ({sys.executable})")
    for pkg, why in (("aiohttp", "the server"), ("psutil", "this machine's load and core reservation (optional)")):
        try:
            print(f"{pkg:<14}{md.version(pkg)}")
        except md.PackageNotFoundError:
            print(f"{pkg:<14}NOT INSTALLED ({why}): pip install -r requirements.txt")
    set_vars = [k for k in BILLING_ENV if k in os.environ]
    print("billing vars  " + (f"SET: {', '.join(set_vars)} (Spider Lab removes them for agents)" if set_vars else "none set"))
    on = []
    c = cfg.provider("claude")
    try:
        import claude_agent_sdk
        print(f"claude sdk    claude-agent-sdk {claude_agent_sdk.__version__}")
        if c.get("enabled", True):
            on.append("Claude")
    except ImportError:
        print("claude sdk    NOT INSTALLED: pip install -r requirements.txt")
    if not c.get("enabled", True):
        print("claude        turned off in config.json (providers.claude.enabled)")
    claude = c.get("cli_path") or shutil.which("claude")
    if claude:
        r = subprocess.run([claude, "auth", "status", "--text"], capture_output=True, text=True, timeout=30)
        print("claude login  " + (r.stdout.strip().replace("\n", "\n              ") or r.stderr.strip()))
    else:
        print("claude login  no `claude` on PATH (the SDK's bundled CLI is used; log in once with it)")
    x = cfg.provider("codex")
    codex = shutil.which(x.get("cli_path") or "codex")
    if not x.get("enabled", True):
        print("codex         turned off in config.json (providers.codex.enabled)")
    elif codex:
        r = subprocess.run([codex, "login", "status"], capture_output=True, text=True, timeout=30)
        print("codex login   " + ((r.stdout or r.stderr).strip() or "unknown"))
        on.append("Codex")
    else:
        print("codex         not installed (npm install -g @openai/codex, then `codex login`)")
    print("providers     both recommended (independent cross-checks across model families, the load spread over two plans);"
          "\n              either one works. Set up here: " + (" and ".join(on) if on else "none yet")
          + (".\n              With one, every step runs on it and the independent checks are same-family audits, marked as"
             " such." if len(on) == 1 else "." if on else ": log in to Claude Code or Codex first."))
    print(f"projects      {', '.join(cfg.projects) or 'none yet: add a lab from the page (New lab)'}")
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
    sub.add_parser("login-code", help="print the director's login code: log the browser in with it for the director's own actions")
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
    la.add_argument("--model", default=None, help="a specific model, e.g. gpt-6.2-astra (it picks its provider)")
    la.add_argument("--pin", action="store_true", help="the step's plan matters: no experiment changes it")
    la.add_argument("--difficulty", default=None, choices=["routine", "standard", "hard"], help="your estimate before it starts")
    ds = sub.add_parser("dataset", help="export the private research dataset (mc/improve.py; docs/EXPERIMENTS.md)")
    ds.add_argument("--out", default="", help="a folder to write (default: <home>/exports/<date-time>); never a tracked git folder")
    ds.add_argument("--with-events", action="store_true", help="include the step sessions' transcripts (events), not just references")
    bl = sub.add_parser("baseline", help="freeze the current policy context under a name (for later comparisons; runs nothing)")
    bl.add_argument("name")
    bl.add_argument("--note", default="")
    ex = sub.add_parser("experiment", help="register, amend or read an experiment (mc/improve.py; docs/EXPERIMENTS.md)")
    ex.add_argument("action", choices=["register", "amend", "show"])
    ex.add_argument("--spec", default="", help="register: a JSON spec file; amend: a JSON file of the changed keys")
    ex.add_argument("--id", default="", help="amend/show: the experiment id")
    ex.add_argument("--reason", default="", help="amend: why (required)")
    ho = sub.add_parser("heldout", help="keep a step, claim or question out of future policy tuning (runs nothing)")
    ho.add_argument("kind", choices=["step", "claim", "question"])
    ho.add_argument("item")
    ho.add_argument("--reason", required=True)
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
    elif a.cmd == "login-code":  # private: the director runs this on the PC; agents can't read it
        print(Config().director_secret())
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
                                                            "decision": a.decision, "model": a.model, "pin": a.pin, "difficulty": a.difficulty})
        it = r.get("queued") or {}
        print(r.get("error") or f"queued as step {it.get('id')}" + (f" on {it['model']}" if it.get("model") else "")
              + "".join(f" ({n})" for n in r.get("notes") or [])
              + (f", number {r['position']} in line" if r.get("position") else "")
              + ": Spider Lab starts it in the director's order when the limits allow, and tells you when it hands back")
    elif a.cmd == "experiment":  # the operator's console: the server reads experiments from the database on every queueing
        import json
        from . import improve
        from .db import DB
        db = DB(Config().dir / "mc.db")
        try:
            if a.action == "register":
                e = improve.create(db, json.loads(Path(a.spec).read_text(encoding="utf-8")), by="operator")
                print(f"{e['id']} registered (version 1, SHA-256 {e['sha256']}); power: {json.dumps(e.get('power'))}")
            elif a.action == "amend":
                e = improve.amend(db, a.id, json.loads(Path(a.spec).read_text(encoding="utf-8")), a.reason, by="operator")
                print(f"{e['id']} is now version {e['version']} (SHA-256 {e['sha256']})")
            else:
                e = next((x for x in improve.experiments(db) if x["id"] == a.id), None)
                if not e:
                    sys.exit(f"no experiment {a.id}")
                r = improve.analyze(e, db, store=False)
                print(json.dumps({k: r[k] for k in ("phase", "reading", "population", "warnings", "intact")}, indent=2, default=str))
        except ValueError as err:
            sys.exit(f"refused: {err}")
    elif a.cmd in ("dataset", "baseline", "heldout"):  # straight from the database: the server keeps the records current
        from . import improve
        from .db import DB
        cfg = Config()
        db = DB(cfg.dir / "mc.db")
        improve.ensure_private(cfg.dir)
        try:
            if a.cmd == "dataset":
                out = Path(a.out) if a.out else cfg.dir / "exports" / time.strftime("%Y-%m-%d-%H%M")
                m = improve.export_bundle(db, out, with_events=a.with_events)
                print(f"exported to {out}: " + ", ".join(f"{k} {v['rows']}" for k, v in m["files"].items()))
            elif a.cmd == "baseline":
                r = improve.freeze_baseline(SimpleNamespace(cfg=cfg, db=db), a.name, a.note)
                print(f"baseline {r['name']} frozen: context {r['sha256'][:12]}")
            else:
                print("held out" if improve.hold_out(db, a.kind, a.item, a.reason) else "already held out")
        except ValueError as e:
            sys.exit(f"refused: {e}")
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
