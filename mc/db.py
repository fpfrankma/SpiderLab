"""SQLite: the sessions, everything that happened in them, approvals, usage snapshots, and the token ledger.

Providers keep their own transcripts (Claude Code under ~/.claude/projects, Codex under ~/.codex);
this is Spider Lab's normalized copy, so the dashboard can show any session, the unified feed
and a project's history instantly, across providers, and after restarts.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
create table if not exists sessions (
    id text primary key, provider text not null, model text, project text, title text,
    status text not null, ref text, cwd text, repo text, branch text, mode text,
    created real, updated real, parent text, relation text, verdict text, target text,
    archived integer default 0, usage text, last text);
create table if not exists events (
    id integer primary key autoincrement, session text not null, ts real not null,
    kind text not null, data text not null);
create index if not exists events_session on events(session, id);
create index if not exists events_ts on events(ts);
create table if not exists approvals (
    id text primary key, session text not null, ts real not null, kind text not null,
    title text, detail text, status text not null, decided real, decision text);
create table if not exists usage (provider text primary key, ts real, data text);
create table if not exists ledger (
    id integer primary key autoincrement, ts real not null, session text, project text, provider text, model text,
    relation text, target text, kind text, input integer, output integer, turns integer, usd real);
create index if not exists ledger_ts on ledger(ts);
create table if not exists plan_history (ts real not null, provider text not null, data text not null);
create table if not exists state (key text primary key, value text);
"""
# The research layer (mc/improve.py) lives in its own file, research.db, beside mc.db: the agents read mc.db for the
# operational state they work from, and this keeps the dataset, the experiments and their outcomes out of that file.
RESEARCH_SCHEMA = """
create table if not exists state (key text primary key, value text);
create table if not exists steps (
    id text primary key, lab text, question text, kind text, mode text, load text, by_ text, provider text, model text,
    arms text, added real, started real, closed real, wait_s real, run_s real, attempts integer, reopens integer,
    interruptions integer, result text, first_pass integer, tokens_in integer, tokens_out integer, usd real,
    sessions text, verdict text, updated real, provenance text, data text);
create index if not exists steps_closed on steps(closed);
-- Append-only: nothing here is updated or deleted, so a randomization, a protocol version, a final analysis or a
-- context snapshot, once written, stays as it was.
create table if not exists assignments (
    experiment text not null, version integer not null, step text not null, arm text not null, ts real not null,
    lab text, question text, kind text, load text, intended_provider text, assigned_provider text, intended_model text,
    changed integer, context text, pace text, primary key (experiment, step));
create table if not exists protocols (
    experiment text not null, version integer not null, ts real not null, sha256 text not null, spec text not null,
    reason text, by_ text, primary key (experiment, version));
create table if not exists analyses (
    id integer primary key autoincrement, experiment text not null, version integer, ts real not null, kind text not null,
    data_sha256 text, code text, result text not null);
create table if not exists contexts (
    sha256 text primary key, ts real not null, data text not null);
create table if not exists claim_snapshots (
    lab text not null, sha text not null, ts real not null, seq integer, claims text not null, publications text,
    inbox_open integer, primary key (lab, sha));
create table if not exists baselines (name text primary key, ts real not null, context text not null, note text);
create table if not exists heldout (kind text not null, item text not null, ts real not null, reason text, primary key (kind, item));
create table if not exists claim_evidence (
    lab text not null, sha text not null, ts real not null, seq integer, changed text not null, primary key (lab, sha));
"""
STEP_FIELDS = ["id", "lab", "question", "kind", "mode", "load", "by_", "provider", "model", "arms", "added", "started", "closed",
               "wait_s", "run_s", "attempts", "reopens", "interruptions", "result", "first_pass", "tokens_in", "tokens_out",
               "usd", "sessions", "verdict", "updated", "provenance", "data"]
RESEARCH_TABLES = ("assignments", "protocols", "analyses", "contexts", "claim_snapshots", "claim_evidence", "baselines", "heldout")

SESSION_FIELDS = ["id", "provider", "model", "project", "title", "status", "ref", "cwd", "repo", "branch", "mode",
                  "created", "updated", "parent", "relation", "verdict", "target", "archived", "usage", "last", "watch",
                  "wake", "bg", "check_kind"]
JSON_FIELDS = ("usage", "watch", "wake", "bg")
# Columns added after the first release, created on older databases at startup.
ADDED = {"watch": "text", "wake": "text", "bg": "text", "check_kind": "text"}  # check_kind: a check session's kind (2026-11-29)


class DB:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("pragma journal_mode=wal")
        self.conn.executescript(SCHEMA)
        have = {r["name"] for r in self.conn.execute("pragma table_info(sessions)")}
        for col, typ in ADDED.items():
            if col not in have:
                self.conn.execute(f"alter table sessions add column {col} {typ}")
        # Phase 1 kept its step records in mc.db; they're rebuilt in research.db from the queue's history (they hold
        # nothing the queue doesn't), so the copy the agents could read goes.
        self.conn.execute("drop table if exists steps")
        self.lock = threading.Lock()
        rdir = Path(path).parent / "private"  # denied to Codex's sandboxed commands (improve.ensure_private)
        rdir.mkdir(parents=True, exist_ok=True)
        old, target = Path(path).with_name("research.db"), rdir / "research.db"
        if old.exists() and not target.exists():  # its first home, beside mc.db: moved with its WAL files
            try:
                for suffix in ("", "-wal", "-shm"):
                    if Path(f"{old}{suffix}").exists():
                        Path(f"{old}{suffix}").replace(rdir / f"research.db{suffix}")
            except OSError:  # held open elsewhere (Windows won't move it): use it where it is, and move it next start
                target = old if old.exists() else target
        self.rconn = sqlite3.connect(target, check_same_thread=False, isolation_level=None)
        self.rconn.row_factory = sqlite3.Row
        self.rconn.execute("pragma journal_mode=wal")
        self.rconn.executescript(RESEARCH_SCHEMA)
        self.rlock = threading.Lock()
        if not self.q("select 1 from ledger limit 1"):  # a new ledger starts from each session's use so far
            for s in self.sessions(include_archived=True):
                u = s.get("usage") or {}
                if u.get("input_tokens") or u.get("output_tokens") or u.get("turns"):
                    self.add_ledger({"ts": s.get("updated") or s.get("created") or time.time(), "session": s["id"],
                                     "project": s.get("project"), "provider": s.get("provider"), "model": s.get("model"),
                                     "relation": s.get("relation") or "research", "target": s.get("target"), "kind": "backfill",
                                     "input": int(u.get("input_tokens") or 0), "output": int(u.get("output_tokens") or 0),
                                     "turns": int(u.get("turns") or 0), "usd": float(u.get("estimate_usd") or 0)})
        self._repair_claude_usd()

    def _repair_claude_usd(self):
        """Once: until 2026-11-28 each Claude turn's estimate was the CLI's running total for its process (see
        providers.claude.turn_cost), so the ledger added that total up turn after turn. Each such row holds the total
        at that turn, which gives back the turn's own figure; a backfill line no turns could reach counts nothing."""
        if self.get_state("ledger_usd_repaired"):
            return
        from .providers.claude import cost_cap, turn_cost
        for s in self.sessions(include_archived=True):
            if s["provider"] != "claude":
                continue
            rows = self.q("select id, kind, input, output, turns, usd from ledger where session = ? order by id", (s["id"],))
            last, spent = None, 0.0
            for r in rows:
                raw, tin, tout = float(r["usd"] or 0), int(r["input"] or 0), int(r["output"] or 0)
                if r["kind"] == "backfill":
                    usd = raw if raw <= cost_cap(tin, tout, int(r["turns"] or 1)) else 0.0
                else:  # a rise no turn could cost is a new process that picked up a larger total from before
                    jump = last is not None and raw - last > cost_cap(tin, tout)
                    usd = turn_cost(raw, None if jump else last, None, tin, tout)
                    last = raw
                spent += usd
                if round(usd, 4) != round(raw, 4):
                    self.x("update ledger set usd = ? where id = ?", (round(usd, 4), r["id"]))
            if rows and s.get("usage"):
                self.update_session(s["id"], usage={**s["usage"], "estimate_usd": round(spent, 4),
                                                    **({"cost_seen": last} if last is not None else {})}, updated=s["updated"])
        self.set_state("ledger_usd_repaired", time.time())

    def q(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def x(self, sql: str, args=()) -> int:
        with self.lock:
            return self.conn.execute(sql, args).lastrowid

    # the research layer (research.db; mc/improve.py)
    def rq(self, sql: str, args=()) -> list[dict]:
        with self.rlock:
            return [dict(r) for r in self.rconn.execute(sql, args).fetchall()]

    def upsert_step(self, rec: dict):
        """A step record (one row per closed lab step; rewritten as the step's facts change, e.g. a later check)."""
        vals = [json.dumps(rec.get(k)) if k in ("arms", "sessions", "data") else rec.get(k) for k in STEP_FIELDS]
        with self.rlock:
            self.rconn.execute(f"insert or replace into steps ({', '.join(STEP_FIELDS)}) values ({', '.join('?' * len(STEP_FIELDS))})", vals)

    def steps(self) -> list[dict]:
        out = []
        for r in self.rq("select * from steps order by closed"):
            r["arms"], r["sessions"] = json.loads(r["arms"] or "{}"), json.loads(r["sessions"] or "[]")
            r["data"] = json.loads(r["data"]) if r.get("data") else {}
            out.append(r)
        return out

    def append(self, table: str, row: dict) -> bool:
        """Insert into one of the append-only research tables; a row already there (same key) is left as it was.
        True when it was new."""
        if table not in RESEARCH_TABLES:
            raise ValueError(f"{table} isn't an append-only research table")
        cols = list(row)
        vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in row.values()]
        with self.rlock:
            cur = self.rconn.execute(f"insert or ignore into {table} ({', '.join(cols)}) values ({', '.join('?' * len(cols))})", vals)
            return cur.rowcount > 0

    def rows(self, table: str, where: str = "", args=(), order: str = "") -> list[dict]:
        if table not in RESEARCH_TABLES:
            raise ValueError(f"{table} isn't a research table")
        return self.rq(f"select * from {table}" + (f" where {where}" if where else "") + (f" order by {order}" if order else ""), args)

    def rstate(self, key: str, default=None):
        """The research layer's own state (experiments, capture start), kept in research.db."""
        r = self.rq("select value from state where key = ?", (key,))
        return json.loads(r[0]["value"]) if r else default

    def set_rstate(self, key: str, value):
        with self.rlock:
            self.rconn.execute("insert into state (key, value) values (?, ?) on conflict(key) do update set value = excluded.value",
                               (key, json.dumps(value)))

    # sessions
    def session(self, sid: str) -> dict | None:
        r = self.q("select * from sessions where id = ?", (sid,))
        return _session(r[0]) if r else None

    def sessions(self, include_archived=False) -> list[dict]:
        sql = "select * from sessions" + ("" if include_archived else " where archived = 0") + " order by updated desc"
        return [_session(r) for r in self.q(sql)]

    def add_session(self, s: dict):
        cols = [k for k in SESSION_FIELDS if k in s]
        vals = [json.dumps(s[k]) if k in JSON_FIELDS and s[k] is not None else s[k] for k in cols]
        self.x(f"insert into sessions ({', '.join(cols)}) values ({', '.join('?' * len(cols))})", vals)

    def update_session(self, sid: str, **fields):
        if not fields:
            return
        fields.setdefault("updated", time.time())
        cols = [k for k in fields if k in SESSION_FIELDS]
        vals = [json.dumps(fields[k]) if k in JSON_FIELDS and fields[k] is not None else fields[k] for k in cols]
        self.x(f"update sessions set {', '.join(f'{k} = ?' for k in cols)} where id = ?", [*vals, sid])

    # events
    def add_event(self, sid: str, kind: str, data: dict, ts: float | None = None) -> dict:
        ts = ts or time.time()
        eid = self.x("insert into events (session, ts, kind, data) values (?, ?, ?, ?)",
                     (sid, ts, kind, json.dumps(data, ensure_ascii=False, default=str)))
        return {"id": eid, "session": sid, "ts": ts, "kind": kind, "data": data}

    def events(self, sid: str, after: int = 0, limit: int = 2000) -> list[dict]:
        rows = self.q("select * from events where session = ? and id > ? order by id limit ?", (sid, after, limit))
        return [_event(r) for r in rows]

    def recent_events(self, sid: str, after: int = 0, limit: int = 400, kinds: tuple = ()) -> list[dict]:
        """The latest `limit` events after `after`, oldest first (a long session's tail, not its head)."""
        k = f" and kind in ({', '.join('?' * len(kinds))})" if kinds else ""
        rows = self.q(f"select * from events where session = ? and id > ?{k} order by id desc limit ?",
                      (sid, after, *kinds, limit))
        return [_event(r) for r in reversed(rows)]

    def last_id(self, sid: str) -> int:
        return self.q("select max(id) m from events where session = ?", (sid,))[0]["m"] or 0

    def events_since(self, after: int, limit: int = 500) -> list[dict]:
        return [_event(r) for r in self.q("select * from events where id > ? order by id limit ?", (after, limit))]

    def events_between(self, t0: float, t1: float, kinds: tuple) -> list[dict]:
        rows = self.q(f"select * from events where ts >= ? and ts < ? and kind in ({', '.join('?' * len(kinds))}) order by id",
                      (t0, t1, *kinds))
        return [_event(r) for r in rows]

    def first_ts(self) -> float | None:
        return self.q("select min(ts) t from events")[0]["t"]

    def feed(self, kinds: list[str], limit: int = 300, before: float | None = None) -> list[dict]:
        sql = (f"select e.*, s.title, s.project, s.provider, s.model from events e join sessions s on s.id = e.session "
               f"where e.kind in ({', '.join('?' * len(kinds))}) and e.data not like '%\"imported\": true%'"
               + (" and e.ts < ?" if before else "") +
               " order by e.ts desc limit ?")
        args = [*kinds, *([before] if before else []), limit]
        out = []
        for r in self.q(sql, args):
            e = _event(r)
            e.update(title=r["title"], project=r["project"], provider=r["provider"], model=r["model"])
            out.append(e)
        return out

    # approvals
    def add_approval(self, a: dict):
        self.x("insert into approvals (id, session, ts, kind, title, detail, status) values (?, ?, ?, ?, ?, ?, 'pending')",
               (a["id"], a["session"], a["ts"], a["kind"], a["title"], json.dumps(a["detail"], default=str)))

    def decide_approval(self, aid: str, status: str, decision: str):
        self.x("update approvals set status = ?, decided = ?, decision = ? where id = ?",
               (status, time.time(), decision, aid))

    def approvals(self, status: str | None = "pending") -> list[dict]:
        rows = self.q("select * from approvals" + (" where status = ?" if status else "") + " order by ts",
                      (status,) if status else ())
        for r in rows:
            r["detail"] = json.loads(r["detail"] or "{}")
        return rows

    # usage
    def set_usage(self, provider: str, data: dict):
        now = time.time()
        self.x("insert or replace into usage values (?, ?, ?)", (provider, now, json.dumps(data, default=str)))
        if provider in ("claude", "codex"):  # the plans' own percentages over time, every 15 minutes at most
            last = self.q("select max(ts) as t from plan_history where provider = ?", (provider,))[0]["t"] or 0
            if now - last >= 900:
                self.x("insert into plan_history values (?, ?, ?)", (now, provider, json.dumps(data, default=str)))

    # Small durable settings (the director's away mode, its nudge bookkeeping).
    def get_state(self, key: str, default=None):
        r = self.q("select value from state where key = ?", (key,))
        return json.loads(r[0]["value"]) if r else default

    def set_state(self, key: str, value):
        self.x("insert or replace into state values (?, ?)", (key, json.dumps(value, default=str)))

    # The token ledger: every increment of a session's token use, kept for good, so the effort behind each
    # direction, question and role can be measured later.
    def add_ledger(self, row: dict):
        self.x("insert into ledger (ts, session, project, provider, model, relation, target, kind, input, output, turns, usd) "
               "values (:ts, :session, :project, :provider, :model, :relation, :target, :kind, :input, :output, :turns, :usd)", row)

    def ledger(self, since: float = 0) -> list[dict]:
        return self.q("select * from ledger where ts >= ? order by id", (since,))

    def tokens_by_session(self) -> dict:
        return {r["session"]: r["t"] or 0 for r in self.q("select session, sum(input) + sum(output) t from ledger group by session")}

    def plan_history(self, since: float = 0) -> list[dict]:
        return [{"ts": r["ts"], "provider": r["provider"], **json.loads(r["data"])}
                for r in self.q("select * from plan_history where ts >= ? order by ts", (since,))]

    def usage(self) -> dict:
        return {r["provider"]: {"ts": r["ts"], **json.loads(r["data"])} for r in self.q("select * from usage")}


def _session(r: dict) -> dict:
    r = dict(r)
    for k in JSON_FIELDS:
        r[k] = json.loads(r[k]) if r.get(k) else None
    return r


def _event(r: dict) -> dict:
    return {"id": r["id"], "session": r["session"], "ts": r["ts"], "kind": r["kind"], "data": json.loads(r["data"])}
