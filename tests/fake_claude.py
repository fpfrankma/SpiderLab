"""A stand-in for the Claude Agent SDK's ClaudeSDKClient: connect, query, receive_messages, interrupt, emitting the
SDK's own message types and calling can_use_tool like the real client. Used by the tests (tests/test_mc.py) and by
tools/simlab.py, which serves Spider Lab with simulated providers.

Turn behaviour depends on the message text:
    "edit"        asks to use the Edit tool (an approval in Spider Lab), then reports whether it was allowed
    "slow"        waits until interrupted (or 2 s)
    "limit"       reports the five-hour window rejected (the plan's limit)
    "background"  starts a background task that finishes after the turn, then continues by itself
"""
from __future__ import annotations

import asyncio

from claude_agent_sdk import (AssistantMessage, RateLimitEvent, ResultMessage, StreamEvent, SystemMessage, TextBlock,
                              ToolResultBlock, ToolUseBlock, UserMessage)
from claude_agent_sdk.types import RateLimitInfo, TaskNotificationMessage, TaskStartedMessage


class FakeClaude:
    """Behaves like ClaudeSDKClient for the provider: connect, query, receive_messages, interrupt."""
    api_key_source = "none"

    def __init__(self, options):
        self.options = options
        self.q: asyncio.Queue = asyncio.Queue()
        self.interrupted = False

    @property
    def sid(self):  # like Claude Code: a resumed session keeps its ID
        return getattr(self.options, "resume", None) or "claude-sess-1"

    async def connect(self):
        await self.q.put(SystemMessage(subtype="init", data={"session_id": self.sid, "model": "claude-test",
                                                             "apiKeySource": self.api_key_source}))

    async def query(self, text):
        asyncio.create_task(self._turn(text))

    async def _turn(self, text):
        await asyncio.sleep(0.05)
        if "edit" in text:
            await self.q.put(AssistantMessage(content=[ToolUseBlock(id="tu1", name="Edit",
                                                                    input={"file_path": "notes.md", "new_string": "x"})],
                                              model="claude-test"))
            r = await self.options.can_use_tool("Edit", {"file_path": "notes.md"}, None)
            await self.q.put(UserMessage(content=[ToolResultBlock(tool_use_id="tu1", content="edited",
                                                                  is_error=r.behavior != "allow")]))
        if "slow" in text:
            for _ in range(100):
                if self.interrupted:
                    break
                await asyncio.sleep(0.02)
        if "limit" in text:
            await self.q.put(RateLimitEvent(rate_limit_info=RateLimitInfo(status="rejected", resets_at=4102444800,
                                                                          rate_limit_type="five_hour", utilization=1.0),
                                            uuid="u", session_id="claude-sess-1"))
        if "background" in text:  # start a background task that ends after the turn, then pick up by itself
            await self.q.put(TaskStartedMessage(subtype="task_started", data={}, task_id="bg1", description="watch the job",
                                                uuid="t", session_id=self.sid))
            asyncio.create_task(self._finish_background())
        reply = self.reply(text)
        for i in range(0, len(reply), 10):
            await self.q.put(StreamEvent(uuid=f"e{i}", session_id="claude-sess-1",
                                         event={"type": "content_block_delta", "index": 0,
                                                "delta": {"type": "text_delta", "text": reply[i:i + 10]}}))
        await self.q.put(AssistantMessage(content=[TextBlock(text=reply)], model="claude-test"))
        await self.q.put(ResultMessage(subtype="error_during_execution" if self.interrupted else "success",
                                       duration_ms=50, duration_api_ms=40, is_error=False, num_turns=1,
                                       session_id=self.sid, total_cost_usd=0.01,
                                       usage={"input_tokens": 10, "output_tokens": 5}))
        self.interrupted = False

    def reply(self, text: str) -> str:
        """The turn's final message (tools/simlab.py answers checks with a verdict here)."""
        return f"Claude heard: {text[:50]}"

    async def _finish_background(self):
        await asyncio.sleep(0.4)
        await self.q.put(TaskNotificationMessage(subtype="task_notification", data={}, task_id="bg1", status="completed",
                                                 output_file="", summary="job done", uuid="n", session_id=self.sid))
        await self.q.put(AssistantMessage(content=[TextBlock(text="The job finished; continuing.")], model="claude-test"))
        await self.q.put(ResultMessage(subtype="success", duration_ms=5, duration_api_ms=4, is_error=False, num_turns=1,
                                       session_id=self.sid, total_cost_usd=0, usage={}))

    async def receive_messages(self):
        while True:
            m = await self.q.get()
            if m is None:  # (a test's) the CLI process exited: the SDK's stream just ends
                return
            yield m

    async def interrupt(self):
        self.interrupted = True

    async def disconnect(self):
        pass
