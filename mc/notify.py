"""What reaches the director's phone, and when: decisions, discoveries and issues, as short pushes (see push.py).

Spider Lab already sees each event; this decides which are worth a buzz:
  * decision: a new open item in a lab's inbox, or a publication record turning `ready` for the director to publish;
  * discovery: a claim (or a question without a claim table) reaching `reviewed` or higher in a lab's registry;
  * issue: a session stopping with an error, a plan's limit reached, the disk below the launch gate, the farm's
    coordinator not answering.
A push names the lab and what happened (for a claim: its id and new standing), never research content: tapping it
opens the page that holds the detail. Bursts merge into one push (at most one per `gap_minutes`, issues sooner);
during quiet hours only issues go through and the rest wait for the morning. Each kind can be switched off.
"""
from __future__ import annotations

import shutil
import time
from datetime import datetime

from . import push
from .labs import STANDING

KINDS = ("decision", "discovery", "issue")
TITLES = {"decision": "Decision waiting", "discovery": "Discovery", "issue": "Issue"}
DEFAULTS = {"decision": True, "discovery": True, "issue": True, "quiet": "23:00-07:00", "gap_minutes": 5}
NOTABLE = STANDING.index("reviewed")  # a claim reaching reviewed or beyond is a discovery
RANKED = STANDING[:STANDING.index("external") + 1]  # refuted and superseded aren't a step up
WATCH_EVERY = 110  # seconds between looks at the registries and the machine
# VAPID's contact claim: generic, never the director's address. Not a ".invalid" domain: Apple refuses those as BadJwtToken,
# so until 2026-11-29 no push ever reached an iPhone (checked against Apple with a throwaway key: .invalid refused, this
# accepted).
SUBJECT = "mailto:notifications@example.com"


def in_quiet(spec: str, when: float) -> bool:
    """Whether a local time falls in "HH:MM-HH:MM" (it may wrap midnight); an empty or broken spec is never quiet."""
    try:
        a, b = [int(x.split(":")[0]) * 60 + int(x.split(":")[1]) for x in str(spec).split("-")]
    except (ValueError, IndexError):
        return False
    t = datetime.fromtimestamp(when)
    m = t.hour * 60 + t.minute
    return a <= m < b if a <= b else (m >= a or m < b)


class Notifier:
    def __init__(self, cfg, db, sender=None):
        self.cfg, self.db = cfg, db
        self.sender = sender or push.send  # tests pass a stand-in for the push service
        self._vapid = None
        self._watched = 0.0

    @property
    def vapid(self) -> push.Vapid:
        if self._vapid is None:
            self._vapid = push.Vapid(self.cfg.dir, (self.cfg.get("notify") or {}).get("vapid_subject") or SUBJECT)
        return self._vapid

    # ---- settings and devices ------------------------------------------------------------------
    def settings(self) -> dict:
        return {**DEFAULTS, **(self.db.get_state("notify_settings", {}) or {})}

    def set_settings(self, d: dict) -> dict:
        s = self.settings()
        for k in KINDS:
            if k in d:
                s[k] = bool(d[k])
        if "quiet" in d:
            q = str(d["quiet"] or "").strip()
            if q and not (len(q.split("-")) == 2 and all(":" in x for x in q.split("-"))):
                raise ValueError("quiet hours look like 23:00-07:00 (or empty for none)")
            s["quiet"] = q
        if "gap_minutes" in d:
            s["gap_minutes"] = max(1, min(120, int(d["gap_minutes"] or DEFAULTS["gap_minutes"])))
        self.db.set_state("notify_settings", {k: s[k] for k in DEFAULTS})
        return s

    def subscriptions(self) -> list[dict]:
        return self.db.get_state("push_subs", []) or []

    def subscribe(self, sub: dict, ua: str = "") -> dict:
        ep, keys = str((sub or {}).get("endpoint") or ""), (sub or {}).get("keys") or {}
        if not ep.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
            raise ValueError("not a push subscription (it needs an https endpoint and its keys)")
        subs = [s for s in self.subscriptions() if s["endpoint"] != ep]
        subs.append({"endpoint": ep, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}, "ua": str(ua)[:160], "added": time.time()})
        self.db.set_state("push_subs", subs)
        return self.status()

    def unsubscribe(self, endpoint: str) -> dict:
        self.db.set_state("push_subs", [s for s in self.subscriptions() if s["endpoint"] != endpoint])
        return self.status()

    def status(self) -> dict:
        return {"key": self.vapid.public_key, "settings": self.settings(),
                "devices": [{"endpoint": s["endpoint"], "ua": s.get("ua", ""), "added": s.get("added")} for s in self.subscriptions()],
                "pending": len(self.db.get_state("notify_pending", []) or []), "last": self.db.get_state("notify_last", 0),
                "results": (self.db.get_state("notify_results", []) or [])[-12:]}

    def deliver(self, msg: dict) -> dict:
        """Send one push to every subscribed device now. Each push gets its own tag, so it alerts instead of silently
        replacing an earlier one of its kind still in Notification Center (2026-11-29: pushes felt like they never came).
        Records what each push service answered (the Notifications panel shows it; until 2026-11-29 nothing kept it), and
        forgets a subscription the service calls gone (404/410). Returns {device: status}, a device being its push host and
        the end of its endpoint (two iPhones share web.push.apple.com: keyed by host alone, they counted as one)."""
        msg = {**msg, "tag": f"{msg.get('tag') or 'spiderlab'}-{int(time.time() * 1000)}"}
        out, keep, log = {}, [], self.db.get_state("notify_results", []) or []
        for sub in self.subscriptions():
            code = self.sender(sub, msg, self.vapid, urgency="high")
            host = sub["endpoint"].split("/")[2]
            out[f"{host} …{sub['endpoint'][-6:]}"] = code
            log.append({"ts": time.time(), "host": host, "device": sub["endpoint"][-6:], "added": sub.get("added"),
                        "what": str(msg.get("title") or "")[:40], "code": code,
                        **({"error": push.LAST_ERROR.pop(host, "")} if not 200 <= code < 300 else {})})
            if code not in (404, 410):
                keep.append(sub)
        self.db.set_state("push_subs", keep)
        self.db.set_state("notify_results", log[-50:])
        return out

    # ---- events --------------------------------------------------------------------------------
    def add(self, kind: str, text: str, url: str = "/", key: str | None = None) -> bool:
        """Queue a push (it goes out with the next flush). Nothing queues while no device is subscribed or the kind is
        off; a `key` already pushed in the last six hours is skipped."""
        if kind not in KINDS or not self.settings().get(kind) or not self.subscriptions():
            return False
        now = time.time()
        sent = {k: t for k, t in (self.db.get_state("notify_keys", {}) or {}).items() if now - t < 6 * 3600}
        pending = self.db.get_state("notify_pending", []) or []
        if key and (key in sent or any(p.get("key") == key for p in pending)):
            return False
        self.db.set_state("notify_pending", (pending + [{"kind": kind, "text": text, "url": url, "key": key, "ts": now}])[-50:])
        return True

    def _lab(self, pid: str | None) -> str:
        return str(((self.cfg.projects or {}).get(pid) or {}).get("name") or pid or "Spider Lab")

    def session_error(self, s: dict):
        """A session stopped with an error (Manager.emit calls this)."""
        self.add("issue", f"{self._lab(s.get('project'))}: a session stopped with an error", f"/#s={s['id']}", key=f"error:{s['id']}")

    def watch(self, labs, manager=None, force: bool = False):
        """Look at each lab's registry and at the machine, and queue what changed since the last look. The first look at a
        lab only records where it stands, so subscribing (or a restart) doesn't replay its history."""
        now = time.time()
        if not force and now - self._watched < WATCH_EVERY:
            return
        self._watched = now
        seen = self.db.get_state("notify_seen", {}) or {}
        for pid in list(self.cfg.projects or {}):
            if not labs.spec(pid):
                continue
            try:
                snap = labs.snapshot(pid)
            except Exception:  # noqa: BLE001 - a registry that can't be read now is looked at next time
                continue
            if not snap:
                continue
            inbox = sorted({str(i["title"]).strip().lower() for i in snap.get("inbox") or [] if i.get("status") == "open"})
            cur = {"inbox": inbox, "claims": dict(snap.get("claims") or {}), "pubs": dict(snap.get("publications") or {})}
            old, name = seen.get(pid), self._lab(pid)
            if old is not None:
                for t in [t for t in inbox if t not in set(old.get("inbox") or [])]:
                    self.add("decision", f"{name}: a new decision is waiting", f"/#lab={pid}", key=f"inbox:{pid}:{t}")
                for slug, st in cur["pubs"].items():
                    if st == "ready" and (old.get("pubs") or {}).get(slug) != "ready":
                        self.add("decision", f"{name}: a release is ready for your review", f"/#lab={pid}", key=f"pub:{pid}:{slug}")
                for c, st in cur["claims"].items():
                    was = (old.get("claims") or {}).get(c)
                    r, r0 = (RANKED.index(st) if st in RANKED else -1), (RANKED.index(was) if was in RANKED else -1)
                    if r >= NOTABLE and r > r0:
                        qid, _, cid = c.partition(":")
                        self.add("discovery", f"{name}: {qid} {cid} is now {st}", f"/#lab={pid}", key=f"claim:{pid}:{c}:{st}")
            seen[pid] = cur
        self.db.set_state("notify_seen", seen)
        self._issues(manager)

    def _issues(self, manager):
        """Conditions that hold while they last: pushed once when they start, again only after they clear."""
        flags, now_on = self.db.get_state("notify_flags", {}) or {}, {}
        farm = self.db.usage().get("farm") or {}
        now_on["farm"] = bool(farm.get("configured") and farm.get("ok") is False)
        from .core import DISK_NEED, Blocked
        need = manager.gate_value("disk_gb") if manager and hasattr(manager, "gate_value") else DISK_NEED
        try:
            now_on["disk"] = shutil.disk_usage(self.cfg.dir).free / 1e9 < need
        except OSError:
            now_on["disk"] = False
        for p in ("claude", "codex"):
            try:
                if manager:
                    manager.monitor.check(p)
                now_on[f"plan:{p}"] = False
            except Blocked:
                now_on[f"plan:{p}"] = True
        texts = {"farm": ("The farm's coordinator isn't answering", "/#view=usage"),
                 "disk": (f"The disk is below {need:g} GB free: lab steps are on hold", "/#view=usage"),
                 "plan:claude": ("The Claude plan's limit is reached: new turns wait for the reset", "/#view=usage"),
                 "plan:codex": ("The ChatGPT plan's Codex limit is reached: new turns wait for the reset", "/#view=usage")}
        for k, on in now_on.items():
            if on and not flags.get(k):
                self.add("issue", texts[k][0], texts[k][1], key=f"cond:{k}:{int(time.time() // 3600)}")
        self.db.set_state("notify_flags", now_on)

    # ---- sending -------------------------------------------------------------------------------
    def compose(self, items: list[dict]) -> dict:
        if len(items) == 1:
            i = items[0]
            return {"title": TITLES[i["kind"]], "body": i["text"], "url": i["url"], "tag": i["kind"]}
        urls = {i["url"] for i in items}
        lines = [f"{TITLES[i['kind']]}: {i['text']}" for i in items[:4]] + ([f"and {len(items) - 4} more"] if len(items) > 4 else [])
        return {"title": f"Spider Lab: {len(items)} updates", "body": "\n".join(lines), "url": urls.pop() if len(urls) == 1 else "/",
                "tag": "updates"}

    def flush(self, now: float | None = None) -> int:
        """Send what's waiting, merged into one push, when the gap since the last one allows (an issue waits at most a
        minute; quiet hours hold everything else). Returns the devices it reached."""
        now = now or time.time()
        pending, subs = self.db.get_state("notify_pending", []) or [], self.subscriptions()
        if not pending or not subs:
            return 0
        s = self.settings()
        ready = [p for p in pending if p["kind"] == "issue" or not in_quiet(s.get("quiet") or "", now)]
        if not ready:
            return 0
        since = now - float(self.db.get_state("notify_last", 0) or 0)
        if since < 60 * int(s.get("gap_minutes") or 5) and not (any(p["kind"] == "issue" for p in ready) and since >= 60):
            return 0
        msg = self.compose(ready)
        # always "high" (deliver): Apple holds "normal" Web Pushes for a moment the phone is awake anyway (in practice,
        # while the app is open), so decisions and discoveries only arrived on opening it (2026-11-28). Pushes are already
        # merged and spaced (gap_minutes) and held in quiet hours, so this doesn't make them more frequent.
        reached = sum(1 for c in self.deliver(msg).values() if 200 <= c < 300)
        keys = {k: t for k, t in (self.db.get_state("notify_keys", {}) or {}).items() if now - t < 86400}
        keys.update({p["key"]: now for p in ready if p.get("key")})
        self.db.set_state("notify_keys", keys)
        self.db.set_state("notify_pending", [p for p in pending if p not in ready])
        self.db.set_state("notify_last", now)
        return reached

    def tick(self, labs, manager=None) -> int:
        self.watch(labs, manager)
        return self.flush()

    def login_link(self, url: str) -> dict:
        """A one-time login link to every registered device, now (web.login_link): it works once, within 10 minutes."""
        return self.deliver({"title": "Spider Lab login", "url": url, "tag": "login",
                             "body": "Tap to log in on this device (works once, for 10 minutes). If you didn't ask for it, ignore it."})

    def test(self) -> dict:
        """A push to every subscribed device now, outside the gap and quiet hours: the director's check that it works."""
        if not self.subscriptions():
            raise ValueError("no device is subscribed yet: turn notifications on from the phone first")
        out = self.deliver({"title": "Spider Lab", "body": "Notifications work on this device.", "url": "/", "tag": "test"})
        if not out:
            raise ValueError("no device is subscribed yet: turn notifications on from the phone first")
        return {"sent": out}
