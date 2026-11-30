"""The HTTP side: one page, a JSON API, and a live event stream (server-sent events).

Listens on 127.0.0.1 by default; `tailscale serve` publishes it to the director's tailnet over HTTPS.
The page asks once for the token (`python -m mc token` prints it) and keeps a session cookie
(HttpOnly, SameSite=Strict). Every write also needs the X-MC header, which a cross-site page
can't send.
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import time
from pathlib import Path

from aiohttp import web

from . import improve, scorecard
from .core import FEED_KINDS, IDLE_RE, LIVE, MAX_UPLOAD, Blocked, _inbox_match, dumps

WEB = Path(__file__).resolve().parent.parent / "web"
# The page as it was before the 2026-11-29 redesign, served at /classic for a while: the director's one-tap way back.
# Same API; its own index, scripts and stylesheet under /classic/static (fonts and icons are the shared ones in web/).
CLASSIC = Path(__file__).resolve().parent.parent / "web-classic"
COOKIE = "mc_session"
REPLAY = 2000  # events a reconnecting page is sent; past this many it reloads its state instead
PING = 20  # seconds between keep-alive pings on a quiet stream


def make_app(ctx) -> web.Application:
    cfg, db, mgr, projects, monitor = ctx.cfg, ctx.db, ctx.manager, ctx.projects, ctx.monitor
    token = cfg.token()
    director = cfg.director_secret()  # what the logged-in browser holds; agents can read the token, not this

    def authed(req) -> bool:
        c = req.cookies.get(COOKIE, "")
        h = req.headers.get("Authorization", "").removeprefix("Bearer ")
        # A browser that logged in before 2026-11-28 still holds the token as its cookie: it keeps ordinary access, but
        # the director's own actions ask it to log in again (from_browser)
        return any(x and hmac.compare_digest(x, token) for x in (c, h)) or bool(c and hmac.compare_digest(c, director))

    @web.middleware
    async def guard(req, handler):
        if req.path.startswith("/api/") and req.path not in ("/api/login", "/api/login/link"):
            if not authed(req):
                return web.json_response({"error": "login required"}, status=401)
            if req.method in ("POST", "PUT", "DELETE") and req.headers.get("X-MC") != "1":
                return web.json_response({"error": "missing X-MC header"}, status=403)
        try:
            resp = await handler(req)
        except (ValueError, KeyError) as e:
            return web.json_response({"error": str(e)}, status=400)
        except Blocked as e:
            return web.json_response({"error": str(e), "blocked": True}, status=409)
        except RuntimeError as e:
            return web.json_response({"error": str(e)}, status=502)
        resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        if req.path in ("/", "/classic", "/classic/") or req.path.endswith(".html"):
            resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; "
                                                       "style-src 'self' 'unsafe-inline'; script-src 'self'")
        return resp

    async def body(req) -> dict:
        try:
            return await req.json()
        except json.JSONDecodeError:
            return {}

    def j(data, status=200):
        return web.json_response(data, status=status, dumps=dumps)

    def j_tagged(req, data):
        """A large read the page refetches on every live change (a lab, its work queue): with an ETag, so a page that
        already holds this exact content (If-None-Match) gets a 304 instead of the whole body again."""
        text = dumps(data)
        tag = '"' + hashlib.sha1(text.encode("utf-8")).hexdigest()[:20] + '"'
        if tag in [x.strip() for x in req.headers.get("If-None-Match", "").split(",")]:
            return web.Response(status=304, headers={"ETag": tag})
        return web.Response(text=text, content_type="application/json", headers={"ETag": tag})

    # ---- page --------------------------------------------------------------------------------
    async def index(req):
        return web.FileResponse(WEB / "index.html")

    async def classic(req):
        return web.FileResponse(CLASSIC / "index.html")

    async def service_worker(req):  # served from the root so it may control the whole page
        return web.FileResponse(WEB / "sw.js", headers={"Content-Type": "application/javascript",
                                                         "Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})

    async def login_check(req):
        c = req.cookies.get(COOKIE, "")
        return j({"authed": authed(req), "director": bool(c and hmac.compare_digest(c, director))})

    async def login(req):
        """The browser logs in with the director's login code (`python -m mc login-code`, kept in private/, out of the
        agents' reach) and then holds the director session. The token, which agents can read, still logs a browser in,
        but only to ordinary access: exchanging the token for the director session would let any agent do what only
        the director may (publish, the real machines' controls, the research dataset). 2026-11-29 security review."""
        b = await body(req)
        code, link = str(b.get("token", "")), str(b.get("link") or "")
        if link and link_codes.pop(link, 0) > time.time():  # a one-time login link (login_link): once, within its time
            value = director
        elif link:
            await asyncio.sleep(1)
            return j({"error": "that login link has expired or was used already: send a new one"}, 401)
        elif code and hmac.compare_digest(code, director):
            value = director
        elif code and hmac.compare_digest(code, token):
            value = token  # ordinary access: director actions ask for the login code
        else:
            await asyncio.sleep(1)
            return j({"error": "wrong code"}, 401)
        r = j({"ok": True, "director": value == director})
        r.set_cookie(COOKIE, value, httponly=True, samesite="Strict", max_age=90 * 86400,
                     secure=req.secure or req.headers.get("X-Forwarded-Proto") == "https")
        return r

    link_codes: dict[str, float] = {}  # one-time login links sent to the director's devices: code -> valid until
    link_sent = [0.0]

    async def login_link(req):
        """The login screen's "send a login link to my phone" (2026-11-29: typing the login code on a phone kept failing).
        A one-time link goes, as a push notification, only to the devices registered for notifications, which only the
        director's browser can register; it logs that device in as the director once, within 10 minutes. Anyone who can
        reach this page (the tailnet: the director's devices, and agents on this machine) can ask for one, but only the
        director's devices receive it, and Spider Lab never shows or logs it. At most one a minute."""
        now = time.time()
        if now - link_sent[0] < 60:
            return j({"error": "a login link went out less than a minute ago: check the phone's notifications"}, 429)
        n = ctx.notifier
        if not n or not await asyncio.to_thread(n.subscriptions):
            return j({"error": "no device is registered for notifications, so there's nowhere to send a link: log in "
                               "with the login code once and turn notifications on"}, 400)
        link_sent[0] = now
        for k, t in list(link_codes.items()):
            if t < now:
                link_codes.pop(k, None)
        code = secrets.token_urlsafe(32)
        link_codes[code] = now + 600
        sent = await asyncio.to_thread(n.login_link, f"/#login={code}")
        ok = sum(1 for c in sent.values() if 200 <= c < 300)
        if not ok:
            link_codes.pop(code, None)
            return j({"error": "the push service didn't take the link for any device (" + ", ".join(f"{h}: {c or 'no connection'}"
                                                                                           for h, c in sent.items())
                               + "): turn notifications off and on again in the app, then try again"}, 502)
        return j({"ok": True, "devices": ok})

    # ---- overview ------------------------------------------------------------------------------
    async def state(req):
        return j({"now": time.time(), "providers": {n: p.status() for n, p in mgr.providers.items()}, "providers_on": mgr.providers_on(),
                  "projects": projects.list(), "sessions": db.sessions(include_archived=req.query.get("archived") == "1"),
                  "approvals": db.approvals(), "usage": monitor.summary(), "host": monitor.host(),
                  "repos": projects.repo_activity(db), "last_event": (db.q("select max(id) m from events")[0]["m"] or 0),
                  "pace": mgr.pace()})

    def work_view(pid: str) -> dict:
        """A lab's work queue for the page: each step with its question's stage and, while it waits, why it can't start
        yet and what it would run on; what the lab can spend now; and the directions with nothing moving."""
        d = ctx.labs.read(pid)
        qs = {str(q.get("id")): q for q in d.get("questions") or []}
        rows, now = [], time.time()
        for it in mgr.queue(pid):
            q = qs.get(it["question"])
            row = {**it, "stage": (q or {}).get("stage"), "qtitle": (q or {}).get("title")}
            if it["status"] in ("queued", "held"):
                row["block"], row["run_provider"], row["run_model"] = mgr.item_block(pid, it, q, gate=False, lab=d)
            elif it["status"] == "started":  # what its session is doing now
                s = db.session(it.get("session") or "") or {}
                quiet = int((now - float(s.get("updated") or now)) / 60)
                row["doing"] = (f"its session {s.get('status') or 'is gone'}: Spider Lab marks it interrupted and resumes it"
                                if s.get("status") in ("error", "ended", None)
                                else "working" if s.get("status") in LIVE and quiet < 90 else f"no activity for {quiet} min" if s.get("status") in LIVE
                                else "waiting on its own job" if s.get("bg") or any(not w.get("every") for w in s.get("wake") or [])
                                else f"idle {quiet} min, handing back soon")
            row["load"] = it.get("load") or "tokens"
            rows.append(row)
        avail = mgr.availability(pid, ctx.compute.status(max_age=20))  # a full reading takes about a second: reuse it
        avail["cpu_room"] = mgr.cpu_room(pid)
        avail["gate"] = mgr.gate(pid, avail)  # what holds every step back at once: shown once, not on each step
        # the steward's own word that nothing authorized is left to do, when that's its latest
        st, idle_report = mgr.steward_of(pid), None
        if st:
            tail = db.recent_events(st["id"], 0, 1, ("assistant",))
            text = (tail[0]["data"].get("text") or "") if tail else ""
            if IDLE_RE.search(text):
                idle_report = {"ts": tail[0]["ts"], "text": IDLE_RE.sub("", text).strip()[-400:]}
        # which waiting steps each open decision holds up (and so what keeps running meanwhile)
        holds = {}
        for it in mgr.queue(pid):
            m = it.get("decision") and it["status"] in ("queued", "held", "blocked") and _inbox_match(d, it["decision"])
            if m:
                holds.setdefault(m["title"], []).append(it["id"])
        return {"queue": rows, "availability": avail, "idle": mgr.idle_directions(pid, d) if avail["enabled"] else [],
                "starving": mgr.starving(pid, d) if avail["enabled"] else [], "idle_report": idle_report,
                "decision_holds": holds, "road": mgr.road(pid, d, ctx.labs)}

    async def work(req):
        pid = req.match_info["pid"]
        if req.method == "POST":
            from_browser(req)  # the director's controls: only from the director's browser
            b = await body(req)
            if b.get("action") == "start":
                await mgr.start_item(str(b.get("id") or ""), ctx.labs, by="director")
            elif b.get("action") in ("done", "failed", "blocked", "superseded", "reopen"):
                mgr.resolve_step(str(b.get("id") or ""), str(b["action"]), str(b.get("evidence") or ""), str(b.get("note") or ""),
                                 by="director", pid=pid)
            else:
                mgr.queue_act(str(b.get("action") or ""), str(b.get("id") or ""), b.get("provider"), b.get("load"))
            mgr.note_reason(str(b.get("id") or ""), b.get("reason") or None)  # optional: why the director stepped in
        return j_tagged(req, await asyncio.to_thread(work_view, pid))

    async def stream(req):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store",
                                           "X-Accel-Buffering": "no"})
        await resp.prepare(req)
        q = ctx.hub.subscribe()
        try:
            # The browser's own reconnects send Last-Event-ID (the last event it got) while repeating the URL it first
            # opened, so the later of the two is where this client stands
            def num(x):
                try:
                    return int(x or 0)
                except ValueError:
                    return 0
            after = max(num(req.query.get("after")), num(req.headers.get("Last-Event-ID")))
            if after:  # replay what this client missed while disconnected
                missed = db.events_since(after, REPLAY + 1)
                if len(missed) > REPLAY:  # too much to replay: the page reloads its state instead of showing a gap
                    await resp.write(f"data: {dumps({'type': 'resync'})}\n\n".encode())
                else:
                    for e in missed:
                        await resp.write(f"id: {e['id']}\ndata: {dumps({'type': 'event', 'event': e})}\n\n".encode())
            await resp.write(b": connected\n\n")
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), PING)
                except asyncio.TimeoutError:
                    if q not in ctx.hub.subs:  # dropped for falling behind: end the stream so the browser reconnects
                        break
                    await resp.write(b": ping\n\n")
                    continue
                eid = (msg.get("event") or {}).get("id")
                await resp.write(((f"id: {eid}\n" if eid else "") + f"data: {dumps(msg)}\n\n").encode())
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            ctx.hub.unsubscribe(q)
        return resp

    # ---- sessions ------------------------------------------------------------------------------
    async def session(req):
        sid = req.match_info["sid"]
        s = db.session(sid)
        if not s:
            return j({"error": "no such session"}, 404)
        kids = [x for x in db.sessions(include_archived=True) if x.get("parent") == sid]
        return j({"session": s, "events": db.recent_events(sid, 0, 2000), "children": kids,  # the latest 2000, not the first
                  "queued": mgr.queues.get(sid, [])})

    async def create(req):
        b = await body(req)
        s = await mgr.create(b["provider"], b.get("prompt", ""), project=b.get("project") or None,
                             model=b.get("model") or None, repo=b.get("repo") if "repo" in b else None,
                             title=b.get("title") or None, mode=b.get("mode") or None, target=b.get("target") or None)
        return j({"session": s})

    async def local_claude(req):
        p = mgr.providers["claude"]
        try:
            items = await asyncio.to_thread(p.local_sessions)
        except ImportError:
            return j({"error": "claude-agent-sdk is not installed"}, 502)
        adopted = {s.get("ref") for s in db.sessions(include_archived=True) if s["provider"] == "claude"}
        for i in items:
            i["adopted"] = i["id"] in adopted
            i["recent"] = time.time() - (i.get("modified") or 0) < 600
        return j({"sessions": items})

    async def adopt(req):
        b = await body(req)
        s = await mgr.adopt(b["ref"], project=b.get("project") or None, title=b.get("title") or None,
                            mode=b.get("mode") or None)
        return j({"session": s})

    async def send(req):
        b = await body(req)
        return j(await mgr.send(req.match_info["sid"], b.get("text", ""), via=b.get("via"), files=b.get("files") or None,
                                reason=b.get("reason") or None))

    async def upload(req):
        """One attachment for a session, streamed to its upload folder (the body is the file; ?name= its name)."""
        sid = req.match_info["sid"]
        if (req.content_length or 0) > MAX_UPLOAD:
            raise ValueError(f"files are limited to {MAX_UPLOAD // (1024 * 1024)} MB")
        p, n = mgr.upload_path(sid, req.query.get("name", "file")), 0
        try:
            with open(p, "wb") as f:
                async for chunk in req.content.iter_chunked(1 << 16):
                    n += len(chunk)
                    if n > MAX_UPLOAD:
                        raise ValueError(f"files are limited to {MAX_UPLOAD // (1024 * 1024)} MB")
                    f.write(chunk)
        except BaseException:
            p.unlink(missing_ok=True)
            raise
        return j({"path": str(p), "name": p.name, "size": n})

    async def review(req):
        b = await body(req)
        return j(await mgr.review(b.get("sessions") or [], b.get("provider") or None, model=b.get("model") or None,
                                  watch=bool(b.get("watch", True)), question=b.get("question", "")))

    async def action(req):
        sid, act = req.match_info["sid"], req.match_info["action"]
        b = await body(req)
        if act == "interrupt":
            await mgr.interrupt(sid)
        elif act == "pause":
            await mgr.pause(sid)
        elif act == "resume":
            await mgr.resume(sid)
        elif act == "terminate":
            await mgr.terminate(sid)
        elif act in ("archive", "unarchive"):
            mgr.archive(sid, act == "archive")
        elif act == "rename":
            mgr.rename(sid, b.get("title", ""))
        elif act == "paste":
            await mgr.paste(sid, b.get("text", ""))
        elif act == "transfer":
            return j(await mgr.transfer(sid, to=b.get("to") or None, event_ids=b.get("event_ids"), note=b.get("note", ""),
                                        new=b.get("new")))
        elif act == "verify":
            return j(await mgr.verify(sid, b.get("provider", "codex"), model=b.get("model") or None,
                                      focus=b.get("focus", ""), event_ids=b.get("event_ids"), target=b.get("target")))
        elif act == "watch":
            mgr.set_watch(sid, bool(b.get("on", True)))
        elif act == "wake":
            return j({"rule": mgr.add_wake(sid, b.get("text", ""), path=b.get("path") or None, minutes=b.get("minutes") or None,
                                           digest_project=b.get("digest_project") or None,
                                           every=b.get("every") or None),
                      "session": db.session(sid)})
        elif act == "unwake":
            mgr.cancel_wake(sid, b.get("id", ""))
        else:
            return j({"error": f"unknown action {act}"}, 404)
        return j({"ok": True, "session": db.session(sid)})

    async def handoff_preview(req):
        ids = [int(x) for x in req.query.get("events", "").split(",") if x.strip().isdigit()]
        text, via = mgr.handoff_text(req.match_info["sid"], ids, req.query.get("note", ""))
        return j({"text": text, "via": via})

    async def workspace(req):
        s = db.session(req.match_info["sid"])
        return j(await asyncio.to_thread(projects.workspace, s))

    async def file(req):
        s = db.session(req.match_info["sid"])
        return j(projects.read_file(s, req.query.get("path", "")))

    async def approval(req):
        # (2026-11-29 review) the director's answer to an agent's request: never the token, which agents can read, or one
        # agent could approve another's command (or its own)
        from_browser(req, "approvals are the director's: they're answered only from his own browser")
        b = await body(req)
        return j(mgr.resolve(req.match_info["aid"], b.get("decision", "decline"), b.get("answer", "")))

    # ---- projects, feed, usage -----------------------------------------------------------------
    async def project(req):
        pid = req.match_info["pid"]
        p = next((x for x in projects.list() if x["id"] == pid), None)
        if not p:
            return j({"error": "no such project"}, 404)
        sess = [s for s in db.sessions(include_archived=True) if s.get("project") == pid]
        return j({"project": p, "history": projects.memory_history(pid), "sessions": sess,
                  "repos": {k: v for k, v in projects.repo_activity(db).items() if k in (p.get("repos") or [])}})

    async def remember(req):
        b = await body(req)
        pid = req.match_info["pid"]
        mem = projects.remember(pid, b.get("text", ""), b.get("source", ""))
        if b.get("session"):
            mgr.emit(b["session"], "system", {"text": "Saved to the project's shared memory."})
        ctx.hub.publish({"type": "project", "project": pid})
        return j({"memory": mem})

    async def set_memory(req):
        b = await body(req)
        pid = req.match_info["pid"]
        mem = projects.set_memory(pid, b.get("text", ""))
        ctx.hub.publish({"type": "project", "project": pid})
        return j({"memory": mem})

    async def feed(req):
        before = float(req.query["before"]) if req.query.get("before") else None
        items = db.feed(FEED_KINDS, limit=int(req.query.get("limit", 200)), before=before)
        pid = req.query.get("project")
        if pid:
            items = [e for e in items if e.get("project") == pid]
        commits = []
        for name, r in projects.repo_activity(db).items():
            for c in r.get("commits", []):
                commits.append({"kind": "commit", "repo": name, **c})
        if pid:
            repos = set(cfg.projects.get(pid, {}).get("repos") or [])
            commits = [c for c in commits if c["repo"] in repos]
        return j({"events": items, "commits": commits})

    async def usage(req):
        return j({"usage": monitor.summary(), "host": monitor.host()})

    # ---- research labs ---------------------------------------------------------------------------
    async def labs(req):
        return j({"labs": await asyncio.to_thread(ctx.labs.list, req.query.get("all") == "1")})

    # ---- lab management and the platform's limits (mc/manage.py): reads for anyone logged in, changes the director's --
    def refused(e) -> web.Response:
        return j({"error": str(e), "fields": getattr(e, "fields", None) or {}}, 400)

    async def limits(req):
        from . import manage
        if req.method == "POST":
            from_browser(req, "the limits change only from the director's own browser")
            try:
                return j(await asyncio.to_thread(manage.set_limits, mgr, (await body(req)).get("changes") or {}))
            except ValueError as e:
                return refused(e)
        return j(await asyncio.to_thread(manage.limits_view, mgr))

    async def lab_settings(req):
        from . import manage
        pid = req.match_info["pid"]
        if req.method == "POST":
            from_browser(req, "a lab's settings change only from the director's own browser")
            try:
                return j(await asyncio.to_thread(manage.set_lab, mgr, pid, (await body(req)).get("changes") or {}))
            except ValueError as e:
                return refused(e)
        return j(await asyncio.to_thread(manage.lab_view, mgr, pid))

    async def lab_running(req):
        from . import manage
        from_browser(req, "pausing and resuming a lab is the director's, from his own browser")
        try:
            return j(await asyncio.to_thread(manage.set_running, mgr, req.match_info["pid"], bool((await body(req)).get("on"))))
        except ValueError as e:
            return refused(e)

    async def lab_archive(req):
        from . import manage
        from_browser(req, "archiving a lab is the director's, from his own browser")
        try:
            return j(await asyncio.to_thread(manage.set_archived, mgr, req.match_info["pid"], bool((await body(req)).get("archived"))))
        except ValueError as e:
            return refused(e)

    async def onboard(req):
        """Create or import a lab (`/api/onboard`), or only check the form (`/api/onboard/check`): all or nothing."""
        from . import manage
        from_browser(req, "labs are created only from the director's own browser")
        b = await body(req)
        try:
            if req.path.endswith("/check"):
                return j({"ok": True, "plan": await asyncio.to_thread(manage.plan, mgr, b)})
            return j(await asyncio.to_thread(manage.onboard, ctx, b))
        except ValueError as e:
            return refused(e)

    async def lab(req):
        pid = req.match_info["pid"]
        out = await asyncio.to_thread(ctx.labs.read, pid)
        steward = mgr.steward_of(pid, live=False)
        checks = [s for s in db.sessions(include_archived=True) if s["relation"] == "verify"
                  and str(s.get("target") or "").startswith(f"lab:{pid}:") and s.get("verdict")]
        audit = await asyncio.to_thread(ctx.labs.audit, pid, checks) if out.get("available") else []
        pc, ap = mgr.publish_conf(pid), cfg.get("autopilot") or {}
        from .core import SAME_FAMILY  # a publication whose claims were checked by the same family says so in its dialog
        same = lambda p: [s["title"] for s in checks if SAME_FAMILY in str(s.get("title") or "")  # noqa: E731
                          and str(s.get("target") or "").split(":", 2)[-1] in {str(c).split(":")[0].strip() for c in p.get("claims") or []}]
        launched = [e for e in db.get_state("autopilot_log", []) if e.get("pid") == pid and time.time() - e["ts"] < 86400]
        own = mgr.lab_conf(pid)
        state = "archived" if own.get("archived") else "paused" if own.get("paused") else "autonomous" if pid in (ap.get("labs") or []) else "manual"
        return j_tagged(req, {**out, **({"publications": [{**p, "same_family": same(p)} for p in out["publications"]]} if out.get("publications") else {}),
                  "steward": steward, "checks": {m: mgr.lab_checks(pid, m) for m in mgr.lab_methods(pid)}, "audit": audit,
                  "methods": mgr.lab_methods(pid), "state": state,
                  "autopilot": {"enabled": pid in (ap.get("labs") or []), "today": len([e for e in launched if e.get("by") != "director"]),
                                "max_per_day": mgr.daily_cap(pid), "max_concurrent": int(own.get("max_concurrent") or ap.get("max_concurrent", 2)),
                                "sessions": [e["session"] for e in launched]},
                  "work": await asyncio.to_thread(work_view, pid) if out.get("available") else None,
                  "publish_to": pc.get("repo") or (re.sub(r"//[^/@]+@", "//", str(pc["url"])) if pc.get("url") else None),
                  "usage": project_usage(pid)})

    def project_usage(pid: str) -> dict:
        """Tokens by provider for one project: in all, and today (against a baseline taken at the day's first read)."""
        tot: dict = {}
        for s in db.sessions(include_archived=True):
            if s.get("project") == pid and s.get("usage"):
                t = tot.setdefault(s["provider"], {"in": 0, "out": 0, "turns": 0})
                t["in"] += int(s["usage"].get("input_tokens") or 0)
                t["out"] += int(s["usage"].get("output_tokens") or 0)
                t["turns"] += int(s["usage"].get("turns") or 0)
        f = cfg.dir / "usage-days.json"
        days = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        today = time.strftime("%Y-%m-%d")
        base = days.setdefault(today, {}).setdefault(pid, None)
        if base is None:
            days[today][pid] = base = tot
            f.write_text(json.dumps({k: v for k, v in days.items() if k >= time.strftime("%Y-%m-%d", time.localtime(time.time() - 40 * 86400))}),
                         encoding="utf-8")
        day = {p: {k: v - (base.get(p) or {}).get(k, 0) for k, v in t.items()} for p, t in tot.items()}
        return {"total": tot, "today": day}

    async def usage_ledger(req):
        """The token ledger summed by day, lab, role, provider, model and target; `format=csv` downloads it."""
        try:
            days = max(1, min(3650, int(req.query.get("days") or 30)))
        except ValueError:
            days = 30
        since = time.time() - days * 86400
        agg: dict = {}
        for r in db.ledger(since):
            k = (time.strftime("%Y-%m-%d", time.localtime(r["ts"])), r["project"] or "", r["relation"] or "",
                 r["provider"] or "", r["model"] or "", r["target"] or "", r["kind"] or "")
            a = agg.setdefault(k, {"input": 0, "output": 0, "turns": 0, "usd_estimate": 0.0, "sessions": set()})
            a["input"] += r["input"] or 0; a["output"] += r["output"] or 0; a["turns"] += r["turns"] or 0
            a["usd_estimate"] += r["usd"] or 0; a["sessions"].add(r["session"])
        rows = [{"date": k[0], "lab": k[1], "role": k[2], "provider": k[3], "model": k[4], "target": k[5], "kind": k[6],
                 "sessions": len(a["sessions"]), "turns": a["turns"], "input_tokens": a["input"], "output_tokens": a["output"],
                 "usd_estimate": round(a["usd_estimate"], 4)} for k, a in sorted(agg.items())]
        if req.query.get("format") == "csv":
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=["date", "lab", "role", "provider", "model", "target", "kind", "sessions", "turns",
                                                "input_tokens", "output_tokens", "usd_estimate"])
            w.writeheader(); w.writerows(rows)
            return web.Response(text=buf.getvalue(), content_type="text/csv",
                                headers={"Content-Disposition": f'attachment; filename="mission-control-tokens-{days}d.csv"'})
        return j({"days": days, "rows": rows, "plans": db.plan_history(since)})

    def from_browser(req, error: str = "publishing happens only from the Lab page in the director's browser"):
        """Publishing is the director's act: only a same-origin request from the logged-in browser counts, never the bearer
        token that scripts, the CLI and agents on this machine use, so nothing can publish by accident from a command line.
        The research dataset is read the same way, so an agent's script can't pull it through the API.
        The cookie must hold the director's session secret (Config.director_secret), not the token: a script can send
        any headers and any cookie it likes, but agents can read the token and not the secret. A browser still holding
        the token from an older login is asked to log in again."""
        c = req.cookies.get(COOKIE, "")
        if (not c or not hmac.compare_digest(c, director) or req.headers.get("Authorization")
                or req.headers.get("Sec-Fetch-Site") != "same-origin" or req.headers.get("Sec-Fetch-Mode") not in ("cors", "same-origin")):
            old = bool(c and hmac.compare_digest(c, token))
            raise web.HTTPForbidden(text=json.dumps({"error": error + (". Log in with your login code (python -m mc login-code) on this device" if old else ""),
                                                     "relogin": old}), content_type="application/json")

    async def launch(req):  # the steward's shell tool: queues a step (Spider Lab starts it in the director's order)
        b = await body(req)
        return j(await asyncio.to_thread(mgr.queue_from_steward, req.match_info["sid"], ctx.labs, str(b.get("kind") or ""),
                                         str(b.get("question") or ""), str(b.get("text") or ""), str(b.get("mode") or "audit"),
                                         b.get("provider") or None, str(b.get("load") or "tokens"), b.get("after"),
                                         str(b.get("decision") or ""), str(b.get("why") or ""), str(b.get("done_when") or ""),
                                         b.get("model") or None, bool(b.get("pin")), b.get("difficulty") or None))

    async def resolve(req):  # the steward's shell tool: closes a handed-back step with its outcome, or reopens one
        b = await body(req)
        return j(await asyncio.to_thread(mgr.resolve_from_steward, req.match_info["sid"], str(b.get("step") or ""),
                                         str(b.get("outcome") or ""), str(b.get("evidence") or ""), str(b.get("note") or ""),
                                         str(b.get("decision") or "")))

    async def compute(req):
        if req.method == "POST":
            from_browser(req)  # the director's controls for real machines: never from a script or an agent
            b = await body(req)
            return j(await asyncio.to_thread(ctx.compute.act, str(b.get("action") or ""), b.get("n"), b.get("name")))
        # the page polls this every few seconds and a full reading takes about a second: a recent one is answered at once
        return j(await asyncio.to_thread(ctx.compute.status_cached))

    card_cache: dict = {}

    async def scorecard_view(req):
        """Spider Lab judged as a system: each lab's last N days against the N before (mc/scorecard.py)."""
        try:
            days = max(1, min(90, int(req.query.get("days") or 7)))
        except ValueError:
            days = 7
        hit = card_cache.get(days)
        if not hit or time.time() - hit[0] > 120:
            hit = card_cache[days] = (time.time(), await asyncio.to_thread(scorecard.build, db, ctx.labs, cfg, days))
        return j(hit[1])

    async def lab_publish(req):
        from_browser(req)
        b = await body(req)
        if not str(b.get("manifest") or ""):  # the director approves exactly what the dialog showed (labs.manifest_sha)
            raise ValueError("reopen the publish dialog: the approval has to name what you read")
        return j(await mgr.publish(req.match_info["pid"], ctx.labs, str(b.get("slug") or ""), bool(b.get("authors_ok")),
                                   manifest=str(b["manifest"])))

    async def lab_withdraw(req):
        from_browser(req)
        return j(await mgr.withdraw(req.match_info["pid"], ctx.labs, str((await body(req)).get("slug") or "")))

    async def advisor(req):
        """The director's advisor (mc/advisor.py): GET is the Right-now digest and the conversations; POST is the director's
        message, from his browser only, since only his messages there can be relayed in his name."""
        from . import advisor as adv
        if req.method == "POST":
            from_browser(req, "the advisor takes the director's messages from his own browser only")
            b = await body(req)
            s = await mgr.ask_advisor(str(b.get("text") or ""), b.get("session") or None, bool(b.get("new")))
            return j({"session": s})
        d = await asyncio.to_thread(adv.digest, mgr)
        convs = sorted(mgr.advisor_sessions(), key=lambda s: -float(s.get("updated") or 0))[:30]
        return j({"digest": d, "text": adv.digest_text(d), "sessions": convs})

    async def lab_file(req):
        return j(await asyncio.to_thread(ctx.labs.file, req.match_info["pid"], req.query.get("path", "")))

    async def lab_steward(req):
        b = await body(req)
        return j(await mgr.start_steward(req.match_info["pid"], ctx.labs, b.get("provider") or None, b.get("model") or None))

    async def lab_decide(req):
        from_browser(req, "a lab's decisions are the director's: they're answered only from his own browser")
        b = await body(req)
        return j(await mgr.decide(req.match_info["pid"], ctx.labs, b.get("title", ""), b.get("answer", "")))

    async def lab_clarify(req):
        from_browser(req, "a lab's decisions are the director's: only he asks the steward to make one plain")
        b = await body(req)
        return j(await mgr.clarify(req.match_info["pid"], ctx.labs, b.get("title", ""), b.get("note", "")))

    async def lab_check(req):
        b = await body(req)
        return j(await mgr.lab_check(req.match_info["pid"], ctx.labs, b.get("question", ""), b.get("kind", "audit"),
                                     b.get("provider") or None, b.get("model") or None, b.get("focus", "")))

    async def lab_investigate(req):
        b = await body(req)
        return j(await mgr.lab_investigate(req.match_info["pid"], ctx.labs, b.get("question", ""), b.get("provider") or None,
                                           b.get("model") or None, b.get("task", "")))

    async def eval_time(req):  # the evaluation plan's passive measure: seconds per view per day, kept locally
        b = await body(req)
        secs = {str(k)[:20]: int(v) for k, v in (b.get("seconds") or {}).items() if isinstance(v, (int, float)) and 0 < v < 86400}
        if secs:
            f = cfg.path("eval") / "view-time.jsonl"
            with open(f, "a", encoding="utf-8") as out:
                out.write(json.dumps({"ts": time.time(), "day": time.strftime("%Y-%m-%d"), "seconds": secs}) + "\n")
        return j({"ok": True})

    async def lab_lesson(req):
        b = await body(req)
        return j(await mgr.lab_lesson(req.match_info["pid"], ctx.labs, b.get("provider") or None, b.get("model") or None))

    async def lab_refresh(req):  # fetch the lab's repository now instead of waiting for the next refresh
        s = ctx.labs.spec(req.match_info["pid"])
        if s:
            await asyncio.to_thread(projects.clone, s["repo"], True)
        return await lab(req)

    private = "the research dataset is shown only in the director's browser (scripts and agents can't read it through the API)"

    async def improve_view(req):  # self-improvement: the records' summary and the experiments' readings, for the director
        from_browser(req, private)
        return j(await asyncio.to_thread(improve.summary, db))

    async def improve_action(req):  # stop an experiment: the director's act (register and amend run from the CLI)
        from_browser(req, private)
        b = await body(req)
        try:
            if req.match_info["action"] == "stop":
                return j(await asyncio.to_thread(improve.stop, db, str(b.get("id") or ""), str(b.get("note") or "")))
        except ValueError as e:
            return j({"error": str(e)}, 400)
        return j({"error": "unknown action"}, 404)

    async def push_status(req):  # the phone's notifications: Spider Lab's public key, the devices, the settings
        return j(await asyncio.to_thread(ctx.notifier.status))

    async def push_action(req):
        # the phone's subscription, its settings and a test push: from the director's browser only (with the token, an
        # agent could subscribe a device of its own and receive the director's notifications)
        from_browser(req, "notifications are set up only from the director's own browser")
        act, b, n = req.match_info["action"], await body(req), ctx.notifier
        try:
            if act == "subscribe":
                return j(await asyncio.to_thread(n.subscribe, b.get("subscription") or {}, req.headers.get("User-Agent", "")))
            if act == "unsubscribe":
                return j(await asyncio.to_thread(n.unsubscribe, str(b.get("endpoint") or "")))
            if act == "settings":
                await asyncio.to_thread(n.set_settings, b)
                return j(await asyncio.to_thread(n.status))
            if act == "test":
                return j(await asyncio.to_thread(n.test))
        except ValueError as e:
            return j({"error": str(e)}, 400)
        return j({"error": f"unknown action {act}"}, 404)

    app = web.Application(middlewares=[guard], client_max_size=4 * 1024 * 1024)
    app.add_routes([
        web.get("/", index), web.get("/classic", classic), web.get("/classic/", classic),
        web.static("/classic/static", CLASSIC, show_index=False), web.get("/sw.js", service_worker), web.get("/api/login", login_check), web.post("/api/login", login), web.post("/api/login/link", login_link), web.get("/api/state", state),
        web.get("/api/stream", stream), web.get("/api/usage/ledger", usage_ledger), web.get("/api/scorecard", scorecard_view), web.post("/api/labs/{pid}/publish", lab_publish), web.get("/api/compute", compute), web.get("/api/labs/{pid}/work", work), web.post("/api/labs/{pid}/work", work), web.post("/api/compute", compute), web.post("/api/sessions/{sid}/launch", launch), web.post("/api/sessions/{sid}/resolve", resolve), web.post("/api/labs/{pid}/withdraw", lab_withdraw), web.get("/api/advisor", advisor), web.post("/api/advisor", advisor), web.post("/api/sessions", create), web.post("/api/review", review),
        web.get("/api/claude/local", local_claude), web.post("/api/claude/adopt", adopt), web.get("/api/sessions/{sid}", session),
        web.post("/api/sessions/{sid}/send", send), web.post("/api/sessions/{sid}/upload", upload), web.post("/api/sessions/{sid}/{action}", action),
        web.get("/api/sessions/{sid}/handoff", handoff_preview), web.get("/api/sessions/{sid}/workspace", workspace),
        web.get("/api/sessions/{sid}/file", file), web.post("/api/approvals/{aid}", approval),
        web.get("/api/projects/{pid}", project), web.post("/api/projects/{pid}/remember", remember),
        web.put("/api/projects/{pid}/memory", set_memory), web.get("/api/feed", feed), web.get("/api/usage", usage),
        web.get("/api/labs", labs), web.get("/api/labs/{pid}", lab), web.get("/api/labs/{pid}/file", lab_file),
        web.post("/api/labs/{pid}/steward", lab_steward), web.post("/api/labs/{pid}/decide", lab_decide),
        web.post("/api/labs/{pid}/clarify", lab_clarify),
        web.post("/api/labs/{pid}/refresh", lab_refresh), web.post("/api/labs/{pid}/check", lab_check),
        web.post("/api/labs/{pid}/lesson", lab_lesson), web.post("/api/labs/{pid}/investigate", lab_investigate),
        web.post("/api/eval/time", eval_time), web.get("/api/push", push_status), web.post("/api/push/{action}", push_action),
        web.get("/api/improve", improve_view), web.post("/api/improve/{action}", improve_action),
        web.get("/api/limits", limits), web.post("/api/limits", limits), web.post("/api/onboard", onboard), web.post("/api/onboard/check", onboard),
        web.get("/api/labs/{pid}/settings", lab_settings), web.post("/api/labs/{pid}/settings", lab_settings),
        web.post("/api/labs/{pid}/running", lab_running), web.post("/api/labs/{pid}/archive", lab_archive),
        web.static("/static", WEB, show_index=False),
    ])
    return app
