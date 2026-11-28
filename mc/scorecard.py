"""The scorecard: Spider Lab judged as a system, each lab's last N days against the N before, read only from what
Spider Lab already records (the event log, the token ledger, the work queue's step history, the labs' registry
history in git, and the page's own view-time log). Nothing here is shown to agents or asks them to report anything;
it answers four questions for the director:

    results     is the lab producing? claims whose standing rose, independent checks and their verdicts, steps
                finished, publications released
    cost        what that took in tokens
    you         how much of the director it needed: decisions and how long they waited, messages, queue actions
    on its own  whether it runs without help: steps started by the queue, how long they waited and ran, interruptions,
                nudges

Every figure is a count over a window, never a target. A window from before Spider Lab kept records is reported
as unknown rather than zero.
"""
from __future__ import annotations

import contextlib
import json
import statistics
import time

from .labs import STANDING

REVIEWED = STANDING.index("reviewed")
ENDED = ("refuted", "superseded")


def _rank(st: str | None) -> int:
    return STANDING.index(st) if st in STANDING and st not in ENDED else -1


def _median_h(xs: list[float]) -> float | None:
    return round(statistics.median(xs) / 3600, 1) if xs else None


def _model(x: dict) -> str:
    """A session's or ledger row's model, else its provider."""
    m = str(x.get("model") or "")
    return m if m and m != "default" else str(x.get("provider") or "unknown")


def _share(spans: list[tuple[float, float]], a: float, b: float, first: float | None) -> int | None:
    """The percentage of [a, b], counted from the first record on, during which at least one span was running."""
    if not first or b <= first:
        return None
    a = max(a, first)
    total, cur = 0.0, None
    for s, e in sorted((max(s, a), min(e, b)) for s, e in spans if e > a and s < b):
        if cur and s <= cur[1]:
            cur[1] = max(cur[1], e)
        else:
            total += (cur[1] - cur[0]) if cur else 0
            cur = [s, e]
    total += (cur[1] - cur[0]) if cur else 0
    return round(100 * total / (b - a))


def snapshot_daily(db, labs, cfg) -> list[str]:
    """Each finished day's scorecard (local midnight to midnight), appended once to `eval/scorecard-daily.jsonl`: the
    baseline and the trend later changes are judged against. Days missed since the first record are filled in."""
    f = cfg.path("eval") / "scorecard-daily.jsonl"
    have = set()
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                have.add(json.loads(line).get("day"))
    first = db.first_ts()
    if not first:
        return []
    midnight = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    ends, t = [], midnight
    while t > first:
        ends.append(t)
        t = time.mktime(time.localtime(t - 43200)[:3] + (0, 0, 0, 0, 0, -1))  # the previous local midnight (DST-safe)
    added = []
    for end in sorted(ends):
        day = time.strftime("%Y-%m-%d", time.localtime(end - 1))
        if day in have:
            continue
        d = build(db, labs, cfg, days=1, now=end)
        rec = {"day": day, "partial": end - 86400 < first, "view_seconds": d["view_seconds"][1],
               "labs": [{"id": x["id"], "rows": {k: v[1] for k, v in x["rows"].items()}, "models": x["models"]} for x in d["labs"]]}
        with open(f, "a", encoding="utf-8") as out:
            out.write(json.dumps(rec) + "\n")
        added.append(day)
    return added


class _Counts:
    """Per-window counts and samples: `n[key] = [previous, this]`."""

    def __init__(self):
        self.n: dict[str, list] = {}
        self.samples: dict[str, list] = {}

    def add(self, key: str, w: int, k: int = 1):
        self.n.setdefault(key, [0, 0])[w] += k

    def sample(self, key: str, w: int, x: float):
        self.samples.setdefault(key, [[], []])[w].append(x)


def build(db, labs, cfg, days: int = 7, now: float | None = None) -> dict:
    now = now or time.time()
    span = days * 86400
    t0, t1 = now - 2 * span, now - span

    def win(ts):
        return None if ts is None or ts < t0 or ts > now else (0 if ts < t1 else 1)

    first = db.first_ts()
    sessions = {s["id"]: s for s in db.sessions(include_archived=True)}
    events = db.events_between(t0, now + 1, ("user", "verdict", "turn", "error"))
    ledger, spent = db.ledger(t0), db.tokens_by_session()
    queue = (db.get_state("work_queue", []) or []) + (db.get_state("work_archive", []) or [])

    out = []
    for lab in [x for x in labs.list() if x["available"]]:
        pid, c, models = lab["id"], _Counts(), {}  # models: this window's throughput by model

        # Results, from the registry at each window's edges.
        snaps = [labs.snapshot(pid, t0), labs.snapshot(pid, t1), labs.snapshot(pid)]
        for w, (ta, tb) in enumerate(((t0, t1), (t1, now))):
            a, b = snaps[w] or {}, snaps[w + 1] or {}
            ca = {**labs.claims_first_seen(pid, ta, tb), **a.get("claims", {})}  # where each claim stood, or entered
            cb = b.get("claims", {})
            up = [k for k, st in cb.items() if k in ca and _rank(st) > _rank(ca[k])]
            c.add("claims_up", w, len(up))
            c.add("claims_reviewed", w, sum(1 for k in up if _rank(cb[k]) >= REVIEWED))
            c.add("claims_down", w, sum(1 for k, st in cb.items() if k in ca and 0 <= _rank(st) < _rank(ca[k])))  # a check lowered it
            c.add("claims_ended", w, sum(1 for k, st in cb.items() if st in ENDED and ca.get(k) not in ENDED))
            pa, pb = a.get("publications", {}), b.get("publications", {})
            c.add("released", w, sum(1 for p, st in pb.items() if st == "published" and pa.get(p) != "published"))

        opened = labs.inbox_opened(pid)
        for e in events:
            w, d, kind = win(e["ts"]), e["data"] or {}, e["kind"]
            if (sessions.get(e["session"]) or {}).get("project") != pid or w is None:
                continue
            if kind == "verdict":
                v = str(d.get("verdict") or "")
                ses = sessions.get(e["session"]) or {}
                title = str(ses.get("title") or "")
                if title.startswith("Formalization"):  # Lean: the kernel check decides it, so it's counted apart
                    c.add("formal_checks", w)
                    c.add("formal_passed", w, v == "confirmed")
                elif title.startswith("Statement audit"):
                    c.add("statement_audits", w)
                    c.add("statement_ok", w, v == "confirmed")
                else:
                    c.add("checks", w)
                    c.add({"confirmed": "confirmed", "inconclusive": "inconclusive", "problems found": "problems"}.get(v, "no_verdict"), w)
                if w == 1:
                    m = models.setdefault(_model(ses), {"steps": 0, "checks": 0, "confirmed": 0, "problems": 0, "tokens": 0})
                    m["checks"] += 1
                    m["confirmed"] += v == "confirmed"
                    m["problems"] += v == "problems found"
            elif kind == "user":
                via = d.get("via") or {}
                if not via:
                    c.add("your_messages", w)
                elif via.get("operator"):
                    c.add("operator_messages", w)
                elif via.get("decision"):
                    c.add("decisions", w)
                    t = opened.get(via["decision"])
                    if t and t <= e["ts"]:
                        c.sample("decision_wait", w, e["ts"] - t)
                elif via.get("nudge") or via.get("afk"):
                    c.add("nudges", w)
            elif kind == "error" or (kind == "turn" and d.get("status") == "failed"):
                c.add("failed_turns", w)

        for row in ledger:
            w = win(row["ts"])
            if row["project"] == pid and w is not None:
                c.add("tokens", w, (row["input"] or 0) + (row["output"] or 0))
                if w == 1:
                    m = models.setdefault(_model(row), {"steps": 0, "checks": 0, "confirmed": 0, "problems": 0, "tokens": 0})
                    m["tokens"] += (row["input"] or 0) + (row["output"] or 0)
        busy: list[tuple[float, float]] = []  # when the lab's steps were running, for the share of the week agents worked

        for it in (i for i in queue if i.get("lab") == pid):
            hist = it.get("history") or []
            start = next((h for h in hist if h.get("status") == "started" and str(h.get("note", "")).startswith("session ")), None)
            run_from = None
            for h in hist:  # every stretch a step was running: started (or resumed) until it stopped
                if h.get("status") == "started" and run_from is None:
                    run_from = h["ts"]
                elif h.get("status") != "started" and run_from is not None:
                    busy.append((run_from, h["ts"]))
                    run_from = None
            if run_from is not None and it.get("status") == "started":
                busy.append((run_from, now))
            if not start and it.get("started"):  # steps from before the history recorded starts: the step's own fields
                start = {"ts": it["started"], "by": "director" if it.get("started_by") == "director" else "mission control"}
                end = next((h["ts"] for h in hist if h.get("ts", 0) >= it["started"]), now if it.get("status") == "started" else None)
                if end:
                    busy.append((it["started"], end))
            w = win(start["ts"]) if start else None
            if w is not None:
                c.add("started_by_you" if start.get("by") == "director" else "started_by_queue", w)
                if it.get("added"):
                    c.sample("queue_wait", w, start["ts"] - it["added"])
                back = next((h for h in hist if h.get("status") == "review" and h["ts"] >= start["ts"]), None)
                if back:
                    c.sample("run_time", w, back["ts"] - start["ts"])
            fin = [h for h in hist if h.get("status") in ("done", "failed")]
            if fin and it.get("status") in ("done", "failed") and win(fin[-1]["ts"]) is not None:
                w = win(fin[-1]["ts"])
                c.add("steps_" + fin[-1]["status"], w)  # a reopened step counts once, when it last closed
                if fin[-1]["status"] == "done":  # what the step's own sessions used, not the steward's or the director's chat
                    c.sample("step_tokens", w, sum(spent.get(x, 0) for x in set((it.get("sessions") or []) + [it.get("session")]) if x))
                    if w == 1 and it.get("session"):
                        m = models.setdefault(_model(sessions.get(it["session"]) or {}), {"steps": 0, "checks": 0, "confirmed": 0, "problems": 0, "tokens": 0})
                        m["steps"] += 1
            cut = next((h for h in hist if h.get("status") == "interrupted"), None)
            if cut and it.get("status") == "done" and win(cut["ts"]) is not None \
                    and not any(h.get("by") == "director" for h in hist if h.get("ts", 0) > cut["ts"]):
                c.add("recovered", win(cut["ts"]))  # interrupted, then finished without the director stepping in
            for h in hist:
                w = win(h.get("ts"))
                if w is not None and h.get("status") == "interrupted":
                    c.add("interrupted", w)
                if w is not None and h.get("by") == "director" and h.get("status") != "started":
                    c.add("your_queue_actions", w)  # held, released, cancelled, reopened or resolved by the director

        r = dict(c.n)
        step_tokens = c.samples.pop("step_tokens", [[], []])
        r.update({k: [_median_h(a), _median_h(b)] for k, (a, b) in c.samples.items()})
        r["tokens_per_step"] = [round(statistics.median(x)) if x else None for x in step_tokens]  # the median finished step
        r["busy_share"] = [_share(busy, a, b, first) for a, b in ((t0, t1), (t1, now))]
        now_open = [i for i in (snaps[2] or {}).get("inbox", []) if i["status"] == "open"]
        ages = [now - opened[i["title"]] for i in now_open if i["title"] in opened]
        out.append({"id": pid, "name": lab["name"], "rows": r, "open_now": len(now_open),
                    "oldest_open_h": round(max(ages) / 3600, 1) if ages else None,
                    "models": dict(sorted(models.items(), key=lambda kv: -kv[1]["tokens"]))})

    seen = [0, 0]  # the director's time on the page, all labs together, from the view-time log
    f = cfg.path("eval") / "view-time.jsonl"
    if f.exists():
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                x = json.loads(line)
            except ValueError:
                continue
            w = win(x.get("ts"))
            if w is not None:
                seen[w] += sum(int(v) for v in (x.get("seconds") or {}).values() if isinstance(v, (int, float)))
    return {"days": days, "edges": [t0, t1, now], "first_record": first,
            "known": [bool(first and first <= t0), bool(first)], "labs": out, "view_seconds": seen}  # a full window each
