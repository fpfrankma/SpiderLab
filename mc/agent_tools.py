"""Tools Spider Lab gives every agent, whatever the provider: scheduling its own wake-up.

An agent waiting on a long detached job (a build, a test battery, a farm batch) should not stay alive
burning tokens, and should not wait for the director either. It starts the job detached, asks Spider
Lab to wake it when the job's done-marker appears (or after a delay, or on a schedule), and ends its
turn. Waiting costs nothing, and the rule survives restarts. Claude sessions get these as an in-process
MCP server, Codex threads as dynamic tools, and anything else through `python -m mc wake`.
"""
from __future__ import annotations

SPECS = [
    {"name": "wake_when_file",
     "description": "Have Spider Lab send you a message when a file appears, e.g. the done-marker a detached job "
                    "writes when it finishes. Use it instead of waiting in the session: start the job detached, call "
                    "this, then end your turn. Waiting costs nothing and survives restarts.",
     "schema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "Absolute path of the file to wait for"},
         "message": {"type": "string", "description": "What to tell you when it appears: what to check and do next"}},
         "required": ["path", "message"]}},
    {"name": "wake_after",
     "description": "Have Spider Lab send you a message after a number of minutes, then end your turn.",
     "schema": {"type": "object", "properties": {
         "minutes": {"type": "number", "description": "Minutes from now"},
         "message": {"type": "string", "description": "What to tell you then"}},
         "required": ["minutes", "message"]}},
    {"name": "wake_every",
     "description": "Have Spider Lab send you a message every N minutes (at least 5) until cancelled, for a "
                    "loop of work. It waits while you are mid-turn, so messages never pile up.",
     "schema": {"type": "object", "properties": {
         "minutes": {"type": "number", "description": "Interval in minutes, at least 5"},
         "message": {"type": "string", "description": "What to tell you each time"}},
         "required": ["minutes", "message"]}},
    {"name": "list_wakes",
     "description": "List your Spider Lab wake-up rules.",
     "schema": {"type": "object", "properties": {}}},
    {"name": "cancel_wake",
     "description": "Cancel one of your Spider Lab wake-up rules by its id (from list_wakes).",
     "schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
]
SPECS += [
    {"name": "queue_task",
     "description": "Lab stewards only: queue a task the lab's plan names (a researcher's investigation), for a primary or "
                    "secondary direction. Spider Lab starts queued steps in the director's order whenever the daily "
                    "limits and each plan's weekly pace allow.",
     "schema": {"type": "object", "properties": {
         "question": {"type": "string", "description": "The question id, e.g. Q-012"},
         "assignment": {"type": "string", "description": "The concrete task and what counts as done"},
         "provider": {"type": "string", "description": "codex or claude (default codex)"},
         "model": {"type": "string", "description": "A specific model, when the step needs one: e.g. gpt-6.2-astra (Astra) for a "
                                                    "proof consult. The model picks its provider. Your brief lists the models on offer; "
                                                    "omit it for the provider's default"},
         "difficulty": {"type": "string", "description": "your estimate before it starts: routine, standard or hard (optional)"},
         "pin": {"type": "boolean", "description": "true when this step's plan matters (an independent check written as a "
                                                   "task, continuity with a session's own work): no experiment changes it"},
         "load": {"type": "string", "description": "what it mostly uses: tokens (default), cpu (a search or computation this PC runs once set up), or both"},
         "why": {"type": "string", "description": "The milestone or open obligation of the direction this step advances"},
         "done_when": {"type": "string", "description": "What counts as done: the acceptance criteria"},
         "after": {"type": "string", "description": "Step ids (space-separated) this one needs done first, if any"},
         "decision": {"type": "string", "description": "The open inbox item it waits on, if it needs the director's answer"}},
         "required": ["question", "assignment"]}},
    {"name": "queue_check",
     "description": "Lab stewards only: queue an independent check of a direction's "
                    "claims in one mode (derivation, audit, reproduction, formalization in Lean, or statement audit of a formalization), by the configured checker (Fable for audits; a statement audit always runs on the other model family from the formalizer).",
     "schema": {"type": "object", "properties": {
         "question": {"type": "string", "description": "The question id"},
         "mode": {"type": "string", "description": "derivation, audit, reproduction, formalization or statement"},
         "focus": {"type": "string", "description": "What to check, e.g. a claim or a family of results"},
         "difficulty": {"type": "string", "description": "your estimate before it starts: routine, standard or hard (optional)"},
         "model": {"type": "string", "description": "A specific model for the checker, if the check needs one (e.g. "
                                                    "claude-fable-5-1); omit it for the configured checker. A statement audit "
                                                    "must stay on the other family from the formalizer"},
         "load": {"type": "string", "description": "tokens (default), cpu or both"},
         "why": {"type": "string", "description": "The milestone or open obligation of the direction this step advances"},
         "done_when": {"type": "string", "description": "What counts as done: the acceptance criteria"},
         "after": {"type": "string", "description": "Step ids (space-separated) this one needs done first, if any"},
         "decision": {"type": "string", "description": "The open inbox item it waits on, if it needs the director's answer"}},
         "required": ["question", "mode"]}},
    {"name": "resolve_step",
     "description": "Lab stewards only: close a queued step that handed back, or reopen one. done needs its evidence (a "
                    "commit, branch or file): an agent stopping isn't the step being done. failed keeps the negative result; "
                    "blocked says on what (name the inbox item when the director must answer: it reopens once they do); "
                    "superseded withdraws it; reopen sends it round again, picking up the earlier session's work.",
     "schema": {"type": "object", "properties": {
         "step": {"type": "string", "description": "The step id"},
         "outcome": {"type": "string", "description": "done, failed, blocked, superseded or reopen"},
         "evidence": {"type": "string", "description": "For done: the commit, branch or file that shows the result"},
         "note": {"type": "string", "description": "What it showed, or why it failed, is blocked or reopens"},
         "decision": {"type": "string", "description": "For blocked: the open inbox item it waits on"}},
         "required": ["step", "outcome"]}},
]
NAMES = [t["name"] for t in SPECS]


def run(manager, sid: str, name: str, args: dict) -> str:
    """Do what the agent asked; a ValueError's message goes back to the agent as the tool's error."""
    from .core import _wake_when
    a = args or {}
    if name == "wake_when_file":
        r = manager.add_wake(sid, str(a.get("message", "")), path=str(a.get("path", "")) or None)
    elif name == "wake_after":
        r = manager.add_wake(sid, str(a.get("message", "")), minutes=float(a.get("minutes") or 0) or None)
    elif name == "wake_every":
        r = manager.add_wake(sid, str(a.get("message", "")), every=float(a.get("minutes") or 0) or None)
    elif name == "list_wakes":
        rules = (manager.db.session(sid) or {}).get("wake") or []
        return "\n".join(f"{x['id']}: {_wake_when(x)}: {x['text']}" for x in rules) or "No wake-up rules."
    elif name in ("queue_task", "queue_check", "start_task", "start_check"):  # start_*: older sessions' names, now queueing
        kind = "task" if name.endswith("_task") else "check"
        r = manager.queue_from_steward(sid, manager.labs, kind, str(a.get("question") or ""), str(a.get("assignment") or a.get("focus") or ""),
                                       str(a.get("mode") or "audit"), a.get("provider"), str(a.get("load") or "tokens"),
                                       after=a.get("after"), decision=str(a.get("decision") or ""), why=str(a.get("why") or ""),
                                       done_when=str(a.get("done_when") or ""), model=a.get("model") or None,
                                       pin=bool(a.get("pin")), difficulty=a.get("difficulty") or None)
        it = r["queued"]
        return (f"Queued as step {it['id']}" + (f" on {it['model']}" if it.get("model") else "")
                + "".join(f" ({n})" for n in r.get("notes") or [])
                + (f", number {r['position']} in line" if r.get("position") else f" (already {it['status']})")
                + ": Spider Lab starts it in the director's order when the limits allow, and tells you when it hands back.")
    elif name == "resolve_step":
        it = manager.resolve_from_steward(sid, str(a.get("step") or ""), str(a.get("outcome") or ""), str(a.get("evidence") or ""),
                                          str(a.get("note") or ""), str(a.get("decision") or ""))
        deps = it.get("dependents") or []
        return (f"Step {it['id']} is {it['status']}." + (f" Steps waiting on it: {', '.join(deps)}." if deps else ""))
    elif name == "cancel_wake":
        manager.cancel_wake(sid, str(a.get("id", "")))
        return "Cancelled."
    else:
        raise ValueError(f"unknown tool {name}")
    return (f"Wake-up rule {r['id']} set: Spider Lab will message you {_wake_when(r)}. End your turn now; waiting "
            "costs nothing and survives restarts.")


def runner(manager, sid: str):
    """What runs a session's tool calls: the advisor's own read-only tools for the director's advisor, else these."""
    from . import advisor as adv
    return adv.run if ((manager.db.session(sid) or {}).get("relation") == "advisor") else run


def claude_server(manager, sid: str, advisor: bool = False):
    """The tools as an in-process MCP server for a Claude Agent SDK session. The director's advisor gets its own
    read-only tools (mc/advisor.py) instead of the wake-up and queue tools."""
    from claude_agent_sdk import create_sdk_mcp_server, tool
    from . import advisor as adv
    specs, runner = (adv.SPECS, adv.run) if advisor else (SPECS, run)

    def make(spec):
        @tool(spec["name"], spec["description"], spec["schema"])
        async def handler(args):
            try:
                return {"content": [{"type": "text", "text": runner(manager, sid, spec["name"], args)}]}
            except (ValueError, KeyError, TypeError) as e:
                return {"content": [{"type": "text", "text": f"Error: {e}"}], "is_error": True}
        return handler
    return create_sdk_mcp_server(name="mission_control", version="1.0.0", tools=[make(s) for s in specs])


def codex_specs(advisor: bool = False) -> list[dict]:
    """The tools as Codex dynamic tools: these, or the advisor's own for the director's advisor (mc/advisor.py)."""
    from . import advisor as adv
    return [{"type": "function", "name": t["name"], "description": t["description"], "inputSchema": t["schema"]}
            for t in (adv.SPECS if advisor else SPECS)]
