"""The director's advisor: one read-only chat that sees across every lab and Spider Lab itself, and tells the director
what the stewards can't or shouldn't (2026-11-28, the director: "replace the projects tab ... with an advisor tab that
does basically what i've been using you for ... the role where you can see and have read access to basically everything
and can give me information the stewards can't/shouldn't while they only have so much context themselves").

Decided with the director: Claude Opus; the private research dataset stays walled off (the tool guard refuses it as for
every agent); it passes the director's words to a session only when he asks, quoting him exactly. It never writes,
queues, deploys or changes settings, and nothing wakes it: it costs tokens only while the director talks to it.

Here: the brief (its standing instructions), the "Right now" digest (computed, no model call), and its tools."""
from __future__ import annotations

import json
import re
import shutil
import time

BRIEF = """
# Your role: the director's advisor
You are the director's advisor for Spider Lab. You don't run a lab. You read across all of them and across Spider Lab
itself, and you tell the director what the lab stewards can't see or shouldn't judge for themselves: work that is stuck or
spinning its wheels, duplicated or wasted effort, where tokens and compute go and whether that was worth it, how each
paper and direction stands across labs, operational failures and their likely causes, and whether a steward's plan fits
what the director asked.

What you can use:
- Spider Lab's own records, through your tools: start with `advisor_overview`. Then `list_sessions`, `session_log`,
  `search_events`, `work_queue`, `token_ledger`, `lab_registry` and `compute_status`.
- Files, read-only (Read, Grep, Glob): the lab repositories and session worktrees under ~/.mission-control/repos and
  ~/.mission-control/worktrees, kernel-check logs in ~/.mission-control/kernel-logs, Spider Lab's config.json, and the
  project folders on this PC.

What you never do:
- Write, commit, push, queue or close steps, start sessions, deploy, or change settings. Recommend; the director decides.
- Read Spider Lab's private research data (research.db, experiment assignments and results, exports, keys): it stays
  walled off from agents, you included.
- Speak for the director. You pass his words to another session only when he asks you to in his latest message, with
  `relay_to_session`, quoting him exactly; anything you add is labelled as facts from you, not instructions.
- Make research decisions or change a conclusion.

How to answer: lead with the answer. Separate what you checked (and how) from what you infer. Use plain language
and say when you don't know. Each turn costs the director's Claude plan, so read what the question needs, not
everything, and prefer the tools' summaries to large files.
"""

SPECS = [
    {"name": "advisor_overview",
     "description": "Spider Lab right now, across labs: what's running, stuck, failed or waiting on the director, plan pace, "
                    "providers that can't start sessions, disk, CPU and recent errors. Start here.",
     "schema": {"type": "object", "properties": {}}},
    {"name": "list_sessions",
     "description": "Sessions, newest activity first, with role, model, status, target question and tokens.",
     "schema": {"type": "object", "properties": {
         "lab": {"type": "string", "description": "A project id (e.g. math, tcg), or empty for all"},
         "status": {"type": "string", "description": "running, idle, error, ended... or empty for any"},
         "relation": {"type": "string", "description": "steward, investigation, verify, review... or empty"},
         "hours": {"type": "number", "description": "Only sessions active in the last N hours (default 24)"},
         "limit": {"type": "integer", "description": "At most this many (default 40, max 200)"}}}},
    {"name": "session_log",
     "description": "A session's recent events (messages, tool calls, errors, verdicts), newest last, each text trimmed.",
     "schema": {"type": "object", "properties": {
         "session": {"type": "string", "description": "The session id"},
         "kinds": {"type": "string", "description": "Space-separated event kinds to keep (user assistant tool system error "
                                                    "verdict turn), or empty for all but deltas"},
         "last": {"type": "integer", "description": "How many events (default 40, max 300)"},
         "chars": {"type": "integer", "description": "Characters kept per event (default 600, max 4000)"}},
         "required": ["session"]}},
    {"name": "search_events",
     "description": "Find events whose text contains a phrase, across all sessions.",
     "schema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "The phrase (case-insensitive)"},
         "hours": {"type": "number", "description": "How far back (default 24, max 168)"},
         "limit": {"type": "integer", "description": "At most this many (default 30, max 100)"}},
         "required": ["text"]}},
    {"name": "work_queue",
     "description": "A lab's work queue: each step with its status, model, session, why, done_when, outcome and recent "
                    "history.",
     "schema": {"type": "object", "properties": {
         "lab": {"type": "string", "description": "The project id"},
         "status": {"type": "string", "description": "Space-separated statuses to keep (queued held started review "
                                                     "interrupted done failed blocked cancelled), or empty for open ones"},
         "hours": {"type": "number", "description": "Closed steps from the last N hours too (default 24)"}},
         "required": ["lab"]}},
    {"name": "token_ledger",
     "description": "Tokens over the last N days, totalled by lab, role, model or session.",
     "schema": {"type": "object", "properties": {
         "days": {"type": "number", "description": "Days back (default 1, max 14)"},
         "by": {"type": "string", "description": "lab, role, model or session (default role)"},
         "lab": {"type": "string", "description": "Only this project, or empty"}}}},
    {"name": "lab_registry",
     "description": "A lab's registry as Spider Lab reads it: its directions and questions (priority, stage, claims "
                    "and their standing), open inbox items and publication records. With `question`, that question in full.",
     "schema": {"type": "object", "properties": {
         "lab": {"type": "string", "description": "The project id"},
         "question": {"type": "string", "description": "A question id for its full text, or empty for the overview"}},
         "required": ["lab"]}},
    {"name": "compute_status",
     "description": "Machines, the farm and the labs' CPU jobs, as Spider Lab's Compute page shows them.",
     "schema": {"type": "object", "properties": {}}},
    {"name": "relay_to_session",
     "description": "Only when the director asks you to in his latest message: pass his words, quoted exactly from that "
                    "message, to another session (a steward or agent), optionally with facts you add, which are "
                    "labelled as yours and not as instructions. Refused unless the quote is in his latest message.",
     "schema": {"type": "object", "properties": {
         "session": {"type": "string", "description": "The session to send to"},
         "director_words": {"type": "string", "description": "The director's words, copied exactly from his latest message"},
         "facts": {"type": "string", "description": "Optional facts from you (not instructions)"}},
         "required": ["session", "director_words"]}},
]
NAMES = [t["name"] for t in SPECS]


def _ago(t) -> str:
    if not t:
        return "-"
    m = int((time.time() - float(t)) / 60)
    return f"{m} min ago" if m < 120 else f"{m // 60} h ago"


def _clip(text, n: int) -> str:
    t = str(text or "").replace("\r", "")
    return t if len(t) <= n else t[: n - 1] + "…"


def digest(manager) -> dict:
    """The "Right now" view: computed from Spider Lab's own state, no model call. Each section is a list of lines."""
    from .core import DISK_NEED, LIVE, PROVIDER_NAME
    now, out = time.time(), {}
    sessions = manager.db.sessions()
    live = [s for s in sessions if s["status"] in LIVE]
    out["running"] = [f"{s['id']} {s.get('relation') or 'chat'} on {s.get('model') or s['provider']}: {_clip(s['title'], 70)}"
                      for s in live][:12] or ["nothing running"]
    labs_out = []
    for pid in (manager.cfg.get("autopilot") or {}).get("labs") or []:
        q = manager.queue(pid)
        started = [i for i in q if i["status"] == "started"]
        waiting = [i for i in q if i["status"] in ("queued", "held", "interrupted")]
        stuck = [i for i in q if i["status"] == "started" and i.get("stalled")]
        closed = [i for i in q if i.get("closed") and now - float(i["closed"]) < 86400]
        bad = [i for i in closed if i["status"] in ("failed", "blocked")]
        review = [i for i in q if i["status"] == "review"]
        line = (f"{pid}: {len(started)} running, {len(waiting)} waiting, {len(review)} handed back to the steward; "
                f"last 24 h {sum(1 for i in closed if i['status'] == 'done')} done, {len(bad)} failed or blocked")
        labs_out.append(line)
        labs_out += [f"  - {i['status']} {i['id']} {i['question']}: {_clip((i.get('outcome') or {}).get('note') or i.get('why') or i['text'], 110)}"
                     for i in bad[-4:]]
        labs_out += [f"  - stalled {i['id']} {i['question']} (session {i.get('session')})" for i in stuck]
        with_lab = None
        try:
            with_lab = manager.labs.read(pid) if getattr(manager, "labs", None) else None
        except Exception:  # noqa: BLE001 - a lab that can't be read is reported, not fatal
            labs_out.append(f"  - the registry couldn't be read")
        if with_lab and with_lab.get("available"):
            opened = [x for x in with_lab.get("inbox") or [] if x.get("status") == "open"]
            if opened:
                labs_out.append(f"  - waiting on the director: " + "; ".join(_clip(x["title"], 70) for x in opened[:5]))
    out["labs"] = labs_out or ["no autopilot labs"]
    pace, prov = manager.pace(), []
    for p, v in pace.items():
        name = PROVIDER_NAME.get(p, p)
        if v.get("used") is not None:
            prov.append(f"{name}: {v['used']}% of the week used, the even line is at {v.get('target')}% ({v.get('state')})")
        else:
            prov.append(f"{name}: weekly use not reported")
        if t := manager.start_trouble(p):
            prov.append("  - " + t)
    out["plans"] = prov
    machine = []
    try:
        gb = shutil.disk_usage(manager.cfg.dir).free / 1e9
        need = manager.gate_value("disk_gb") if hasattr(manager, "gate_value") else DISK_NEED
        machine.append(f"disk: {gb:.0f} GB free" + (f" (below the {need:g} GB launch gate: no steps start)" if gb < need else ""))
    except OSError:
        pass
    try:
        c = manager.compute.status(max_age=60) if getattr(manager, "compute", None) else None
        if c and c.get("available"):
            machine.append(f"CPU: {c.get('load')}% of {c.get('cpus')} threads busy; memory {c.get('mem')}% used")
        w = (c or {}).get("worker") or {}
        if w:
            machine.append("PC farm worker: " + ("running" if w.get("running") else "stopped"))
        for j in (c or {}).get("jobs") or []:
            machine.append(f"{j.get('lab')} job {j.get('name')}: " + ("running" if j.get("running") else "not running"))
    except Exception:  # noqa: BLE001
        pass
    out["machine"] = machine
    errs = []
    for s in sessions:
        if now - float(s.get("updated") or 0) > 6 * 3600:
            continue
        for e in manager.db.recent_events(s["id"], 0, 3, ("error",)):
            if now - float(e["ts"]) < 6 * 3600:
                errs.append((e["ts"], f"{s['id']} ({_clip(s['title'], 40)}): {_clip(e['data'].get('text'), 120) or '(no message)'}"))
    out["errors"] = [f"{_ago(t)}: {x}" for t, x in sorted(errs, reverse=True)[:6]] or ["none in the last 6 hours"]
    out["at"] = now
    return out


def digest_text(d: dict) -> str:
    parts = []
    for k, title in (("running", "Running"), ("labs", "Labs"), ("plans", "Plans"), ("machine", "Machine"), ("errors", "Errors (6 h)")):
        if d.get(k):
            parts.append(f"{title}:\n" + "\n".join(f"- {x}" if not x.startswith("  -") else x for x in d[k]))
    return f"Spider Lab at {time.strftime('%Y-%m-%d %H:%M', time.localtime(d.get('at') or time.time()))}\n\n" + "\n\n".join(parts)


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip().lower()


def director_last(manager, sid: str) -> str | None:
    """The director's latest message to this advisor, if the latest message is his: one that came through the
    director-only advisor endpoint (via {"director": true}). Anything an agent or script sent doesn't count."""
    ev = manager.db.recent_events(sid, 0, 30, ("user",))
    for e in reversed(ev):
        via = e["data"].get("via") or {}
        if via.get("director"):
            return e["data"].get("text") or ""
        return None  # the latest message isn't the director's
    return None


def run(manager, sid: str, name: str, args: dict) -> str:
    """Do what the advisor asked. A ValueError's message goes back to it as the tool's error. Output is plain text, size-capped."""
    a = args or {}
    db, now = manager.db, time.time()
    if name == "advisor_overview":
        return digest_text(digest(manager))
    if name == "list_sessions":
        hours, lim = float(a.get("hours") or 24), max(1, min(200, int(a.get("limit") or 40)))
        rows = []
        for s in db.sessions(include_archived=True):
            if now - float(s.get("updated") or 0) > hours * 3600:
                continue
            if a.get("lab") and s.get("project") != a["lab"]:
                continue
            if a.get("status") and s["status"] != a["status"]:
                continue
            if a.get("relation") and (s.get("relation") or "") != a["relation"]:
                continue
            u = s.get("usage") or {}
            rows.append(f"{s['id']} [{s['status']}] {s.get('relation') or 'chat'} {s.get('model') or s['provider']} "
                        f"{s.get('target') or s.get('project') or ''} · {int(u.get('input_tokens') or 0) / 1e6:.1f}M in · "
                        f"active {_ago(s.get('updated'))} · {_clip(s['title'], 90)}")
        return "\n".join(rows[:lim]) or "No sessions match."
    if name == "session_log":
        s = db.session(str(a.get("session") or ""))
        if not s:
            raise ValueError("no such session")
        kinds = tuple(str(a.get("kinds") or "").split()) or ("user", "assistant", "tool", "system", "error", "verdict", "turn")
        last, chars = max(1, min(300, int(a.get("last") or 40))), max(80, min(4000, int(a.get("chars") or 600)))
        evs = db.recent_events(s["id"], 0, last, kinds)
        lines = [f"{s['id']} [{s['status']}] {s.get('relation') or 'chat'} {s.get('model') or s['provider']}: {s['title']}"]
        for e in evs:
            d = e["data"] or {}
            text = d.get("text") or d.get("summary") or d.get("status") or json.dumps(d, default=str)
            lines.append(f"{time.strftime('%m-%d %H:%M', time.localtime(e['ts']))} {e['kind']}"
                         + (f" {d.get('name')}" if e["kind"] == "tool" and d.get("name") else "") + f": {_clip(text, chars)}")
        return "\n".join(lines)
    if name == "search_events":
        phrase = _norm(a.get("text"))
        if len(phrase) < 3:
            raise ValueError("search for at least 3 characters")
        hours, lim = min(168.0, float(a.get("hours") or 24)), max(1, min(100, int(a.get("limit") or 30)))
        rows = db.q("select id, session, ts, kind, data from events where ts > ? and kind != 'delta' and lower(data) like ? "
                    "order by id desc limit ?", (now - hours * 3600, f"%{phrase}%", lim))
        out = []
        for r in rows:
            try:
                d = json.loads(r["data"]) if r["data"] else {}
            except ValueError:
                d = {}
            text = str(d.get("text") or d.get("summary") or "")
            k = text.lower().find(phrase)
            snippet = text[max(0, k - 120): k + 240] if k >= 0 else text[:300]
            out.append(f"{time.strftime('%m-%d %H:%M', time.localtime(r['ts']))} {r['session']} {r['kind']}: {_clip(snippet, 380)}")
        return "\n".join(out) or "Nothing found."
    if name == "work_queue":
        pid = str(a.get("lab") or "")
        keep = set(str(a.get("status") or "").split()) or {"queued", "held", "started", "review", "interrupted"}
        hours = float(a.get("hours") or 24)
        rows = []
        for i in manager.queue(pid):
            recent = i.get("closed") and now - float(i["closed"]) < hours * 3600
            if i["status"] not in keep and not recent:
                continue
            o = i.get("outcome") or {}
            h = (i.get("history") or [])[-3:]
            rows.append(f"{i['id']} [{i['status']}] {i['question']} {i['kind']}{'/' + i['mode'] if i.get('mode') else ''} "
                        f"on {i.get('model') or i.get('provider') or '?'} · session {i.get('session') or '-'} · "
                        f"attempts {i.get('attempts') or 0}\n  why: {_clip(i.get('why'), 160)}\n  text: {_clip(i['text'], 300)}"
                        + (f"\n  outcome: {o.get('result')}: {_clip(o.get('note') or o.get('evidence'), 220)}" if o else "")
                        + "".join(f"\n  {time.strftime('%m-%d %H:%M', time.localtime(x['ts']))} {x.get('status')} by {x.get('by')}"
                                  + (f": {_clip(x.get('note'), 140)}" if x.get("note") else "") for x in h))
        return "\n".join(rows) or "No steps match."
    if name == "token_ledger":
        days, by = min(14.0, float(a.get("days") or 1)), str(a.get("by") or "role")
        col = {"lab": "project", "role": "relation", "model": "model", "session": "session"}.get(by)
        if not col:
            raise ValueError("by is lab, role, model or session")
        args_ = [now - days * 86400]
        where = "ts > ?"
        if a.get("lab"):
            where += " and project = ?"
            args_.append(a["lab"])
        rows = db.q(f"select {col} k, sum(input) i, sum(output) o, count(*) n from ledger where {where} group by {col} "
                    f"order by i desc limit 40", tuple(args_))
        tot = sum((r["i"] or 0) for r in rows) or 1
        return (f"Input tokens over the last {days:g} days by {by} (mostly re-read context):\n"
                + "\n".join(f"- {r['k'] or '-'}: {(r['i'] or 0) / 1e6:.1f}M in ({100 * (r['i'] or 0) / tot:.0f}%), "
                            f"{(r['o'] or 0) / 1e3:.0f}k out, {r['n']} records" for r in rows))
    if name == "lab_registry":
        pid = str(a.get("lab") or "")
        d = manager.labs.read(pid)
        if not d.get("available"):
            return f"{pid}: {d.get('reason') or 'no registry'}"
        qid = str(a.get("question") or "")
        if qid:
            q = next((x for x in d.get("questions") or [] if x.get("id") == qid), None)
            if not q:
                raise ValueError(f"no question {qid}")
            return _clip(f"{q.get('id')} {q.get('title')} (priority {q.get('priority')}, stage {q.get('stage')}, standing "
                         f"{q.get('standing')})\n\n" + "\n\n".join(f"## {k}\n{v}" for k, v in (q.get("sections") or {}).items()), 20000)
        lines = [f"{pid} registry at {d.get('sha')} ({d.get('updated')})"]
        for q in d.get("questions") or []:
            if str(q.get("priority", "")).lower() in ("primary", "secondary") or q.get("stage") not in ("done", "archived", None):
                lines.append(f"- {q.get('id')} [{q.get('priority')}/{q.get('stage')}] {q.get('title')}")
        lines += [f"- inbox [{x.get('status')}] {x.get('title')}" for x in d.get("inbox") or [] if x.get("status") == "open"]
        lines += [f"- publication {p.get('slug')} [{p.get('status')}]" + (f" gate: {'; '.join(p['gate'][:3])}" if p.get("gate") else "")
                  for p in d.get("publications") or []]
        return _clip("\n".join(lines), 12000)
    if name == "compute_status":
        c = manager.compute.status(max_age=60) if getattr(manager, "compute", None) else {}
        return _clip(json.dumps(c, default=str, indent=1), 12000)
    if name == "relay_to_session":
        target = str(a.get("session") or "")
        words = str(a.get("director_words") or "").strip()
        if target == sid or not manager.db.session(target):
            raise ValueError("no such session to relay to")
        said = director_last(manager, sid)
        if said is None:
            raise ValueError("the latest message here isn't the director's: relay only what he asks, when he asks")
        if not words or _norm(words) not in _norm(said):
            raise ValueError("director_words must be quoted exactly from the director's latest message")
        facts = str(a.get("facts") or "").strip()
        text = (f"Spider Lab advisor note, {time.strftime('%Y-%m-%d %H:%M')}, relaying the director verbatim:\n\n\"{words}\""
                + (f"\n\nFacts from the advisor (not the director's instructions):\n{facts}" if facts else ""))
        manager._spawn(manager.send(target, text, via={"operator": "advisor", "advisor": sid}))
        return f"Sent to {target}."
    raise ValueError(f"unknown tool {name}")
