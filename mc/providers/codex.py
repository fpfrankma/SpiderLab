"""Codex sessions (and the ChatGPT models Codex offers: Sol, Astra, Luna, Terra, ...) through the
official Codex app-server, on the director's own ChatGPT sign-in.

`codex app-server` is the JSON-RPC interface (newline-delimited JSON over stdio) that Codex's own
rich clients use. One app-server process serves every Codex session; each session is a thread.
It uses the sign-in made with `codex login` on this machine (ChatGPT plan usage). Spider Lab
checks `account/read` and only runs threads when the account type is "chatgpt": an API-key account
would bill the API. It never calls the login or token methods and never sees credentials; a
server request to refresh tokens is refused.

The model list comes from `model/list` with the director's account, so the dashboard offers exactly
the models Codex itself offers. A model being listed is not proof the plan includes it; a turn on a
model the plan lacks fails visibly.

    send a message                   turn/start (idle) or turn/steer (mid-turn)
    live text and tool activity      item/agentMessage/delta, item/started, item/completed
    approvals                        item/commandExecution|fileChange/requestApproval, item/tool/requestUserInput
    interrupt / pause                turn/interrupt
    resume after restart             thread/resume
    plan usage                       account/rateLimits/read, account/rateLimits/updated
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import itertools
import json
import os
import shutil
import subprocess
import time

from .. import agent_tools
from ..config import agent_env


class RPCError(Exception):
    pass


class StartTimeout(RuntimeError):
    """The app-server didn't answer in time. The core counts these for the provider (see Manager.start_trouble)."""


SLOW_START = 300  # seconds to wait for thread/start, thread/resume and turn/start before giving up


class AppServer:
    """One `codex app-server` child process and its JSON-RPC traffic."""

    def __init__(self, exe: str, on_notify, on_request, on_exit=None):
        self.exe, self.on_notify, self.on_request = exe, on_notify, on_request
        # Called (with this server) when its output stream ends or breaks while the server is in use: the process died,
        # or the reader can't go on. Not called after stop(), which is a shutdown on purpose.
        self.on_exit = on_exit
        self.closed = False  # its reader has stopped: nothing it sends is read any more, so it can't be used
        self.proc = None
        self.ids = itertools.count(1)
        self.pending: dict[int, asyncio.Future] = {}
        self.ready = asyncio.Event()
        self.stderr_tail: list[str] = []

    async def start(self):
        env, _ = agent_env()
        self.proc = await asyncio.create_subprocess_exec(
            self.exe, "app-server", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env, limit=64 * 1024 * 1024)
        asyncio.create_task(self._read())
        asyncio.create_task(self._read_err())
        r = await self.request("initialize", {"clientInfo": {"name": "mission_control", "title": "Spider Lab",
                                                             "version": "0.2.0"},
                                              # experimental: lets threads carry Spider Lab's own tools (dynamicTools)
                                              "capabilities": {"experimentalApi": True}})
        await self.notify("initialized")
        self.ready.set()
        return r

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None and not self.closed

    async def _write(self, obj: dict):
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, params=None, timeout: float | None = None):
        # starting a thread or a turn can be slow on a busy machine; giving up early leaves a thread Spider Lab lost
        timeout = timeout or (SLOW_START if method in ("thread/start", "thread/resume", "turn/start") else 120)
        i = next(self.ids)
        fut = asyncio.get_running_loop().create_future()
        msg = {"method": method, "id": i}
        if params is not None:
            msg["params"] = params
        try:
            self.pending[i] = fut
            await self._write(msg)
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:  # (its message is empty: say what happened)
            raise StartTimeout(f"Codex didn't answer {method} within {int(timeout)} s") from None
        finally:
            self.pending.pop(i, None)

    async def notify(self, method: str, params=None):
        await self._write({"method": method, **({"params": params} if params is not None else {})})

    async def respond(self, rid, result=None, error: str | None = None):
        await self._write({"id": rid, "error": {"code": -32000, "message": error}} if error else {"id": rid, "result": result})

    async def _read(self):
        try:
            while True:
                line = await self.proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:  # not JSON, or not UTF-8 (UnicodeDecodeError is a ValueError too): skipped
                    continue
                if not isinstance(msg, dict):  # JSON, but not a JSON-RPC message
                    continue
                if "method" in msg and "id" not in msg:  # a notification: awaited here, so they're handled in order
                    try:
                        await self.on_notify(msg["method"], msg.get("params") or {})
                    except Exception:  # noqa: BLE001 - one bad notification never stops the stream
                        import traceback
                        traceback.print_exc()
                    continue
                try:
                    self._dispatch(msg)
                except Exception:  # noqa: BLE001 - one malformed message never stops the stream
                    import traceback
                    traceback.print_exc()
        except Exception:  # noqa: BLE001 - the pipe itself broke (e.g. a line over the limit): the server is unusable
            import traceback
            traceback.print_exc()
        finally:
            self.closed = True
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(RPCError("codex app-server exited: " + " | ".join(self.stderr_tail[-3:])))
            if self.on_exit:
                try:
                    self.on_exit(self)
                except Exception:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()

    def _dispatch(self, msg: dict):
        """A response (to its pending request), or a request from the server (handled in its own task)."""
        if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
            fut = self.pending.get(msg["id"])
            if fut and not fut.done():
                if "error" in msg:
                    err = msg["error"]
                    fut.set_exception(RPCError((err.get("message") if isinstance(err, dict) else str(err)) or "error"))
                else:
                    fut.set_result(msg.get("result"))
        elif "method" in msg and "id" in msg:
            asyncio.create_task(self.on_request(msg["id"], msg["method"], msg.get("params") or {}))

    async def _read_err(self):
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                break
            self.stderr_tail = (self.stderr_tail + [line.decode(errors="replace").strip()])[-20:]

    async def stop(self):
        self.on_exit = None  # a shutdown on purpose: its sessions aren't cut off (recover() resumes them after a restart)
        if self.proc is not None and self.proc.returncode is None:
            self.proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.proc.wait(), 10)
        if self.proc is not None:
            with contextlib.suppress(Exception):
                self.proc.stdin.close()


class CodexProvider:
    name = "codex"
    can_steer = True  # follow-ups mid-turn go in with turn/steer

    def __init__(self, cfg, projects):
        self.cfg, self.projects = cfg, projects
        self.manager = None
        self.server: AppServer | None = None
        self._lock = asyncio.Lock()
        self.threads: dict[str, str] = {}  # thread id -> session id
        self.turns: dict[str, str] = {}    # session id -> active turn id
        self.finished: collections.deque = collections.deque(maxlen=200)  # recently completed turn ids
        self.turn_done: dict[str, asyncio.Event] = {}
        self.loaded: set[str] = set()      # thread ids loaded in this app-server
        self.account: dict | None = None
        self.models: list[dict] = []
        self.error: str | None = None
        self._exe: tuple = (0.0, None, None)  # when, the cli_path looked up, what it found

    # ---- availability ------------------------------------------------------------------------
    def exe(self) -> str | None:
        """The codex CLI, looked up on PATH at most every 30 seconds (and again whenever cli_path changes)."""
        path = self.cfg.provider("codex").get("cli_path") or "codex"
        t, key, found = self._exe
        if key != path or time.time() - t > 30:
            found = shutil.which(path)
            self._exe = (time.time(), path, found)
        return found

    def status(self) -> dict:
        c = self.cfg.provider("codex")
        if not c.get("enabled", True):
            return {"ok": False, "detail": "disabled in config.json"}
        if not self.exe():
            return {"ok": False, "detail": "the codex CLI isn't installed on this machine"}
        if self.error:
            return {"ok": False, "detail": self.error}
        acct = (self.account or {}).get("account") or {}
        return {"ok": acct.get("type") == "chatgpt" or self.account is None,
                "detail": (f"ChatGPT {acct.get('planType', '')} plan" if acct.get("type") == "chatgpt" else
                           "connects on first use"),
                "models": [m["id"] for m in self.models if not m.get("hidden")] or ([c["model"]] if c.get("model") else []),
                "model_info": [{"id": m["id"], "name": m["displayName"], "description": m["description"],
                                "default": m.get("isDefault")} for m in self.models if not m.get("hidden")],
                "modes": ["workspace-write", "read-only"]}

    async def ensure(self) -> AppServer:
        async with self._lock:
            if self.server and self.server.alive:
                return self.server
            exe = self.exe()
            if not exe:
                raise RuntimeError("the codex CLI isn't installed on this machine")
            if self.server is not None:  # a dead one nobody let go of yet: cut its turns off first
                self._cut_off(self._take(self.server), "The Codex app-server stopped: this turn was cut off")
            srv = self.server = AppServer(exe, self._notify, self._request, self._server_exited)
            self.loaded.clear()
            await srv.start()
            self.account = await srv.request("account/read", {})
            acct = (self.account or {}).get("account")
            if not acct:
                self.error = "Codex isn't signed in. On this machine run `codex login` and choose ChatGPT sign-in."
                raise RuntimeError(self.error)
            if acct.get("type") != "chatgpt":
                self.error = (f"Codex is signed in with {acct.get('type')}, which isn't the ChatGPT plan. Spider Lab "
                              "only runs Codex on a ChatGPT sign-in, so nothing is billed per use.")
                raise RuntimeError(self.error)
            self.error = None
            with contextlib.suppress(Exception):
                self.models = (await srv.request("model/list", {"limit": 100}))["data"]
            await self.refresh_limits()
            return srv

    async def restart(self, why: str) -> list[str]:
        """Stop the app-server and everything it started, so the next request starts a fresh one (Manager._start_failed
        calls this when sessions keep failing to start). A session whose turn was running is cut off: it's marked
        errored with the reason, so the work queue picks its step up again. Returns those sessions."""
        async with self._lock:
            srv = self.server
            cut = self._take(srv)
            if srv:
                await self._kill(srv)
        return self._cut_off(cut, f"Spider Lab restarted its Codex connection ({why}): this turn was cut off")

    def _server_exited(self, srv: AppServer):
        """The app-server's stream ended while it was in use (it crashed, was killed, or its output broke). Until
        2026-11-29 nothing noticed: its sessions stayed "running" and their steps were never picked up again. All of it
        happens here, before anything else runs, so no request can reach the dead server in between."""
        if srv is not self.server or self.manager is None:
            return  # already let go of (a restart, a shutdown, a newer server)
        tail = " | ".join(srv.stderr_tail[-2:])
        self._cut_off(self._take(srv), "The Codex app-server stopped" + (f" ({tail[:300]})" if tail else "") + ": this turn was cut off")
        self.manager._spawn(self._kill(srv))  # its output broke but the process (and its helpers) may still run

    def _take(self, srv: AppServer | None) -> list[str]:
        """Let go of the current app-server: nothing reaches it any more. The sessions whose turns it was running."""
        if srv is not None:
            srv.on_exit = None
        self.server = None
        cut = list(self.turns)
        self.turns.clear()
        self.loaded.clear()
        return cut

    async def _kill(self, srv: AppServer):
        if srv.proc is None:
            return
        if srv.proc.returncode is None:
            if os.name == "nt":  # its helpers (one per thread) die with it, not left behind
                await asyncio.to_thread(subprocess.run, ["taskkill", "/T", "/F", "/PID", str(srv.proc.pid)], capture_output=True)
            else:
                srv.proc.kill()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(srv.proc.wait(), 10)
        with contextlib.suppress(Exception):  # its last open pipe: closing it lets asyncio release the process's handles
            srv.proc.stdin.close()

    def _cut_off(self, cut: list[str], text: str) -> list[str]:
        """Sessions whose turn was cut off: an error each (so the work queue picks their steps up again), with their
        pending approvals cancelled and anyone waiting on the turn released."""
        for sid in cut:
            self.turn_done.setdefault(sid, asyncio.Event()).set()
            self.manager.cancel_approvals(sid, "the Codex connection was lost")
            self.manager.emit(sid, "error", {"text": text})
            self.manager.set_status(sid, "error")
        return cut

    async def refresh_limits(self):
        if not (self.server and self.server.alive):
            return
        with contextlib.suppress(Exception):
            r = await self.server.request("account/rateLimits/read")
            self.manager.monitor.codex_rate_limits(r.get("rateLimits") or {}, r.get("rateLimitsByLimitId"))

    # ---- lifecycle ---------------------------------------------------------------------------
    def _thread_params(self, s: dict) -> dict:
        c = self.cfg.provider("codex")
        safe = ("read-only", "workspace-write")
        sandbox = s.get("mode") if s.get("mode") in safe else c.get("sandbox") if c.get("sandbox") in safe else "workspace-write"
        advisor = s.get("relation") == "advisor"  # the director's advisor: read-only, with its own tools (mc/advisor.py)
        if advisor:
            sandbox = "read-only"
        policy = c.get("approval_policy") if c.get("approval_policy") in ("on-request", "untrusted") else "on-request"
        # Approvals stay on; Codex's own reviewer answers them unless config.json says "user".
        reviewer = c.get("approvals_reviewer") if c.get("approvals_reviewer") in ("auto_review", "user") else "auto_review"
        # A worktree's commits and fetches write to its clone's .git, which sits outside the workspace.
        git_dir = self.cfg.dir / "repos" / s["repo"] / ".git" if s.get("repo") else None
        return {"cwd": s.get("cwd"), "model": s.get("model") or c.get("model") or None,
                "approvalPolicy": policy, "sandbox": sandbox,  # never "never", never full access
                "approvalsReviewer": reviewer,
                "config": {"sandbox_workspace_write.writable_roots": [str(git_dir)]} if git_dir and git_dir.is_dir() else None,
                "dynamicTools": agent_tools.codex_specs(advisor=advisor),
                "developerInstructions": self.projects.context(s.get("project"), s.get("cwd"), s.get("branch"), s.get("repo"),
                                                               sid=s.get("id"), tools=True, relation=s.get("relation"))}

    async def start(self, s: dict, prompt: str):
        srv = await self.ensure()
        r = await srv.request("thread/start", self._thread_params(s))
        tid = r["thread"]["id"]
        self.threads[tid] = s["id"]
        self.loaded.add(tid)
        self.manager.update(s["id"], ref=tid, model=r.get("model") or s.get("model"))
        if r.get("reasoningEffort"):  # the effort this attempt ran at (the model's default unless set): research records
            self.manager.emit(s["id"], "system", {"text": f"Reasoning effort: {r['reasoningEffort']}.",
                                                  "reasoning_effort": r["reasoningEffort"]})
        await self._turn(s["id"], tid, prompt)

    async def send(self, s: dict, text: str):
        srv = await self.ensure()
        tid = s.get("ref")
        if not tid:
            raise RuntimeError("this Codex session never started a thread")
        if tid not in self.loaded:
            p = self._thread_params(s)
            p.pop("developerInstructions", None)  # resuming keeps the thread's own instructions and tools
            p.pop("dynamicTools", None)
            await srv.request("thread/resume", {"threadId": tid, "excludeTurns": True, **{k: v for k, v in p.items() if v}})
            self.threads[tid] = s["id"]
            self.loaded.add(tid)
            self.manager.emit(s["id"], "system", {"text": "Resumed the Codex thread."})
        active = self.turns.get(s["id"])
        if active:
            await srv.request("turn/steer", {"threadId": tid, "expectedTurnId": active, "input": [_text(text)]})
        else:
            await self._turn(s["id"], tid, text)

    async def _turn(self, sid: str, tid: str, text: str):
        self.manager.set_status(sid, "running")
        if not self.server:
            raise RuntimeError("the Codex app-server stopped")
        r = await self.server.request("turn/start", {"threadId": tid, "input": [_text(text)]})
        turn = (r or {}).get("turn") or {}
        # A quick turn can complete before this reply is handled: never mark a finished turn active again.
        if turn.get("id") and turn["id"] not in self.finished:
            self.turns[sid] = turn["id"]

    async def interrupt(self, s: dict):
        """Interrupt the running turn and wait until Codex reports it ended, so nothing sent next
        lands in a turn that is going away."""
        t = self.turns.get(s["id"])
        if t and self.server and self.server.alive:
            done = self.turn_done.setdefault(s["id"], asyncio.Event())
            done.clear()
            await self.server.request("turn/interrupt", {"threadId": s["ref"], "turnId": t})
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(done.wait(), 15)

    async def close(self, s: dict):
        await self.interrupt(s)
        tid = s.get("ref")
        if tid and self.server and self.server.alive:
            with contextlib.suppress(Exception):
                await self.server.request("thread/unsubscribe", {"threadId": tid})
        self.loaded.discard(tid)
        self.turns.pop(s["id"], None)

    # ---- the stream --------------------------------------------------------------------------
    async def _notify(self, method: str, p: dict):
        m = self.manager
        if method == "account/rateLimits/updated":
            m.monitor.codex_rate_limits(p.get("rateLimits") or {})
            return
        sid = self.threads.get(p.get("threadId", ""))
        if not sid:
            return
        if method == "turn/started":
            self.turns[sid] = (p.get("turn") or {}).get("id")
            m.set_status(sid, "running")
        elif method == "item/agentMessage/delta":
            m.emit(sid, "delta", {"item": p.get("itemId"), "text": p.get("delta", "")}, store=False)
        elif method == "item/started":
            it = p.get("item") or {}
            ev = _tool_event(it, "started")
            if ev:
                m.emit(sid, "tool", ev)
        elif method == "item/completed":
            it = p.get("item") or {}
            t = it.get("type")
            if t == "agentMessage":
                if (it.get("text") or "").strip():
                    m.emit(sid, "assistant", {"text": it["text"], "item": it.get("id")})
            elif t == "reasoning":
                txt = "\n".join(it.get("summary") or [])
                if txt.strip():
                    m.emit(sid, "reasoning", {"text": txt[:4000]})
            else:
                ev = _tool_event(it, "completed")
                if ev:
                    m.emit(sid, "tool", ev)
        elif method == "thread/tokenUsage/updated":
            tot = ((p.get("tokenUsage") or {}).get("total")) or {}
            prev = (m.db.session(sid) or {}).get("usage") or {}
            m.update(sid, usage={**prev, "input_tokens": tot.get("inputTokens", 0), "output_tokens": tot.get("outputTokens", 0),
                                 "context_window": (p.get("tokenUsage") or {}).get("modelContextWindow")})
        elif method == "turn/completed":
            turn = p.get("turn") or {}
            self.turns.pop(sid, None)
            if turn.get("id"):
                self.finished.append(turn["id"])
            self.turn_done.setdefault(sid, asyncio.Event()).set()
            prev = (m.db.session(sid) or {}).get("usage") or {}
            m.update(sid, usage={**prev, "turns": int(prev.get("turns", 0)) + 1})
            err = (turn.get("error") or {}).get("message")
            m.emit(sid, "turn", {"status": turn.get("status"), "duration_ms": turn.get("durationMs"), "error": err})
            s = m.db.session(sid) or {}
            if s.get("status") not in ("paused", "ended"):
                m.set_status(sid, "idle")
            asyncio.create_task(self.refresh_limits())
            # Its own task, never awaited here: turn_ended may send this session's queued follow-up (turn/start), and the
            # reply to that request is read by this very loop. Awaited inline, every Codex request waited out its
            # timeout behind it, so no session could start (2026-11-28 23:00-23:35)
            m._spawn(m.turn_ended(sid))
        elif method == "error" and not p.get("willRetry"):
            m.emit(sid, "error", {"text": ((p.get("error") or {}).get("message")) or "Codex reported an error"})
        elif method == "model/rerouted":
            m.emit(sid, "system", {"text": f"Codex rerouted the model: {json.dumps(p)[:300]}"})

    async def _request(self, rid, method: str, p: dict):
        """Requests from the app-server to us: approvals and questions go to the director."""
        srv = self.server
        sid = self.threads.get(p.get("threadId", ""))
        try:
            if method == "item/commandExecution/requestApproval" and sid:
                r = await self.manager.request_approval(sid, "command", f"Run: {p.get('command') or '(command)'}",
                                                        {"command": p.get("command"), "cwd": p.get("cwd"),
                                                         "reason": p.get("reason"), "agent": "codex"})
                await srv.respond(rid, {"decision": _decision(r["decision"])})
            elif method == "item/fileChange/requestApproval" and sid:
                r = await self.manager.request_approval(sid, "files", "Apply file changes" +
                                                        (f": {p['reason']}" if p.get("reason") else ""),
                                                        {"reason": p.get("reason"), "grantRoot": p.get("grantRoot"),
                                                         "agent": "codex"})
                await srv.respond(rid, {"decision": _decision(r["decision"])})
            elif method == "item/tool/requestUserInput" and sid:
                qs = p.get("questions") or []
                r = await self.manager.request_approval(sid, "question", "Codex asks you",
                                                        {"questions": [{"id": q["id"], "header": q.get("header"),
                                                                        "question": q.get("question"),
                                                                        "options": [o.get("label") if isinstance(o, dict) else o
                                                                                    for o in (q.get("options") or [])]}
                                                                       for q in qs if not q.get("isSecret")],
                                                         "agent": "codex"})
                ans = r.get("answer") or r.get("decision") or ""
                await srv.respond(rid, {"answers": {q["id"]: {"answers": [ans]} for q in qs if not q.get("isSecret")}})
            elif method == "item/tool/call" and sid:  # one of Spider Lab's own tools (agent_tools; the advisor's for it)
                try:
                    run = agent_tools.runner(self.manager, sid)
                    text, ok = run(self.manager, sid, p.get("tool", ""), p.get("arguments") or {}), True
                except (ValueError, KeyError, TypeError) as e:
                    text, ok = f"Error: {e}", False
                await srv.respond(rid, {"contentItems": [{"type": "inputText", "text": text}], "success": ok})
            elif method == "account/chatgptAuthTokens/refresh":
                await srv.respond(rid, error="Spider Lab does not handle credentials")
            else:
                if sid:
                    self.manager.emit(sid, "system", {"text": f"Codex asked for '{method}', which Spider Lab "
                                                              "doesn't support yet; it was declined."})
                await srv.respond(rid, error=f"{method} is not supported by this client")
        except Exception as e:  # noqa: BLE001
            with contextlib.suppress(Exception):
                await srv.respond(rid, error=str(e))


def _text(t: str) -> dict:
    return {"type": "text", "text": t, "text_elements": []}


def _decision(d: str) -> str:
    return {"accept": "accept", "approve": "accept", "acceptForSession": "acceptForSession",
            "decline": "decline", "deny": "decline", "cancel": "cancel"}.get(d, "decline")


def _tool_event(it: dict, phase: str) -> dict | None:
    t = it.get("type")
    status = it.get("status") if phase == "completed" else "started"
    status = {"inProgress": "started", "completed": "completed", "failed": "failed", "declined": "declined"}.get(status, status)
    if t == "commandExecution":
        ev = {"item": it["id"], "name": "shell", "status": status, "summary": (it.get("command") or "")[:300]}
        if phase == "completed":
            ev.update(output=(it.get("aggregatedOutput") or "")[-6000:], exit=it.get("exitCode"))
        return ev
    if t == "fileChange":
        ch = it.get("changes") or []
        ev = {"item": it["id"], "name": "edit", "status": status,
              "summary": ", ".join(c.get("path", "") for c in ch)[:300] or "file changes"}
        if phase == "completed":
            ev["output"] = "\n".join(c.get("diff", "") for c in ch)[:12000]
        return ev
    if t == "mcpToolCall":
        ev = {"item": it["id"], "name": f"{it.get('server')}.{it.get('tool')}", "status": status,
              "summary": json.dumps(it.get("arguments"), default=str)[:300]}
        if phase == "completed":
            ev["output"] = json.dumps(it.get("result") or it.get("error"), default=str)[:6000]
        return ev
    if t == "webSearch":
        return {"item": it.get("id"), "name": "web search", "status": status, "summary": (it.get("query") or "")[:300]}
    if t in ("dynamicToolCall", "collabAgentToolCall"):
        return {"item": it.get("id"), "name": it.get("tool") or t, "status": status,
                "summary": json.dumps(it.get("arguments") or it.get("prompt"), default=str)[:300]}
    return None
