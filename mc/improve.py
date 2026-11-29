"""Spider Lab as an experiment in improving AI research: the labs' work is recorded as research-trajectory data, and a
change to how Spider Lab runs the labs is tried as a pre-registered, randomized experiment before anything is adopted.
Everything here is deterministic bookkeeping over what Spider Lab already sees: no model call, no extra research task.
docs/EXPERIMENTS.md is the protocol standard and the dataset's schema.

Records (`steps`). One row per queued step once it closes: what it was (objective, why, acceptance, dependencies, the
director's decision it waited on), the plan and model it was meant for and the ones that ran it (every attempt, with its
session and provider transcript reference), the experiment arms, tokens and Claude's API-equivalent estimate, queue and
run time, how it ended (done on the first pass, after rework, failed, blocked or withdrawn, with the reason), the
director's interventions, tool calls, pushed artifacts and kernel checks, errors, and the checks that verified it.
Steps that closed before a field was captured keep it as missing (`data.missing`), never as zero or as a guess;
`provenance` says whether a record was captured live or rebuilt from the queue's history.

Append-only tables. `assignments` (every randomization, written once at queueing, whatever later happens to the step),
`protocols` (every version of every experiment's spec, with its SHA-256 and the reason for an amendment), `analyses`
(final readings with the hash of their data and the code version), `contexts` (snapshots of everything that shapes a
step apart from the model's weights: Spider Lab's code, config and prompt templates, the CLI and SDK versions, the
models on offer), `claim_snapshots` (each lab registry commit's claim standings, rebuilt from git: when claims
advanced, were refuted or superseded), `baselines` (frozen policy contexts) and `heldout` (items kept out of future
tuning). Nothing in them is updated or deleted.

Experiments. A spec frozen with a SHA-256 when it starts; a change is a new, recorded version (`amend`), never an edit.
Eligible steps split between arms by a hash of the experiment and step ids. The analysis population is fixed in advance:
the first `min_per_arm` steps assigned to each arm. Before the planned analysis only operational counts show (assigned,
closed, withdrawn by arm); outcomes stay hidden so repeated looks can't steer the result, and a Haybittle-Peto harm
monitor (99.9% interval) runs on them. The final analysis (once every step in the population has closed, or at
`max_days`) is computed once and stored: intention-to-treat (every assigned step; a withdrawn, failed, blocked or still
open step counts as not done on the first pass) and completion-based (steps that ran to an outcome), each with a
step-level Newcombe interval and a cluster bootstrap over research questions, stratified by lab; the reported interval
is the wider envelope of the two. Non-inferiority needs both analyses' lower bounds above the margin; inferiority is
an upper bound below it; anything else is inconclusive. Nothing is adopted automatically.

Privacy. All of this lives in the private database under <home>, which Spider Lab keeps out of every git repository;
exports go to <home>/exports by default and never into a tracked folder. The agents are never shown it, and Claude
sessions are refused file access to it (providers/claude.py). docs/EXPERIMENTS.md lists what that does and doesn't stop.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import random
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

CAPTURE_VERSION = 4  # 1: phase 1; 2: attempts, context, interventions, verification links, withdrawals;
#                     3: prospective difficulty, the director's optional reasons, each attempt's brief hash;
#                     4 (2026-11-29 telemetry audit): records refresh when their sessions change after the step
#                        closed (tokens after close kept apart); kernel checks keep the commit they checked; every
#                        pushed commit, not only the last; each attempt's start commit, Codex reasoning effort and the
#                        machine at its start; why a step waited (the scheduler's reasons as they changed); claim
#                        evidence per registry commit (claim_evidence); the export adds every session, the token ledger
#                        and plan history (orchestration overhead).
SID_RE = re.compile(r"\b(\d{4}-[0-9a-f]{6})\b")
PUSHED_RE = re.compile(r"pushed this session's work to GitHub: (\S+) at ([0-9a-f]{7,40})")
CLAIM_RE = re.compile(r"\b(Q-\d+)\s*[:·]?\s*(C\d+)\b")
TERMINAL = ("done", "failed", "blocked", "cancelled")
SPEC_KEYS = ("title", "hypothesis", "stage", "lever", "unit", "eligible", "arms", "assignment", "primary", "secondary",
             "guards", "min_per_arm", "max_days", "stopping", "analysis", "power", "adoption")
SUBSTANTIVE = ("lever", "eligible", "arms", "primary", "min_per_arm")  # changing these after data exists is flagged
# A step written as a task can still be a check in substance (a non-author reproduction, an audit): its plan is chosen
# for independence, so no experiment reroutes it, pinned or not.
INDEPENDENCE_RE = re.compile(r"non-author|independent(ly)?\b|cross-family|verif|reproduc|audit", re.I)
HARM_Z = 3.2905  # 99.9% two-sided: the Haybittle-Peto harm boundary, which leaves the final test's alpha intact
ROOT = Path(__file__).resolve().parent.parent


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


# ---- context: everything that shapes a step apart from the model's weights ------------------------------
_CACHE: dict = {}


def code_version() -> str | None:
    if "code" not in _CACHE:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ROOT), capture_output=True, text=True)
        _CACHE["code"] = r.stdout.strip() if r.returncode == 0 else None
    return _CACHE["code"]


def prompt_versions() -> dict:
    """A hash of each prompt template in the code (the module-level texts the agents are briefed with). The exact text
    each session received is in its own transcript; this tells which template version produced it."""
    from . import core, labs
    out = {}
    for mod in (core, labs):
        for k, v in vars(mod).items():
            if isinstance(v, str) and len(v) > 200 and k.isupper():
                out[f"{mod.__name__.split('.')[-1]}.{k}"] = hashlib.sha256(v.encode()).hexdigest()[:16]
    return dict(sorted(out.items()))


def _cli_version(key: str, cmd: list[str] | None, bundled: Path | None = None) -> str | None:
    if key not in _CACHE:
        v = None
        if bundled and bundled.exists():
            v = bundled.read_text(encoding="utf-8").strip()
        elif cmd:
            try:
                r = subprocess.run(cmd + ["--version"], capture_output=True, text=True, timeout=15)
                v = (r.stdout or r.stderr).strip().splitlines()[0] if r.returncode == 0 else None
            except (OSError, subprocess.TimeoutExpired, IndexError):
                v = None
        _CACHE[key] = v
    return _CACHE[key]


def context(manager) -> dict:
    cfg = manager.cfg
    conf = copy.deepcopy(cfg.data)
    for section in conf.values() if isinstance(conf, dict) else []:
        if isinstance(section, dict):
            for k in [k for k in section if k.lower() in ("token", "password", "secret")]:
                section[k] = "(withheld)"
    claude_bin = (cfg.provider("claude") or {}).get("cli_path")
    try:
        import claude_agent_sdk
        sdk, bundled = claude_agent_sdk.__version__, Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude.version"
    except ImportError:
        sdk, bundled = None, None
    codex_bin = (cfg.provider("codex") or {}).get("cli_path")
    return {"code": code_version(), "capture": CAPTURE_VERSION, "config_sha256": _sha(conf), "config": conf, "prompts": prompt_versions(),
            "claude_sdk": sdk, "claude_cli": _cli_version("claude_cli", [claude_bin] if claude_bin else None, None if claude_bin else bundled),
            "codex_cli": _cli_version("codex_cli", [codex_bin] if codex_bin else None),
            "models": {p: manager.models(p) for p in ("claude", "codex")} if hasattr(manager, "models") else {},
            "python": sys.version.split()[0]}


def capture_context(manager) -> str:
    """Snapshot the context; a new row only when something in it changed. Returns its SHA-256."""
    data = context(manager)
    sha = _sha(data)
    if manager.db.append("contexts", {"sha256": sha, "ts": time.time(), "data": data}) and not manager.db.rstate("capture_started"):
        manager.db.set_rstate("capture_started", time.time())
    return sha


def context_at(db, ts: float | None, _rows=None) -> str | None:
    """The context in force at a time, or None if nothing was captured yet then (not a guess)."""
    if not ts:
        return None
    rows = _rows if _rows is not None else db.rows("contexts", order="ts")
    best = None
    for r in rows:
        if r["ts"] <= ts:
            best = r["sha256"]
    return best


# ---- records --------------------------------------------------------------------------------------
def _events(db, sid: str) -> list[dict]:
    return db.events(sid, 0, 100000)


def _session_facts(db, sid: str) -> dict:
    """What one attempt's session shows: the director's messages (not the opening brief), approvals, tool calls,
    pushed artifacts, kernel checks and errors."""
    ev = _events(db, sid)
    users = [e for e in ev if e["kind"] == "user"]
    director = [e for e in users[1:] if not (e["data"].get("via") or {}) and not e["data"].get("imported")]
    brief = users[0] if users else None  # the exact text the session was started with
    tools: dict = {}
    failed_tools = 0
    pushed, formal, errors = [], [], []
    start_commit = effort = None
    for e in ev:
        d = e["data"]
        if e["kind"] == "tool" and d.get("status") in ("completed", "failed"):
            tools[d.get("name") or "tool"] = tools.get(d.get("name") or "tool", 0) + 1
            failed_tools += d.get("status") == "failed"
        elif e["kind"] == "system":
            m = PUSHED_RE.search(d.get("text") or "")
            if m:
                pushed.append({"branch": m.group(1), "sha": m.group(2), "ts": e["ts"]})
            if d.get("formal"):
                f = d["formal"]  # the commit it checked binds the verdict to an exact proof revision (since 2026-11-28)
                formal.append({"ok": f.get("ok"), "entries": len(f.get("entries") or []), "problems": len(f.get("problems") or []),
                               "commit": f.get("commit"), "dirty": f.get("dirty"), "resource": f.get("resource"), "ts": e["ts"]})
            start_commit = start_commit or d.get("start_commit")
            effort = effort or d.get("reasoning_effort")
        elif e["kind"] == "error":
            errors.append(str(d.get("text") or "")[:200])
    approvals = db.q("select status, decision from approvals where session = ?", (sid,))
    return {"brief_sha256": hashlib.sha256(str(brief["data"].get("text") or "").encode("utf-8")).hexdigest() if brief else None,
            "brief_event": brief["id"] if brief else None,
            "director_reasons": [e["data"]["reason"] for e in director if e["data"].get("reason")],
            "director_messages": len(director), "operator_messages": sum(1 for e in users[1:] if (e["data"].get("via") or {}).get("operator")),
            "approvals": len(approvals), "approvals_declined": sum(1 for a in approvals if str(a.get("decision") or "").startswith(("decline", "deny", "reject"))),
            "tools": tools, "failed_tools": failed_tools, "artifacts": pushed[-20:], "kernel_checks": formal, "errors": errors,
            "start_commit": start_commit, "reasoning_effort": effort}


def record(it: dict, db, by_after: dict | None = None, items: dict | None = None, ctx_rows=None, started_capture: float | None = None) -> dict | None:
    """A closed step as one row, from its history, its sessions and the steps linked to it. None while it is open."""
    if it.get("status") not in TERMINAL:
        return None
    h = it.get("history") or []
    sessions: list[str] = []
    for x in h:
        if x.get("status") == "started":
            m = SID_RE.search(str(x.get("note") or ""))
            if m and m.group(1) not in sessions:
                sessions.append(m.group(1))
    if it.get("session") and it["session"] not in sessions:
        sessions.append(it["session"])
    starts = [i for i, x in enumerate(h) if x.get("status") == "started"]
    ends = []
    run = 0.0
    for i in starts:  # each attempt runs until it hands back, is interrupted or closes
        end = next((x["ts"] for x in h[i + 1:] if x.get("status") in ("review", "interrupted") + TERMINAL), None)
        ends.append(end)
        if end:
            run += max(0.0, end - h[i]["ts"])
    first = starts[0] if starts else None
    reopens = sum(1 for x in h[first + 1:] if x.get("status") == "queued") if first is not None else 0
    done_then_reopened = any(h[j].get("status") == "done" and any(y.get("status") == "queued" for y in h[j + 1:]) for j in range(len(h)))
    ss = {x: db.session(x) for x in sessions}
    have = [s for s in ss.values() if s and s.get("usage")]
    tin = sum(int((s.get("usage") or {}).get("input_tokens") or 0) for s in have) if have else None
    tout = sum(int((s.get("usage") or {}).get("output_tokens") or 0) for s in have) if have else None
    claude = [s for s in have if s.get("provider") == "claude"]
    usd = round(sum(float((s.get("usage") or {}).get("estimate_usd") or 0) for s in claude), 4) if claude else None
    closed_at = it.get("closed") or (h[-1]["ts"] if h else None)
    after = db.q(f"select coalesce(sum(input), 0) i, coalesce(sum(output), 0) o from ledger where ts > ? and session in "
                 f"({', '.join('?' * len(sessions))})", (closed_at, *sessions))[0] if (sessions and closed_at) else None
    last = next((s for s in reversed(list(ss.values())) if s), {}) or {}
    facts = {x: _session_facts(db, x) for x, s in ss.items() if s}
    attempts = []
    for n, i in enumerate(starts):
        m = SID_RE.search(str(h[i].get("note") or ""))
        sid = m.group(1) if m else (it.get("session") if n == len(starts) - 1 else None)
        s = ss.get(sid) or {}
        f = facts.get(sid) or {}
        attempts.append({"session": sid, "provider": s.get("provider"), "model": s.get("model"), "ref": s.get("ref"),
                         "started": h[i]["ts"], "ended": ends[n], "verdict": s.get("verdict"),
                         "brief_sha256": f.get("brief_sha256"), "brief_event": f.get("brief_event"),
                         "start_commit": f.get("start_commit"), "reasoning_effort": f.get("reasoning_effort"),
                         "env": h[i].get("env")})
    outcome = it.get("outcome") or {}
    withdrawal = None
    if it["status"] == "cancelled":
        withdrawal = {"by": outcome.get("by") or next((x.get("by") for x in reversed(h) if x.get("status") == "cancelled"), None),
                      "reason": outcome.get("note") or next((x.get("note") for x in reversed(h) if x.get("status") == "cancelled"), None),
                      "after_start": first is not None}
    verifiers = []
    for c in (by_after or {}).get(it["id"], []):
        cs = db.session(c.get("session")) if c.get("session") else None
        verifiers.append({"step": c["id"], "mode": c.get("mode"), "status": c.get("status"),
                          "provider": (cs or {}).get("provider") or c.get("provider"), "model": (cs or {}).get("model"),
                          "verdict": (cs or {}).get("verdict")})
    added = it.get("added")
    live = bool(started_capture and added and added >= started_capture)
    missing = []
    if not live:
        missing += ["context", "assignment_snapshot"]
    if tin is None:
        missing.append("tokens")
    if it.get("kind") == "check" and not last.get("verdict"):
        missing.append("verdict")
    if not it.get("difficulty"):
        missing.append("difficulty")  # only steps queued with an estimate have one
    human = {"director_messages": sum(f["director_messages"] for f in facts.values()),
             "operator_messages": sum(f["operator_messages"] for f in facts.values()),
             "approvals": sum(f["approvals"] for f in facts.values()),
             "approvals_declined": sum(f["approvals_declined"] for f in facts.values()),
             "director_queue_actions": sum(1 for x in h[1:] if x.get("by") == "director"),  # holds, resumes, cancels, moves
             "reasons": [r for f in facts.values() for r in f["director_reasons"]] + [x["reason"] for x in h if x.get("by") == "director" and x.get("reason")],
             "waited_on_decision": it.get("decision") or None}
    tools: dict = {}
    for f in facts.values():
        for k, v in f["tools"].items():
            tools[k] = tools.get(k, 0) + v
    text = str(it.get("text") or "")
    data = {"capture": CAPTURE_VERSION, "objective": text, "why": it.get("why"), "done_when": it.get("done_when"),
            "after": it.get("after") or [], "decision": it.get("decision") or None, "resumes": it.get("resumes"),
            "pin": bool(it.get("pin")), "difficulty": it.get("difficulty"),
            "rejected_alternatives": it.get("rejected") or None,  # kept when a step carries them; never asked for
            "intended": {"provider": next((a.get("from") for a in (it.get("arms") or {}).values()), it.get("provider")),
                                                     "model": it.get("model")},
            "attempts": attempts, "history": h, "outcome": outcome or None, "withdrawal": withdrawal,
            "failure_reason": outcome.get("note") if it["status"] in ("failed", "blocked") else None,
            "reopened_after_done": bool(done_then_reopened), "human": human, "tools": tools,
            "failed_tools": sum(f["failed_tools"] for f in facts.values()),
            "artifacts": [a for f in facts.values() for a in f["artifacts"]], "kernel_checks": [k for f in facts.values() for k in f["kernel_checks"]],
            "errors": [e for f in facts.values() for e in f["errors"]][:10], "verifiers": verifiers,
            "claims_ref": sorted({f"{a}:{b}" for a, b in CLAIM_RE.findall(text)} | ({f"{it.get('question')}:{c}" for c in re.findall(r"\bC\d+\b", text)} if it.get("question") else set())),
            "deviations": it.get("deviations") or [],
            "waits": it.get("waits") or [],  # why it waited: the scheduler's reasons as they changed (since capture 4)
            "tokens_after_close": {"in": after["i"], "out": after["o"]} if after else None,
            "context": {"at_queue": context_at(db, added, ctx_rows) if live else None,
                        "at_start": context_at(db, h[first]["ts"], ctx_rows) if (live and first is not None) else None},
            "missing": missing}
    return {"id": it["id"], "lab": it.get("lab"), "question": it.get("question"), "kind": it.get("kind"), "mode": it.get("mode"),
            "load": it.get("load") or "tokens", "by_": "director" if it.get("by") == "director" else "steward",
            "provider": last.get("provider") or it.get("provider"), "model": last.get("model") or it.get("model"),
            "arms": it.get("arms") or {}, "added": added, "started": h[first]["ts"] if first is not None else None,
            "closed": it.get("closed") or (h[-1]["ts"] if h else None),
            "wait_s": (h[first]["ts"] - added) if first is not None and added else None,
            "run_s": run if starts else None, "attempts": len(starts), "reopens": reopens,
            "interruptions": sum(1 for x in h if x.get("status") == "interrupted"), "result": it["status"],
            "first_pass": int(it["status"] == "done" and reopens == 0), "tokens_in": tin, "tokens_out": tout,
            "usd": usd, "sessions": sessions, "verdict": last.get("verdict") if it.get("kind") == "check" else None,
            "provenance": "live" if live else "backfill", "data": data}


def _all_items(db) -> list[dict]:
    seen, out = set(), []
    for it in db.get_state("work_queue", []) + db.get_state("work_archive", []):
        if it["id"] not in seen:
            seen.add(it["id"])
            out.append(it)
    return out


def sync(manager) -> int:
    """Bring the `steps` table up to date with the work queue (and its archive). Returns rows written. A record keeps
    its first provenance: a step captured live stays live even after the queue archives it."""
    db, n = manager.db, 0
    items = _all_items(db)
    by_after: dict = {}
    for c in items:
        for a in c.get("after") or []:
            by_after.setdefault(a, []).append(c)
    have = {r["id"]: r for r in db.steps()}
    ctx_rows = db.rows("contexts", order="ts")
    started = db.rstate("capture_started")
    for it in items:
        if it.get("status") not in TERMINAL:
            continue
        # a cheap fingerprint of what a record is built from (the step's history and the steps that name it in
        # `after`): unchanged means the record is current, so its transcripts aren't read again
        sids = list(dict.fromkeys([m.group(1) for x in it.get("history") or [] if x.get("status") == "started"
                                   for m in [SID_RE.search(str(x.get("note") or ""))] if m]
                                  + [*(it.get("sessions") or []), *([it["session"]] if it.get("session") else [])]))  # as record() finds them
        # (pushes and kernel checks can land after the step closed: each session's latest event counts too)
        sess = [(x, ((s := db.session(x) or {}).get("usage") or {}).get("input_tokens"), (s.get("usage") or {}).get("output_tokens"),
                 s.get("verdict"), (db.q("select max(id) m from events where session = ?", (x,)) or [{}])[0].get("m")) for x in sids]
        fp = _sha([it.get("status"), len(it.get("history") or []), (it.get("history") or [{}])[-1].get("ts"), it.get("session"),
                   sorted((c["id"], c.get("status"), c.get("session")) for c in by_after.get(it["id"], [])), CAPTURE_VERSION,
                   sess, len(it.get("waits") or [])])
        old = have.get(it["id"])
        if old and (old.get("data") or {}).get("fp") == fp:
            continue
        rec = record(it, db, by_after, None, ctx_rows, started)
        rec["data"]["fp"] = fp
        if old:
            rec["provenance"] = old.get("provenance") or rec["provenance"]
        db.upsert_step({**rec, "updated": time.time()})
        n += 1
    return n


# ---- claim history, from the registries' git history -----------------------------------------------
def claims_sync(manager) -> int:
    """Snapshot every registry commit not seen yet (claim standings, publication status, open inbox items), from git.
    The first run recovers the whole history; later runs add only new commits. Returns snapshots written."""
    from .labs import _cat, _parse, claim_standing, inbox, sections
    from .config import git
    db, labs, n = manager.db, getattr(manager, "labs", None), 0
    if not labs:
        return 0
    for pid in list(manager.cfg.projects or {}):
        s = labs.spec(pid)
        clone = manager.cfg.dir / "repos" / s["repo"] if s else None
        if not s or not (clone / ".git").exists():
            continue
        where = s["path"] + "/"
        r = git(clone, "rev-list", "--reverse", "--format=%H %ct", f"origin/{s['branch']}", "--", where, check=False)
        have = {x["sha"] for x in db.rows("claim_snapshots", "lab = ?", (pid,))}
        # claim evidence (since capture 4): each claim's "verified_by | evidence" text, the registry's own attribution of who
        # established what, stored per commit as the claims whose text changed (replay in order for the full state)
        ev_rows = {x["sha"]: json.loads(x["changed"]) for x in db.rows("claim_evidence", "lab = ?", (pid,))}
        evidence: dict = {}
        commits = [ln.split() for ln in r.stdout.splitlines() if len(ln.split()) == 2 and ln.split()[0] != "commit"]
        for seq, (sha, ts) in enumerate(commits):  # git's own order breaks ties between commits in the same second
            if sha in have and sha in ev_rows:
                evidence.update(ev_rows[sha])
                continue
            ts = float(ts)
            names = [x for x in git(clone, "ls-tree", "-r", "--name-only", sha, "--", where).stdout.splitlines() if x.endswith(".md")]
            files = _cat(clone, sha, names)
            claims, pubs, ev = {}, {}, {}
            for name, text in files.items():
                rel = name[len(where):]
                if rel.startswith("questions/"):
                    meta, body = _parse(text)
                    qid = Path(rel).stem
                    table = claim_standing(sections(body).get("Claim standing", ""))
                    claims.update({f"{qid}:{c}": st for c, (st, _) in table.items()})
                    ev.update({f"{qid}:{c}": str(rest or "").strip() for c, (_, rest) in table.items()})
                    if not table and meta.get("standing"):
                        claims[f"{qid}:C1"] = str(meta["standing"]).lower()
                elif rel.startswith("publications/"):
                    pubs[Path(rel).stem] = str(_parse(text)[0].get("status", "draft")).lower()
            if sha not in have:
                box = inbox(_parse(files.get(f"{where}inbox.md", ""))[1])
                if db.append("claim_snapshots", {"lab": pid, "sha": sha, "ts": ts, "seq": seq, "claims": claims, "publications": pubs,
                                                 "inbox_open": sum(1 for i in box if i["status"] == "open")}):
                    n += 1
            if sha not in ev_rows:
                changed = {c: v for c, v in ev.items() if evidence.get(c) != v}
                changed.update({c: None for c in evidence if c not in ev})  # a claim that left the registry
                db.append("claim_evidence", {"lab": pid, "sha": sha, "ts": ts, "seq": seq, "changed": changed})
                evidence.update(changed)
            else:
                evidence.update(ev_rows[sha])
    return n


def claim_history(db, lab: str) -> dict:
    """Each claim's standing changes over time: {claim: [(ts, standing, commit)]}, from the snapshots."""
    out: dict = {}
    for r in db.rows("claim_snapshots", "lab = ?", (lab,), order="ts, seq"):
        for c, st in json.loads(r["claims"]).items():
            seq = out.setdefault(c, [])
            if not seq or seq[-1][1] != st:
                seq.append((r["ts"], st, r["sha"]))
    return out


# ---- experiments -----------------------------------------------------------------------------------
def experiments(db) -> list[dict]:
    return db.rstate("experiments", []) or []


def _spec(exp: dict) -> dict:
    return {k: exp.get(k) for k in SPEC_KEYS}


def power_ni(p: float, margin: float, n: int, alpha: float = 0.025) -> float:
    """Power of a non-inferiority test of two proportions (normal approximation, equal true rates p, one-sided alpha,
    n per arm): the chance the interval's lower bound clears the margin when there is no real difference."""
    from statistics import NormalDist
    nd = NormalDist()
    se = math.sqrt(2 * p * (1 - p) / n)
    return nd.cdf(abs(margin) / se - nd.inv_cdf(1 - alpha)) if se else 1.0


def n_ni(p: float, margin: float, power: float = 0.8, alpha: float = 0.025, deff: float = 1.0) -> int:
    """Steps per arm for a non-inferiority test at that power (normal approximation), times a design effect for
    correlated steps (1 + (m - 1) * ICC for clusters of m steps)."""
    from statistics import NormalDist
    nd = NormalDist()
    return math.ceil((nd.inv_cdf(1 - alpha) + nd.inv_cdf(power)) ** 2 * 2 * p * (1 - p) / margin ** 2 * deff)


def simulate_power(p_c: float, p_t: float, margin: float, n: int, sims: int = 2000, seed: int = 1) -> float:
    """The power of the actual decision rule (Newcombe lower bound above the margin), by simulation with a fixed seed."""
    rng, hits = random.Random(seed), 0
    for _ in range(sims):
        kt = sum(rng.random() < p_t for _ in range(n))
        kc = sum(rng.random() < p_c for _ in range(n))
        hits += newcombe(kt, n, kc, n)[1] > margin
    return hits / sims


def plan_power(spec: dict) -> dict:
    """The power block an experiment carries in its frozen spec, from its assumed first-pass rate and margin."""
    pr = spec.get("primary") or {}
    p, margin, n = float(pr.get("assumed_rate", 0.85)), float(pr.get("margin", -0.10)), int(spec.get("min_per_arm") or 40)
    return {"assumed_rate": p, "margin": margin, "n_per_arm": n, "alpha_one_sided": 0.025,
            "power_analytic": round(power_ni(p, margin, n), 3), "power_simulated": round(simulate_power(p, p, margin, n), 3),
            "n_for_80": n_ni(p, margin, 0.8), "n_for_90": n_ni(p, margin, 0.9),
            "n_for_80_icc05_m10": n_ni(p, margin, 0.8, deff=1 + 9 * 0.05),
            "method": "normal approximation, equal true rates; simulated power uses the Newcombe decision rule (2,000 runs, seed 1)"}


def create(db, spec: dict, by: str = "director") -> dict:
    """Register an experiment and start it: its spec, with its power block, is frozen with a SHA-256 as version 1."""
    missing = [k for k in ("title", "hypothesis", "lever", "eligible", "arms", "primary", "min_per_arm") if not spec.get(k)]
    if missing:
        raise ValueError(f"an experiment needs {', '.join(missing)} before it starts")
    if spec["lever"] not in LEVERS:
        raise ValueError(f"no such lever {spec['lever']}: {', '.join(LEVERS)}")
    if len(spec["arms"]) != 2:
        raise ValueError("an experiment has two arms: control first, then the change")
    frozen = {k: spec.get(k) for k in SPEC_KEYS}
    frozen["stage"] = frozen.get("stage") or "pilot"
    if (frozen.get("primary") or {}).get("kind") == "non-inferiority":
        frozen["power"] = plan_power(frozen)
    exps = experiments(db)
    eid = f"E-{len(exps) + 1:03d}"
    sha, now = _sha(frozen), time.time()
    exp = {"id": eid, **frozen, "version": 1, "sha256": sha, "registered": now, "status": "running", "amendments": []}
    db.append("protocols", {"experiment": eid, "version": 1, "ts": now, "sha256": sha, "spec": frozen, "reason": "registered", "by_": by})
    db.set_rstate("experiments", exps + [exp])
    return exp


def amend(db, eid: str, changes: dict, reason: str, by: str = "director") -> dict:
    """A new, recorded version of an experiment's spec. Changing what is compared or measured after steps have been
    assigned is allowed only with a reason, and is flagged in every reading from then on."""
    if not str(reason or "").strip():
        raise ValueError("an amendment needs its reason")
    exps = experiments(db)
    exp = next((e for e in exps if e["id"] == eid), None)
    if not exp:
        raise ValueError(f"no experiment {eid}")
    bad = [k for k in changes if k not in SPEC_KEYS]
    if bad:
        raise ValueError(f"not part of a spec: {', '.join(bad)}")
    spec = {**_spec(exp), **changes}
    if (spec.get("primary") or {}).get("kind") == "non-inferiority":
        spec["power"] = plan_power(spec)
    assigned = len(db.rows("assignments", "experiment = ?", (eid,)))
    v, sha, now = exp["version"] + 1, _sha(spec), time.time()
    db.append("protocols", {"experiment": eid, "version": v, "ts": now, "sha256": sha, "spec": spec, "reason": reason, "by_": by})
    exp.update(spec)
    exp["amendments"] = exp.get("amendments", []) + [{"version": v, "ts": now, "by": by, "reason": str(reason)[:500],
                                                      "changed": sorted(changes), "previous": exp["sha256"], "assigned_before": assigned,
                                                      "substantive_after_data": bool(assigned and set(changes) & set(SUBSTANTIVE))}]
    exp.update(version=v, sha256=sha)
    db.set_rstate("experiments", exps)
    return exp


def stop(db, eid: str, note: str = "", by: str = "director") -> dict:
    exps = experiments(db)
    exp = next((e for e in exps if e["id"] == eid), None)
    if not exp:
        raise ValueError(f"no experiment {eid}")
    exp.update(status="stopped", stopped=time.time(), note=str(note)[:500])
    db.append("analyses", {"experiment": eid, "version": exp["version"], "ts": time.time(), "kind": "stop", "data_sha256": None,
                           "code": code_version(), "result": {"note": str(note)[:500], "by": by}})
    db.set_rstate("experiments", exps)
    return exp


def intact(exp: dict, db=None) -> bool:
    """The spec still hashes to its registered version, and (given the database) that version is the one on record."""
    if _sha(_spec(exp)) != exp.get("sha256"):
        return False
    if db is not None:
        row = db.rows("protocols", "experiment = ? and version = ?", (exp["id"], exp.get("version", 1)))
        return bool(row) and row[0]["sha256"] == exp["sha256"]
    return True


def arm(exp: dict, step_id: str) -> str:
    h = int(hashlib.sha256(f"{exp['id']}:{step_id}".encode()).hexdigest(), 16)
    return exp["arms"][h % len(exp["arms"])]["name"]


def eligible(exp: dict, it: dict) -> bool:
    e = exp.get("eligible") or {}
    if e.get("kinds") and it.get("kind") not in e["kinds"]:
        return False
    if e.get("loads") and (it.get("load") or "tokens") not in e["loads"]:
        return False
    if e.get("labs") and it.get("lab") not in e["labs"]:
        return False
    if e.get("not_director", True) and it.get("by") == "director":
        return False
    if e.get("not_model", True) and it.get("model"):
        return False
    if e.get("not_pinned", True) and it.get("pin"):
        return False
    if e.get("not_independence", True) and INDEPENDENCE_RE.search(str(it.get("text") or "")):
        return False
    return True


def _under_line(manager) -> str | None:
    """The plan furthest under its even weekly line (most headroom), when both report their weekly use."""
    pace = manager.pace()
    known = {p: v for p, v in pace.items() if v.get("state") != "unknown" and v.get("ahead") is not None}
    if len(known) < 2:
        return None
    return min(known, key=lambda p: known[p]["ahead"])


def _route(manager, exp: dict, it: dict, name: str) -> dict:
    """The routing lever: the treatment arm runs on the plan furthest under its weekly line; control keeps the
    steward's choice."""
    before = it.get("provider") or "codex"
    if name != exp["arms"][1]["name"]:
        return {"arm": name, "from": before, "to": before, "changed": False}
    to = _under_line(manager) or before
    it["provider"] = to
    return {"arm": name, "from": before, "to": to, "changed": to != before}


LEVERS = {"routing": _route}
# Providers a lever needs set up: routing moves steps between the two plans, so with one set up no step is eligible
# (nothing is randomized, nothing is recorded as an assignment). With both, nothing changes.
LEVER_PROVIDERS = {"routing": 2}


def apply(manager, it: dict) -> list[str]:
    """At queueing: put the step in an arm of each running experiment it's eligible for, apply the arm, and write the
    assignment to the append-only table at once (so it survives whatever later happens to the step). Returns one line
    per change, for the steward's confirmation."""
    notes, db = [], manager.db
    on = len(manager.providers_on()) if hasattr(manager, "providers_on") else 2
    for exp in experiments(db):
        if exp.get("status") != "running" or not intact(exp, db) or not eligible(exp, it):
            continue
        if on < LEVER_PROVIDERS.get(exp.get("lever"), 0):
            continue
        counts: dict = {}
        for r in db.rows("assignments", "experiment = ?", (exp["id"],)):
            counts[r["arm"]] = counts.get(r["arm"], 0) + 1
        if all(counts.get(a["name"], 0) >= int(exp["min_per_arm"]) for a in exp["arms"]):
            continue  # recruitment is complete: no step beyond the planned population is randomized
        name = arm(exp, it["id"])
        a = LEVERS[exp["lever"]](manager, exp, it, name)
        a["version"] = exp["version"]
        it.setdefault("arms", {})[exp["id"]] = a
        try:
            pace = {p: {k: v.get(k) for k in ("used", "target", "ahead", "state")} for p, v in manager.pace().items()}
        except Exception:  # noqa: BLE001 - a pace that can't be read is recorded as missing
            pace = None
        db.append("assignments", {"experiment": exp["id"], "version": exp["version"], "step": it["id"], "arm": name, "ts": time.time(),
                                  "lab": it.get("lab"), "question": it.get("question"), "kind": it.get("kind"), "load": it.get("load"),
                                  "intended_provider": a["from"], "assigned_provider": a["to"], "intended_model": it.get("model"),
                                  "changed": int(bool(a.get("changed"))), "context": capture_context(manager), "pace": pace})
        if a.get("changed"):
            notes.append(f"experiment {exp['id']} put it on {a['to']} (the plan with the most weekly headroom)")
    return notes


# ---- analysis --------------------------------------------------------------------------------------
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if not n:
        return (0.0, 1.0)
    p, d = k / n, 1 + z * z / n
    c, w = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - w), min(1.0, c + w))


def newcombe(k1: int, n1: int, k0: int, n0: int, z: float = 1.96) -> tuple[float, float, float]:
    """The difference of two proportions (arm 1 minus arm 0) with its interval (Newcombe's hybrid score, method 10)."""
    p1, p0 = (k1 / n1 if n1 else 0.0), (k0 / n0 if n0 else 0.0)
    l1, u1 = wilson(k1, n1, z)
    l0, u0 = wilson(k0, n0, z)
    d = p1 - p0
    return (d, d - math.sqrt((p1 - l1) ** 2 + (u0 - p0) ** 2), d + math.sqrt((u1 - p1) ** 2 + (p0 - l0) ** 2))


def mh_diff(t: list[dict], c: list[dict], key: str = "lab", y: str = "y") -> float | None:
    """The Mantel-Haenszel risk difference, stratified by `key` (each lab weighs by n_t n_c / (n_t + n_c))."""
    num = den = 0.0
    for s in {r[key] for r in t + c}:
        ts, cs = [r for r in t if r[key] == s and r[y] is not None], [r for r in c if r[key] == s and r[y] is not None]
        if ts and cs:
            w = len(ts) * len(cs) / (len(ts) + len(cs))
            num += w * (sum(r[y] for r in ts) / len(ts) - sum(r[y] for r in cs) / len(cs))
            den += w
    return num / den if den else None


def cluster_boot(t: list[dict], c: list[dict], y: str = "y", b: int = 2000, seed: int = 7) -> tuple | None:
    """A percentile interval for the stratified difference, resampling research questions (clusters) within each lab,
    so steps on the same question aren't treated as independent. None with too few clusters to resample."""
    clusters: dict = {}
    for r in t + c:
        if r[y] is not None:
            clusters.setdefault(r["lab"], {}).setdefault(r["question"], []).append(r)
    if sum(len(v) for v in clusters.values()) < 4:
        return None
    rng, est = random.Random(seed), []
    for _ in range(b):
        tt, cc = [], []
        for lab, qs in clusters.items():
            keys = list(qs)
            for k in (rng.choice(keys) for _ in keys):
                for r in qs[k]:
                    (tt if r["arm"] == "t" else cc).append(r)
        d = mh_diff(tt, cc, y=y)
        if d is not None:
            est.append(d)
    if len(est) < b // 2:
        return None
    est.sort()
    return (est[int(0.025 * len(est))], est[int(0.975 * len(est)) - 1], sum(len(v) for v in clusters.values()))


def classify(lo: float, hi: float, margin: float) -> str:
    return "non-inferior" if lo > margin else "inferior" if hi < margin else "inconclusive"


def _status(rec: dict | None, cutoff: float | None = None) -> str:
    """A step's outcome for the analysis; with a cutoff (a time-limited final analysis), as it stood then."""
    if not rec or rec.get("result") not in TERMINAL or (cutoff and (rec.get("closed") or 0) > cutoff):
        return "open"
    if rec["result"] == "cancelled":
        return "withdrawn"
    if rec["result"] == "done":
        return "success" if rec.get("first_pass") else "rework"
    return rec["result"]


def population(exp: dict, db, cutoff: float | None = None) -> tuple[list[dict], list[dict]]:
    """The planned analysis population (the first `min_per_arm` assignments to each arm, in assignment order) and the
    assignments beyond it, each joined to its step record (as of `cutoff`, when given)."""
    recs = {r["id"]: r for r in db.steps()}
    rows = db.rows("assignments", "experiment = ?", (exp["id"],), order="ts")
    names, n = [a["name"] for a in exp["arms"]], int(exp["min_per_arm"])
    seen, pop, extra = {x: 0 for x in names}, [], []
    for a in rows:
        rec = recs.get(a["step"])
        row = {"step": a["step"], "arm": "t" if a["arm"] == names[1] else "c", "arm_name": a["arm"], "lab": a["lab"],
               "question": a["question"], "version": a["version"], "changed": a["changed"], "status": _status(rec, cutoff),
               "provider": (rec or {}).get("provider"), "withdrawal": ((rec or {}).get("data") or {}).get("withdrawal")}
        (pop if seen.get(a["arm"], n) < n else extra).append(row)
        seen[a["arm"]] = seen.get(a["arm"], 0) + 1
    return pop, extra


def _arm_ops(rows: list[dict], name: str) -> dict:
    rs = [r for r in rows if r["arm_name"] == name]
    w = [r for r in rs if r["status"] == "withdrawn"]
    return {"assigned": len(rs), "closed": sum(1 for r in rs if r["status"] != "open"), "open": sum(1 for r in rs if r["status"] == "open"),
            "withdrawn": len(w), "withdrawal_rate": round(len(w) / len(rs), 3) if rs else None,
            "withdrawal_reasons": [str((r["withdrawal"] or {}).get("reason") or "not recorded")[:160] for r in w],
            "rerouted": sum(1 for r in rs if r["changed"]),
            "ran_on": {p: sum(1 for r in rs if r["provider"] == p) for p in ("claude", "codex")}}


def _estimate(pop: list[dict], y: str, margin: float) -> dict:
    t, c = [r for r in pop if r["arm"] == "t" and r[y] is not None], [r for r in pop if r["arm"] == "c" and r[y] is not None]
    kt, kc = sum(r[y] for r in t), sum(r[y] for r in c)
    d, lo, hi = newcombe(kt, len(t), kc, len(c))
    boot = cluster_boot(t, c, y=y)
    env = (min(lo, boot[0]), max(hi, boot[1])) if boot else (lo, hi)
    return {"n": [len(c), len(t)], "k": [kc, kt], "rates": [round(kc / len(c), 3) if c else None, round(kt / len(t), 3) if t else None],
            "difference": round(d, 3), "newcombe": [round(lo, 3), round(hi, 3)],
            "stratified": None if (m := mh_diff(t, c, y=y)) is None else round(m, 3),
            "cluster_bootstrap": [round(boot[0], 3), round(boot[1], 3)] if boot else None, "clusters": boot[2] if boot else 0,
            "interval": [round(env[0], 3), round(env[1], 3)], "classification": classify(env[0], env[1], margin)}


def analyze(exp: dict, db, now: float | None = None, store: bool = True) -> dict:
    """The experiment's reading. Before the planned analysis: operational counts and the harm monitor only. At it:
    the final analysis, computed once, stored with the hash of its data, and returned as stored from then on."""
    now = now or time.time()
    names, margin = [a["name"] for a in exp["arms"]], float((exp.get("primary") or {}).get("margin", -0.10))
    pop, extra = population(exp, db)
    ops = {name: _arm_ops(pop, name) for name in names}
    out = {"intact": intact(exp, db), "version": exp.get("version", 1), "stage": exp.get("stage", "pilot"), "power": exp.get("power"),
           "population": ops, "extra_assignments": len(extra), "amendments": exp.get("amendments", []),
           "warnings": [f"amended after data: version {a['version']} changed {', '.join(a['changed'])}"
                        for a in exp.get("amendments", []) if a.get("substantive_after_data")]}
    if not out["intact"]:
        out["warnings"].append("the spec no longer matches its registered hash: no reading is valid")
    stored = [r for r in db.rows("analyses", "experiment = ? and kind = 'final'", (exp["id"],), order="ts")]
    if stored:
        final = json.loads(stored[-1]["result"])
        out.update(phase="final", final=final, analyzed=stored[-1]["ts"], reading=final["reading"])
        return out
    n = int(exp["min_per_arm"])
    full = all(ops[x]["assigned"] >= n for x in names)
    deadline = exp["registered"] + float(exp.get("max_days") or 21) * 86400
    late = now > deadline
    if late and not (full and all(ops[x]["open"] == 0 for x in names)):
        pop, extra = population(exp, db, cutoff=deadline)  # time-limited: outcomes as they stood at the deadline
    if not (full and all(ops[x]["open"] == 0 for x in names)) and not late:
        # interim: outcomes hidden; the harm monitor alone looks at them (Haybittle-Peto, 99.9%)
        t = [r for r in pop if r["arm"] == "t" and r["status"] != "open"]
        c = [r for r in pop if r["arm"] == "c" and r["status"] != "open"]
        hi = newcombe(sum(r["status"] == "success" for r in t), len(t), sum(r["status"] == "success" for r in c), len(c), HARM_Z)[2] \
            if len(t) >= 10 and len(c) >= 10 else None
        out.update(phase="recruiting" if not full else "awaiting outcomes",
                   harm={"checked": hi is not None, "signal": hi is not None and hi < margin},
                   reading=("recruiting: " if not full else "awaiting the last outcomes: ") +
                           f"{ops[names[0]]['assigned']} and {ops[names[1]]['assigned']} of {n} assigned per arm; outcomes stay hidden until the planned analysis")
        if out["harm"]["signal"]:
            out["reading"] = "HARM SIGNAL: the treatment's 99.9% upper bound is past the margin; the director decides whether to stop"
        return out
    for r in pop:  # intention to treat: every assigned step; completion: steps that ran to an outcome
        r["itt"] = int(r["status"] == "success")
        r["completion"] = None if r["status"] in ("withdrawn", "open") else int(r["status"] == "success")
        r["best"] = int(r["status"] == "success" or (r["status"] in ("withdrawn", "open") and r["arm"] == "t"))
        r["worst"] = int(r["status"] == "success" or (r["status"] in ("withdrawn", "open") and r["arm"] == "c"))
    itt, comp = _estimate(pop, "itt", margin), _estimate(pop, "completion", margin)
    both_ni = itt["classification"] == comp["classification"] == "non-inferior"
    any_inf = "inferior" in (itt["classification"], comp["classification"])
    verdict = "non-inferior" if both_ni else "inferior" if any_inf else "inconclusive"
    by_lab = {}
    for lab in sorted({r["lab"] for r in pop}):
        sub = [r for r in pop if r["lab"] == lab]
        by_lab[lab] = {"itt": _estimate(sub, "itt", margin)["rates"], "completion": _estimate(sub, "completion", margin)["rates"],
                       "n": [sum(1 for r in sub if r["arm"] == "c"), sum(1 for r in sub if r["arm"] == "t")]}
    warn = list(out["warnings"])
    if min(itt["clusters"], comp["clusters"]) < 8:
        warn.append(f"only {itt['clusters']} research questions: the cluster interval is unreliable with this few clusters")
    if late and not full:
        warn.append("stopped by time before each arm reached its planned size")
    st = exp.get("stage", "pilot")
    power = (exp.get("power") or {}).get("power_simulated")
    reading = (f"{'PILOT ' if st == 'pilot' else ''}{verdict}: intention-to-treat {itt['difference']:+.0%} "
               f"({itt['interval'][0]:+.0%} to {itt['interval'][1]:+.0%}), completion {comp['difference']:+.0%} "
               f"({comp['interval'][0]:+.0%} to {comp['interval'][1]:+.0%}), margin {margin:+.0%}"
               + (f"; this design has about {power:.0%} power, so it estimates effect size and variance rather than confirming"
                  if st == "pilot" and power is not None else ""))
    final = {"verdict": verdict, "itt": itt, "completion": comp,
             "bounds": {"best_case": _estimate(pop, "best", margin)["difference"], "worst_case": _estimate(pop, "worst", margin)["difference"]},
             "by_lab": by_lab, "warnings": warn, "reading": reading, "population": [r["step"] for r in pop], "time_limited": bool(late and not full)}
    data_sha = _sha(sorted((r["step"], r["arm"], r["status"], r["lab"], r["question"]) for r in pop))
    if store:
        db.append("analyses", {"experiment": exp["id"], "version": exp.get("version", 1), "ts": now, "kind": "final",
                               "data_sha256": data_sha, "code": code_version(), "result": final})
    out.update(phase="final", final=final, analyzed=now, reading=reading)
    return out


def reproduce(exp: dict, db) -> bool | None:
    """Recompute the stored final analysis from today's data: True if it comes out the same, False if the data under it
    changed since, None if there is no final analysis yet."""
    stored = db.rows("analyses", "experiment = ? and kind = 'final'", (exp["id"],), order="ts")
    if not stored:
        return None
    final = json.loads(stored[-1]["result"])
    cutoff = exp["registered"] + float(exp.get("max_days") or 21) * 86400 if final.get("time_limited") else None
    pop, _ = population(exp, db, cutoff)
    return _sha(sorted((r["step"], r["arm"], r["status"], r["lab"], r["question"]) for r in pop)) == stored[-1]["data_sha256"]


# ---- scientific quality: separate measurements, never one composite score --------------------------
def quality(db, lab: str) -> dict:
    """What the records and the claim history show about one lab's science, measured separately: independent
    verification, corrections and retractions, the director's interventions, claims advanced, resources per advanced
    claim (the two numbers kept apart as well as their ratio), and time from a claim's first appearance to review."""
    from .labs import STANDING
    rows = [r for r in db.steps() if r["lab"] == lab]
    checks = [r for r in rows if r["kind"] == "check" and r["result"] == "done"]
    tasks = [r for r in rows if r["kind"] == "task" and r["result"] == "done"]
    verdicts: dict = {}
    for r in checks:
        v = r.get("verdict") or "not recorded"
        verdicts.setdefault(r.get("mode") or "check", {}).setdefault(v, 0)
        verdicts[r.get("mode") or "check"][v] += 1
    tv = {"confirmed": 0, "problems found": 0, "no linked check": 0}
    for r in tasks:
        vs = [v.get("verdict") for v in (r["data"].get("verifiers") or []) if v.get("verdict")]
        tv["problems found" if "problems found" in vs else "confirmed" if "confirmed" in vs else "no linked check"] += 1
    hist = claim_history(db, lab)
    rank = {s: i for i, s in enumerate(STANDING)}
    reviewed = rank["reviewed"]
    advanced, retracted, to_review, entered_reviewed = [], [], [], 0
    for c, seq in hist.items():
        first, first_st = seq[0][0], seq[0][1]
        hit = next((ts for ts, st, _ in seq if st in rank and reviewed <= rank[st] <= rank["external"]), None)
        if hit:
            advanced.append(c)
            if first_st in rank and rank[first_st] < reviewed:
                to_review.append((hit - first) / 3600)  # the climb was observed
            else:
                entered_reviewed += 1  # first seen already reviewed: its start wasn't observed (left-censored), not counted
        if any(st in ("refuted", "superseded") for _, st, _ in seq[1:]):
            retracted.append(c)
    tokens = [r["tokens_in"] + r["tokens_out"] for r in rows if r.get("tokens_in") is not None]
    human = [r["data"].get("human") or {} for r in rows if r.get("data")]
    return {"steps": len(rows), "checks_by_mode": verdicts, "tasks_by_linked_verification": tv,
            "reopened_after_done": sum(1 for r in rows if (r.get("data") or {}).get("reopened_after_done")),
            "failed": sum(1 for r in rows if r["result"] == "failed"), "blocked": sum(1 for r in rows if r["result"] == "blocked"),
            "withdrawn": sum(1 for r in rows if r["result"] == "cancelled"),
            "director_messages": sum(h.get("director_messages", 0) for h in human), "approvals": sum(h.get("approvals", 0) for h in human),
            "steps_with_intervention_data": len(human),
            "claims_tracked": len(hist), "claims_reached_review": len(advanced), "claims_refuted_or_superseded": len(retracted),
            "median_hours_to_review": round(statistics.median(to_review), 1) if to_review else None,
            "climbs_observed": len(to_review), "claims_first_seen_reviewed": entered_reviewed,
            "tokens_recorded": sum(tokens), "steps_with_tokens": len(tokens),
            "tokens_per_claim_reaching_review": round(sum(tokens) / len(advanced)) if advanced and tokens else None,
            "note": "claims are counted from the registry's git history; the steps' tokens cover queued steps only (not the stewards' or the director's own chats)"}


# ---- groundwork for model-independent evaluation (nothing runs from here) ---------------------------
def freeze_baseline(manager, name: str, note: str = "") -> dict:
    """Record the current policy context (code, config, prompt templates, CLI versions, models on offer) under a name,
    so later work can be compared against exactly this policy whatever the models have become."""
    data = context(manager)
    if not manager.db.append("baselines", {"name": name, "ts": time.time(), "context": data, "note": str(note)[:500]}):
        raise ValueError(f"a baseline named {name} already exists (baselines never change)")
    return {"name": name, "sha256": _sha(data)}


def hold_out(db, kind: str, item: str, reason: str) -> bool:
    """Keep an item (a step, a claim, a question) out of future policy tuning, for later evaluation."""
    if kind not in ("step", "claim", "question"):
        raise ValueError("held out: a step, a claim or a question")
    return db.append("heldout", {"kind": kind, "item": item, "ts": time.time(), "reason": str(reason)[:500]})


# ---- privacy and export ----------------------------------------------------------------------------
SANDBOX_GROUP = "CodexSandboxUsers"  # the local group Codex's Windows sandbox runs agents' commands as


def ensure_private(home: Path) -> list[str]:
    """Keep the research data away from git and from the agents.
    Git: an ignore-everything file in Spider Lab's home (the home folder is a git repository on this PC), in `private/`
    (research.db, held-out evaluation data), `exports/` and `research/` (notes, literature, the backlog).
    Agents: where Codex's Windows sandbox runs commands as separate local accounts (the CodexSandboxUsers group), those
    three folders and push/ (the push-signing key) deny that group all access, an operating-system boundary the agents can't talk their way past
    (Spider Lab runs as the director, so it keeps its access). Claude sessions run as the director, so for them the
    tool guard in providers/claude.py is the boundary. Returns the folders the deny rule was applied to."""
    home, applied = Path(home), []
    for d in (home, home / "private", home / "private" / "heldout", home / "exports", home / "research"):
        d.mkdir(parents=True, exist_ok=True)
        gi = d / ".gitignore"
        if not gi.exists():
            gi.write_text("# Spider Lab's private data (sessions, research records, notes, keys): never commit any of it.\n*\n", encoding="utf-8")
    if sys.platform == "win32":
        # push/ too (2026-11-29 security review): it holds the key that signs pushes to the director's phone, and the
        # phone's subscription is in mc.db, which agents read, so an agent with the key could send look-alike notifications
        (home / "push").mkdir(parents=True, exist_ok=True)
        for d in (home / "private", home / "exports", home / "research", home / "push"):
            try:
                cur = subprocess.run(["icacls", str(d)], capture_output=True, text=True, timeout=20).stdout
                if f"{SANDBOX_GROUP}:(OI)(CI)(N)" in cur or f"{SANDBOX_GROUP}:(OI)(CI)(DENY)" in cur:  # icacls shows deny-all as (N)
                    applied.append(str(d))
                    continue
                r = subprocess.run(["icacls", str(d), "/deny", f"{SANDBOX_GROUP}:(OI)(CI)F"], capture_output=True, text=True, timeout=20)
                if r.returncode == 0:  # fails harmlessly where the group doesn't exist (no Codex sandbox on this machine)
                    applied.append(str(d))
            except (OSError, subprocess.TimeoutExpired):
                pass
    return applied


def export_allowed(path: Path) -> str | None:
    """Why an export may not be written there (None when it may): inside a git working tree, unless git ignores it."""
    p = Path(path).resolve()
    probe = next((x for x in [p, *p.parents] if x.exists()), None)
    if probe is None:
        return None
    probe = probe if probe.is_dir() else probe.parent
    r = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=str(probe), capture_output=True, text=True)
    if r.returncode != 0 or r.stdout.strip() != "true":
        return None
    # ask about a file the export writes: a folder rule (`exports/`) only matches a path git can see is inside it
    ign = subprocess.run(["git", "check-ignore", "-q", str(p / "MANIFEST.json")], cwd=str(probe), capture_output=True)
    return None if ign.returncode == 0 else f"{p} is inside a git working tree and not ignored: the dataset could be committed"


def export_bundle(db, out: Path, with_events: bool = False) -> dict:
    """Write the private dataset as JSON-lines files plus a manifest with each file's SHA-256. Transcripts are
    referenced by session id (and the provider's own reference), and included only with `with_events`."""
    out = Path(out)
    why = export_allowed(out)
    if why:
        raise ValueError(why)
    out.mkdir(parents=True, exist_ok=True)
    tables = {"steps": db.steps(), "experiments": experiments(db)}
    for t in ("assignments", "protocols", "analyses", "contexts", "claim_snapshots", "claim_evidence", "baselines", "heldout"):
        tables[t] = db.rows(t)
    sids = sorted({s for r in tables["steps"] for s in r.get("sessions") or []})
    # every session, not only the steps' own: stewards, reviewers, the advisor, chats (orchestration overhead, capture 4)
    tables["sessions"] = [{k: s.get(k) for k in ("id", "provider", "model", "project", "title", "status", "ref", "created", "updated",
                                                 "parent", "relation", "verdict", "target", "usage")}
                          for s in db.sessions(include_archived=True)]
    tables["ledger"] = db.ledger(0)  # every increment of every session's tokens, with its role and target
    tables["plan_history"] = db.plan_history(0)
    if with_events:
        tables["events"] = [e for x in sids for e in db.events(x, 0, 100000)]
    files = {}
    for name, rows in tables.items():
        text = "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows)
        raw = text.encode("utf-8")
        (out / f"{name}.jsonl").write_bytes(raw)  # bytes as hashed (no newline translation), so the manifest verifies
        files[f"{name}.jsonl"] = {"rows": len(rows), "sha256": hashlib.sha256(raw).hexdigest()}
    manifest = {"dataset": "Spider Lab research trajectories (private)", "schema_capture_version": CAPTURE_VERSION,
                "exported": time.time(), "code": code_version(), "files": files,
                "notes": ["missing values are null and listed per record under data.missing; never zero or guessed",
                          "provenance: 'live' records were captured as the step ran; 'backfill' ones were rebuilt from the queue's history",
                          "transcripts: events.jsonl only with --with-events; otherwise sessions.jsonl gives each session's provider reference",
                          "private: keep this folder out of git, shared drives and agents' workspaces"]}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def tick(manager) -> dict:
    """The background bookkeeping (every few minutes): snapshot the context if it changed, bring the records up to date,
    add new registry commits to the claim history (hourly), and store any experiment's final analysis once it is due.
    Deterministic, local and cheap: git and SQLite only, no model call."""
    db, out = manager.db, {}
    out["context"] = capture_context(manager)
    out["records"] = sync(manager)
    last = float(db.rstate("claims_synced", 0) or 0)
    if time.time() - last > 3600:
        out["claims"] = claims_sync(manager)
        db.set_rstate("claims_synced", time.time())
    for exp in experiments(db):
        if exp.get("status") == "running":
            analyze(exp, db)
    return out


def summary(db) -> dict:
    rows = db.steps()
    labs: dict = {}
    for r in rows:  # first pass among the steps that ran to an outcome: a withdrawn step (re-planned) isn't a miss
        x = labs.setdefault(r["lab"] or "?", {"steps": 0, "ran": 0, "done_first_pass": 0, "live": 0})
        x["steps"] += 1
        x["ran"] += int(r.get("result") != "cancelled")
        x["done_first_pass"] += int(r.get("first_pass") or 0)
        x["live"] += int(r.get("provenance") == "live")
    return {"dataset": {"steps": len(rows), "by_lab": labs, "since": rows[0]["closed"] if rows else None,
                        "assignments": len(db.rows("assignments")), "contexts": len(db.rows("contexts")),
                        "claim_snapshots": len(db.rows("claim_snapshots"))},
            "quality": {lab: quality(db, lab) for lab in sorted(labs)},
            "experiments": [{**e, "analysis": analyze(e, db)} for e in experiments(db)]}
