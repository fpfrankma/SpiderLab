"""Manual handoff sessions, for anything with no programmatic access: an ordinary ChatGPT chat (with
its own memory, files, deep research), a Claude app conversation, or any model not offered through
Codex or Claude Code.

The session behaves like the others in the dashboard. Each message you write is turned into a
paste-ready prompt (the project's overview and memory, the conversation so far, the new message);
you copy it into the app, then paste the reply back. The reply is recorded like any agent's answer,
so it can be remembered, handed to another session or verified by another agent.
"""
from __future__ import annotations


class ManualProvider:
    name = "manual"
    can_steer = True  # nothing runs: every message is a new handoff

    def __init__(self, cfg, projects):
        self.cfg, self.projects = cfg, projects
        self.manager = None

    def status(self) -> dict:
        return {"ok": True, "detail": "copy a prompt into another app, paste the reply back",
                "targets": self.cfg.provider("manual").get("targets") or ["ChatGPT app"]}

    async def start(self, s: dict, prompt: str):
        self._handoff(s, prompt, first=True)

    async def send(self, s: dict, text: str):
        self._handoff(s, text, first=False)

    def _handoff(self, s: dict, text: str, first: bool):
        m = self.manager
        if first:
            ctx = self.projects.context(s.get("project"))
            prompt = (f"{ctx}\n\n# Your task\n\n{text}\n\n"
                      "When you answer, state what you verified and how, and what you did not.")
        else:
            history = [e for e in m.db.events(s["id"]) if e["kind"] in ("user", "assistant")][:-1][-6:]
            recap = "\n\n".join(f"[{'me' if e['kind'] == 'user' else 'you'}] {e['data'].get('text', '')[:3000]}"
                                for e in history)
            prompt = (f"(Continuing our conversation. If this chat already has the earlier messages, ignore the recap.)\n\n"
                      f"# Recap\n\n{recap}\n\n# My next message\n\n{text}")
        m.emit(s["id"], "handoff", {"prompt": prompt, "target": s.get("target") or "ChatGPT app",
                                    "text": f"Prompt ready to paste into {s.get('target') or 'the app'}."})
        m.set_status(s["id"], "idle")

    def paste(self, s: dict, text: str):
        m = self.manager
        m.emit(s["id"], "assistant", {"text": text.strip(), "pasted": True})
        m.emit(s["id"], "turn", {"status": "completed", "manual": True})

    async def interrupt(self, s: dict):
        return None

    async def close(self, s: dict):
        return None
