"""Claude sessions through the official Claude Agent SDK, running the director's own logged-in
Claude Code.

Why this is on the subscription: the SDK runs the Claude Code CLI, which uses the login made with
`claude` (/login) on this machine. Anthropic's support article "Use the Claude Agent SDK with your
Claude plan" says that when signed in with a Claude plan, the Agent SDK and `claude -p` draw from the
subscription's limits. An API key would take precedence and bill the API, so Spider Lab removes
API-key variables from the environment, and refuses a session whose init message reports any
`apiKeySource` other than "none". Spider Lab never reads or stores Claude credentials.

What maps where:
    send a message           ClaudeSDKClient.query()
    live text                StreamEvent text deltas (include_partial_messages)
    tool activity            ToolUseBlock / ToolResultBlock
    approvals                can_use_tool callback, held until the director answers
    interrupt / pause        ClaudeSDKClient.interrupt()
    terminate                ClaudeSDKClient.disconnect()
    resume after restart     ClaudeAgentOptions(resume=<session id>)
    plan usage               RateLimitEvent (status, reset, overage state; each window's use from its raw
                             `unifiedWindows`), and Claude Code's own `/usage` command between sessions
"""
from __future__ import annotations

import asyncio
import contextlib
import traceback
import json
import os
import re
import time

from .. import agent_tools

NO_SESSION_ALLOW = {"Bash"}  # shell commands are approved one at a time, never "for the rest of the session"
# What a reviewer may use (it reads and searches; it never changes anything), and what it isn't even offered.
READ_ONLY_RELATIONS = ("review", "tutor", "advisor")
REVIEW_TOOLS = {"Read", "Grep", "Glob", "LS", "WebSearch", "WebFetch", "TodoWrite"}
REVIEW_DENIED = ["Bash", "Edit", "Write", "MultiEdit", "NotebookEdit", "ExitPlanMode", "Task", "Agent", "KillShell"]


PATH_KEYS = ("file_path", "path", "notebook_path")
BLIND_MARKERS = ("worktrees", "mission-control", "desktop", "..")  # plus the labs' repository names
# Spider Lab's private stores: the research dataset (research.db: records, experiments, their outcomes), exports of
# it, the push key and the API token, in the live home and in the snapshot demo's copy. mc.db, the operational state the
# stewards read to follow their sessions, stays open to them.
PRIVATE_RE = re.compile(r"\.mission-control(?:-demo)?[\\/]+(?:research\.db|private\b|exports\b|research\b|push\b|token\b)", re.I)


def private_denial(tool: str, inp: dict) -> str | None:
    """Why a research agent may not make this tool call (None: it may): it reaches for Spider Lab's private data. A guard
    against the plain ways in, like blind_denial; the API refuses the dataset to scripts and agents as well."""
    text = " ".join(str((inp or {}).get(k) or "") for k in PATH_KEYS + ("command", "pattern", "glob"))
    if PRIVATE_RE.search(text):
        return ("Spider Lab's research dataset, its exports and its keys are private to the director and not open to "
                "research agents; use Spider Lab's tools for what you need (wake-ups, the work queue)")
    return None


def blind_denial(cwd: str, tool: str, inp: dict, home: str = "", repos: tuple = ()) -> str | None:
    """Why a blind derivation may not make this tool call (None: it may). Its brief says to use only its empty
    workspace; this enforces that for Claude's file tools, and refuses shell commands that reach for the lab's
    repositories or Spider Lab's files. A guard against the easy ways to peek, not a sandbox."""
    root = os.path.normcase(os.path.abspath(cwd))
    for k in PATH_KEYS:
        p = (inp or {}).get(k)
        if p:
            full = os.path.normcase(os.path.abspath(os.path.join(cwd, str(p))))
            if full != root and not full.startswith(root + os.sep):
                return f"a blind derivation works only in its own workspace ({cwd}); {p} is outside it"
    if tool in ("Glob", "Grep") and os.path.isabs(str((inp or {}).get("pattern") or "")):
        return "a blind derivation searches only its own workspace"
    if tool == "Bash":
        cmd = str((inp or {}).get("command") or "").lower()
        hit = next((m for m in BLIND_MARKERS + tuple(r.lower() for r in repos) + ((home.lower(),) if home else ()) if m and m in cmd), None)
        if hit:
            return f"a blind derivation doesn't reach outside its workspace (the command mentions {hit!r})"
    return None


def cost_cap(tokens_in: int, tokens_out: int, turns: int = 1) -> float:
    """More than these turns with these tokens could cost at any Claude price (every input token at $30 per million,
    every output token at $150), so a larger figure must include turns from before."""
    return max(1, turns) * 1.0 + tokens_in * 30e-6 + tokens_out * 150e-6


def turn_cost(total: float, last: float | None, seen: float | None, tokens_in: int, tokens_out: int) -> float:
    """One turn's API-equivalent estimate from the CLI's `total_cost_usd`, which is the running total of its process
    (and of the session before it, when the CLI restores that on resume), not the turn's own cost. Within a process
    it's the difference from the last total. A process's first turn counts from the last total this session saw if the
    CLI picked it up again, else from zero; a first total no single turn could reach, with nothing it continues from,
    carries an unknown amount from before (an adopted chat's whole history) and counts nothing. `last` is the previous
    total in this process; a total below it (seen only when replaying old ledger rows) means a new process began."""
    if last is not None and total >= last:
        return total - last
    if last is not None:
        seen = last
    seen, cap = float(seen or 0), cost_cap(tokens_in, tokens_out)
    if seen and seen <= total <= seen + cap:
        return total - seen
    return total if total <= cap else 0.0


def rate_limit_reading(i) -> dict:
    """What a RateLimitEvent says about the plan. The CLI fills the top-level `utilization` only near a limit (it was
    None at 36% of the week); every event carries each window's use in its raw `unifiedWindows`, so that fills it in."""
    raw = getattr(i, "raw", None) or {}
    windows = {k: {"utilization": v.get("utilization"), "resets_at": v.get("resetsAt"), "status": v.get("status")}
               for k, v in (raw.get("unifiedWindows") or {}).items() if isinstance(v, dict) and v.get("utilization") is not None}
    util = i.utilization
    if util is None:
        util = (windows.get(i.rate_limit_type or "") or {}).get("utilization")
    return {"status": i.status, "resets_at": i.resets_at, "rate_limit_type": i.rate_limit_type, "utilization": util,
            "overage_status": i.overage_status, "overage_disabled_reason": i.overage_disabled_reason,
            **({"windows": windows} if windows else {})}


USAGE_WEEK = re.compile(r"Current week \(all models\):\s*(\d+(?:\.\d+)?)%\s*used")


def usage_week(text: str) -> float | None:
    """The all-models week's use, as a fraction, from the text of Claude Code's `/usage` command."""
    m = USAGE_WEEK.search(text or "")
    return float(m.group(1)) / 100 if m else None


class ClaudeProvider:
    name = "claude"
    can_steer = False  # follow-ups typed during a turn are queued and sent when it ends

    def __init__(self, cfg, projects, client_factory=None, sessions_api=None):
        self.cfg, self.projects = cfg, projects
        self.manager = None
        self.live: dict[str, dict] = {}  # session id -> {client, reader, allow, model}
        self._factory = client_factory
        self._sessions_api = sessions_api  # tests pass a stand-in; otherwise the SDK's session functions
        self.usage_query = None  # tests pass a stand-in for the SDK's query(); None uses the SDK
        self.usage_off: str | None = None  # why the `/usage` reading is off for this process, if it is

    # ---- availability ------------------------------------------------------------------------
    def status(self) -> dict:
        try:
            import claude_agent_sdk  # noqa: F401
        except ImportError:
            return {"ok": False, "detail": "claude-agent-sdk is not installed (pip install -r requirements.txt)"}
        c = self.cfg.provider("claude")
        return {"ok": bool(c.get("enabled", True)), "detail": "Claude Code via the Agent SDK, on your Claude login",
                "models": c.get("models") or ["default"], "modes": ["default", "acceptEdits", "plan", "auto"]}

    async def plan_usage(self) -> float | None:
        """The plan's all-models weekly use (a fraction), read with Claude Code's own `/usage` command, the same
        numbers its usage screen shows. It's a local command: no model call, no tokens, and the CLI handles the login,
        so Spider Lab still never reads a credential. A reply that cost anything or took a model turn means the command
        isn't local any more: the reading turns itself off for this process rather than spend on it again."""
        if self.usage_off:
            return None
        from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, SystemMessage
        c = self.cfg.provider("claude")
        opts = ClaudeAgentOptions(max_turns=1, tools=[], model="haiku", setting_sources=[], cwd=str(self.cfg.dir),
                                  cli_path=c.get("cli_path") or None, stderr=lambda line: None)
        if self.usage_query is None:
            from claude_agent_sdk import query as run
        else:
            run = self.usage_query
        result = None
        async for msg in run(prompt="/usage", options=opts):
            if isinstance(msg, SystemMessage) and msg.subtype == "init" and (msg.data or {}).get("apiKeySource", "none") not in (None, "none"):
                self.usage_off = "Claude Code is on an API key, not the subscription"
                return None
            if isinstance(msg, ResultMessage):
                result = msg
        if result is None:
            return None
        if float(result.total_cost_usd or 0) > 0 or int(result.num_turns or 0) > 0:
            self.usage_off = "`/usage` took a model turn instead of running locally"
            return None
        return usage_week(result.result or "")

    # ---- Claude Code chats already on this computer ----------------------------------------------
    def _api(self):
        if self._sessions_api:
            return self._sessions_api
        import claude_agent_sdk
        return claude_agent_sdk

    def local_sessions(self, limit: int = 300) -> list[dict]:
        """Every Claude Code chat stored on this computer (the SDK's list_sessions), newest first."""
        out = []
        for i in self._api().list_sessions(limit=limit):
            out.append({"id": i.session_id, "title": i.custom_title or i.summary or "(untitled)",
                        "first_prompt": (i.first_prompt or "")[:300], "cwd": i.cwd, "branch": i.git_branch,
                        "modified": (i.last_modified or 0) / 1000, "size": i.file_size})
        return out

    def local_session(self, ref: str) -> dict | None:
        i = self._api().get_session_info(ref)
        if not i:
            return None
        return {"id": i.session_id, "title": i.custom_title or i.summary or "(untitled)", "cwd": i.cwd,
                "branch": i.git_branch, "modified": (i.last_modified or 0) / 1000}

    def history(self, ref: str, keep: int = 400) -> tuple[list[tuple[str, dict]], int]:
        """A chat's conversation as Spider Lab events: its messages and tool calls, newest `keep`."""
        events: list[tuple[str, dict]] = []
        for m in self._api().get_session_messages(ref):
            msg = m.message if isinstance(m.message, dict) else {}
            content = msg.get("content")
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                t = b.get("type")
                if t == "text" and (b.get("text") or "").strip():
                    events.append(("user" if m.type == "user" else "assistant", {"text": b["text"], "imported": True}))
                elif t == "tool_use":
                    events.append(("tool", {"item": b.get("id"), "name": b.get("name"), "status": "completed",
                                            "summary": _summary(b.get("name", ""), b.get("input") or {}), "imported": True}))
        return events[-keep:], len(events)

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self, s: dict, prompt: str):
        await self._connect(s, resume=False)
        await self._query(s["id"], prompt)

    async def send(self, s: dict, text: str):
        if s["id"] not in self.live:
            await self._connect(s, resume=bool(s.get("ref")))
        await self._query(s["id"], text)

    async def interrupt(self, s: dict):
        """Interrupt the running turn and wait for its result message, so a message sent next
        starts a new turn instead of racing the old one."""
        rt = self.live.get(s["id"])
        if rt:
            rt["done"].clear()
            await rt["client"].interrupt()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(rt["done"].wait(), 15)

    async def close(self, s: dict):
        rt = self.live.pop(s["id"], None)
        if rt:
            rt["reader"].cancel()
            with contextlib.suppress(Exception):
                await rt["client"].disconnect()
        if (self.manager.db.session(s["id"]) or {}).get("bg"):  # its background tasks ended with its process
            self.manager.update(s["id"], bg=None)

    async def _query(self, sid: str, text: str):
        self.live[sid]["done"].clear()
        self.live[sid]["in_turn"] = True
        self.manager.set_status(sid, "running")
        self.live[sid]["turn_started"] = time.time()
        await self.live[sid]["client"].query(text)

    async def _connect(self, s: dict, resume: bool):
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
        c = self.cfg.provider("claude")
        sid = s["id"]
        mode = s.get("mode") or c.get("permission_mode") or "default"
        if mode not in ("default", "acceptEdits", "plan", "auto"):
            mode = "default"  # Spider Lab never runs Claude without approvals (no bypassPermissions)
        review = s.get("relation") in READ_ONLY_RELATIONS
        if review:  # a reviewer reads and talks: read-only tools, nothing to approve, no plan mode to exit
            mode = "default"
        advisor = s.get("relation") == "advisor"  # the director's advisor: its own read-only tools (mc/advisor.py)
        from .. import advisor as adv
        wake_tools = [f"mcp__mission_control__{n}" for n in (adv.NAMES if advisor else agent_tools.NAMES)]
        from claude_agent_sdk import HookMatcher  # every tool call, whatever the permission mode
        blind = s.get("relation") == "verify" and not s.get("repo") and str(s.get("title") or "").startswith("Blind derivation") and s.get("cwd")
        home = str(self.cfg.dir)

        async def guard(data, _tool_use_id, _ctx):
            tool, inp = data.get("tool_name") or "", data.get("tool_input") or {}
            why = private_denial(tool, inp) or (blind_denial(s["cwd"], tool, inp, home, tuple(self.cfg.repos)) if blind else None)
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": why}} if why else {}
        hooks = {"PreToolUse": [HookMatcher(matcher=None, hooks=[guard])]}
        opts = ClaudeAgentOptions(
            hooks=hooks,
            allowed_tools=(sorted(REVIEW_TOOLS) if review else []) + wake_tools,
            disallowed_tools=REVIEW_DENIED if review else [],
            mcp_servers={"mission_control": agent_tools.claude_server(self.manager, sid, advisor=advisor)},
            # In-session background waits otherwise end at Claude Code's 10-minute shell limit.
            env={"BASH_MAX_TIMEOUT_MS": str(24 * 3600 * 1000)},
            cwd=s.get("cwd") or None,
            model=None if s.get("model") in (None, "", "default") else s["model"],
            resume=s.get("ref") if resume else None,
            permission_mode=mode,
            include_partial_messages=True,
            # a turn that reads images (scans, plots) sends messages well over the SDK's 1 MB default, which crashed the
            # session ("JSON message exceeded maximum buffer size")
            max_buffer_size=64 * 1024 * 1024,
            can_use_tool=lambda name, inp, ctx: self._can_use_tool(sid, name, inp, ctx),
            system_prompt={"type": "preset", "preset": "claude_code",
                           "append": self.projects.context(s.get("project"), s.get("cwd"), s.get("branch"), s.get("repo"),
                                                           sid=sid, tools=True, relation=s.get("relation"))},
            setting_sources=["user", "project", "local"],
            cli_path=c.get("cli_path") or None,
            stderr=lambda line: None,
        )
        client = (self._factory or ClaudeSDKClient)(options=opts)
        await client.connect()
        rt = {"client": client, "allow": set(), "pending_tool": {}, "done": asyncio.Event()}
        rt["reader"] = asyncio.create_task(self._read(sid, client))
        self.live[sid] = rt
        if resume:
            self.manager.emit(sid, "system", {"text": "Resumed the Claude Code session."})

    # ---- the stream --------------------------------------------------------------------------
    async def _read(self, sid: str, client):
        from claude_agent_sdk import (AssistantMessage, RateLimitEvent, ResultMessage, StreamEvent, SystemMessage,
                                      TextBlock, ThinkingBlock, ToolResultBlock, ToolUseBlock, UserMessage)
        from claude_agent_sdk.types import (TERMINAL_TASK_STATUSES, TaskNotificationMessage, TaskStartedMessage,
                                            TaskUpdatedMessage)
        m = self.manager

        def turn_begins():  # Claude can start a turn by itself, e.g. when a background task it waits on ends
            rt = self.live.get(sid) or {}
            if not rt.get("in_turn"):
                rt["in_turn"] = True
                rt["turn_started"] = time.time()
                m.set_status(sid, "running")

        def task_over(task_id: str, status: str):
            bg = dict((m.db.session(sid) or {}).get("bg") or {})
            t = bg.pop(task_id, None)
            if t is not None:
                m.update(sid, bg=bg or None)
                m.emit(sid, "system", {"text": f"Background task {status}: {t.get('desc') or task_id}."})
        try:
            async for msg in client.receive_messages():
                if isinstance(msg, StreamEvent):
                    if not msg.parent_tool_use_id:  # a background subagent streaming isn't the chat taking a turn
                        turn_begins()
                    ev = msg.event or {}
                    if ev.get("type") == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
                        m.emit(sid, "delta", {"item": f"s{ev.get('index', 0)}", "text": ev["delta"]["text"]},
                               store=False)
                elif isinstance(msg, TaskStartedMessage):
                    bg = dict((m.db.session(sid) or {}).get("bg") or {})
                    bg[msg.task_id] = {"desc": msg.description, "type": msg.task_type, "started": time.time()}
                    m.update(sid, bg=bg)
                elif isinstance(msg, TaskNotificationMessage):
                    task_over(msg.task_id, str(msg.status or "ended"))
                elif isinstance(msg, TaskUpdatedMessage):
                    st = msg.status or (msg.patch or {}).get("status")
                    if st in TERMINAL_TASK_STATUSES:
                        task_over(msg.task_id, str(st))
                elif isinstance(msg, SystemMessage):
                    if msg.subtype == "init":
                        d = msg.data or {}
                        src = d.get("apiKeySource", "none")
                        if src not in (None, "none"):
                            m.emit(sid, "error", {"text": f"Claude Code is authenticated with {src}, which bills the API. "
                                                          "Spider Lab only runs Claude on your subscription login: "
                                                          "remove the API key and log in with `claude` (/login)."})
                            m.set_status(sid, "error")
                            asyncio.create_task(self.close({"id": sid}))
                            return
                        fields = {"ref": d.get("session_id")}
                        if d.get("model"):
                            fields["model"] = d["model"]
                        m.update(sid, **{k: v for k, v in fields.items() if v})
                elif isinstance(msg, AssistantMessage):
                    if not msg.parent_tool_use_id:
                        turn_begins()
                    for b in msg.content:
                        if isinstance(b, TextBlock) and b.text.strip():
                            m.emit(sid, "assistant", {"text": b.text})
                        elif isinstance(b, ToolUseBlock):
                            self.live[sid]["pending_tool"][b.id] = b.name
                            m.emit(sid, "tool", {"item": b.id, "name": b.name, "status": "started",
                                                 "summary": _summary(b.name, b.input), "input": _trim(b.input)})
                        elif isinstance(b, ThinkingBlock) and getattr(b, "thinking", "").strip():
                            m.emit(sid, "reasoning", {"text": b.thinking[:4000]})
                elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
                    for b in msg.content:
                        if isinstance(b, ToolResultBlock):
                            name = self.live[sid]["pending_tool"].pop(b.tool_use_id, "tool")
                            m.emit(sid, "tool", {"item": b.tool_use_id, "name": name,
                                                 "status": "failed" if b.is_error else "completed",
                                                 "output": _text(b.content)[:6000]})
                elif isinstance(msg, ResultMessage):
                    u = msg.usage or {}
                    prev = (m.db.session(sid) or {}).get("usage") or {}
                    tin = int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
                    total = float(msg.total_cost_usd or 0)  # the CLI's running total for its process, not this turn's
                    cost = turn_cost(total, self.live[sid].get("cost"), prev.get("cost_seen"), tin, int(u.get("output_tokens") or 0))
                    self.live[sid]["cost"] = total
                    usage = {"input_tokens": int(prev.get("input_tokens", 0)) + tin,
                             "output_tokens": int(prev.get("output_tokens", 0)) + int(u.get("output_tokens") or 0),
                             "turns": int(prev.get("turns", 0)) + 1,
                             "estimate_usd": round(float(prev.get("estimate_usd", 0)) + cost, 4), "cost_seen": total}
                    self.live[sid]["done"].set()
                    self.live[sid]["in_turn"] = False
                    status = "completed" if msg.subtype == "success" else (
                        "interrupted" if msg.subtype == "error_during_execution" else "failed")
                    m.emit(sid, "turn", {"status": status, "duration_ms": msg.duration_ms, "turns": msg.num_turns,
                                         "error": msg.result if msg.is_error else None})
                    s = m.db.session(sid) or {}
                    m.update(sid, usage=usage, ref=msg.session_id or s.get("ref"))
                    if s.get("status") not in ("paused", "ended"):
                        m.set_status(sid, "idle")
                    try:
                        await m.turn_ended(sid)
                    except Exception:  # noqa: BLE001 - Spider Lab's own bookkeeping failing never stops the session's stream
                        traceback.print_exc()
                elif isinstance(msg, RateLimitEvent):
                    i = msg.rate_limit_info
                    m.monitor.claude_rate_limit(rate_limit_reading(i))
                    if i.status == "rejected":
                        m.emit(sid, "system", {"text": "Claude reports the plan's limit is reached. New turns are held "
                                                       "until it resets, so nothing spills into extra usage."})
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self._lost(sid, client, f"Claude Code session stopped: {e}")
            return
        # The stream ended by itself: the CLI process exited (close() cancels this reader instead). Until 2026-11-29 that
        # went unnoticed: the dead client stayed live and the session's next message failed with it.
        self._lost(sid, client, "Claude Code session ended: its process exited")

    def _lost(self, sid: str, client, text: str):
        """A session's Claude Code process is gone: say so, mark it errored (the work queue picks its step up again), and
        let go of the client (its process may still be running) unless a newer connection has replaced it."""
        m = self.manager
        rt = self.live.get(sid)
        if rt and rt.get("client") is not client:
            return  # a newer connection serves this session
        self.live.pop(sid, None)
        m.emit(sid, "error", {"text": text})
        m.set_status(sid, "error", bg=None)  # its background tasks lived in the process that just stopped
        m.cancel_approvals(sid, "its Claude Code process stopped")

        async def disconnect():
            with contextlib.suppress(Exception):
                await client.disconnect()
        m._spawn(disconnect())

    # ---- approvals ---------------------------------------------------------------------------
    async def _can_use_tool(self, sid: str, name: str, inp: dict, ctx):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
        rt = self.live.get(sid, {})
        if name in rt.get("allow", set()):
            return PermissionResultAllow(updated_input=inp)
        if (self.manager.db.session(sid) or {}).get("relation") in READ_ONLY_RELATIONS:  # reviewers and tutors only read, never ask
            if name in REVIEW_TOOLS:
                return PermissionResultAllow(updated_input=inp)
            return PermissionResultDeny(message="Reviewers are read-only and don't use that tool: answer the director "
                                                "in the chat instead.", interrupt=False)
        if name == "AskUserQuestion":
            r = await self.manager.request_approval(sid, "question", "Claude asks you", {"questions": inp.get("questions"),
                                                                                         "tool": name})
            ans = r.get("answer") or r.get("decision")
            # The answer reaches Claude as the tool's result message.
            return PermissionResultDeny(message=f"The director answered: {ans}", interrupt=False)
        r = await self.manager.request_approval(sid, "tool", f"{name}: {_summary(name, inp)}",
                                                {"tool": name, "input": _trim(inp), "agent": "claude"})
        d = r["decision"]
        if d in ("accept", "acceptForSession", "approve"):
            if d == "acceptForSession" and name not in NO_SESSION_ALLOW:
                rt.get("allow", set()).add(name)
            return PermissionResultAllow(updated_input=inp)
        msg = "The director declined this." + (f" Their note: {r['answer']}" if r.get("answer") else "")
        return PermissionResultDeny(message=msg, interrupt=d == "cancel")


def _summary(name: str, inp: dict) -> str:
    inp = inp or {}
    for k in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt"):
        if inp.get(k):
            return str(inp[k]).replace("\n", " ")[:200]
    return json.dumps(inp, default=str)[:200]


def _trim(inp, n: int = 4000):
    s = json.dumps(inp, default=str)
    return inp if len(s) <= n else {"truncated": s[:n]}


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return "" if content is None else str(content)
