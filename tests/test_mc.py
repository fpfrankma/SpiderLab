"""End-to-end tests with stand-ins for both providers: a fake `codex app-server` speaking the real
JSON-RPC protocol (tests/fake_codex.py) and a fake Claude SDK client that emits the SDK's own
message types and calls can_use_tool. Run:

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from claude_agent_sdk import (AssistantMessage, RateLimitEvent, ResultMessage, StreamEvent, SystemMessage,  # noqa: E402
                              TextBlock, ToolResultBlock, ToolUseBlock, UserMessage)
from claude_agent_sdk.types import RateLimitInfo, TaskNotificationMessage, TaskStartedMessage  # noqa: E402

from mc.__main__ import build  # noqa: E402
from mc.config import Config  # noqa: E402
from mc.core import Blocked, verdict_of  # noqa: E402
from mc.labs import claim_standing, leak_scan, split_brief  # noqa: E402
from mc.web import make_app  # noqa: E402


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
        reply = f"Claude heard: {text[:50]}"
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

    async def _finish_background(self):
        await asyncio.sleep(0.4)
        await self.q.put(TaskNotificationMessage(subtype="task_notification", data={}, task_id="bg1", status="completed",
                                                 output_file="", summary="job done", uuid="n", session_id=self.sid))
        await self.q.put(AssistantMessage(content=[TextBlock(text="The job finished; continuing.")], model="claude-test"))
        await self.q.put(ResultMessage(subtype="success", duration_ms=5, duration_api_ms=4, is_error=False, num_turns=1,
                                       session_id=self.sid, total_cost_usd=0, usage={}))

    async def receive_messages(self):
        while True:
            yield await self.q.get()

    async def interrupt(self):
        self.interrupted = True

    async def disconnect(self):
        pass


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


class MCTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        os.environ.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"),
                           "GIT_CONFIG_NOSYSTEM": "1"})
        (self.tmp / "gitconfig").write_text("[init]\n\tdefaultBranch = main\n[protocol \"file\"]\n\tallow = always\n")
        work = self.tmp / "proj"
        work.mkdir()
        git(work, "init", "-q", "-b", "main")
        (work / "README.md").write_text("hello\n")
        git(work, "add", "-A")
        git(work, "commit", "-qm", "init")
        git(self.tmp, "clone", "-q", "--bare", str(work), "proj.git")
        fake = self.tmp / "fake_codex"
        shutil.copy(ROOT / "tests" / "fake_codex.py", fake)
        fake.chmod(0o755)
        if os.name == "nt":  # Windows can't execute a script by its shebang: wrap it like npm wraps codex
            shutil.copy(ROOT / "tests" / "fake_codex.py", self.tmp / "fake_codex.py")
            fake = self.tmp / "fake_codex.cmd"
            fake.write_text(f'@"{sys.executable}" "{self.tmp / "fake_codex.py"}" %*\r\n')
        home = self.tmp / "home"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({
            "projects": {"lab": {"name": "Test Lab", "repos": ["proj"], "default_repo": "proj"}},
            "repos": {"proj": {"url": str(self.tmp / "proj.git"), "base": "main"}},
            "providers": {"codex": {"cli_path": str(fake)}}}))
        cfg = Config(home)
        (cfg.dir / "projects" / "lab").mkdir(exist_ok=True)
        (cfg.dir / "projects" / "lab" / "PROJECT.md").write_text("---\nphase: testing\n---\nA test project.\n")
        self.FakeClaude = type("FC", (FakeClaude,), {})
        self.ctx = build(cfg, claude_factory=self.FakeClaude)
        self.m = self.ctx.manager
        self.client = TestClient(TestServer(make_app(self.ctx)))
        await self.client.start_server()

    async def asyncTearDown(self):
        codex = self.m.providers["codex"]
        if codex.server:
            await codex.server.stop()
        await self.client.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def until(self, cond, timeout=10.0):
        end = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < end:
            v = cond()
            if v:
                return v
            await asyncio.sleep(0.02)
        self.fail("timed out waiting")

    def kinds(self, sid):
        return [(e["kind"], e["data"].get("status")) for e in self.ctx.db.events(sid)]

    def status(self, sid):
        return self.ctx.db.session(sid)["status"]

    # ---- the reviewer --------------------------------------------------------------------------
    async def test_reviewer_briefed_watches_and_suggests(self):
        t = (await self.m.create("codex", "plan the experiment", project="lab"))["id"]
        await self.until(lambda: self.status(t) == "idle")
        r = (await self.m.review([t], "codex", question="how is it going?"))["session"]
        rs = self.ctx.db.session(r)
        self.assertEqual((rs["relation"], rs["mode"], rs["parent"], rs["repo"]), ("review", "read-only", t, ""))
        brief = self.ctx.db.events(r)[0]["data"]
        self.assertIn("Fake Codex heard: plan the experiment", brief["text"])  # it has the chat's transcript
        self.assertEqual(brief["via"]["review"][0]["session"], t)
        await self.until(lambda: self.status(r) == "idle")
        suggestions = lambda: [e for e in self.ctx.db.events(t) if e["kind"] == "suggestion"]  # noqa: E731
        auto = lambda: [e for e in self.ctx.db.events(r) if e["kind"] == "user" and (e["data"].get("via") or {}).get("auto")]  # noqa: E731
        # a new turn in the watched chat reaches the reviewer; NOTHING stays quiet
        await self.m.send(t, "boring update")
        await self.until(lambda: len(auto()) == 1)
        await self.until(lambda: self.status(r) == "idle" and not self.ctx.db.session(r)["watch"].get("pending"))
        self.assertEqual(suggestions(), [])
        # anything else becomes a suggestion on the chat it is about
        await self.m.send(t, "found a gap in the proof")
        s = (await self.until(suggestions))[0]
        self.assertEqual(s["data"]["reviewer"], r)
        self.assertNotIn("boring", auto()[1]["data"]["text"])  # only what is new since the last update
        with self.assertRaises(ValueError):
            await self.m.review([r])  # reviewers never review reviewers, so watching can't loop
        self.m.set_watch(r, False)
        await self.m.send(t, "more work")
        await self.until(lambda: self.status(t) == "idle" and len(self.ctx.db.events(t)) > 0)
        await asyncio.sleep(0.3)
        self.assertEqual(len(auto()), 2)

    async def test_lab_registry_steward_and_decisions(self):
        labs = self.ctx.labs
        self.ctx.projects.clone("proj")
        self.assertFalse(labs.read("lab")["available"])  # no registry yet
        work = self.tmp / "labwork"
        git(self.tmp, "clone", "-q", str(self.tmp / "proj.git"), str(work))
        (work / "lab" / "questions").mkdir(parents=True)
        (work / "lab" / "glossary").mkdir()
        (work / "lab" / "briefings").mkdir()
        (work / "lab" / "LAB.md").write_text("---\nname: Test Lab\ndiscipline: mathematics\nobjective: Settle Q-001.\n"
                                             "stages: [discovery, proof, verification]\nteam:\n  - \"Sol: exploration\"\n---\nOverview.\n")
        (work / "lab" / "questions" / "Q-001.md").write_text(
            "---\nid: Q-001\ntitle: A bound\nfield: Graph theory\ndirection: Colouring\npriority: active\nstage: proof\n"
            "standing: written\nnovelty: VERIFIED-OPEN\nevidence:\n  - \"Proof | README.md\"\nterms: [outerplanar graph]\n---\n"
            "## Claims\nC1: Every planar $G$ has \\(\\chi(G) \\le 4\\).\n\n## Statement\nEvery graph $G$ has \\(\\chi(G) \\le 4\\).\n\n## Executive\nWe think it holds.\n\n"
            "## Our results\nC1 proved by discharging (SECRET-PROOF-MARKER).\n\n## History\n- 2026-11-26 opened\n")
        (work / "lab" / "questions" / "Q-002.md").write_text(
            "---\nid: Q-002\ntitle: A checked bound\npriority: backlog\nstanding: reviewed\nverified_by: Fable\n---\n"
            "## Claims\nC1: The bound is 29/9.\n\n## Claim standing\nC1: reviewed | verified_by: Fable adversarial audit\n\n"
            "## Verification\n- C1: adversarial audit by Fable, confirmed\n")
        (work / "lab" / "publications").mkdir()
        (work / "lab" / "publications" / "bound.md").write_text(
            "---\ntitle: A 29/9 bound\nkind: result\nclaims: [Q-002:C1]\nfiles: [README.md]\nnovelty_checked: 2026-11-27\nstatus: ready\n---\n"
            "## Public text\nWe show the bound is 29/9.\n\n## Post\nA new lower bound: 29/9.\n")
        (work / "lab" / "publications" / "early.md").write_text(
            "---\ntitle: Too early\nkind: result\nclaims: [Q-001:C1]\nstatus: ready\n---\n## Public text\nNot yet.\n")
        (work / "lab" / "glossary" / "outerplanar-graph.md").write_text("---\nterm: outerplanar graph\n---\n## Definition\nDrawn with all vertices outside.\n")
        (work / "lab" / "inbox.md").write_text("## [open] Verify Q-001 first?\nRecommend yes.\n\n## [decided 2026-11-25] Old\nDone.\n")
        (work / "lab" / "briefings" / "2026-11-26.md").write_text("## What changed\nA proof was written.\n")
        git(work, "add", "-A")
        git(work, "commit", "-qm", "lab")
        git(work, "push", "-q", "origin", "main")
        self.ctx.projects.clone("proj")
        d = labs.read("lab")
        self.assertTrue(d["available"])
        self.assertEqual(d["lab"]["stages"], ["discovery", "proof", "verification"])
        q = d["questions"][0]
        self.assertEqual((q["id"], q["standing"], q["sections"]["Executive"]), ("Q-001", "written", "We think it holds."))
        self.assertEqual([i["status"] for i in d["inbox"]], ["open", "decided"])
        self.assertEqual(d["briefing"]["date"], "2026-11-26")
        self.assertEqual(d["glossary"][0]["slug"], "outerplanar-graph")
        self.assertEqual(labs.file("lab", "README.md")["text"], "hello\n")  # evidence from the same repository
        with self.assertRaises(ValueError):
            labs.file("lab", "../secret")
        r = await self.client.get("/api/labs/lab", headers={"Authorization": f"Bearer {self.ctx.cfg.token()}"})
        self.assertEqual((await r.json())["questions"][0]["id"], "Q-001")
        # the steward: one per lab, a daily update that carries the lab's session digests
        worker = (await self.m.create("codex", "explore Q-001", project="lab"))["id"]
        await self.until(lambda: self.status(worker) == "idle")
        st = (await self.m.start_steward("lab", labs, "codex"))["session"]
        self.assertEqual((await self.m.start_steward("lab", labs, "codex"))["session"], st)
        await self.until(lambda: self.status(st) == "idle")
        self.assertIn("lab steward", self.ctx.db.events(st)[0]["data"]["text"])
        rules = self.m.providers["codex"]._thread_params(self.ctx.db.session(st))["developerInstructions"]
        self.assertIn("You are this lab's steward", rules)  # its own repository rules, not the generic "don't push"
        self.assertNotIn("Don't push, merge", rules)
        self.ctx.cfg.data["projects"]["lab"]["lab"] = False
        self.assertEqual(labs.list(), [])  # a project can stay out of the Lab view
        self.ctx.cfg.data["projects"]["lab"].pop("lab")
        rule = self.ctx.db.session(st)["wake"][0]
        self.assertEqual((rule["every"], rule["digest_project"]), (10080, "lab"))  # weekly briefings
        self.ctx.cfg.data["projects"]["lab"]["lab"] = {"steward_session": worker}  # a lab's main chat can be its steward
        self.assertEqual(self.m.steward_of("lab")["id"], worker)
        self.assertEqual((await self.m.start_steward("lab", labs, "codex"))["session"], worker)
        self.ctx.cfg.data["projects"]["lab"].pop("lab")
        self.assertEqual(self.m.steward_of("lab")["id"], st)
        await self.m.send(worker, "found a lemma")
        await self.until(lambda: self.status(worker) == "idle" and len(self.ctx.db.events(worker)) > 5)
        self.ctx.db.update_session(st, wake=[{**rule, "at": 1}])
        await self.m.check_wakes()
        daily = [e for e in self.ctx.db.events(st) if e["kind"] == "user"][-1]["data"]["text"]
        self.assertIn("found a lemma", daily)
        self.assertNotIn("[director] explore Q-001", daily)  # only what's new since the last update
        await self.until(lambda: self.status(st) == "idle")
        await self.m.decide("lab", labs, "Verify Q-001 first?", "Yes, Fable verifies blind.")
        # a decision the director can't answer as written goes back to be made plain (the item stays open)
        await self.m.clarify("lab", labs, "Verify Q-001 first?", "Which checker would run it?")
        ask = [e for e in self.ctx.db.events(st) if e["kind"] == "user"][-1]["data"]
        self.assertEqual(ask["via"], {"clarify": "Verify Q-001 first?"})
        self.assertIn("Which checker would run it?", ask["text"])
        self.assertIn("the one you recommend", ask["text"])
        # three verification modes, each seeing only what its method allows
        der = (await self.m.lab_check("lab", labs, "Q-001", "derivation", "codex"))["session"]
        brief = self.ctx.db.events(der)[0]["data"]["text"]
        self.assertIn("BLIND INDEPENDENT DERIVATION", brief)
        self.assertIn("C1: Every planar", brief)
        self.assertIn("Drawn with all vertices outside", "Drawn with all vertices outside")  # glossary terms not linked to Q-001's claims here
        self.assertNotIn("SECRET-PROOF-MARKER", brief)  # never the proof
        self.assertNotIn("README.md", brief)            # never the manuscript or evidence files
        self.assertEqual(self.ctx.db.session(der)["title"], "Blind derivation: Q-001")
        self.assertEqual(self.ctx.db.session(der)["repo"], "")  # an empty workspace, not the repository
        await self.until(lambda: self.status(der) == "idle")
        chk = (await self.m.lab_check("lab", labs, "Q-001", "audit", "codex"))["session"]
        brief = self.ctx.db.events(chk)[0]["data"]["text"]
        self.assertIn("ADVERSARIAL AUDIT", brief)
        self.assertIn("SECRET-PROOF-MARKER", brief)
        self.assertIn("README.md", brief)
        await self.until(lambda: self.ctx.db.session(chk)["verdict"] == "confirmed")
        await self.until(lambda: any("independent check of Q-001" in (e["data"].get("text") or "")
                                     for e in self.ctx.db.events(st) if e["kind"] == "user"))
        # a formalization's verdict is Spider Lab's kernel check, not what the agent says; its statement audit runs
        # on the other model family
        from unittest import mock
        passed = {"ok": True, "problems": [], "log": "", "entries": [{"claim": "Q-001:C1", "scope": "full", "theorem": "Lab.T",
                                                                       "module": "Lab.T", "ok": True, "axioms": ["propext"], "problems": []}]}
        with mock.patch("mc.core.formal.check", return_value=passed) as kc:
            fz = (await self.m.lab_check("lab", labs, "Q-001", "formalization", "codex"))["session"]
            self.assertIn("LEAN 4 FORMALIZATION", self.ctx.db.events(fz)[0]["data"]["text"])
            self.assertIn("under `lean/Lab/` (e.g. `Lab/Q001/...`)", self.ctx.db.events(fz)[0]["data"]["text"])  # lakefile's library, else Lab
            await self.until(lambda: self.ctx.db.session(fz)["verdict"] == "confirmed")
            self.assertTrue(kc.called)
        self.assertTrue(any("Kernel check: passed" in (e["data"].get("text") or "") for e in self.ctx.db.events(fz)))
        sa = (await self.m.lab_check("lab", labs, "Q-001", "statement", "codex"))["session"]
        self.assertEqual((self.ctx.db.session(sa)["provider"], self.ctx.db.session(sa)["title"]), ("claude", "Statement audit: Q-001"))
        self.assertEqual(self.m.launch_block("lab", "check", "Q-001", "codex", "statement", None, False)[1], "claude")
        with mock.patch("mc.core.formal.check", return_value={**passed, "ok": False, "entries": []}):
            fz2 = (await self.m.lab_check("lab", labs, "Q-001", "formalization", "codex"))["session"]
            await self.until(lambda: self.ctx.db.session(fz2)["verdict"] == "inconclusive")  # nothing registered: no verdict
        with self.assertRaises(ValueError):
            await self.m.lab_check("lab", labs, "Q-999")
        with self.assertRaises(ValueError):
            await self.m.lab_check("lab", labs, "Q-001", "vibes")
        # registry rules checked by code, including Spider Lab's own record of checks
        checks = [x for x in self.ctx.db.sessions() if x["relation"] == "verify" and x.get("verdict")]
        Path(self.ctx.db.session(worker)["cwd"], "notes.txt").write_text("unpushed\n")  # work GitHub doesn't have
        labs._stranded.clear()  # the Lab view caches this for two minutes
        issues = labs.audit("lab", checks)
        texts = " | ".join(f"{i['where']}: {i['text']}" for i in issues)
        self.assertIn("Q-001: active question without `next_milestone`", texts)
        self.assertIn("Q-001: direction without a Milestones section", texts)
        self.assertIn(f"check {chk}", texts)  # the audit's verdict isn't in the registry yet
        self.assertNotIn("evidence not found", texts)  # README.md resolves
        self.assertIn(f"unpushed: session {worker}: 1 uncommitted or untracked file", texts)
        self.assertIn("Q-001: claims without a `Claim standing` section", texts)
        self.assertEqual(claim_standing("- C1: reviewed | verified_by: Fable audit | evidence: a.md\nC2 - `written`"),
                         {"C1": ("reviewed", " | verified_by: Fable audit | evidence: a.md"), "C2": ("written", "")})
        # the token ledger records each increment of a session's use, and downloads as CSV
        u = self.ctx.db.session(worker).get("usage") or {}
        self.m.update(worker, usage={**u, "input_tokens": int(u.get("input_tokens") or 0) + 50, "output_tokens": int(u.get("output_tokens") or 0) + 5})
        row = self.ctx.db.ledger()[-1]
        self.assertEqual((row["session"], row["project"], row["input"], row["output"], row["kind"]), (worker, "lab", 50, 5, "turn"))
        r = await self.client.get("/api/usage/ledger?days=1&format=csv", headers={"Authorization": f"Bearer {self.ctx.cfg.token()}"})
        self.assertIn("date,lab,role,provider,model,target,kind,sessions,turns,input_tokens", await r.text())
        # publication: the gate is checked by code; only a ready, verified result goes to the public repository
        pubs = {p["slug"]: p for p in labs.read("lab")["publications"]}
        self.assertEqual(pubs["bound"]["gate"], [])
        self.assertTrue(any("publishing needs reviewed or better" in g for g in pubs["early"]["gate"]))
        self.assertTrue(any("no dated novelty check" in g for g in pubs["early"]["gate"]))
        with self.assertRaises(ValueError):
            await self.m.publish("lab", labs, "bound", True)  # no public repository configured yet
        public = self.tmp / "public.git"
        git(self.tmp, "init", "-q", "--bare", str(public))
        self.ctx.cfg.data["publish"] = {"url": str(public), "branch": "main"}
        with self.assertRaises(ValueError):
            await self.m.publish("lab", labs, "early", True)
        with self.assertRaises(ValueError):
            await self.m.publish("lab", labs, "bound", False)  # the director confirms the authors first
        r = await self.client.post("/api/labs/lab/publish", json={"slug": "bound", "authors_ok": True},
                                   headers={"Authorization": f"Bearer {self.ctx.cfg.token()}", "X-MC": "1"})
        self.assertEqual(r.status, 403)  # a script or agent with the token can't publish; only the director's browser
        # what goes public is byte for byte the blob the leak scan and the gate read, not a fresh read of some branch
        from unittest import mock
        import mc.core
        bound = next(p for p in labs.read("lab")["publications"] if p["slug"] == "bound")
        clone = self.ctx.cfg.dir / "repos" / "proj"
        self.assertEqual(bound["file_blobs"]["README.md"], git(clone, "rev-parse", "origin/main:README.md").strip())
        with mock.patch("mc.core.blob_bytes", wraps=mc.core.blob_bytes) as bb:
            out = await self.m.publish("lab", labs, "bound", True)
        self.assertEqual([c.args[1] for c in bb.call_args_list], [bound["file_blobs"]["README.md"]])
        readme = git(self.tmp, "--git-dir", str(public), "show", f"main:{out['folder']}/README.md")
        self.assertIn("We show the bound is 29/9.", readme)
        self.assertIn("verified by Fable adversarial audit", readme)
        await self.m.withdraw("lab", labs, "bound")  # one step takes it down again
        self.assertNotIn(out["folder"], git(self.tmp, "--git-dir", str(public), "ls-tree", "-r", "--name-only", "main"))
        self.ctx.cfg.data.pop("publish")
        leaks = " | ".join(leak_scan("Run C:\\Users\\user\\x with ghp_abcdefghijklmnopqrstuv123 from 100.64.12.34; see session 1126-a9e389 "
                                     "or mail me@example.org. Do not publish. Mentions unreleased-study.", ["unreleased-study"]))
        for what in ("key or token", "local file path", "private network", "session id", "email", "marked private", "private list"):
            self.assertIn(what, leaks)
        self.assertEqual(leak_scan("Every 4-cycle-free planar graph has fractional chromatic number at least 29/9.", []), [])
        # the compute desk: a reservation keeps the farm worker off the math cores; stopping a job leaves a STOP file
        jobdir = self.tmp / "mathjob"; jobdir.mkdir()
        self.ctx.cfg.data["compute"] = {"math_jobs": [{"name": "search", "dir": str(jobdir), "match": "no-such-process-xyz"}]}
        self.assertEqual(self.ctx.compute.act("reserve", 4)["reserve"], 4)
        self.assertLessEqual(self.ctx.compute.act("reserve", 99)["reserve"], 14)  # the farm always keeps two cores
        self.ctx.compute.act("job_stop", name="search")
        self.assertTrue((jobdir / "STOP").exists())
        r = await self.client.post("/api/compute", json={"action": "reserve", "n": 2}, headers={"Authorization": f"Bearer {self.ctx.cfg.token()}", "X-MC": "1"})
        self.assertEqual(r.status, 403)  # controls for real machines only from the director's browser
        self.ctx.compute.act("reserve", 0)
        self.ctx.cfg.data.pop("compute")
        # autopilot, whether or not the director is around: an idle session assigned to an active direction is nudged
        # to keep going; nothing else is started
        self.ctx.cfg.data["afk"] = {"every_hours": 0}
        self.ctx.db.update_session(worker, target="lab:lab:Q-001")
        await self.until(lambda: self.status(worker) == "idle")
        n = len(self.ctx.db.sessions())
        await self.m.check_autopilot(labs)
        nudge = [e for e in self.ctx.db.events(worker) if e["kind"] == "user"][-1]["data"]
        self.assertIn("Keep your assigned research moving", nudge["text"])
        self.assertEqual(len(self.ctx.db.sessions()), n)  # no session was started
        await self.until(lambda: self.status(worker) == "idle")
        # the work queue: the steward queues the plan's steps, the director orders them, Spider Lab starts them in order
        self.ctx.cfg.data["autopilot"] = {"labs": ["lab"], "max_per_day": 1, "max_concurrent": 1}
        with self.assertRaises(ValueError):
            self.m.queue_add("lab", labs, "task", "Q-002", "tighten it")  # a backlog question
        with self.assertRaises(ValueError):
            self.m.queue_from_steward(worker, labs, "task", "Q-001", "x")  # not the steward
        t1 = self.m.queue_from_steward(st, labs, "task", "Q-001", "check the base case", provider="codex")["queued"]
        c1 = self.m.queue_add("lab", labs, "check", "Q-001", "C1", mode="audit", by=st)
        self.assertEqual(self.m.queue_add("lab", labs, "task", "Q-001", "Check the base case")["id"], t1["id"])  # no duplicates
        self.m.queue_act("top", c1["id"])
        self.assertEqual([i["id"] for i in self.m.queue("lab")], [c1["id"], t1["id"]])
        self.m.queue_act("hold", c1["id"])
        # a direction with nothing moving: nothing running, nothing queued, no decision asked
        lab = {"available": True, "inbox": [], "questions": [{"id": "Q-009", "title": "Idle", "priority": "primary", "sections": {}}]}
        self.assertEqual([x["question"] for x in self.m.idle_directions("lab", lab)], ["Q-009"])
        lab["inbox"] = [{"status": "open", "title": "Reproduce Q-009 on Codex?", "body": ""}]
        self.assertEqual(self.m.idle_directions("lab", lab), [])  # it waits on a decision
        self.assertEqual(self.m.idle_directions("lab", {**d, "inbox": []}), [])  # Q-001 has steps queued
        # the weekly pace (100/7 a day): a plan ahead of its line waits; one behind it runs
        self.ctx.db.set_usage("codex", {"windows": [{"label": "7 d", "usedPercent": 60, "windowDurationMins": 10080, "resetsAt": time.time() + 5 * 86400}]})
        self.assertEqual(self.m.pace()["codex"]["state"], "over")
        q1 = d["questions"][0]
        self.assertIn("ahead of its even weekly line", self.m.launch_block("lab", "task", "Q-001", "codex", q=q1)[0])
        self.m.queue_act("hold", t1["id"])
        await self.m.dispatch(labs)
        self.assertEqual([i["status"] for i in self.m.queue("lab")], ["held", "held"])  # nothing starts while held
        self.m.queue_act("resume", t1["id"])
        self.ctx.db.set_usage("codex", {"windows": [{"label": "7 d", "usedPercent": 5, "windowDurationMins": 10080, "resetsAt": time.time() + 5 * 86400}]})
        self.assertIn("prefer it", self.m.pace_text())
        self.assertIsNone(self.m.launch_block("lab", "task", "Q-001", "codex", q=q1)[0])
        await self.m.dispatch(labs)
        started = self.m.queue("lab")[1]
        self.assertEqual(started["status"], "started")
        self.assertEqual(self.ctx.db.session(started["session"])["target"], "lab:lab:Q-001")
        self.assertIn("launches are used", self.m.launch_block("lab", "check", "Q-001", None, "audit", q=q1)[0])  # today's one is used
        # a finished task's committed work goes to GitHub as its own mc/<session> branch, and only from its own worktree
        sid = started["session"]
        await self.until(lambda: self.status(sid) == "idle")
        # a finished step hands back to the steward at once, to record and queue what comes next (no waiting for a check-in)
        handed = lambda: sum("A research task on Q-001 handed back" in (e["data"].get("text") or "") for e in self.ctx.db.events(st) if e["kind"] == "user")
        await self.until(lambda: handed() == 1)
        self.assertTrue(next(i for i in self.m.queue("lab") if i.get("session") == sid).get("finished"))
        self.assertIn("a few steps ahead", next(e for e in reversed(self.ctx.db.events(st)) if e["kind"] == "user")["data"]["text"])
        self.m.emit(sid, "user", {"text": "one more thing", "via": None})
        self.assertFalse(self.m._lab_task_done(self.ctx.db.session(sid)))  # the director talking with it: not handed back
        self.m.emit(sid, "user", {"text": "keep going", "via": {"nudge": True}})
        self.ctx.db.update_session(sid, wake=[{"id": "W-1", "text": "check the run", "at": time.time() + 600}])
        self.assertFalse(self.m._lab_task_done(self.ctx.db.session(sid)))  # waiting on its own job: hands back when it ends
        self.ctx.db.update_session(sid, wake=None)
        await self.until(lambda: self.status(st) == "idle" and not self.m.queues.get(st) and any(  # the steward answered the handback
            "heard: A research task on Q-001" in (e["data"].get("text") or "") for e in self.ctx.db.events(st) if e["kind"] == "assistant"))
        self.assertEqual(self.m.push_handoffs(labs), [])  # not working in Spider Lab's worktree for it: never pushed
        clone, wt = self.ctx.cfg.dir / "repos" / "proj", self.ctx.cfg.dir / "worktrees" / "proj" / sid
        if not (wt / ".git").exists():  # the fake providers here record no worktree: make the one Spider Lab would use
            git(clone, "worktree", "add", "-q", str(wt), f"mc/{sid}")
        self.ctx.db.update_session(sid, cwd=str(wt), branch=f"mc/{sid}")
        (wt / "audit.md").write_text("ok\n")
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", "audit")
        self.assertEqual(self.m.push_handoffs(labs), [sid])
        self.assertIn(f"mc/{sid}", git(self.tmp, "--git-dir", str(self.tmp / "proj.git"), "branch"))
        self.assertEqual(self.m.push_handoffs(labs), [])  # nothing new: nothing pushed
        # the road to publication: what still stands between a direction and a record the director publishes
        from mc.labs import publication_road
        road = publication_road("lab", d, self.ctx.db.sessions(), set())
        steps = " | ".join(x["text"] for x in road[0]["steps"])
        self.assertEqual((road[0]["question"], road[0]["eligible"], road[0]["ready"]), ("Q-001", [], False))
        self.assertIn("not independently checked yet: C1 (written)", steps)
        self.assertIn("no dated novelty check", steps)
        orig_checks = self.ctx.cfg.data.get("lab_checks")
        self.ctx.cfg.data["autopilot"] = {"labs": ["lab"], "max_per_day": 9, "max_concurrent": 9}
        self.ctx.cfg.data["lab_checks"] = {"audit": {"provider": "claude", "model": "claude-fable-5-1"}}
        log = self.ctx.db.get_state("autopilot_log", [])
        self.ctx.db.set_state("autopilot_log", log + [{"ts": time.time(), "pid": "other", "kind": "check", "qid": "Q-7", "session": "x", "model": "claude-fable-5-1"}])
        self.assertIn("Fable run is used", self.m.launch_block("lab", "check", "Q-001", None, "audit", q=q1)[0])  # one Fable run a day, across labs
        self.ctx.cfg.data["autopilot"]["fable_per_day"] = 0  # 0: no daily cap
        self.assertNotIn("Fable run", self.m.launch_block("lab", "check", "Q-001", None, "audit", q=q1)[0] or "")
        self.ctx.cfg.data["autopilot"].pop("fable_per_day")
        pace0 = self.ctx.cfg.data.get("pace")
        self.ctx.cfg.data["pace"] = {"unknown_daily": 1}
        self.ctx.db.set_state("autopilot_log", log + [{"ts": time.time(), "pid": "other", "kind": "task", "qid": "Q-7", "session": "y", "provider": "claude", "model": ""}])
        if self.m.pace().get("claude", {}).get("state") == "unknown":  # a plan that doesn't report weekly use: the labs share its launches
            self.assertIn("labs share 1 launch a day", self.m.launch_block("lab", "task", "Q-001", "claude", q=q1)[0])
            self.ctx.cfg.data["pace"] = {"unknown_daily": 0}  # 0: no daily cap
            self.assertNotIn("labs share", self.m.launch_block("lab", "task", "Q-001", "claude", q=q1)[0] or "")
            self.assertIn("no daily cap", self.m.pace_text())
        self.ctx.cfg.data.pop("pace") if pace0 is None else self.ctx.cfg.data.update(pace=pace0)
        self.ctx.db.set_state("autopilot_log", log)
        from unittest import mock
        from types import SimpleNamespace as NS
        with mock.patch("mc.core.shutil.disk_usage", return_value=NS(free=5e9)):
            self.assertIn("disk is nearly full", self.m.launch_block("lab", "task", "Q-001", "codex", q=q1)[0])
        self.ctx.cfg.data.pop("lab_checks") if orig_checks is None else self.ctx.cfg.data.update(lab_checks=orig_checks)
        self.assertIn("[held by the director]", self.m.queue_text("lab", d))
        r = await self.client.post("/api/labs/lab/work", json={"action": "remove", "id": c1["id"]},
                                   headers={"Authorization": f"Bearer {self.ctx.cfg.token()}", "X-MC": "1"})
        self.assertEqual(r.status, 403)  # the director's controls only from the director's browser
        r = await self.client.post(f"/api/sessions/{st}/launch", json={"kind": "task", "question": "Q-001", "text": "tighten the bound"},
                                   headers={"Authorization": f"Bearer {self.ctx.cfg.token()}", "X-MC": "1"})
        self.assertEqual((await r.json())["position"], 2)  # the steward's shell tool queues behind the held check
        self.assertNotIn("ChatGPT", self.m.starving("lab", d))  # ChatGPT has a step queued; only a plan with nothing queued counts
        # what a step mostly uses decides what it waits for: a CPU step waits on free cores, not on a plan's weekly line
        from types import SimpleNamespace
        real, busy = self.m.compute, {"available": True, "cpus": 16, "load": 99.0, "reserve": 2, "jobs": []}
        self.m.compute = SimpleNamespace(status=lambda max_age=0: busy)
        cpu = self.m.queue_add("lab", labs, "task", "Q-001", "run the certificate search", provider="codex", load="cpu")
        self.assertEqual(cpu["load"], "cpu")
        self.assertIn("CPU is busy", self.m.item_block("lab", cpu, q1)[0])
        self.assertIsNone(self.m.launch_block("lab", "task", "Q-001", "codex", q=q1)[0])  # a token step doesn't wait on the CPU
        busy["load"] = 20.0
        self.ctx.db.set_usage("codex", {"windows": [{"label": "7 d", "usedPercent": 60, "windowDurationMins": 10080, "resetsAt": time.time() + 5 * 86400}]})
        self.assertIsNone(self.m.item_block("lab", cpu, q1)[0])  # ChatGPT ahead of its line: a CPU step still starts
        self.assertIn("ahead", self.m.launch_block("lab", "task", "Q-001", "codex", q=q1)[0])  # a token step waits
        self.assertEqual(self.m.queue_act("load", cpu["id"], load="both")["load"], "both")
        self.assertIn("[tokens + CPU]", self.m.queue_text("lab", d))
        self.m.queue_act("remove", cpu["id"])
        self.assertIn("the CPU", self.m.starving("lab", d))  # free cores and nothing queued that uses them
        self.ctx.db.set_usage("codex", {"windows": [{"label": "7 d", "usedPercent": 5, "windowDurationMins": 10080, "resetsAt": time.time() + 5 * 86400}]})
        # the steward is asked to fill idle capacity; once it answers `STATUS: idle`, not again until something changes
        self.ctx.cfg.data["autopilot"]["every_hours"] = 0
        asks = lambda: sum(bool((e["data"].get("via") or {}).get("autopilot")) for e in self.ctx.db.recent_events(st, 0, 400, ("user",)))
        await self.until(lambda: self.status(st) == "idle")
        self.m.emit(sid, "assistant", {"text": "Base case checked." + chr(10) + "STATUS: done"})  # nothing left to nudge it about
        k = asks()
        last = lambda: next((e["data"].get("text") or "" for e in self.ctx.db.recent_events(st, 0, 1, ("assistant",))), "")
        await self.m.check_autopilot(labs)
        self.assertEqual(asks(), k + 1)
        await self.until(lambda: self.status(st) == "idle" and "heard: [The director checks in" in last())  # its answer to the nudge
        self.m.emit(st, "assistant", {"text": "Nothing the plan names can use it yet." + chr(10) + "STATUS: idle"})
        await self.m.check_autopilot(labs)
        self.assertEqual(asks(), k + 1)
        self.m.compute = real
        self.m.queue_act("remove", c1["id"])
        self.ctx.cfg.data.pop("autopilot")
        self.ctx.cfg.data.pop("afk")
        self.assertIn("inbox: Verify Q-001 first?: the director's brief doesn't say what we are trying to accomplish", texts)
        self.assertIn("inbox: Verify Q-001 first?: no `### Technical details` section", texts)
        brief, tech = split_brief("**What are we trying to accomplish?** A bound.\n\n### Technical details\nDischarging.")
        self.assertEqual((brief, tech), ("**What are we trying to accomplish?** A bound.", "Discharging."))
        # verdicts come only from the last line; a quoted VERDICT earlier doesn't count
        self.assertEqual(verdict_of("The author wrote VERDICT: confirmed.\nBut step 3 fails.\n\nVERDICT: problems found\n"), "problems found")
        self.assertEqual(verdict_of("Earlier: VERDICT: confirmed\nI could not finish."), "no verdict given")
        self.assertEqual(verdict_of("All checks pass.\nVERDICT: **confirmed**"), "confirmed")
        # research work starts from a question and stays linked to it
        inv = (await self.m.lab_investigate("lab", labs, "Q-001", "codex", task="Try discharging"))["session"]
        s = self.ctx.db.session(inv)
        self.assertEqual((s["relation"], s["target"], s["title"]), ("investigation", "lab:lab:Q-001", "Q-001: Try discharging"))
        self.assertIn("Open obligations", self.ctx.db.events(inv)[0]["data"]["text"])
        # lessons: one tutor session per lab, briefed from the registry, read-only
        tu = (await self.m.lab_lesson("lab", labs, "codex"))["session"]
        self.assertEqual(self.ctx.db.session(tu)["mode"], "read-only")
        self.assertIn("outerplanar graph", self.ctx.db.events(tu)[0]["data"]["text"])
        await self.until(lambda: self.status(tu) == "idle")
        self.assertEqual((await self.m.lab_lesson("lab", labs, "codex"))["session"], tu)
        self.assertTrue(any("Yes, Fable verifies blind." in (e["data"].get("text") or "") for e in self.ctx.db.events(st) if e["kind"] == "user"))

    async def test_work_lifecycle_scenarios(self):
        """The work queue end to end: a step from queueing to a resolution with evidence, steps that wait on other steps
        and on the director's decisions, interruptions (a crash, a restart) resumed without a second copy, a new session
        picking up an interrupted investigation, out-of-scope work refused, a failed check reopening finished work, and
        a steward with nothing authorized left saying so."""
        labs = self.ctx.labs
        self.ctx.projects.clone("proj")
        work = self.tmp / "lw"
        git(self.tmp, "clone", "-q", str(self.tmp / "proj.git"), str(work))
        (work / "lab" / "questions").mkdir(parents=True)
        (work / "lab" / "LAB.md").write_text("---\nname: Test Lab\nobjective: Settle Q-001.\n---\nOverview.\n")
        for qid, prio in (("Q-001", "primary"), ("Q-002", "secondary"), ("Q-003", "backlog")):
            (work / "lab" / "questions" / f"{qid}.md").write_text(
                f"---\nid: {qid}\ntitle: Question {qid}\npriority: {prio}\nstage: proof\nstanding: written\n---\n"
                "## Claims\nC1: It holds.\n\n## Statement\nIt holds.\n")
        inbox = "## [open] Which search bound for Q-002?\nRecommend 40.\n"
        (work / "lab" / "inbox.md").write_text(inbox)
        git(work, "add", "-A"); git(work, "commit", "-qm", "lab"); git(work, "push", "-q", "origin", "main")
        self.ctx.projects.clone("proj")
        d = labs.read("lab")
        st = (await self.m.start_steward("lab", labs, "codex"))["session"]
        await self.until(lambda: self.status(st) == "idle")
        self.ctx.cfg.data["autopilot"] = {"labs": ["lab"], "max_per_day": 50, "max_concurrent": 9}
        self.ctx.cfg.data["lab_checks"] = {"audit": {"provider": "codex"}}
        q = lambda: {i["id"]: i for i in self.m.queue("lab")}  # noqa: E731
        handbacks = lambda: [e["data"]["text"] for e in self.ctx.db.recent_events(st, 0, 400, ("user",)) if "handed back" in (e["data"].get("text") or "")]  # noqa: E731

        # out of scope: a backlog question, and an endless queue on one direction, are refused
        with self.assertRaises(ValueError):
            self.m.queue_from_steward(st, labs, "task", "Q-003", "explore it")
        with self.assertRaises(ValueError):
            self.m.queue_from_steward(st, labs, "task", "Q-002", "pick a bound", decision="no such question")

        # 1. inception to verified completion, and a check that waits for the task it checks
        t1 = self.m.queue_from_steward(st, labs, "task", "Q-001", "prove the base case", provider="codex",
                                       why="milestone 1", done_when="base case written and committed")["queued"]
        self.assertEqual(self.m.queue_from_steward(st, labs, "task", "Q-001", "Prove the base case")["queued"]["id"], t1["id"])  # idempotent
        c1 = self.m.queue_from_steward(st, labs, "check", "Q-001", "the base case", mode="audit", after=t1["id"])["queued"]
        # 4. a decision blocks only its own branch
        b1 = self.m.queue_from_steward(st, labs, "task", "Q-002", "run the search to the chosen bound", provider="codex",
                                       load="tokens", decision="search bound")["queued"]
        self.assertIn("waits on your decision", self.m.item_block("lab", b1, d["questions"][1], lab=d)[0])
        self.assertIn(f"waits for step {t1['id']}", self.m.item_block("lab", c1, d["questions"][0], lab=d)[0])
        for n in range(2):
            self.m.queue_from_steward(st, labs, "task", "Q-001", f"extra step {n}")
        with self.assertRaises(ValueError):  # five waiting on one direction: drift
            self.m.queue_from_steward(st, labs, "task", "Q-001", "yet another step")
        for i in list(q().values()):
            if i["text"].startswith("extra step"):
                self.m.queue_act("cancel", i["id"])
        self.assertEqual(q()[next(i for i in q() if q()[i]["text"] == "extra step 0")]["status"], "cancelled")  # kept, not deleted
        await self.m.dispatch(labs)
        self.assertEqual(q()[t1["id"]]["status"], "started")
        with self.assertRaises(ValueError):
            await self.m.start_item(t1["id"], labs)  # a step starts once
        s1 = q()[t1["id"]]["session"]
        self.assertIn("What counts as done: base case written", self.ctx.db.events(s1)[0]["data"]["text"])
        await self.until(lambda: q()[t1["id"]]["status"] == "review")  # it handed back: awaiting the steward, not done
        await self.until(lambda: any(f"queued step {t1['id']}" in x for x in handbacks()))
        await self.m.dispatch(labs)
        self.assertEqual(q()[c1["id"]]["status"], "queued")  # still waits: the task isn't done until it's resolved
        self.assertEqual(q()[b1["id"]]["status"], "queued")  # and the decision's branch waits too
        with self.assertRaises(ValueError):
            self.m.resolve_from_steward(st, t1["id"], "done", evidence="")  # stopping isn't done: evidence needed
        with self.assertRaises(ValueError):  # evidence that only looks like evidence: nothing by that name exists
            self.m.resolve_from_steward(st, t1["id"], "done", evidence="proof.md at abc1234")
        r = self.m.resolve_from_steward(st, t1["id"], "done", evidence=f"mc/{s1} (its session branch)", note="base case holds")
        self.assertEqual((r["status"], r["dependents"]), ("done", [c1["id"]]))
        self.assertEqual(self.m.resolve_from_steward(st, t1["id"], "done", evidence="abc1234")["status"], "done")  # idempotent
        await self.m.dispatch(labs)
        self.assertEqual(q()[c1["id"]]["status"], "started")
        await self.until(lambda: q()[c1["id"]]["status"] == "review")
        self.assertEqual(self.m.resolve_from_steward(st, c1["id"], "done", evidence="README.md")["status"], "done")  # on the base branch
        hist = [h["status"] for h in q()[t1["id"]]["history"]]
        self.assertEqual(hist, ["queued", "started", "review", "done"])

        # 9. a failed check reopens finished work: the step goes round again, picking up its earlier session
        r = self.m.resolve_from_steward(st, t1["id"], "reopen", note="the audit found a gap in case 2")
        self.assertEqual((r["status"], r["resumes"]), ("queued", s1))
        await self.m.dispatch(labs)
        s1b = q()[t1["id"]]["session"]
        self.assertNotEqual(s1b, s1)
        brief = self.ctx.db.events(s1b)[0]["data"]["text"]
        self.assertIn("# Picking up earlier work", brief)
        self.assertIn(f"continues session {s1}", brief)
        self.assertIn("the audit found a gap in case 2", brief)  # the step's history travels with it
        await self.until(lambda: q()[t1["id"]]["status"] == "review")
        self.m.resolve_from_steward(st, t1["id"], "failed", note="case 2 needs a new idea")  # the negative result is kept
        self.assertEqual(q()[t1["id"]]["outcome"]["note"], "case 2 needs a new idea")

        # 3 + 6. a crash mid-step: interrupted, then continued in a new session with the handoff (never a duplicate)
        t2 = self.m.queue_from_steward(st, labs, "task", "Q-001", "try a second approach", provider="codex")["queued"]
        await self.m.dispatch(labs)
        s2 = q()[t2["id"]]["session"]
        await self.until(lambda: q()[t2["id"]]["status"] == "review")
        items = self.ctx.db.get_state("work_queue", [])  # put it back to mid-step, then crash its session
        for i in items:
            if i["id"] == t2["id"]:
                i["status"] = "started"
        self.ctx.db.set_state("work_queue", items)
        self.ctx.db.update_session(s2, status="error")
        self.m.reconcile("lab", d)
        self.assertEqual(q()[t2["id"]]["status"], "interrupted")
        self.m.reconcile("lab", d)
        self.assertEqual((q()[t2["id"]]["status"], q()[t2["id"]]["resumes"]), ("queued", s2))  # a new session will continue it
        n = len(self.ctx.db.sessions())
        await self.m.dispatch(labs)
        self.assertEqual(len(self.ctx.db.sessions()), n + 1)  # exactly one new session
        self.assertIn(f"continues session {s2}", self.ctx.db.events(q()[t2["id"]]["session"])[0]["data"]["text"])
        await self.until(lambda: q()[t2["id"]]["status"] == "review")

        # 8. Spider Lab restarts with a step mid-turn: interrupted, resumed in the same session, not started again
        t3 = self.m.queue_from_steward(st, labs, "task", "Q-001", "tidy the write-up", provider="codex")["queued"]
        await self.m.dispatch(labs)
        s3 = q()[t3["id"]]["session"]
        await self.until(lambda: q()[t3["id"]]["status"] == "review")
        items = self.ctx.db.get_state("work_queue", [])
        for i in items:
            if i["id"] == t3["id"]:
                i["status"] = "started"
        self.ctx.db.set_state("work_queue", items)
        self.ctx.db.update_session(s3, status="running")
        self.m.recover()
        self.assertEqual((q()[t3["id"]]["status"], self.status(s3)), ("interrupted", "idle"))
        n = len(self.ctx.db.sessions())
        self.m.reconcile("lab", d)
        self.assertEqual((q()[t3["id"]]["status"], q()[t3["id"]]["attempts"]), ("started", 1))
        self.assertEqual(len(self.ctx.db.sessions()), n)  # the same session carries on
        await self.until(lambda: any("your step was interrupted" in (e["data"].get("text") or "")
                                     for e in self.ctx.db.recent_events(s3, 0, 50, ("user",))))
        await self.until(lambda: q()[t3["id"]]["status"] == "review")  # and hands back when it ends

        # 2. tokens run out while CPU work continues
        from types import SimpleNamespace
        real = self.m.compute
        self.m.compute = SimpleNamespace(status=lambda max_age=0: {"available": True, "cpus": 16, "load": 10.0, "reserve": 0, "jobs": []})
        pace = self.m.pace  # the fake Codex reports its own usage after every turn: pin the plan ahead of its line here
        self.m.pace = lambda: {**pace(), "codex": {"state": "over", "used": 70.0, "target": 40.0, "ahead": 30.0}}
        tok = self.m.queue_from_steward(st, labs, "task", "Q-001", "write the next section", provider="codex")["queued"]
        cpu = self.m.queue_from_steward(st, labs, "task", "Q-001", "run the certificate search", provider="codex", load="cpu")["queued"]
        self.assertIn("ahead of its even weekly line", self.m.item_block("lab", tok, d["questions"][0], lab=d)[0])
        await self.m.dispatch(labs)
        self.assertEqual((q()[tok["id"]]["status"], q()[cpu["id"]]["status"]), ("queued", "started"))
        self.m.pace = pace
        self.m.compute = real
        self.m.queue_act("cancel", tok["id"])

        # 5. the director's answer unblocks exactly the steps that waited on it, and a step blocked on it reopens
        await self.until(lambda: q()[cpu["id"]]["status"] == "review")
        self.m.resolve_from_steward(st, cpu["id"], "blocked", note="needs the bound", decision="search bound")
        await self.m.decide("lab", labs, "Which search bound for Q-002?", "Use 40.")
        told = next(t for t in (e["data"].get("text") or "" for e in self.ctx.db.recent_events(st, 0, 30, ("user",))) if "The director decided" in t)
        self.assertIn(f"step {b1['id']}", told)  # the steward hears which steps wait on it
        (work / "lab" / "inbox.md").write_text(inbox.replace("[open]", "[decided 2026-11-27]") + "Use 40.\n")
        git(work, "commit", "-qam", "decided"); git(work, "push", "-q", "origin", "main")
        self.ctx.projects.clone("proj")
        d = labs.read("lab")
        self.assertIsNone(self.m.step_waits("lab", q()[b1["id"]], d))
        self.m.reconcile("lab", d)
        self.assertEqual(q()[cpu["id"]]["status"], "queued")  # the blocked step reopened by itself
        self.assertIn("the director answered", q()[cpu["id"]]["history"][-1]["note"])

        # bounded investigation: a direction's weekly budget of started steps, then its milestone review decides
        self.ctx.cfg.data["autopilot"]["direction_budget"] = 2
        self.assertIn("has started its 2 steps this week", self.m.item_block("lab", q()[cpu["id"]], d["questions"][0], lab=d)[0])
        self.ctx.cfg.data["autopilot"].pop("direction_budget")

        # 10. nothing authorized left: the steward says so, and the page shows it (retried: late handbacks from the
        # fake steward's earlier turns can land after the line the test writes)
        quiet = lambda: self.status(st) == "idle" and not self.m.queues.get(st)  # noqa: E731
        for _ in range(20):
            await self.until(quiet)
            self.m.emit(st, "assistant", {"text": "Every step the plan names is queued or done." + chr(10) + "STATUS: idle"})
            r = await self.client.get("/api/labs/lab/work", headers={"Authorization": f"Bearer {self.ctx.cfg.token()}"})
            w = await r.json()
            if w.get("idle_report"):
                break
            await asyncio.sleep(0.3)
        self.assertIn("Every step the plan names", w["idle_report"]["text"])
        self.assertTrue(any(row["status"] == "failed" for row in w["queue"]))
        r = await self.client.post("/api/sessions/" + st + "/resolve", json={"step": cpu["id"], "outcome": "superseded", "note": "replanned"},
                                   headers={"Authorization": f"Bearer {self.ctx.cfg.token()}", "X-MC": "1"})
        self.assertEqual((await r.json())["status"], "cancelled")
        self.ctx.cfg.data.pop("autopilot"); self.ctx.cfg.data.pop("lab_checks")

    async def test_claude_reviewer_is_read_only_and_never_asks(self):
        t = (await self.m.create("claude", "hello", project="lab"))["id"]
        await self.until(lambda: self.status(t) == "idle")
        r = (await self.m.review([t], "claude"))["session"]  # the briefing says "edit", so FakeClaude tries Edit
        await self.until(lambda: self.status(r) == "idle" and any(e["kind"] == "assistant" for e in self.ctx.db.events(r)))
        self.assertEqual(self.ctx.db.approvals(None), [])  # refused quietly, nothing waits on the director
        edit = [e["data"] for e in self.ctx.db.events(r) if e["kind"] == "tool" and e["data"].get("status") == "failed"]
        self.assertTrue(edit)
        opts = self.m.providers["claude"].live[r]["client"].options
        self.assertEqual(opts.permission_mode, "default")
        self.assertIn("Edit", opts.disallowed_tools)

    async def test_background_task_then_self_started_turn(self):
        s = (await self.m.create("claude", "start the background job", project="lab"))["id"]
        await self.until(lambda: self.status(s) == "idle" and self.ctx.db.session(s)["bg"])
        self.assertEqual(self.ctx.db.session(s)["bg"]["bg1"]["desc"], "watch the job")  # idle, but not "your turn"
        await self.until(lambda: any("continuing" in (e["data"].get("text") or "") for e in self.ctx.db.events(s)))
        await self.until(lambda: self.status(s) == "idle")
        self.assertIsNone(self.ctx.db.session(s)["bg"])
        texts = [e["data"].get("text") or "" for e in self.ctx.db.events(s) if e["kind"] == "system"]
        self.assertTrue(any("Background task completed: watch the job" in x for x in texts))
        self.assertEqual(self.ctx.db.session(s)["usage"]["turns"], 2)  # the turn it started by itself counts

    async def test_agents_schedule_their_own_wake_up(self):
        """Agents wait on long jobs without staying alive: Spider Lab's own tools, on both providers."""
        c = (await self.m.create("claude", "start the build", project="lab"))["id"]
        await self.until(lambda: self.status(c) == "idle")
        opts = self.m.providers["claude"].live[c]["client"].options
        self.assertIn("mission_control", opts.mcp_servers)
        self.assertIn("mcp__mission_control__wake_when_file", opts.allowed_tools)
        self.assertIn(c, opts.system_prompt["append"])  # it knows its session id and how to wait
        from mc import agent_tools
        out = agent_tools.run(self.m, c, "wake_when_file", {"path": str(self.tmp / "build.done"), "message": "run the tests"})
        self.assertIn("End your turn", out)
        self.assertIn("run the tests", agent_tools.run(self.m, c, "list_wakes", {}))
        with self.assertRaises(ValueError):
            agent_tools.run(self.m, c, "wake_every", {"minutes": 1, "message": "too often"})
        x = (await self.m.create("codex", "start the batch", project="lab"))["id"]
        await self.until(lambda: self.status(x) == "idle")
        codex = self.m.providers["codex"]
        s = self.ctx.db.session(x)
        self.assertEqual([t["name"] for t in codex._thread_params(s)["dynamicTools"]], agent_tools.NAMES)
        await codex._request(9999, "item/tool/call", {"threadId": s["ref"], "tool": "wake_after",
                                                      "arguments": {"minutes": 30, "message": "check the batch"}})
        self.assertEqual(self.ctx.db.session(x)["wake"][0]["text"], "check the batch")

    async def test_wake_rules(self):
        s = (await self.m.create("claude", "start the long run", project="lab"))["id"]
        await self.until(lambda: self.status(s) == "idle")
        marker = self.tmp / "run.done"
        self.m.add_wake(s, "The run finished: carry on.", path=str(marker))
        self.m.add_wake(s, "Hourly check-in.", minutes=60)
        await self.m.check_wakes()
        self.assertEqual(len(self.ctx.db.session(s)["wake"]), 2)  # nothing due yet
        marker.write_text("0\n")
        await self.m.check_wakes()
        await self.until(lambda: any("carry on" in (e["data"].get("text") or "") for e in self.ctx.db.events(s) if e["kind"] == "assistant"))
        woke = [e for e in self.ctx.db.events(s) if e["kind"] == "user" and (e["data"].get("via") or {}).get("wake")]
        self.assertEqual(len(woke), 1)
        rules = self.ctx.db.session(s)["wake"]
        self.assertEqual([r["text"] for r in rules], ["Hourly check-in."])
        self.m.cancel_wake(s, rules[0]["id"])
        self.assertIsNone(self.ctx.db.session(s)["wake"])
        with self.assertRaises(ValueError):
            self.m.add_wake(s, "no trigger")
        # a repeating rule fires, is rescheduled, and waits while the session is mid-turn
        loop = self.m.add_wake(s, "Next avenue, please.", every=30)
        self.ctx.db.update_session(s, wake=[{**loop, "at": 1}])
        self.ctx.db.update_session(s, status="running")
        await self.m.check_wakes()
        self.assertEqual(self.ctx.db.session(s)["wake"][0].get("fired"), None)  # busy: not sent
        self.ctx.db.update_session(s, status="idle")
        await self.m.check_wakes()
        await self.until(lambda: any("Next avenue" in (e["data"].get("text") or "") for e in self.ctx.db.events(s) if e["kind"] == "assistant"))
        r = self.ctx.db.session(s)["wake"][0]
        self.assertEqual(r["fired"], 1)
        self.assertGreater(r["at"], time.time() + 25 * 60)
        with self.assertRaises(ValueError):
            self.m.add_wake(s, "too often", every=1)

    # ---- codex ---------------------------------------------------------------------------------
    async def test_codex_session_with_approval(self):
        s = await self.m.create("codex", "run the listing", project="lab", model="gpt-6.2-sol")
        sid = s["id"]
        a = await self.until(lambda: self.ctx.db.approvals())
        self.assertEqual(a[0]["kind"], "command")
        self.assertIn("ls -la", a[0]["title"])
        self.assertEqual(self.status(sid), "approval")
        self.m.resolve(a[0]["id"], "accept")
        await self.until(lambda: self.status(sid) == "idle")
        evs = self.ctx.db.events(sid)
        tools = [e["data"] for e in evs if e["kind"] == "tool"]
        self.assertEqual([t["status"] for t in tools], ["started", "completed"])
        self.assertIn("README.md", tools[1]["output"])
        self.assertIn("Fake Codex heard: run the listing", [e["data"]["text"] for e in evs if e["kind"] == "assistant"][0])
        s = self.ctx.db.session(sid)
        self.assertTrue(s["ref"].startswith("thr-"))
        self.assertEqual(s["usage"]["output_tokens"], 50)
        self.assertEqual(s["branch"], f"mc/{sid}")
        self.assertTrue((Path(s["cwd"]) / "README.md").exists())
        self.assertEqual(self.ctx.monitor.summary()["codex"]["plan"], "pro")
        self.assertIn("gpt-6.2-astra", self.m.providers["codex"].status()["models"])

    async def test_codex_reviewer_and_git_root(self):
        """Approvals stay on but go to Codex's reviewer, and a worktree may write its clone's .git."""
        codex = self.m.providers["codex"]
        self.ctx.projects.clone("proj")
        p = codex._thread_params({"cwd": str(self.tmp), "repo": "proj", "project": "lab"})
        self.assertEqual((p["approvalPolicy"], p["approvalsReviewer"]), ("on-request", "auto_review"))
        self.assertEqual(p["config"]["sandbox_workspace_write.writable_roots"],
                         [str(self.ctx.cfg.dir / "repos" / "proj" / ".git")])
        self.ctx.cfg.data["providers"]["codex"].update(approvals_reviewer="user", approval_policy="never")
        p = codex._thread_params({"cwd": str(self.tmp)})
        self.assertEqual((p["approvalPolicy"], p["approvalsReviewer"], p["config"]), ("on-request", "user", None))

    async def test_codex_steer_interrupt_and_guard(self):
        s = await self.m.create("codex", "slow work", project="lab")
        sid = s["id"]
        await self.until(lambda: self.status(sid) == "running" and self.m.providers["codex"].turns.get(sid))
        r = await self.m.send(sid, "also check the tests")
        self.assertFalse(r["queued"])  # steered into the running turn
        await self.m.interrupt(sid)
        await self.until(lambda: self.status(sid) == "idle")
        self.assertIn(("turn", "interrupted"), self.kinds(sid))
        await self.m.send(sid, "exhaust the plan")
        await self.until(lambda: "codex" in self.ctx.monitor.summary()["blocked"])
        with self.assertRaises(Blocked):
            await self.m.send(sid, "one more")

    # ---- claude --------------------------------------------------------------------------------
    async def test_claude_session_approval_queue_and_limit(self):
        s = await self.m.create("claude", "please edit the notes", project="lab")
        sid = s["id"]
        a = await self.until(lambda: self.ctx.db.approvals())
        self.assertEqual(a[0]["detail"]["tool"], "Edit")
        r = await self.m.send(sid, "and then summarise")  # Claude can't take input mid-turn: queued
        self.assertTrue(r["queued"])
        self.m.resolve(a[0]["id"], "accept")
        await self.until(lambda: len([e for e in self.ctx.db.events(sid) if e["kind"] == "assistant"]) == 2)
        await self.until(lambda: self.status(sid) == "idle")
        s = self.ctx.db.session(sid)
        self.assertEqual((s["ref"], s["model"]), ("claude-sess-1", "claude-test"))
        self.assertEqual(s["usage"]["turns"], 2)
        self.assertIn("Spider Lab", self.m.providers["claude"].live[sid]["client"].options.system_prompt["append"])
        await self.m.send(sid, "hit the limit")
        await self.until(lambda: "claude" in self.ctx.monitor.summary()["blocked"])
        with self.assertRaises(Blocked):
            await self.m.send(sid, "more")

    async def test_claude_refuses_api_key_billing(self):
        self.FakeClaude.api_key_source = "ANTHROPIC_API_KEY"
        s = await self.m.create("claude", "hello", project="lab")
        await self.until(lambda: self.status(s["id"]) == "error")
        self.assertIn("bills the API", [e["data"]["text"] for e in self.ctx.db.events(s["id"]) if e["kind"] == "error"][0])

    # ---- moves between agents ------------------------------------------------------------------
    async def test_verify_transfer_manual_and_memory(self):
        s = await self.m.create("claude", "prove the lemma", project="lab")
        sid = s["id"]
        await self.until(lambda: self.status(sid) == "idle")
        v = await self.m.verify(sid, "codex", focus="the second step")
        await self.until(lambda: (self.ctx.db.session(sid)["verdict"] or "").startswith("confirmed"))
        vs = self.ctx.db.session(v["session"])
        self.assertEqual((vs["relation"], vs["parent"]), ("verify", sid))
        first = self.ctx.db.events(v["session"])[0]["data"]
        self.assertEqual(first["via"]["session"], sid)
        self.assertIn("Claude heard: prove the lemma", first["text"])
        # hand the answer to a manual ChatGPT-app session, paste a reply back
        t = await self.m.transfer(sid, new={"provider": "manual", "target": "ChatGPT app"})
        mid = t["session"]
        h = await self.until(lambda: [e for e in self.ctx.db.events(mid) if e["kind"] == "handoff"])
        self.assertIn("Claude heard: prove the lemma", h[0]["data"]["prompt"])
        self.assertIn("Test Lab", h[0]["data"]["prompt"])
        await self.m.paste(mid, "ChatGPT says the lemma holds (TD).")
        self.assertEqual([e["data"]["text"] for e in self.ctx.db.events(mid) if e["kind"] == "assistant"],
                         ["ChatGPT says the lemma holds (TD)."])
        # remember it: every later session in the project starts with it
        self.ctx.projects.remember("lab", "Lemma 2 holds (TD), checked by ChatGPT", source=f"session {mid}")
        self.assertIn("Lemma 2 holds", self.ctx.projects.context("lab"))
        self.assertTrue(self.ctx.projects.memory_history("lab"))

    async def test_pause_resume_terminate(self):
        s = await self.m.create("codex", "slow start", project="lab")
        sid = s["id"]
        await self.until(lambda: self.m.providers["codex"].turns.get(sid))
        await self.m.pause(sid)
        await self.until(lambda: self.status(sid) == "paused")
        r = await self.m.send(sid, "held message")
        self.assertTrue(r["queued"])
        await self.m.resume(sid)
        await self.until(lambda: any("held message" in (e["data"].get("text") or "")
                                     for e in self.ctx.db.events(sid) if e["kind"] == "assistant"))
        await self.until(lambda: self.status(sid) == "idle")
        await self.m.terminate(sid)
        self.assertEqual(self.status(sid), "ended")
        await self.m.send(sid, "reopen please")  # resumes the thread
        await self.until(lambda: self.status(sid) == "idle")
        self.assertTrue(any("Resumed the Codex thread" in (e["data"].get("text") or "") for e in self.ctx.db.events(sid)))

    # ---- adopting a Claude Code chat already on this computer --------------------------------------
    async def test_adopt_local_claude_chat_with_real_sdk_reader(self):
        """A synthetic Claude Code transcript, read by the real SDK functions (list_sessions,
        get_session_info, get_session_messages); then the next message resumes that session."""
        import uuid
        conf = self.tmp / "claude-config"
        cwd = self.tmp / "engine"
        cwd.mkdir()
        git(cwd, "init", "-q", "-b", "master")
        (cwd / "x.txt").write_text("x\n")
        git(cwd, "add", "-A")
        git(cwd, "commit", "-qm", "engine work")
        ref = str(uuid.uuid4())
        pdir = conf / "projects" / __import__("re").sub(r"[^a-zA-Z0-9]", "-", str(cwd))
        pdir.mkdir(parents=True)
        base = {"sessionId": ref, "cwd": str(cwd), "timestamp": "2026-11-25T10:00:00Z", "isSidechain": False}
        lines = [
            {**base, "type": "user", "uuid": "u1", "parentUuid": None, "message": {"role": "user", "content": "Plan the H1 report"}},
            {**base, "type": "assistant", "uuid": "a1", "parentUuid": "u1", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Reading the shards."},
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "python tools/mutants_report.py"}}]}},
            {**base, "type": "user", "uuid": "u2", "parentUuid": "a1", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}},
            {**base, "type": "assistant", "uuid": "a2", "parentUuid": "u2", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "H1: 61 of 102 core shards done."}]}},
            {"type": "custom-title", "customTitle": "Research & Engineering", "sessionId": ref},
        ]
        (pdir / f"{ref}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        old = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = str(conf)
        try:
            local = self.m.providers["claude"].local_sessions()
            mine = [x for x in local if x["id"] == ref]
            self.assertEqual(len(mine), 1)
            self.assertEqual((mine[0]["title"], mine[0]["cwd"]), ("Research & Engineering", str(cwd)))
            s = await self.m.adopt(ref, project="lab", mode="auto")
            sid = s["id"]
            self.assertEqual((s["status"], s["ref"], s["cwd"], s["title"], s["relation"]),
                             ("idle", ref, str(cwd), "Research & Engineering", "adopted"))
            evs = [(e["kind"], e["data"].get("text") or e["data"].get("summary")) for e in self.ctx.db.events(sid)]
            self.assertEqual(evs[:4], [("user", "Plan the H1 report"), ("assistant", "Reading the shards."),
                                       ("tool", "python tools/mutants_report.py"), ("assistant", "H1: 61 of 102 core shards done.")])
            self.assertFalse([e for e in self.ctx.db.feed(["user", "assistant"]) if e["session"] == sid])  # history isn't news
            with self.assertRaises(ValueError):
                await self.m.adopt(ref)
            ws = self.ctx.projects.workspace(self.ctx.db.session(sid))
            self.assertTrue(ws["available"] and ws["own_checkout"])
            self.assertEqual(ws["commits"][0]["subject"], "engine work")
            await self.m.send(sid, "continue with the survivors")
            await self.until(lambda: self.status(sid) == "idle" and sid in self.m.providers["claude"].live)
            opts = self.m.providers["claude"].live[sid]["client"].options
            self.assertEqual((opts.resume, str(opts.cwd), opts.permission_mode), (ref, str(cwd), "auto"))
            await self.until(lambda: any("continue with the survivors" in (e["data"].get("text") or "")
                                         for e in self.ctx.db.events(sid) if e["kind"] == "assistant"))
            r = await self.client.get("/api/claude/local", headers={"Authorization": f"Bearer {self.ctx.cfg.token()}"})
            listed = [x for x in (await r.json())["sessions"] if x["id"] == ref]
            self.assertTrue(listed[0]["adopted"])
        finally:
            if old is None:
                os.environ.pop("CLAUDE_CONFIG_DIR", None)
            else:
                os.environ["CLAUDE_CONFIG_DIR"] = old

    # ---- the scorecard and the cost estimate ------------------------------------------------------
    async def test_claude_turn_cost_and_ledger_repair(self):
        """The CLI's total_cost_usd is its process's running total: a turn costs the difference, a restored total from
        before counts nothing, and ledger rows written while that total was added up are repaired once."""
        from mc.db import DB
        from mc.providers.claude import turn_cost
        self.assertAlmostEqual(turn_cost(0.5, None, None, 1000, 100), 0.5)        # a new session's first turn
        self.assertAlmostEqual(turn_cost(0.9, 0.5, None, 1000, 100), 0.4)         # the same process
        self.assertAlmostEqual(turn_cost(6600.2, None, 6600.0, 1000, 100), 0.2)   # a restart that picked the total up again
        self.assertEqual(turn_cost(6586.0, None, 6600.0, 1000, 100), 0.0)         # a restart that restored an older total
        self.assertEqual(turn_cost(6586.0, None, None, 1000, 100), 0.0)           # an adopted chat's history
        self.assertAlmostEqual(turn_cost(0.3, 6600.0, None, 1000, 100), 0.3)      # replaying rows: a fall is a new process
        path = self.tmp / "repair.db"
        db = DB(path)
        db.add_session({"id": "c1", "provider": "claude", "status": "idle", "project": "lab", "updated": 1000.0,
                        "usage": {"input_tokens": 7000, "output_tokens": 700, "turns": 8, "estimate_usd": 1e6}})
        db.add_session({"id": "x1", "provider": "codex", "status": "idle", "project": "lab", "updated": 1000.0})
        row = {"session": "c1", "project": "lab", "provider": "claude", "model": "m", "relation": "research", "target": None,
               "input": 1000, "output": 100, "turns": 1}
        db.add_ledger({**row, "ts": 1.0, "kind": "backfill", "turns": 2, "usd": 1e6})  # an inflated total, before the ledger
        for i, raw in enumerate([0.4, 0.9, 1.5, 6586.0, 6587.0, 0.2]):  # each the running total, as the old code stored it
            db.add_ledger({**row, "ts": 2.0 + i, "kind": "turn", "usd": raw})
        db.add_ledger({**row, "session": "x1", "provider": "codex", "ts": 9.0, "kind": "turn", "usd": 0.0})
        db.x("delete from state where key = 'ledger_usd_repaired'")
        db = DB(path)  # the repair runs at startup, once
        self.assertEqual([round(r["usd"], 4) for r in db.ledger() if r["session"] == "c1"], [0.0, 0.4, 0.5, 0.6, 0.0, 1.0, 0.2])
        s = db.session("c1")
        self.assertEqual((round(s["usage"]["estimate_usd"], 4), s["usage"]["cost_seen"], s["updated"]), (2.7, 0.2, 1000.0))
        db.x("update ledger set usd = 5 where session = 'c1'")
        self.assertEqual(DB(path).ledger()[1]["usd"], 5)  # never again

    async def test_synthetic_demo_lab(self):
        """The public demo's synthetic lab builds, passes its own registry checks, and gives the scorecard a week to compare."""
        sys.path.insert(0, str(ROOT / "tools"))
        import synthetic_lab
        from mc import scorecard
        from mc.labs import Labs
        from mc.projects import Projects
        from mc.db import DB
        home = synthetic_lab.build(self.tmp / "synthetic")
        cfg = Config(home)
        labs, db = Labs(cfg, Projects(cfg)), DB(home / "mc.db")
        checks = [s for s in db.sessions() if s.get("relation") == "verify" and s.get("verdict")]
        for pid in ("comb", "games"):
            d = labs.read(pid)
            self.assertTrue(d["available"], pid)
            self.assertEqual(labs.audit(pid, [c for c in checks if c["project"] == pid]), [], pid)
        q1 = next(q for q in labs.read("comb")["questions"] if q["id"] == "Q-001")
        self.assertEqual(q1["axes"]["C1"], {"informal": True, "computational": False, "formal": "part"})
        card = scorecard.build(db, labs, cfg)
        comb = next(x for x in card["labs"] if x["id"] == "comb")
        self.assertEqual((card["known"], comb["rows"]["claims_up"], comb["rows"]["formal_passed"][1]), ([True, True], [1, 3], 1))

    async def test_restart_safety_and_blind_guard(self):
        """A step whose launch a crash cut short is adopted (or waits again), never launched twice; follow-ups queued
        before a restart still reach the agent; a blind derivation's file tools stay in its workspace."""
        from mc.providers.claude import blind_denial
        db, now = self.ctx.db, time.time()
        db.add_session({"id": "orph", "provider": "codex", "status": "running", "project": "lab", "relation": "investigation",
                        "target": "lab:lab:Q-001", "created": now + 1, "updated": now + 1})
        db.set_state("work_queue", [
            {"id": "a1", "lab": "lab", "question": "Q-001", "kind": "task", "status": "queued", "text": "t", "history": [],
             "launching": {"ts": now, "by": "queue"}},
            {"id": "b2", "lab": "lab", "question": "Q-002", "kind": "check", "mode": "audit", "status": "queued", "text": "c",
             "history": [], "launching": {"ts": now, "by": "director"}}])
        self.m.recover()
        q = {i["id"]: i for i in db.get_state("work_queue", [])}
        self.assertEqual((q["a1"]["session"], q["a1"]["status"]), ("orph", "interrupted"))  # adopted, then cut by the restart
        self.assertEqual((q["b2"]["status"], "launching" in q["b2"]), ("queued", False))  # no session: it simply waits again
        # a follow-up typed while the session was busy survives a restart and is delivered once it's idle
        sid = (await self.m.create("claude", "first question", project="lab"))["id"]
        await self.until(lambda: self.status(sid) == "idle")
        db.update_session(sid, status="paused")
        self.assertEqual((await self.m.send(sid, "the follow-up"))["queued"], True)
        self.assertEqual(db.get_state("msg_queue")[sid][0]["text"].strip(), "the follow-up")
        self.m.queues = {}  # a restart: memory is gone, the database isn't
        self.m.queues = db.get_state("msg_queue", {})
        db.update_session(sid, status="idle", updated=now - 120)
        await self.m.flush_queues()
        await self.until(lambda: any("Claude heard: the follow-up" in (e["data"].get("text") or "") for e in db.events(sid)))
        self.assertEqual(db.get_state("msg_queue", {}), {})
        # the blind derivation guard
        ws = str(self.tmp / "scratch" / "x")
        self.assertIsNone(blind_denial(ws, "Write", {"file_path": "derivation.md"}))
        self.assertIn("outside it", blind_denial(ws, "Read", {"file_path": str(self.tmp / "home" / "repos" / "proj" / "README.md")}))
        self.assertIn("outside it", blind_denial(ws, "Read", {"file_path": "../../secret.md"}))
        self.assertIn("mentions", blind_denial(ws, "Bash", {"command": "type C:\\Users\\user\\.mission-control\\repos\\proj\\x.tex"}))
        self.assertIsNone(blind_denial(ws, "Bash", {"command": "python check.py"}))

    async def test_formal_rules(self):
        """The kernel check's rules that don't need Lean: what counts as cheating in a source (prose doesn't), the pins,
        the registry of formalized claims, and how a claim's three verification axes are read."""
        from mc import formal
        from mc.labs import claim_axes, formal_gate
        qs = [{"id": "Q-9", "axes": {"C1": {"formal": "part"}, "C2": {"formal": "registered"}}}]
        self.assertEqual(formal_gate({"claims": ["Q-9:C1"]}, qs), [])  # a stated part counts
        self.assertEqual([g.split(" ")[0] for g in formal_gate({"claims": ["Q-9:C1", "Q-9:C2"]}, qs)], ["Q-9:C2"])  # listed isn't checked
        self.assertEqual(formal_gate({"claims": ["Q-9:C2"], "formal_exception": "planarity isn't in Mathlib"}, qs), [])  # the director weighs it
        src = ('/- a sorry in a block comment /- nested -/ still a comment -/\n-- and admit in a line comment\n'
               'def s := "sorry inside a string"\ntheorem t : 1 = 1 := rfl\n')
        self.assertEqual(formal.scan(src), [])
        self.assertEqual(formal.scan("theorem t : 2 ^ 10 = 1024 := by native_decide"), ["native_decide (trusts compiled code: adds Lean.ofReduceBool)"])
        self.assertEqual(formal.scan("axiom choice' : False\ntheorem u : False := by sorry"), ["sorry", "an axiom declaration"])
        self.assertEqual(formal.scan("theorem admits_coloring : True := trivial"), [])  # a name, not the tactic
        self.assertEqual(formal.scan("@[implemented_by fastImpl] def slow := 0"), ["implemented_by or extern (code the kernel doesn't check)"])
        m = {"packages": [{"name": "mathlib", "rev": "a"}, {"name": "aesop", "rev": "b"}]}
        self.assertEqual(formal.pins_key(m), formal.pins_key({"packages": list(reversed(m["packages"]))}))
        wt = self.tmp / "fwt"
        self.assertIn("no lean/ Lake project in this worktree", formal.check(self.tmp, wt, {})["problems"])
        (wt / "lean").mkdir(parents=True)
        (wt / "lean" / "lakefile.toml").write_text('name = "Lab"\n')
        (wt / "lean" / "lean-toolchain").write_text("leanprover/lean4:v4.99.0\r\n")
        r = formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.99.0\n"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["problems"], ["nothing registered in lean/formal-claims.json"])  # line endings don't count as a change
        r = formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.37.0-rc1\n"})
        self.assertTrue(any("differs from the lab's pinned one" in p for p in r["problems"]))
        (wt / "lean" / "formal-claims.json").write_text(json.dumps([{"claim": "Q-1:C1", "theorem": "Lab.A.t", "module": "Lab.A"}]))
        r = formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.99.0"})
        self.assertEqual(r["entries"][0]["problems"], ["module Lab.A has no file"])
        self.assertIn("Kernel check: FAILED.", formal.summary(r))
        q = {"id": "Q-9", "standing": "reviewed", "sections": {"Claims": "C1: a\nC2: b\nC3: c",
             "Verification": "- C1: adversarial audit by Fable, confirmed\n- C2: evidence reproduction, confirmed\n"
                             "- C2: formalization (Lean kernel check), confirmed\n- C3: audit planned"}}
        fc = [{"claim": "Q-9:C2", "scope": "part"}, {"claim": "Q-9:C3", "scope": "full"}]
        self.assertEqual(claim_axes(q, fc), {"C1": {"informal": True, "computational": False, "formal": None},
                                             "C2": {"informal": False, "computational": True, "formal": "part"},
                                             "C3": {"informal": False, "computational": False, "formal": "registered"}})

    async def test_scorecard(self):
        """Each lab's last 7 days against the 7 before, from the registry's git history, the event log, the ledger, the
        work queue and the view-time log; nothing it counts asks an agent for anything."""
        from mc import scorecard
        now, day = time.time(), 86400
        work = self.tmp / "scorework"
        git(self.tmp, "clone", "-q", str(self.tmp / "proj.git"), str(work))
        (work / "lab" / "questions").mkdir(parents=True)
        (work / "lab" / "publications").mkdir()
        (work / "lab" / "LAB.md").write_text("---\nname: Test Lab\n---\nOverview.\n")

        def commit(ts, files):
            for name, text in files.items():
                (work / "lab" / name).write_text(text)
            env = {**os.environ, "GIT_COMMITTER_DATE": f"{int(ts)} +0000", "GIT_AUTHOR_DATE": f"{int(ts)} +0000"}
            subprocess.run(["git", "add", "-A"], cwd=work, check=True, env=env)
            subprocess.run(["git", "commit", "-qm", "lab"], cwd=work, check=True, env=env)

        q = lambda st: f"---\nid: Q-001\ntitle: T\n---\n## Claims\nC1: x\n\n## Claim standing\nC1: {st} | verified_by: Fable\n"  # noqa: E731
        commit(now - 10 * day, {"questions/Q-001.md": q("candidate"), "inbox.md": "## [open] Pick a checker\nWhich?\n"})
        commit(now - 3 * day, {"questions/Q-001.md": q("reviewed"), "questions/Q-002.md": "---\nid: Q-002\nstanding: \"hypothesis\"\n---\nBody.\n",
                               "questions/Q-003.md": q("written").replace("Q-001", "Q-003"),
                               "publications/p.md": "---\ntitle: P\nstatus: published\n---\nText.\n",
                               "inbox.md": "## [decided 2026-11-27] Pick a checker\nFable.\n\n## [open] Second\nWhich?\n"})
        commit(now - 2 * day, {"questions/Q-002.md": "---\nid: Q-002\nstanding: \"computational\"\n---\nBody.\n",
                               "questions/Q-003.md": q("preliminary").replace("Q-001", "Q-003")})
        git(work, "push", "-q", "origin", "main")
        self.ctx.projects.clone("proj")
        db = self.ctx.db
        for sid, rel in (("s1", "investigation"), ("st", "steward")):
            db.add_session({"id": sid, "provider": "codex", "status": "idle", "project": "lab", "relation": rel, "created": now - 2 * day})
        for ts, sid, kind, data in [(now - day, "st", "user", {"text": "hi"}),                                   # the director
                                    (now - day, "st", "user", {"text": "relay", "via": {"operator": "claude"}}),
                                    (now - 2.5 * day, "st", "user", {"text": "d", "via": {"decision": "Pick a checker"}}),
                                    (now - day, "st", "user", {"text": "n", "via": {"nudge": True}}),
                                    (now - day, "st", "verdict", {"verdict": "confirmed"}),
                                    (now - day, "st", "verdict", {"verdict": "problems found"}),
                                    (now - 9 * day, "st", "user", {"text": "last week"})]:
            db.add_event(sid, kind, data, ts=ts)
        db.add_ledger({"ts": now - day, "session": "s1", "project": "lab", "provider": "codex", "model": "m", "relation": "investigation",
                       "target": None, "kind": "turn", "input": 100, "output": 10, "turns": 1, "usd": 0})
        db.set_state("work_queue", [
            {"id": "a", "lab": "lab", "added": now - day - 600, "status": "done", "session": "s1", "sessions": ["s1"], "history": [
                {"ts": now - day, "status": "started", "by": "mission control", "note": "session s1"},
                {"ts": now - day + 1800, "status": "review", "by": "mission control"},
                {"ts": now - day + 1900, "status": "done", "by": "st"}]},
            {"id": "b", "lab": "lab", "added": now - day, "status": "held", "history": [{"ts": now - day, "status": "held", "by": "director"}]}])
        (self.ctx.cfg.path("eval") / "view-time.jsonl").write_text(json.dumps({"ts": now - day, "seconds": {"lab": 120, "feed": 30}}) + "\n")
        d = scorecard.build(db, self.ctx.labs, self.ctx.cfg, 7, now=now)
        lab = d["labs"][0]
        this = {k: v[1] for k, v in lab["rows"].items()}
        self.assertEqual({k: this.get(k) for k in ("claims_up", "claims_reviewed", "claims_down", "released")},
                         {"claims_up": 2, "claims_reviewed": 1, "claims_down": 1, "released": 1})  # Q-002 counts from where it entered
        self.assertEqual({k: this.get(k) for k in ("checks", "confirmed", "problems", "your_messages", "operator_messages", "decisions", "nudges")},
                         {"checks": 2, "confirmed": 1, "problems": 1, "your_messages": 1, "operator_messages": 1, "decisions": 1, "nudges": 1})
        self.assertEqual(this["decision_wait"], 180.0)  # opened 10 days ago, answered 2.5 days ago
        self.assertEqual((lab["open_now"], lab["oldest_open_h"]), (1, 72.0))
        self.assertEqual({k: this.get(k) for k in ("started_by_queue", "steps_done", "queue_wait", "run_time", "your_queue_actions", "tokens", "tokens_per_step")},
                         {"started_by_queue": 1, "steps_done": 1, "queue_wait": 0.2, "run_time": 0.5, "your_queue_actions": 1, "tokens": 110, "tokens_per_step": 110})
        self.assertEqual(lab["rows"]["your_messages"][0], 1)  # the week before, counted on its own
        self.assertEqual((d["view_seconds"], d["known"]), ([0, 150], [False, True]))  # records start 9 days ago: no full week before
        self.assertEqual(lab["models"]["m"]["tokens"], 110)  # by model: the ledger row's model
        self.assertIsInstance(this["busy_share"], int)
        r = await self.client.get("/api/scorecard", headers={"Authorization": f"Bearer {self.ctx.cfg.token()}"})
        self.assertEqual((await r.json())["labs"][0]["id"], "lab")
        added = scorecard.snapshot_daily(db, self.ctx.labs, self.ctx.cfg)  # each finished day once, back to the first record
        self.assertGreaterEqual(len(added), 9)
        self.assertEqual(scorecard.snapshot_daily(db, self.ctx.labs, self.ctx.cfg), [])
        days = [json.loads(x) for x in (self.ctx.cfg.path("eval") / "scorecard-daily.jsonl").read_text().splitlines()]
        self.assertEqual(len({d["day"] for d in days}), len(days))

    # ---- the HTTP API --------------------------------------------------------------------------
    async def test_attachments(self):
        """The director attaches files to a message: each is streamed into the session's own upload folder (inside its
        worktree, ignored by git), names are made plain and never overwrite, and the agent gets their paths."""
        from unittest import mock
        c, h = self.client, {"X-MC": "1"}
        await c.post("/api/login", json={"token": self.ctx.cfg.token()})
        r = await c.post("/api/sessions", json={"provider": "codex", "prompt": "hello there", "project": "lab"}, headers=h)
        sid = (await r.json())["session"]["id"]
        await self.until(lambda: self.status(sid) == "idle")
        cwd = Path(self.ctx.db.session(sid)["cwd"])
        r = await c.post(f"/api/sessions/{sid}/upload?name=..%2F..%2Fnotes%3F.txt", data=b"abc", headers=h)
        a = await r.json()
        self.assertEqual(r.status, 200, a)
        self.assertEqual((Path(a["path"]).parent, a["name"], a["size"]), (cwd / ".mc-uploads", "notes_.txt", 3))
        b = await (await c.post(f"/api/sessions/{sid}/upload?name=notes_.txt", data=b"defg", headers=h)).json()
        self.assertEqual(b["name"], "notes_-2.txt")  # never overwrites an earlier attachment
        self.assertNotIn(".mc-uploads", git(cwd, "status", "--porcelain"))  # kept out of every commit
        with mock.patch("mc.web.MAX_UPLOAD", 2):
            r = await c.post(f"/api/sessions/{sid}/upload?name=big.bin", data=b"too big", headers=h)
            self.assertEqual(r.status, 400)
        self.assertFalse((cwd / ".mc-uploads" / "big.bin").exists())
        got = []
        codex = self.m.providers["codex"]

        async def capture(s, text):
            got.append(text)
        with mock.patch.object(codex, "send", capture):
            r = await c.post(f"/api/sessions/{sid}/send", json={"text": "", "files": [a["path"], b["path"]]}, headers=h)
            self.assertEqual(r.status, 200)
            r = await c.post(f"/api/sessions/{sid}/send", json={"text": "look", "files": [str(cwd / "README.md")]}, headers=h)
            self.assertEqual(r.status, 400)  # only this session's own uploads
        self.assertIn("The director attached 2 files", got[0])
        self.assertIn(a["path"], got[0])
        ev = [e for e in self.ctx.db.events(sid) if e["kind"] == "user"][-1]["data"]
        self.assertEqual(([f["name"] for f in ev["files"]], ev["text"]), (["notes_.txt", "notes_-2.txt"], ""))

    async def test_api_auth_and_stream(self):
        c = self.client
        r = await c.get("/api/state")
        self.assertEqual(r.status, 401)
        r = await c.post("/api/login", json={"token": "wrong"})
        self.assertEqual(r.status, 401)
        r = await c.post("/api/login", json={"token": self.ctx.cfg.token()})
        self.assertEqual(r.status, 200)
        r = await c.post("/api/sessions", json={"provider": "codex", "prompt": "hi"})
        self.assertEqual(r.status, 403)  # no X-MC header
        h = {"X-MC": "1"}
        stream = await c.get("/api/stream")
        r = await c.post("/api/sessions", json={"provider": "codex", "prompt": "hello there", "project": "lab"}, headers=h)
        sid = (await r.json())["session"]["id"]
        got = []
        while True:
            line = (await asyncio.wait_for(stream.content.readline(), 10)).decode()
            if line.startswith("data: "):
                msg = json.loads(line[6:])
                got.append(msg)
                if msg.get("type") == "event" and msg["event"]["kind"] == "assistant":
                    break
        self.assertTrue(any(g.get("type") == "event" and g["event"]["kind"] == "delta" for g in got))
        stream.close()
        st = await (await c.get("/api/state")).json()
        self.assertEqual(st["sessions"][0]["id"], sid)
        self.assertTrue(st["providers"]["codex"]["ok"])
        r = await c.post(f"/api/projects/lab/remember", json={"text": "note from the API", "session": sid}, headers=h)
        self.assertIn("note from the API", (await r.json())["memory"])
        feed = await (await c.get("/api/feed?project=lab")).json()
        self.assertTrue(any(e["kind"] == "user" for e in feed["events"]))
        ws = await (await c.get(f"/api/sessions/{sid}/workspace")).json()
        self.assertTrue(ws["available"])
        page = await c.get("/")
        self.assertEqual(page.status, 200)


if __name__ == "__main__":
    unittest.main()
