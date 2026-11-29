"""Usage and compute: the plans' limits as the providers report them, the machine, and the farm.

The usage guard is how Spider Lab keeps to "no incremental charges":
  * Claude Code reports rate-limit state in its stream (status allowed / allowed_warning / rejected,
    each window's utilization and reset time, and the state of pay-as-you-go overage), and its own
    `/usage` command reports the week's use between sessions. When the plan's limit is
    reached, new Claude turns are refused until the reset, instead of spilling into extra usage.
  * Codex reports the ChatGPT plan's windows (used percent, reset time) and any purchased credits.
    When a window is exhausted, new Codex turns are refused until the reset rather than drawing on
    credits (providers.codex.allow_credits: false).
Nothing here estimates or reads anything the providers don't report themselves.
"""
from __future__ import annotations

import json
import os
import shutil
import time
import urllib.request
from pathlib import Path

from .core import Blocked


class Monitor:
    def __init__(self, cfg, db):
        self.cfg, self.db = cfg, db
        self.manager = None

    # ---- the guard ---------------------------------------------------------------------------
    def check(self, provider: str):
        """Raise Blocked if a new turn for this provider would exceed the plan."""
        u = self.db.usage().get(provider)
        if not u:
            return
        now = time.time()
        if provider == "claude":
            info = u.get("info") or {}
            if info.get("status") == "rejected" and (not info.get("resets_at") or info["resets_at"] > now):
                when = time.strftime("%H:%M", time.localtime(info["resets_at"])) if info.get("resets_at") else "the reset"
                raise Blocked(f"Claude plan limit reached ({info.get('rate_limit_type') or 'usage'}); "
                              f"new turns wait until {when} so nothing spills into extra usage")
        if provider == "codex":
            for w in _codex_windows(u):
                if w["usedPercent"] >= 100 and (not w.get("resetsAt") or w["resetsAt"] > now):
                    if not self.cfg.provider("codex").get("allow_credits"):
                        when = time.strftime("%H:%M", time.localtime(w["resetsAt"])) if w.get("resetsAt") else "the reset"
                        raise Blocked(f"ChatGPT plan's Codex limit reached ({w['label']}); new turns wait until {when} "
                                      "rather than drawing on credits")
            if u.get("reached") and not self.cfg.provider("codex").get("allow_credits"):
                raise Blocked(f"Codex reports {u['reached']}; new turns are held")

    def claude_rate_limit(self, info: dict):
        prev = (self.db.usage().get("claude") or {}).get("info") or {}
        now = time.time()
        # an event can report fewer windows than the last one: keep the others until they reset
        windows = {k: v for k, v in (prev.get("windows") or {}).items() if not v.get("resets_at") or v["resets_at"] > now}
        windows.update({k: {**v, "read": now} for k, v in (info.get("windows") or {}).items()})
        info = {**info, "windows": windows} if windows else {k: v for k, v in info.items() if k != "windows"}
        self.db.set_usage("claude", {"info": info})
        self._publish()
        if info.get("status") != prev.get("status") and self.manager and info.get("status") in ("allowed_warning", "rejected"):
            self.manager.hub.publish({"type": "notice", "level": "warn" if info["status"] == "allowed_warning" else "bad",
                                      "text": f"Claude plan usage: {info['status'].replace('_', ' ')}"
                                              + (f" ({round(100 * info['utilization'])}% used)" if info.get("utilization") is not None else "")})

    def claude_week(self, utilization: float):
        """The week's use from `/usage`, between the sessions' own reports. The reset comes from the last event (the
        command prints it only as text); a weekly window that has reset since moves on by whole weeks."""
        now = time.time()
        info = dict((self.db.usage().get("claude") or {}).get("info") or {})
        windows = dict(info.get("windows") or {})
        w = dict(windows.get("seven_day") or {})
        resets = w.get("resets_at") or (info.get("resets_at") if info.get("rate_limit_type") == "seven_day" else None)
        while resets and resets <= now:
            resets += 7 * 86400
        w.update(utilization=utilization, read=now, source="usage", **({"resets_at": resets} if resets else {}))
        windows["seven_day"] = w
        info["windows"] = windows
        if info.get("rate_limit_type") == "seven_day":
            info["utilization"] = utilization
            info["resets_at"] = resets or info.get("resets_at")
        self.db.set_usage("claude", {**(self.db.usage().get("claude") or {}), "info": info})
        self._publish()

    def claude_week_read(self) -> float:
        """When the week's use was last read, by either route (0: never)."""
        info = (self.db.usage().get("claude") or {}).get("info") or {}
        return float(((info.get("windows") or {}).get("seven_day") or {}).get("read") or 0)

    def codex_rate_limits(self, snapshot: dict, by_id: dict | None = None):
        windows = []
        for label, w in (("primary", snapshot.get("primary")), ("secondary", snapshot.get("secondary"))):
            if w:
                windows.append({"label": _window_label(w, label), **w})
        data = {"windows": windows, "plan": snapshot.get("planType"), "credits": snapshot.get("credits"),
                "reached": snapshot.get("rateLimitReachedType"), "spendControlReached": snapshot.get("spendControlReached")}
        if by_id:
            data["by_limit"] = {k: {"windows": [{"label": _window_label(w, lab), **w} for lab, w in
                                                (("primary", v.get("primary")), ("secondary", v.get("secondary"))) if w]}
                                for k, v in by_id.items() if v}
        self.db.set_usage("codex", data)
        self._publish()

    def _publish(self):
        if self.manager:
            self.manager.hub.publish({"type": "usage", "usage": self.summary()})

    def summary(self) -> dict:
        u = self.db.usage()
        out = {k: v for k, v in u.items() if not k.startswith("repo:")}
        tokens: dict = {}
        for s in self.db.sessions(include_archived=True):
            us = s.get("usage") or {}
            t = tokens.setdefault(s["provider"], {"sessions": 0, "input": 0, "output": 0, "turns": 0})
            t["sessions"] += 1
            t["input"] += int(us.get("input_tokens") or 0)
            t["output"] += int(us.get("output_tokens") or 0)
            t["turns"] += int(us.get("turns") or 0)
        out["tokens"] = tokens
        out["blocked"] = {}
        for p in ("claude", "codex"):
            try:
                self.check(p)
            except Blocked as e:
                out["blocked"][p] = str(e)
        return out

    # ---- the machine ---------------------------------------------------------------------------
    def host(self) -> dict:
        out = {"cpus": os.cpu_count()}
        try:
            out["load"] = [round(x, 2) for x in os.getloadavg()]
        except (OSError, AttributeError):
            pass
        try:
            mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
            kb = lambda k: int(mem[k].strip().split()[0])  # noqa: E731
            out["mem_total_gb"] = round(kb("MemTotal") / 1048576, 1)
            out["mem_available_gb"] = round(kb("MemAvailable") / 1048576, 1)
        except (OSError, KeyError, ValueError):
            pass
        du = shutil.disk_usage(self.cfg.dir)
        out["disk_free_gb"] = round(du.free / 1e9, 1)
        out["disk_total_gb"] = round(du.total / 1e9, 1)
        return out

    # ---- the compute farm (read-only: one GET of its status) ---------------------------------
    def farm_endpoint(self) -> tuple[str, str] | None:
        f = self.cfg["farm"]
        server, token = f.get("server"), None
        src = f.get("token_from")
        if src:
            p = Path(src).expanduser()
            if p.exists():
                try:
                    c = json.loads(p.read_text(encoding="utf-8"))
                    server, token = server or c.get("server"), c.get("token")
                except (OSError, json.JSONDecodeError):
                    pass
        if not server or not token:
            return None
        return (server if server.startswith("http") else "http://" + server).rstrip("/"), token

    def poll_farm(self) -> dict:
        ep = self.farm_endpoint()
        if not ep:
            return {"configured": False}
        req = urllib.request.Request(ep[0] + "/api/status", headers={"Authorization": f"Bearer {ep[1]}"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                d = json.loads(r.read().decode("utf-8"))
            data = {"configured": True, "ok": True, "polled": time.time(),
                    "workers": [{"name": w.get("name"), "job": w.get("job"), "note": w.get("note"),
                                 "seen": round(w.get("seen") or 0), "cpus": (w.get("info") or {}).get("cpus")}
                                for w in d.get("workers", [])],
                    "batches": [{"id": b.get("id"), "name": b.get("name"), "state": b.get("state"),
                                 "total": sum((b.get("counts") or {}).values()), **(b.get("counts") or {})}
                                for b in d.get("batches", [])]}
        except Exception as e:  # noqa: BLE001
            prev = self.db.usage().get("farm") or {}
            data = {**prev, "configured": True, "ok": False, "error": str(e)[:200], "polled": time.time()}
        self.db.set_usage("farm", data)
        self._publish()
        return data


def _codex_windows(u: dict) -> list[dict]:
    out = list(u.get("windows") or [])
    for v in (u.get("by_limit") or {}).values():
        out += v.get("windows") or []
    return [w for w in out if isinstance(w.get("usedPercent"), (int, float))]


def _window_label(w: dict, fallback: str) -> str:
    m = w.get("windowDurationMins")
    if not m:
        return fallback
    return f"{m // 60} h" if m < 1440 * 2 else f"{round(m / 1440)} d"
