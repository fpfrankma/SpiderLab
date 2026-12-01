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
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from claude_agent_sdk import ResultMessage, SystemMessage  # noqa: E402
from claude_agent_sdk.types import RateLimitInfo  # noqa: E402

from mc.__main__ import build  # noqa: E402
from fake_claude import FakeClaude  # noqa: E402  (also used by tools/simlab.py)
from mc.config import Config  # noqa: E402
from mc.core import Blocked, verdict_of  # noqa: E402
from mc.labs import claim_standing, leak_scan, split_brief  # noqa: E402
from mc.web import make_app  # noqa: E402


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


class MCTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # The launch gate reads this machine's free disk: the tests see a roomy one (the tests of the gate itself patch
        # it again), so a nearly full disk never fails them (the clean installation's run, 2026-11-29: 16 GB free)
        from collections import namedtuple
        from unittest import mock
        roomy = mock.patch("shutil.disk_usage", return_value=namedtuple("usage", "total used free")(2000e9, 1500e9, 500e9))
        roomy.start()
        self.addCleanup(roomy.stop)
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
            "---\ntitle: A 29/9 bound\nkind: result\nclaims: [Q-002:C1]\nfiles: [evidence/bound-check.txt]\nnovelty_checked: 2026-11-27\nstatus: ready\n---\n"
            "## Public text\nWe show the bound is 29/9.\n\n## Post\nA new lower bound: 29/9.\n")
        (work / "lab" / "publications" / "early.md").write_text(
            "---\ntitle: Too early\nkind: result\nclaims: [Q-001:C1]\nstatus: ready\n---\n## Public text\nNot yet.\n")
        (work / "evidence").mkdir()
        (work / "evidence" / "bound-check.txt").write_text("29/9: every case checked\n")  # (not a README.md: the folder's is generated)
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
        # the lab's own pages link relative to its folder: `inbox.md` is lab/inbox.md (2026-11-29, "isn't in the repository")
        self.assertEqual(labs.file("lab", "inbox.md")["path"], "lab/inbox.md")
        self.assertEqual(labs.file("lab", "briefings/2026-11-26.md")["path"], "lab/briefings/2026-11-26.md")
        self.assertEqual(labs.file("lab", "lab/inbox.md")["path"], "lab/inbox.md")
        with self.assertRaises(ValueError):
            labs.file("lab", "../secret")
        with self.assertRaises(ValueError):
            labs.file("lab", "nowhere.md")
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
        self.assertEqual(bound["file_blobs"]["evidence/bound-check.txt"], git(clone, "rev-parse", "origin/main:evidence/bound-check.txt").strip())
        with mock.patch("mc.core.blob_bytes", wraps=mc.core.blob_bytes) as bb:
            out = await self.m.publish("lab", labs, "bound", True)
        self.assertEqual([c.args[1] for c in bb.call_args_list], [bound["file_blobs"]["evidence/bound-check.txt"]])
        self.assertEqual(git(self.tmp, "--git-dir", str(public), "show", f"main:{out['folder']}/bound-check.txt"), "29/9: every case checked\n")
        readme = git(self.tmp, "--git-dir", str(public), "show", f"main:{out['folder']}/README.md")
        self.assertIn("We show the bound is 29/9.", readme)
        self.assertIn("verified by Fable adversarial audit", readme)
        # (2026-11-28 review) the approval names what the dialog showed; a record that changed since is refused
        with self.assertRaises(ValueError):
            await self.m.publish("lab", labs, "bound", True, manifest="not-what-was-shown")
        # nothing a failed attempt left in the publishing checkout rides along with the next publication
        work = self.ctx.cfg.path("publish") / "public"
        (work / "stray.txt").write_text("a leftover from a failed attempt\n")
        (work / "lab" / "half-written").mkdir(parents=True, exist_ok=True)
        (work / "lab" / "half-written" / "draft.md").write_text("private draft\n")
        (work / out["folder"] / "old-version.txt").write_text("a file the earlier version had\n")
        git(work, "add", "--", f"{out['folder']}/old-version.txt")  # (only it: the leftovers above stay untracked)
        git(work, "commit", "-qm", "an earlier version's extra file")
        git(work, "push", "-q", "origin", "HEAD:main")
        again = await self.m.publish("lab", labs, "bound", True, manifest=bound["manifest"])
        self.assertEqual(again["folder"], out["folder"])  # its own folder again, not a second one
        tree = git(self.tmp, "--git-dir", str(public), "ls-tree", "-r", "--name-only", "main")
        self.assertNotIn("stray.txt", tree)
        self.assertNotIn("half-written", tree)
        self.assertNotIn("old-version.txt", tree)  # (2026-11-29) nothing of the earlier version lingers
        index = git(self.tmp, "--git-dir", str(public), "show", "main:README.md")
        self.assertEqual(index.count(f"]({out['folder']}/)"), 1)  # one index line, not one per publish
        # the README Spider Lab writes (claim text, who verified, the lab's name) is leak-scanned like the rest
        labs._cache.clear()  # reads are cached by the registry's commit
        with mock.patch("mc.labs.public_readme", return_value="Checked in session 1126-a9e389 on C:\\Users\\user\\x"):
            leaky = next(p for p in labs.read("lab")["publications"] if p["slug"] == "bound")
        labs._cache.clear()
        self.assertTrue(any(g.startswith("public README: a Spider Lab session id") for g in leaky["gate"]))
        self.assertTrue(any("local file path" in g for g in leaky["gate"]))
        # (2026-11-30) Publish does the whole release: it pushes the staged folder to the result's own repository as one
        # commit (exactly the blobs the gate scanned, under the configured public identity), tags it, then adds the
        # index entry that links it. Once the tag is public, Publish only links it. In a lab that formalizes before
        # publishing, the release carries a Lean project. A lab without the switch saw none of this (bound's gate above)
        labwork = self.tmp / "labwork"
        staged = labwork / "lab" / "staging" / "rel"
        (staged / "lean" / "Proof").mkdir(parents=True)
        (staged / "README.md").write_text("The release.\n")
        (staged / "lean" / "lean-toolchain").write_text("leanprover/lean4:v4.37.0-rc1\n")
        (staged / "lean" / "lakefile.toml").write_text('name = "proof"\n')
        (staged / "lean" / "Proof" / "Main.lean").write_text("theorem t : 1 = 1 := rfl\n")
        (labwork / "lab" / "publications" / "rel.md").write_text(
            "---\ntitle: A released bound\nkind: result\nclaims: [Q-002:C1]\nnovelty_checked: 2026-11-27\nstatus: ready\n"
            "release: o/r@v0.2.0\nrelease_tree: lab/staging/rel\n---\n## Public text\nThe release, with its Lean proof.\n")
        git(labwork, "add", "-A")
        git(labwork, "commit", "-qm", "a staged release")
        git(labwork, "push", "-q", "origin", "HEAD:main")
        self.ctx.projects.clone("proj")
        dest = self.tmp / "o-r.git"  # the result's own repository, empty as the director creates it
        git(self.tmp, "init", "-q", "--bare", str(dest))
        self.ctx.cfg.data["publish"].update(release_url=str(self.tmp / "{owner}-{repo}.git"),
                                            author={"name": "Lab Director", "email": "1+director@users.noreply.github.com"})
        conf = self.ctx.cfg.data["projects"]["lab"].setdefault("lab", {})
        conf["require_formal"] = True
        labs._cache.clear()
        gh = {"public": True, "head": "", "tag": False, "lean": None, "why": ""}
        rel_now = lambda: next(p for p in labs.read("lab")["publications"] if p["slug"] == "rel")  # noqa: E731
        with mock.patch("mc.labs.formal_gate", return_value=[]), \
                mock.patch.object(labs.releases, "get", side_effect=lambda key: gh), \
                mock.patch.object(labs.releases, "check_now", side_effect=lambda key: gh):
            self.assertEqual(rel_now()["gate"], [])
            self.assertEqual((rel_now()["release_plan"]["push"], rel_now()["release_plan"]["files"]), (True, 4))
            bound = next(p for p in labs.read("lab")["publications"] if p["slug"] == "bound")
            self.assertTrue(any("`release`" in g for g in bound["gate"]))  # bound names no release
            gh["public"] = False
            with self.assertRaises(ValueError) as refused:
                await self.m.publish("lab", labs, "rel", True)
            self.assertIn("create it there as a public repository", str(refused.exception))  # asked afresh at the click
            gh["public"] = True
            rel_out = await self.m.publish("lab", labs, "rel", True, manifest=rel_now()["manifest"])
            self.assertEqual(rel_out["release"]["tag"], "v0.2.0")
            pushed = git(self.tmp, "--git-dir", str(dest), "rev-parse", "main").strip()
            self.assertEqual(git(self.tmp, "--git-dir", str(dest), "rev-list", "-n", "1", "v0.2.0").strip(), pushed)
            self.assertEqual(sorted(git(self.tmp, "--git-dir", str(dest), "ls-tree", "-r", "--name-only", "main").split()),
                             ["README.md", "lean/Proof/Main.lean", "lean/lakefile.toml", "lean/lean-toolchain"])
            clone = self.ctx.cfg.dir / "repos" / "proj"
            self.assertEqual(git(self.tmp, "--git-dir", str(dest), "rev-parse", "main:lean/Proof/Main.lean").strip(),
                             git(clone, "rev-parse", "origin/main:lab/staging/rel/lean/Proof/Main.lean").strip())  # byte for byte
            self.assertEqual(git(self.tmp, "--git-dir", str(dest), "log", "-1", "--format=%an <%ae>", "main").strip(),
                             "Lab Director <1+director@users.noreply.github.com>")  # the public identity, not the machine's
            readme = git(self.tmp, "--git-dir", str(public), "show", f"main:{rel_out['folder']}/README.md")
            self.assertIn("[o/r, tag v0.2.0](https://github.com/o/r/tree/v0.2.0)", readme)  # the index entry links it
            self.assertEqual(git(self.tmp, "--git-dir", str(public), "log", "-1", "--format=%ae", "main").strip(),
                             "1+director@users.noreply.github.com")
            # (2026-11-30) a push that died between the branch and the tag: the gate lets the retry through (the
            # branch holds exactly the staged tree, as the first commit of the once-empty repository), and Publish only
            # tags it, with no second commit
            from mc.labs import tree_sha
            self.assertEqual(tree_sha(rel_now()["release_tree_info"]["files"]),
                             git(self.tmp, "--git-dir", str(dest), "log", "-1", "--format=%T", "main").strip())  # git's own tree id
            git(self.tmp, "--git-dir", str(dest), "tag", "-d", "v0.2.0")
            gh.update(head=pushed, head_tree=git(self.tmp, "--git-dir", str(dest), "log", "-1", "--format=%T", "main").strip(),
                      head_parents=[])
            self.assertEqual(rel_now()["gate"], [])
            gh["head_tree"] = "0" * 40
            self.assertTrue(any("release_base" in g for g in rel_now()["gate"]))  # anything else on the branch: refused
            gh["head_tree"] = git(self.tmp, "--git-dir", str(dest), "log", "-1", "--format=%T", "main").strip()
            await self.m.publish("lab", labs, "rel", True)
            self.assertEqual(git(self.tmp, "--git-dir", str(dest), "rev-parse", "main").strip(), pushed)  # no new commit
            self.assertEqual(git(self.tmp, "--git-dir", str(dest), "rev-list", "-n", "1", "v0.2.0").strip(), pushed)  # tagged
            for k in ("head_tree", "head_parents"):
                gh.pop(k)
            # once the tag is public, Publish only links it; a later release staged without its base is refused
            gh.update(tag=True, lean=True, head=pushed)
            self.assertFalse(rel_now()["release_plan"]["push"])
            await self.m.publish("lab", labs, "rel", True)
            self.assertEqual(git(self.tmp, "--git-dir", str(dest), "rev-parse", "main").strip(), pushed)  # nothing pushed
            gh.update(tag=False, lean=None)
            self.assertTrue(any("`release_base`" in g for g in rel_now()["gate"]))
            with self.assertRaises(ValueError):
                await self.m.publish("lab", labs, "rel", True)
        conf.pop("require_formal")
        labs._cache.clear()
        # (2026-11-30) a destination that isn't public on GitHub is refused: publishing there would reach nobody
        self.ctx.cfg.data["publish"] = {"url": str(public), "repo": "spider-test/notes", "branch": "main"}
        with mock.patch("mc.core.github_public", return_value=False), self.assertRaises(ValueError) as private_dest:
            await self.m.publish("lab", labs, "bound", True)
        self.assertIn("isn't public on GitHub", str(private_dest.exception))
        self.ctx.cfg.data["publish"] = {"url": str(public), "branch": "main"}
        sib = work / "lab" / "2026-01-01-lower-bound"  # another publication whose name ends in this one's
        sib.mkdir(parents=True, exist_ok=True)
        (sib / "README.md").write_text("A lower bound.\n")
        git(work, "add", "-A")
        git(work, "commit", "-qm", "another publication")
        git(work, "push", "-q", "origin", "HEAD:main")
        await self.m.withdraw("lab", labs, "bound")  # one step takes it down again
        tree = git(self.tmp, "--git-dir", str(public), "ls-tree", "-r", "--name-only", "main")
        self.assertNotIn(out["folder"], tree)
        self.assertIn("lab/2026-01-01-lower-bound/README.md", tree)  # (2026-11-29) "bound" doesn't take "lower-bound" down
        self.ctx.cfg.data.pop("publish")
        leaks = " | ".join(leak_scan("Run C:\\Users\\user\\x with ghp_abcdefghijklmnopqrstuv123 from 100.64.12.34; see session 1126-a9e389 "
                                     "or mail me@example.org. Do not publish. Mentions unreleased-study.", ["unreleased-study"]))
        for what in ("key or token", "local file path", "private network", "session id", "email", "marked private", "private list"):
            self.assertIn(what, leaks)
        self.assertEqual(leak_scan("Every 4-cycle-free planar graph has fractional chromatic number at least 29/9.", []), [])
        # the compute desk: a reservation keeps the farm worker off the math cores; stopping a job leaves a STOP file
        jobdir = self.tmp / "mathjob"; jobdir.mkdir()
        self.ctx.cfg.data["compute"] = {"math_jobs": [{"name": "search", "dir": str(jobdir), "match": "no-such-process-xyz"}]}
        from mc import compute as compute_mod  # the reservation is capped at this machine's cores less the farm's two
        cpus = (compute_mod.psutil.cpu_count() if compute_mod.psutil else 16) or 16
        self.assertEqual(self.ctx.compute.act("reserve", 4)["reserve"], max(0, min(4, cpus - 2)))
        self.assertEqual(self.ctx.compute.act("reserve", 99)["reserve"], max(0, cpus - 2))  # the farm always keeps two cores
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
        # ...but not once its queue step has closed: a finished step's session would only redo finished work
        saved, users = self.ctx.db.get_state("work_queue", []), lambda: len([e for e in self.ctx.db.events(worker) if e["kind"] == "user"])
        self.ctx.db.set_state("work_queue", saved + [{"id": "closed01", "lab": "lab", "question": "Q-001", "kind": "task",
                                                      "text": "check the base case", "status": "done", "session": worker}])
        self.ctx.db.set_state("afk_nudged", {})
        before = users()
        await self.m.check_autopilot(labs)
        self.assertEqual(users(), before)
        self.ctx.db.set_state("work_queue", saved)
        self.ctx.db.set_state("afk_nudged", {})
        # the work queue: the steward queues the plan's steps, the director orders them, Spider Lab starts them in order
        self.ctx.cfg.data["autopilot"] = {"labs": ["lab"], "max_per_day": 1, "max_concurrent": 1}
        with self.assertRaises(ValueError):
            self.m.queue_add("lab", labs, "task", "Q-002", "tighten it")  # a backlog question
        with self.assertRaises(ValueError):
            self.m.queue_from_steward(worker, labs, "task", "Q-001", "x")  # not the steward
        t1 = self.m.queue_from_steward(st, labs, "task", "Q-001", "check the base case", provider="codex")["queued"]
        # a step can name a model (an Astra proof consult): the model picks its provider, an unknown one is refused
        await self.m.providers["codex"].ensure()  # Codex reports its models (model/list) once it starts
        self.assertIn("gpt-6.2-astra", self.m.models_text())
        from mc import agent_tools
        out = agent_tools.run(self.m, st, "queue_task", {"question": "Q-001", "assignment": "write the embedding blueprint", "model": "gpt-6.2-astra"})
        self.assertIn("on gpt-6.2-astra", out)
        astra = next(i for i in self.m.queue("lab") if i["text"] == "write the embedding blueprint")
        self.assertEqual((astra["provider"], astra["model"]), ("codex", "gpt-6.2-astra"))
        self.assertEqual(self.m.item_block("lab", astra, d["questions"][0], gate=False, lab=d)[1:], ("codex", "gpt-6.2-astra"))
        self.assertIn("on gpt-6.2-astra", self.m.queue_text("lab", d))
        with self.assertRaises(ValueError) as e:
            self.m.queue_from_steward(st, labs, "task", "Q-001", "x", model="gpt-9-nope", provider="codex")
        self.assertIn("gpt-6.2-astra", str(e.exception))  # the refusal lists what is on offer
        self.m.queue_act("provider", astra["id"], provider="claude")  # moved to the other plan: its model goes
        self.assertEqual([(i["provider"], i["model"]) for i in self.m.queue("lab") if i["id"] == astra["id"]], [("claude", None)])
        self.ctx.db.set_state("work_queue", [i for i in self.ctx.db.get_state("work_queue", []) if i["id"] != astra["id"]])  # out of the way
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
        # never to a public repository, and not while GitHub can't say (2026-11-29: the public pre-registration repo)
        (wt / "more.md").write_text("more\n"); git(wt, "add", "-A"); git(wt, "commit", "-qm", "more")
        self.m._repo_public = lambda repo: True
        self.assertEqual(self.m.push_handoffs(labs), [])
        self.assertEqual(self.m.push_handoffs(labs), [])
        held = [e for e in self.ctx.db.events(sid) if "is public on GitHub" in (e["data"].get("text") or "")]
        self.assertEqual(len(held), 1)  # said once
        self.m._repo_public = lambda repo: None
        self.assertEqual(self.m.push_handoffs(labs), [])
        del self.m._repo_public
        self.assertEqual(self.m.push_handoffs(labs), [sid])  # a local remote isn't GitHub: pushed as before
        import io as io_, urllib.error as ue
        from unittest import mock
        self.ctx.cfg.data["repos"]["gh-pub"] = {"url": "https://github.com/someone/open.git"}
        self.ctx.cfg.data["repos"]["gh-priv"] = {"url": "git@github.com:someone/closed.git"}
        self.ctx.cfg.data["repos"]["gh-down"] = {"url": "https://github.com/someone/down"}
        asked = []

        def fake_urlopen(req, timeout=None):
            asked.append(req.full_url)
            if req.full_url.endswith("/open"):
                return contextlib_.closing(io_.BytesIO(b'{"private": false}'))
            if req.full_url.endswith("/closed"):
                raise ue.HTTPError(req.full_url, 404, "Not Found", {}, None)
            raise ue.URLError("offline")
        import contextlib as contextlib_
        with mock.patch("mc.core.urllib.request.urlopen", fake_urlopen):
            self.assertEqual([self.m._repo_public(r) for r in ("gh-pub", "gh-priv", "gh-down", "proj")], [True, False, None, False])
            self.assertTrue(self.m._repo_public("gh-pub"))
        self.assertEqual(asked, ["https://api.github.com/repos/someone/open", "https://api.github.com/repos/someone/closed",
                                 "https://api.github.com/repos/someone/down"])  # answers kept; unknown isn't
        for r in ("gh-pub", "gh-priv", "gh-down"):
            del self.ctx.cfg.data["repos"][r]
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

    async def test_codex_queued_follow_up_doesnt_freeze_the_connection(self):
        """A Codex session's queued follow-up goes out when its turn ends. That used to happen inside the loop that reads
        Codex's replies, so its own turn/start reply couldn't be read: every Codex request then waited out its timeout,
        and no session could start (2026-11-28 23:00-23:35)."""
        from unittest import mock
        import mc.providers.codex as cx
        with mock.patch.object(cx, "SLOW_START", 4):  # a frozen reader shows up as this timeout
            s = await self.m.create("codex", "first message", project="lab")
            r = await self.m.send(s["id"], "the queued follow-up")
            self.assertTrue(r["queued"])  # it was still starting
            reply = lambda: next((e for e in self.ctx.db.events(s["id"]) if e["kind"] == "assistant"
                                  and "the queued follow-up" in (e["data"].get("text") or "")), None)
            await self.until(reply, timeout=10)
            first_turn = next(e for e in self.ctx.db.events(s["id"]) if e["kind"] == "turn")
            self.assertLess(reply()["ts"] - first_turn["ts"], 2.5)  # sent at once, not after the reader's timeout
            await asyncio.sleep(0.5)
            self.assertFalse(self.m.queues.get(s["id"]))  # delivered once: not put back to be sent a second time

    async def test_sessions_that_never_start_hold_the_provider_and_spare_the_step(self):
        """When a provider stops starting sessions, Spider Lab restarts its connection, holds new steps on it for a while
        and doesn't spend the steps' resumes on it."""
        from unittest import mock
        import mc.providers.codex as cx
        codex = self.m.providers["codex"]

        async def wedged(s, prompt):
            raise cx.StartTimeout("Codex didn't answer thread/start within 300 s")
        with mock.patch.object(codex, "start", side_effect=wedged), mock.patch.object(codex, "restart", new=mock.AsyncMock()) as rs:
            a = await self.m.create("codex", "one", project="lab")
            await self.until(lambda: self.status(a["id"]) == "error")
            self.assertIn("thread/start within 300 s", [e["data"]["text"] for e in self.ctx.db.events(a["id"]) if e["kind"] == "error"][0])
            self.assertIsNone(self.m.start_trouble("codex"))  # one failure isn't trouble yet
            b = await self.m.create("codex", "two", project="lab")
            await self.until(lambda: self.status(b["id"]) == "error")
            await self.until(lambda: rs.await_count == 1)  # the connection is restarted, once
            self.assertIn("failed to start 2 times", self.m.start_trouble("codex"))
        # the step whose session never opened a thread goes round again without spending a resume
        now = time.time()
        self.ctx.db.set_state("work_queue", [{"id": "nf1", "lab": "lab", "question": "Q-001", "kind": "task", "text": "x",
                                              "status": "started", "session": b["id"], "added": now, "history": []}])
        self.m.reconcile("lab", {})
        self.m.reconcile("lab", {})
        it = self.m.queue("lab")[0]
        self.assertEqual((it["status"], int(it.get("attempts") or 0), it.get("start_fails")), ("queued", 0, 1))
        self.m._start_fails.clear()  # a session that starts clears it anyway; out of the way of later tests
        self.ctx.db.set_state("work_queue", [])

    async def test_queue_edits_from_threads_dont_overwrite_each_other(self):
        """The stewards' tools edit the queue from worker threads while the event loop edits it too. Each edit reads,
        changes and rewrites the whole queue, so without a lock one of two overlapping edits is lost (2026-11-28 review)."""
        import threading
        from unittest import mock
        now = time.time()
        self.ctx.db.set_state("work_queue", [{"id": x, "lab": "lab", "question": "Q-001", "kind": "task", "text": x,
                                              "status": "queued", "added": now, "history": []} for x in ("a1", "b2")])
        real = self.ctx.db.get_state

        def slow(key, default=None):  # widen the window between reading the queue and writing it back
            v = real(key, default)
            if key == "work_queue":
                time.sleep(0.3)
            return v
        with mock.patch.object(self.ctx.db, "get_state", side_effect=slow):
            ts = [threading.Thread(target=self.m.queue_act, args=("hold", x)) for x in ("a1", "b2")]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual({i["id"]: i["status"] for i in self.m.queue("lab")}, {"a1": "held", "b2": "held"})

    async def test_stream_resumes_where_the_browser_stopped(self):
        """A reconnecting page is sent what it missed from where it actually stopped, told to reload when that's too
        much, and a stream dropped for falling behind ends so the browser reconnects instead of looking connected."""
        import mc.web
        from unittest import mock
        tok = self.ctx.cfg.token()
        s = await self.m.create("codex", "hello", project="lab")
        ids = [self.ctx.db.add_event(s["id"], "system", {"text": f"e{n}"})["id"] for n in range(5)]

        async def read(headers, until=b": connected"):
            r = await self.client.get(f"/api/stream?after={ids[0]}", headers={"Authorization": f"Bearer {tok}", **headers})
            buf = b""
            while until not in buf:
                buf += await asyncio.wait_for(r.content.readany(), 5)
            r.close()
            return buf.decode()
        got = await read({"Last-Event-ID": str(ids[3])})  # the browser repeats its first URL but says where it stopped
        self.assertIn(f"id: {ids[4]}", got)
        self.assertNotIn(f"id: {ids[2]}", got)
        with mock.patch.object(mc.web, "REPLAY", 2):
            self.assertIn('"resync"', await read({}))  # 4 missed, 2 replayable: reload instead of a gap
        with mock.patch.object(mc.web, "PING", 0.2):
            r = await self.client.get("/api/stream", headers={"Authorization": f"Bearer {tok}"})
            await asyncio.wait_for(r.content.readany(), 5)  # connected
            for q in list(self.ctx.hub.subs):
                self.ctx.hub.subs.discard(q)  # what publish() does to a subscriber that fell 5000 messages behind
            async def drained():
                while await r.content.readany():
                    pass
            await asyncio.wait_for(drained(), 5)  # the server ended the stream: the browser will reconnect
            r.close()

    async def test_advisor_reads_everything_and_relays_only_the_directors_words(self):
        """The director's advisor (mc/advisor.py): a read-only Claude chat across every lab. Only the director's browser
        can talk to it; it gets its own read-only tools, never the queue or wake-up tools; its digest needs no model call;
        and it passes on only words quoted from the director's latest message."""
        from mc import advisor as adv
        director = self.ctx.cfg.director_secret()
        browser = {"Cookie": f"mc_session={director}", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "X-MC": "1"}
        tok = {"Authorization": f"Bearer {self.ctx.cfg.token()}", "X-MC": "1"}
        r = await self.client.post("/api/advisor", json={"text": "what is stuck?"}, headers=tok)
        self.assertEqual(r.status, 403)  # a script or agent with the token can't speak to it as the director
        r = await self.client.post("/api/advisor", json={"text": "what is stuck?"}, headers=browser)
        a = (await r.json())["session"]
        self.assertEqual((a["relation"], a["provider"], a["model"]), ("advisor", "claude", "opus"))
        await self.until(lambda: self.status(a["id"]) == "idle")
        opts = self.m.providers["claude"].live[a["id"]]["client"].options
        self.assertIn("mcp__mission_control__advisor_overview", opts.allowed_tools)
        self.assertNotIn("mcp__mission_control__queue_task", opts.allowed_tools)  # it can't queue or wake anything
        self.assertIn("Bash", opts.disallowed_tools)
        self.assertIn("Your role: the director's advisor", opts.system_prompt["append"])
        self.client.session.cookie_jar.clear()
        r = await self.client.get("/api/advisor", headers={"Authorization": f"Bearer {self.ctx.cfg.token()}"})
        d = await r.json()
        self.assertIn("Running:", d["text"])
        self.assertEqual([s["id"] for s in d["sessions"]], [a["id"]])
        # its tools read Spider Lab's records
        self.assertIn(a["id"], adv.run(self.m, a["id"], "list_sessions", {"relation": "advisor"}))
        self.assertIn("what is stuck?", adv.run(self.m, a["id"], "session_log", {"session": a["id"]}))
        self.assertIn("Input tokens", adv.run(self.m, a["id"], "token_ledger", {"days": 1, "by": "role"}))
        self.assertIn("what is stuck", adv.run(self.m, a["id"], "search_events", {"text": "what is stuck"}))
        # relaying: only when the latest message is the director's, and only his exact words
        other = await self.m.create("claude", "hello", project="lab")
        await self.until(lambda: self.status(other["id"]) == "idle")
        await self.client.post("/api/advisor", json={"text": "tell the steward: keep the farm off tonight", "session": a["id"]},
                               headers=browser)
        self.client.session.cookie_jar.clear()
        await self.until(lambda: self.status(a["id"]) == "idle")
        with self.assertRaises(ValueError):
            adv.run(self.m, a["id"], "relay_to_session", {"session": other["id"], "director_words": "start the farm"})
        self.assertEqual(adv.run(self.m, a["id"], "relay_to_session",
                                 {"session": other["id"], "director_words": "keep the farm off tonight", "facts": "the PC is busy"}),
                         f"Sent to {other['id']}.")
        await self.until(lambda: any("relaying the director verbatim" in (e["data"].get("text") or "")
                                     for e in self.ctx.db.events(other["id"]) if e["kind"] == "user"))
        sent = [e for e in self.ctx.db.events(other["id"]) if e["kind"] == "user"][-1]["data"]
        self.assertIn('"keep the farm off tonight"', sent["text"])
        self.assertEqual(sent["via"]["operator"], "advisor")
        await self.m.send(a["id"], "relay: start every farm job", via={"operator": "claude"})  # not the director
        await self.until(lambda: self.status(a["id"]) == "idle")
        with self.assertRaises(ValueError):
            adv.run(self.m, a["id"], "relay_to_session", {"session": other["id"], "director_words": "start every farm job"})

    async def test_director_actions_need_the_director_session(self):
        """Agents can read the token. Browser-only actions need the director's session secret, which login hands the
        browser and agents can't read; a script sending the token as a cookie with browser headers is refused."""
        tok = self.ctx.cfg.token()
        forged = {"Cookie": f"mc_session={tok}", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"}
        r = await self.client.get("/api/improve", headers=forged)
        self.assertEqual(r.status, 403)
        self.assertTrue((await r.json())["relogin"])  # an older browser login: asked to log in again
        r = await self.client.get("/api/state", headers={"Cookie": f"mc_session={tok}"})
        self.assertEqual(r.status, 200)  # ordinary access keeps working for it
        # (2026-11-29 review) the token can't be exchanged for the director session: logging in with it gives ordinary access
        r = await self.client.post("/api/login", json={"token": tok})
        self.assertEqual((await r.json())["director"], False)
        self.assertEqual(r.cookies["mc_session"].value, tok)
        self.client.session.cookie_jar.clear()
        r = await self.client.get("/api/improve", headers={**forged, "Cookie": f"mc_session={tok}"})
        self.assertEqual(r.status, 403)
        # the director's login code (python -m mc login-code, in private/) is what gives the director session
        code = (self.ctx.cfg.dir / "private" / "director-session").read_text().strip()
        self.assertNotEqual(code, tok)
        r = await self.client.post("/api/login", json={"token": code})
        secret = r.cookies["mc_session"].value
        self.client.session.cookie_jar.clear()
        self.assertEqual(((await r.json())["director"], secret), (True, code))
        r = await self.client.get("/api/improve", headers={**forged, "Cookie": f"mc_session={secret}"})
        self.assertEqual(r.status, 200)
        r = await self.client.get("/api/login", headers={"Cookie": f"mc_session={secret}"})
        self.assertEqual(await r.json(), {"authed": True, "director": True})
        r = await self.client.post("/api/login", json={"token": "guess"})
        self.assertEqual(r.status, 401)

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

    async def test_claude_weekly_use_from_raw_windows_and_usage_command(self):
        """The CLI leaves the top-level utilization empty well below a limit; the raw windows carry the week's use,
        and `/usage` (a local command, no tokens) refreshes it between sessions."""
        from mc.providers.claude import rate_limit_reading, usage_week
        reset = time.time() + 5 * 86400
        info = RateLimitInfo(status="allowed", resets_at=int(reset), rate_limit_type="seven_day", utilization=None,
                             raw={"status": "allowed", "resetsAt": int(reset), "rateLimitType": "seven_day",
                                  "unifiedWindows": {"seven_day": {"utilization": 0.36, "resetsAt": int(reset), "status": "allowed"}}})
        r = rate_limit_reading(info)
        self.assertEqual((r["utilization"], r["windows"]["seven_day"]["utilization"]), (0.36, 0.36))
        self.ctx.monitor.claude_rate_limit(r)
        p = self.m.pace()["claude"]
        self.assertEqual((p["used"], p["state"]), (36.0, "over"))  # two days in, the line is near 29%
        self.assertIn("points ahead", self.m.pace_text())
        self.ctx.cfg.data["pace"] = {"ahead_allowed": {"claude": 20}}  # the director lets Claude run ahead this week
        self.assertEqual(self.m.pace()["claude"]["state"], "on")
        self.ctx.cfg.data.pop("pace")
        self.assertFalse(self.m._plan_busy("claude"))
        # a later event about another window keeps the week
        five = RateLimitInfo(status="allowed_warning", resets_at=int(time.time() + 3600), rate_limit_type="five_hour",
                             utilization=0.85, raw={"unifiedWindows": {"five_hour": {"utilization": 0.85, "resetsAt": int(time.time() + 3600)}}})
        self.ctx.monitor.claude_rate_limit(rate_limit_reading(five))
        self.assertEqual(self.m.pace()["claude"]["used"], 36.0)
        self.assertTrue(self.m._plan_busy("claude"))  # the five-hour window is above 80%
        self.ctx.cfg.data["pace"] = {"hard_stop": {"claude": 95}}  # the director's hard stop for Claude
        self.assertFalse(self.m._plan_busy("claude"))
        self.assertTrue(self.m._plan_busy("codex") is False and self.m.hard_stop("codex") == 80)
        self.ctx.cfg.data.pop("pace")
        # `/usage` between sessions: parsed from the command's text, and only while it stays free
        text = "Current week (all models): 41% used · resets Dec 3, 11:59am (America/Phoenix)\nCurrent week (Fable): 8% used"
        self.assertEqual(usage_week(text), 0.41)
        self.assertIsNone(usage_week("no usage here"))
        claude = self.m.providers["claude"]

        def fake_query(cost, turns):
            async def run(prompt, options):
                self.assertEqual((prompt, options.tools, options.max_turns), ("/usage", [], 1))
                yield SystemMessage(subtype="init", data={"apiKeySource": "none"})
                yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=0, is_error=False, num_turns=turns,
                                    session_id="u", total_cost_usd=cost, result=text)
            return run
        claude.usage_query = fake_query(0, 0)
        self.assertEqual(await claude.plan_usage(), 0.41)
        self.ctx.monitor.claude_week(0.41)
        self.assertEqual(self.m.pace()["claude"]["used"], 41.0)
        self.assertAlmostEqual(self.ctx.monitor.claude_week_read(), time.time(), delta=5)
        claude.usage_query = fake_query(0.006, 1)  # it reached the model: never again this process
        self.assertIsNone(await claude.plan_usage())
        self.assertIn("model turn", claude.usage_off)
        claude.usage_query = fake_query(0, 0)
        self.assertIsNone(await claude.plan_usage())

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

    async def test_deploy_drain(self):
        """While a deploy drains, Spider Lab starts nothing new (its own messages wait, queued) so the turns in flight end
        and the restart can come; the director's messages still go through; the restart ends the drain."""
        db = self.ctx.db
        sid = (await self.m.create("claude", "hello", project="lab"))["id"]
        await self.until(lambda: self.status(sid) == "idle")
        (self.ctx.cfg.dir / "DRAIN").write_text("deploy")
        self.assertTrue(self.m.draining())
        self.assertEqual(await self.m.send(sid, "a nudge", via={"nudge": True}), {"queued": True})
        self.assertTrue(any("Held for an update" in (e["data"].get("text") or "") for e in db.events(sid)))
        db.update_session(sid, updated=time.time() - 120)
        await self.m.flush_queues()  # still draining: it stays queued
        self.assertEqual(len(db.get_state("msg_queue", {}).get(sid, [])), 1)
        self.assertNotEqual((await self.m.send(sid, "from the director")).get("queued"), True)
        await self.until(lambda: any("Claude heard: from the director" in (e["data"].get("text") or "") for e in db.events(sid)))
        await self.until(lambda: self.status(sid) == "idle")
        self.assertEqual(len(db.get_state("msg_queue", {}).get(sid, [])), 1)  # the turn's end didn't send the held nudge
        await self.m.dispatch(self.ctx.labs)  # starts nothing while draining
        await self.m.check_wakes()
        self.m.recover()  # the restart
        self.assertFalse(self.m.draining())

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

    async def test_routine_step_errors_dont_wake_the_director(self):
        """(2026-11-29 operational review) An error in a session that runs a queued step is routine: the queue resumes or
        requeues it and the steward re-plans repeated failures, so no push. A steward's or a chat's error still pushes."""
        db, now = self.ctx.db, time.time()
        db.set_state("push_subs", [{"endpoint": "https://web.push.apple.com/test", "keys": {"p256dh": "x", "auth": "y"}}])
        db.set_state("notify_pending", [])
        for sid, rel, target in (("1129-cc0001", "investigation", "lab:lab:Q-1"), ("1129-cc0002", "steward", None),
                                 ("1129-cc0003", None, None)):
            db.add_session({"id": sid, "provider": "codex", "model": "m", "project": "lab", "title": "t", "status": "running",
                            "created": now, "updated": now, "archived": 0, "relation": rel, "target": target})
        db.set_state("work_queue", [{"id": "nq01", "lab": "lab", "question": "Q-1", "kind": "task", "text": "x", "added": now,
                                     "status": "started", "session": "1129-cc0001", "history": []}])
        self.m.emit("1129-cc0001", "error", {"text": "the agent crashed"})
        self.assertEqual(db.get_state("notify_pending", []), [])
        self.m.emit("1129-cc0002", "error", {"text": "the steward crashed"})
        self.m.emit("1129-cc0003", "error", {"text": "a chat crashed"})
        self.assertEqual(len(db.get_state("notify_pending", [])), 2)
        # the external health monitor's note (it restarted Spider Lab) becomes one push once Spider Lab is back, then goes
        from mc.__main__ import watchdog_note
        note = self.ctx.cfg.dir / "watchdog-restart.json"
        note.write_text('{"down_since": "2026-11-29T03:10:00", "restarted": "2026-11-29T03:15:00", "at_logon": false}', encoding="utf-8")
        self.assertIn("health monitor restarted it at 03:15", watchdog_note(self.ctx))
        self.assertFalse(note.exists())
        self.assertIsNone(watchdog_note(self.ctx))
        self.assertEqual(len(db.get_state("notify_pending", [])), 3)
        db.set_state("push_subs", []); db.set_state("notify_pending", []); db.set_state("work_queue", [])

    async def test_records_stay_complete_across_interruptions_restarts_and_archiving(self):
        """(2026-11-29 telemetry review) A step's record keeps every attempt and its tokens across: an interrupted attempt
        requeued by Spider Lab, a session that never started, an archived session, a reopen after done, a restart's
        recovery pass, and the step moving to the queue's archive."""
        from mc import improve
        db, now = self.ctx.db, time.time()
        sess = {"1129-bb0001": ("codex", "ref-1", 300), "1129-bb0002": ("codex", "ref-2", 700), "1129-bb0003": ("codex", None, 0),
                "1129-bb0004": ("claude", "ref-4", 900), "1129-bb0005": ("claude", "ref-5", 400)}
        for sid, (prov, ref, tin) in sess.items():
            db.add_session({"id": sid, "provider": prov, "model": f"{prov}-m", "project": "lab", "title": "t", "status": "idle",
                            "created": now - 900, "updated": now - 100, "archived": 0, "usage": {"input_tokens": tin, "output_tokens": 5},
                            **({"ref": ref} if ref else {})})
            self.m.emit(sid, "user", {"text": f"brief {sid}", "via": None})
        db.update_session("1129-bb0004", archived=1)  # the director archived this session afterwards
        h = lambda *xs: [{"ts": now - 800 + i * 50, **x} for i, x in enumerate(xs)]  # noqa: E731
        interrupted = {"id": "rs01", "lab": "lab", "question": "Q-1", "kind": "task", "load": "tokens", "by": "1126-steward", "text": "a",
                       "added": now - 850, "status": "done", "closed": now - 100, "history": h(
                           {"status": "queued"}, {"status": "started", "by": "mission control", "note": "session 1129-bb0001"},
                           {"status": "interrupted", "by": "mission control", "note": "its session errored"},
                           {"status": "queued", "by": "mission control", "note": "requeued to continue in a new session"},
                           {"status": "started", "by": "mission control", "note": "session 1129-bb0002"}, {"status": "review"},
                           {"status": "done", "by": "1126-steward"})}
        never = {"id": "rs02", "lab": "lab", "question": "Q-1", "kind": "task", "load": "tokens", "by": "1126-steward", "text": "b",
                 "added": now - 850, "status": "done", "closed": now - 100, "start_fails": 1, "history": h(
                     {"status": "queued"}, {"status": "started", "by": "mission control", "note": "session 1129-bb0003"},
                     {"status": "interrupted", "by": "mission control", "note": "its session errored"},
                     {"status": "queued", "by": "mission control", "note": "requeued: its session never started (start failure 1)"},
                     {"status": "started", "by": "mission control", "note": "session 1129-bb0004"}, {"status": "done", "by": "1126-steward"})}
        reopened = {"id": "rs03", "lab": "lab", "question": "Q-1", "kind": "task", "load": "tokens", "by": "1126-steward", "text": "c",
                    "added": now - 850, "status": "done", "closed": now - 100, "history": h(
                        {"status": "queued"}, {"status": "started", "note": "session 1129-bb0005"}, {"status": "done", "by": "1126-steward"},
                        {"status": "queued", "by": "1126-steward", "note": "reopen: the audit found a gap"},
                        {"status": "started", "note": "session 1129-bb0005"}, {"status": "done", "by": "1126-steward"})}
        db.set_state("work_queue", [interrupted, never, reopened])
        self.m.recover()  # a restart's recovery pass touches nothing closed
        self.assertEqual(improve.sync(self.m), 3)
        recs = {r["id"]: r for r in db.steps()}
        a, b, c = recs["rs01"], recs["rs02"], recs["rs03"]
        self.assertEqual((a["attempts"], a["interruptions"], a["sessions"], a["tokens_in"]), (2, 1, ["1129-bb0001", "1129-bb0002"], 1000))
        self.assertEqual([x.get("by") for x in a["data"]["history"] if x["status"] == "queued"][1:], ["mission control"])  # cause kept
        self.assertEqual([x["ref"] for x in b["data"]["attempts"]], [None, "ref-4"])  # the start that never opened a thread
        self.assertEqual(b["tokens_in"], 900)  # the archived session still counts
        self.assertTrue(c["data"]["reopened_after_done"])
        self.assertEqual((c["reopens"], c["first_pass"]), (1, 0))
        # the queue archives a closed step: its record stays as it was, provenance included
        before = {k: recs["rs01"][k] for k in ("attempts", "tokens_in", "provenance")}
        db.set_state("work_archive", [interrupted])
        db.set_state("work_queue", [never, reopened])
        self.assertEqual(improve.sync(self.m), 0)
        self.assertEqual({k: {r["id"]: r for r in db.steps()}["rs01"][k] for k in before}, before)
        db.set_state("work_queue", [])
        db.set_state("work_archive", [])

    async def test_self_improvement_records_and_experiments(self):
        """mc/improve.py and docs/EXPERIMENTS.md: research-trajectory records (missing kept apart from negative), the
        context snapshots, every randomization kept in an append-only table, protocols frozen and amended only as new
        versions, outcomes hidden until the planned analysis, the harm monitor, the final analysis (intention to treat
        and completion, three-way verdict) stored once and reproducible, power, claim history from git, the quality
        measurements, and the privacy boundaries (research.db apart from mc.db, the API, the file guard, exports)."""
        from unittest import mock
        from mc import improve
        from mc.providers.claude import private_denial
        db, now = self.ctx.db, time.time()
        # --- records ---
        for sid, prov, tin in (("1128-aa0001", "claude", 1000), ("1128-aa0002", "codex", 500), ("1128-aa0003", "claude", 200)):
            db.add_session({"id": sid, "provider": prov, "model": f"{prov}-model", "project": "lab", "title": "t", "status": "idle",
                            "created": now, "updated": now, "archived": 0, "usage": {"input_tokens": tin, "output_tokens": 10},
                            "ref": f"ref-{sid}", "verdict": "confirmed" if sid == "1128-aa0003" else None})
        self.m.emit("1128-aa0001", "user", {"text": "the brief", "via": None})  # the opening brief isn't the director
        self.m.emit("1128-aa0001", "user", {"text": "try the other lemma", "via": None})  # this is
        self.m.emit("1128-aa0001", "system", {"text": "Spider Lab pushed this session's work to GitHub: origin/mc/1128-aa0001 at abc1234"})
        h = lambda *xs: [{"ts": now - 1000 + i * 100, **x} for i, x in enumerate(xs)]  # noqa: E731
        task = {"id": "st000001", "lab": "lab", "question": "Q-1", "kind": "task", "load": "tokens", "by": "1126-steward", "provider": "claude",
                "text": "prove C2 of Q-1", "added": now - 1000, "status": "done", "closed": now, "history": h(
                    {"status": "queued"}, {"status": "started", "note": "session 1128-aa0001"}, {"status": "review"},
                    {"status": "queued", "note": "reopened"}, {"status": "started", "note": "session 1128-aa0002"}, {"status": "review"},
                    {"status": "done"})}
        check = {"id": "st000002", "lab": "lab", "question": "Q-1", "kind": "check", "mode": "audit", "load": "tokens", "by": "1126-steward",
                 "text": "audit C2", "after": ["st000001"], "added": now - 300, "status": "done", "closed": now, "session": "1128-aa0003",
                 "history": h({"status": "queued"}, {"status": "started", "note": "session 1128-aa0003"}, {"status": "done"})}
        gone = {"id": "st000003", "lab": "lab", "question": "Q-2", "kind": "task", "load": "tokens", "by": "1126-steward", "text": "x",
                "added": now - 200, "status": "cancelled", "closed": now, "outcome": {"result": "superseded", "note": "re-planned", "by": "1126-steward"},
                "history": h({"status": "queued"}, {"status": "cancelled", "note": "re-planned"})}
        db.set_state("work_queue", [task, check, gone])
        self.assertEqual(improve.sync(self.m), 3)
        self.assertEqual(improve.sync(self.m), 0)  # unchanged: nothing rewritten
        recs = {r["id"]: r for r in db.steps()}
        r = recs["st000001"]
        self.assertEqual((r["attempts"], r["reopens"], r["first_pass"], r["tokens_in"], r["provenance"]), (2, 1, 0, 1500, "backfill"))
        self.assertEqual([a["ref"] for a in r["data"]["attempts"]], ["ref-1128-aa0001", "ref-1128-aa0002"])
        self.assertEqual(r["data"]["human"]["director_messages"], 1)
        self.assertEqual([(a["branch"], a["sha"]) for a in r["data"]["artifacts"]], [("origin/mc/1128-aa0001", "abc1234")])
        self.assertEqual([(v["step"], v["verdict"]) for v in r["data"]["verifiers"]], [("st000002", "confirmed")])
        # --- capture 4 (2026-11-29 telemetry audit) ---
        self.assertEqual(improve.context(self.m)["capture"], improve.CAPTURE_VERSION)  # instrumentation is in the policy context
        # what a session shows after its step closed refreshes the record: tokens (kept apart), pushes, kernel checks
        self.m.update("1128-aa0002", usage={"input_tokens": 900, "output_tokens": 30})  # a ledger increment after the close
        self.m.emit("1128-aa0002", "system", {"text": "Working tree at 0123456789ab (mc/1128-aa0002).", "start_commit": "0123456789abcdef"})
        self.m.emit("1128-aa0002", "system", {"text": "Reasoning effort: low.", "reasoning_effort": "low"})
        for sha in ("def5678", "9abcdef"):
            self.m.emit("1128-aa0002", "system", {"text": f"Spider Lab pushed this session's work to GitHub: origin/mc/1128-aa0002 at {sha}"})
        self.m.emit("1128-aa0002", "system", {"text": "Kernel check: passed.", "formal": {"ok": True, "entries": [{}], "problems": [],
                                                                                         "commit": "9abcdef0", "dirty": False, "resource": False}})
        self.assertEqual(improve.sync(self.m), 1)
        r = {x["id"]: x for x in db.steps()}["st000001"]
        self.assertEqual((r["tokens_in"], r["data"]["tokens_after_close"]["in"]), (1900, 400))
        a2 = r["data"]["attempts"][1]
        self.assertEqual((a2["start_commit"], a2["reasoning_effort"]), ("0123456789abcdef", "low"))
        self.assertEqual([a["sha"] for a in r["data"]["artifacts"]], ["abc1234", "def5678", "9abcdef"])  # every push, not the last
        self.assertEqual([(k["ok"], k["commit"], k["dirty"]) for k in r["data"]["kernel_checks"]], [(True, "9abcdef0", False)])
        # why a step waited: the scheduler's reasons as they change (numbers aside), and the machine as it starts
        wq = db.get_state("work_queue", [])
        db.set_state("work_queue", wq + [{"id": "st000009", "lab": "lab", "question": "Q-1", "kind": "task", "text": "w",
                                          "added": now, "status": "queued", "history": []}])
        for why in ("the CPU is busy: 1 of 16 free", "the CPU is busy: 2 of 16 free", "the disk is nearly full (12 GB free)", None):
            self.m._note_wait("st000009", why)
        waits = next(i for i in db.get_state("work_queue", []) if i["id"] == "st000009")["waits"]
        self.assertEqual([w["reason"] for w in waits], ["the CPU is busy: 1 of 16 free", "the disk is nearly full (12 GB free)", "free to start"])
        self.assertTrue({"running", "disk_gb"} <= set(self.m._start_env()))
        db.set_state("work_queue", wq)
        self.assertEqual(r["data"]["claims_ref"], ["Q-1:C2"])
        self.assertIn("context", r["data"]["missing"])  # closed before capture began: not recorded, and said so
        self.assertIsNone(r["data"]["context"]["at_start"])
        g = recs["st000003"]
        self.assertEqual((g["tokens_in"], g["usd"]), (None, None))  # no session: missing, not zero
        self.assertIn("tokens", g["data"]["missing"])
        self.assertEqual(g["data"]["withdrawal"]["reason"], "re-planned")
        self.assertEqual(recs["st000002"]["verdict"], "confirmed")
        self.assertIsNotNone(db.rconn)  # the research layer lives in research.db, apart from the agents' mc.db
        self.assertFalse(db.q("select name from sqlite_master where name = 'steps'"))
        # --- context snapshots ---
        sha = improve.capture_context(self.m)
        self.assertEqual(improve.capture_context(self.m), sha)
        self.assertEqual(len(db.rows("contexts")), 1)
        self.ctx.cfg.data["pace"] = {"ahead_allowed": {"claude": 20}}
        self.assertNotEqual(improve.capture_context(self.m), sha)  # a policy change is a new context
        self.ctx.cfg.data.pop("pace")
        self.assertTrue(db.rstate("capture_started"))
        # --- power ---
        self.assertAlmostEqual(improve.power_ni(0.85, -0.10, 40), 0.24, places=2)
        self.assertEqual(improve.n_ni(0.85, -0.10, 0.8), 201)
        self.assertEqual(improve.classify(-0.05, 0.08, -0.10), "non-inferior")
        self.assertEqual(improve.classify(-0.30, -0.12, -0.10), "inferior")
        self.assertEqual(improve.classify(-0.15, 0.05, -0.10), "inconclusive")
        self.assertEqual((round(improve.wilson(8, 10)[0], 3), round(improve.wilson(8, 10)[1], 3)), (0.490, 0.943))
        # --- an experiment: frozen, versioned, never silently edited ---
        spec = {"title": "Route to headroom", "hypothesis": "h", "lever": "routing", "unit": "step",
                "eligible": {"kinds": ["task"], "loads": ["tokens", "both"]},
                "arms": [{"name": "control", "description": "the steward's choice"}, {"name": "treatment", "description": "most headroom"}],
                "primary": {"metric": "first_pass", "kind": "non-inferiority", "margin": -0.10, "assumed_rate": 0.85},
                "min_per_arm": 12, "max_days": 21}
        with self.assertRaises(ValueError):
            improve.create(db, {**spec, "lever": "telepathy"})
        exp = improve.create(db, spec)
        self.assertEqual((exp["id"], exp["version"], exp["stage"]), ("E-001", 1, "pilot"))
        self.assertTrue(improve.intact(exp, db))
        self.assertEqual(len(db.rows("protocols")), 1)
        self.assertLess(exp["power"]["power_simulated"], 0.5)
        tampered = {**exp, "min_per_arm": 3}
        self.assertFalse(improve.intact(tampered, db))  # an edited spec no longer matches its hash or the protocol on record
        # assignments: fixed, balanced, written once, with intended and assigned plans and the context
        arms = [improve.arm(exp, f"s{i:05d}") for i in range(400)]
        self.assertTrue(150 < arms.count("treatment") < 250)
        base = {"lab": "lab", "question": "Q-1", "kind": "task", "load": "tokens", "by": "1126-steward", "provider": "claude", "text": "write the section"}
        for bad in ({"by": "director"}, {"model": "gpt-6.2-astra"}, {"pin": True}, {"kind": "check"}, {"load": "cpu"},
                    {"text": "You are a non-author verifier. Reproduce C3."}):
            self.assertFalse(improve.eligible(exp, {**base, **bad}), bad)
        self.m.pace = lambda: {"claude": {"state": "on", "ahead": 12.0}, "codex": {"state": "under", "ahead": -9.0}}
        steps = {}
        for i in range(400):
            if len([s for s in steps.values() if s["arms"]["E-001"]["arm"] == "treatment"]) >= 14 and \
                    len([s for s in steps.values() if s["arms"]["E-001"]["arm"] == "control"]) >= 14:
                break
            it = {**base, "id": f"x{i:05d}", "question": f"Q-{i % 9}"}
            improve.apply(self.m, it)
            if it.get("arms"):
                steps[it["id"]] = it
        asg = db.rows("assignments", "experiment = 'E-001'")
        self.assertEqual(sorted(a["step"] for a in asg), sorted(steps))  # every randomization, in the append-only table
        t0 = next(a for a in asg if a["arm"] == "treatment")
        self.assertEqual((t0["intended_provider"], t0["assigned_provider"], t0["changed"]), ("claude", "codex", 1))
        self.assertTrue(t0["context"] and json.loads(t0["pace"])["codex"]["ahead"] == -9.0)
        counts = {x: sum(1 for a in asg if a["arm"] == x) for x in ("control", "treatment")}
        self.assertTrue(min(counts.values()) == 12 or all(v >= 12 for v in counts.values()))
        extra = {**base, "id": "late00001"}
        improve.apply(self.m, extra)
        self.assertNotIn("arms", extra)  # recruitment complete: nothing beyond the planned population is randomized
        self.assertFalse(db.append("assignments", {"experiment": "E-001", "version": 1, "step": t0["step"], "arm": "control", "ts": now}))  # never overwritten
        del self.m.pace
        # interim: outcomes hidden, harm monitor only
        pop, _ = improve.population(exp, db)
        self.assertEqual(sum(1 for p in pop if p["arm"] == "t"), 12)
        a1 = improve.analyze(exp, db)
        self.assertIn(a1["phase"], ("recruiting", "awaiting outcomes"))
        self.assertNotIn("final", a1)
        self.assertFalse({"k", "rates", "success", "first_pass"} & {k for v in a1["population"].values() for k in v})  # no outcomes yet
        # the harm monitor, mid-study (outcomes still open): a treatment far worse than the margin trips it
        for p_ in [x for x in pop if x["arm"] == "c"][:10] + [x for x in pop if x["arm"] == "t"][:10]:
            db.upsert_step({"id": p_["step"], "lab": "lab", "question": p_["question"], "kind": "task", "result": "done", "closed": now,
                            "first_pass": int(p_["arm"] == "c"), "provider": "codex", "arms": {}, "provenance": "live", "data": {}, "sessions": []})
        hm = improve.analyze(exp, db, store=False)
        self.assertEqual((hm["phase"], hm["harm"]["signal"]), ("awaiting outcomes", True))
        self.assertIn("HARM SIGNAL", hm["reading"])
        # close the population: control does well, treatment badly enough to trip the harm monitor first
        def close(arm_name, n_ok, n_withdrawn=0):
            q = [p for p in pop if p["arm_name"] == arm_name]
            for k, p in enumerate(q):
                st = "cancelled" if k < n_withdrawn else "done"
                ok = k >= n_withdrawn and k < n_withdrawn + n_ok
                hist = [{"ts": now, "status": "queued"}, {"ts": now + 1, "status": "started", "note": "session 1128-aa0002"}]
                hist += [{"ts": now + 2, "status": st}] if (ok or st == "cancelled") else [{"ts": now + 2, "status": "review"},
                                                                                          {"ts": now + 3, "status": "queued"},
                                                                                          {"ts": now + 4, "status": "started"}, {"ts": now + 5, "status": "done"}]
                db.upsert_step({"id": p["step"], "lab": "lab", "question": p["question"], "kind": "task", "result": st, "closed": now + 6,
                                "first_pass": int(ok), "provider": "codex", "arms": {"E-001": {"arm": arm_name}}, "provenance": "live",
                                "data": {"withdrawal": {"reason": "re-planned"} if st == "cancelled" else None}, "sessions": []})
        close("control", 11, 0)
        close("treatment", 0, 0)
        harm = improve.analyze(exp, db, store=False)
        self.assertEqual(harm["phase"], "final")  # all closed: the final analysis, here showing inferiority
        self.assertEqual(harm["final"]["verdict"], "inferior")
        close("treatment", 10, 1)
        a2 = improve.analyze(exp, db)
        f = a2["final"]
        self.assertEqual(f["itt"]["n"], [12, 12])  # every assigned step
        self.assertEqual(f["completion"]["n"], [12, 11])  # the withdrawn step is out of the completion analysis
        self.assertEqual(f["itt"]["k"], [11, 10])
        self.assertIn(f["verdict"], ("non-inferior", "inconclusive", "inferior"))
        self.assertTrue(f["reading"].startswith("PILOT "))
        self.assertEqual(a2["population"]["treatment"]["withdrawn"], 1)
        self.assertEqual(a2["population"]["treatment"]["withdrawal_reasons"], ["re-planned"])
        self.assertEqual(len(db.rows("analyses", "kind = 'final'")), 1)
        close("treatment", 12, 0)  # data changed under a stored final analysis:
        self.assertEqual(improve.analyze(exp, db)["final"], f)  # the stored result stands
        self.assertFalse(improve.reproduce(exp, db))  # and the change is detected
        # amendments: new versions with their reason, flagged when substantive after data
        with self.assertRaises(ValueError):
            improve.amend(db, "E-001", {"min_per_arm": 20}, "")
        e2 = improve.amend(db, "E-001", {"min_per_arm": 20}, "pilot extended")
        self.assertEqual((e2["version"], len(db.rows("protocols"))), (2, 2))
        self.assertTrue(e2["amendments"][0]["substantive_after_data"])
        self.assertTrue(improve.intact(e2, db))
        # --- claim history from git, and the quality measurements ---
        work = self.tmp / "qw"
        git(self.tmp, "clone", "-q", str(self.tmp / "proj.git"), str(work))
        (work / "lab" / "questions").mkdir(parents=True)
        for st, by in (("written", ""), ("reviewed", " | verified_by: Fable audit 1128-aa0003 | evidence: a.md"),
                       ("refuted", " | verified_by: Fable audit 1128-aa0003 | evidence: a.md")):
            (work / "lab" / "LAB.md").write_text("---\nname: Test Lab\n---\n")
            (work / "lab" / "questions" / "Q-1.md").write_text(f"---\nid: Q-1\ntitle: q\npriority: primary\n---\n## Claim standing\n- C1: {st}{by}\n")
            git(work, "add", "-A"); git(work, "commit", "-qm", st)
        git(work, "push", "-q", "origin", "main")
        self.ctx.projects.clone("proj")
        self.assertEqual(improve.claims_sync(self.m), 3)
        self.assertEqual(improve.claims_sync(self.m), 0)
        # claim evidence (capture 4): per commit, the claims whose verified_by/evidence text changed; replayed in order
        ce = db.rows("claim_evidence", "lab = ?", ("lab",), order="ts, seq")
        self.assertEqual(len(ce), 3)
        changed = [json.loads(x["changed"]) for x in ce]
        self.assertEqual(changed[2], {})  # the third commit changed the standing, not who verified it
        self.assertIn("Fable audit 1128-aa0003", changed[1]["Q-1:C1"])
        self.assertEqual([s for _, s, _ in improve.claim_history(db, "lab")["Q-1:C1"]], ["written", "reviewed", "refuted"])
        ql = improve.quality(db, "lab")
        self.assertEqual((ql["claims_reached_review"], ql["claims_refuted_or_superseded"]), (1, 1))
        self.assertEqual(ql["tasks_by_linked_verification"]["confirmed"], 1)
        # --- privacy ---
        home = self.ctx.cfg.dir
        self.assertIsNotNone(private_denial("Read", {"file_path": "C:/Users/<you>/.mission-control/research.db"}))
        self.assertIsNotNone(private_denial("Read", {"file_path": str(Path("C:/Users/<you>/.mission-control") / "research.db")}))
        self.assertIsNotNone(private_denial("Bash", {"command": "sqlite3 C:/Users/<you>/.mission-control/research.db .dump"}))
        self.assertIsNotNone(private_denial("Bash", {"command": "type C:\\Users\\user\\.mission-control\\token"}))
        self.assertIsNone(private_denial("Bash", {"command": "python tools/mc-launch.py 1126-x task Q-1 --brief y"}))
        self.assertIsNone(private_denial("Read", {"file_path": "C:/Users/<you>/.mission-control/mc.db"}))  # operational state stays open
        improve.ensure_private(home)
        self.assertIn("*", (home / ".gitignore").read_text())
        repo = self.tmp / "tracked"
        repo.mkdir()
        git(repo, "init", "-q")
        self.assertIsNotNone(improve.export_allowed(repo / "exports"))  # never into a tracked folder
        (repo / ".gitignore").write_text("exports/\n")
        self.assertIsNone(improve.export_allowed(repo / "exports"))
        out = home / "exports" / "test"  # the private exports folder (its .gitignore keeps it out of any repository)
        m = improve.export_bundle(db, out)
        self.assertEqual(m["files"]["steps.jsonl"]["rows"], len(db.steps()))
        self.assertEqual(m["files"]["assignments.jsonl"]["rows"], len(asg))
        import hashlib
        self.assertEqual(hashlib.sha256((out / "steps.jsonl").read_bytes()).hexdigest(), m["files"]["steps.jsonl"]["sha256"])
        self.assertNotIn("events.jsonl", m["files"])  # transcripts only on request
        # orchestration overhead and attribution travel with the dataset (capture 4): every session, the ledger, plan
        # history and claim evidence
        self.assertEqual(m["files"]["sessions.jsonl"]["rows"], len(db.sessions(include_archived=True)))
        self.assertEqual(m["files"]["ledger.jsonl"]["rows"], len(db.ledger(0)))
        self.assertIn("plan_history.jsonl", m["files"])
        self.assertEqual(m["files"]["claim_evidence.jsonl"]["rows"], 3)
        tok = self.ctx.cfg.token()
        r = await self.client.get("/api/improve", headers={"Authorization": f"Bearer {tok}"})
        self.assertEqual(r.status, 403)  # a script or agent with the token can't read the dataset
        r = await self.client.get("/api/improve", headers={"Cookie": f"mc_session={tok}", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"})
        self.assertEqual(r.status, 403)  # nor by sending the token as the browser's cookie
        director = self.ctx.cfg.director_secret()  # what the director's browser holds after logging in
        r = await self.client.get("/api/improve", headers={"Cookie": f"mc_session={director}", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"})
        s = await r.json()
        self.assertEqual((r.status, s["experiments"][0]["id"]), (200, "E-001"))
        # approved 11-28: a prospective difficulty, the director's optional reasons, each attempt's brief hash
        with self.assertRaises(ValueError) as e:
            self.m.queue_add("lab", self.ctx.labs, "task", "Q-1", "x", difficulty="impossible")
        self.assertIn("routine, standard, hard", str(e.exception))
        rec1 = {x["id"]: x for x in db.steps()}["st000001"]
        self.assertEqual(rec1["data"]["attempts"][0]["brief_sha256"], hashlib.sha256(b"the brief").hexdigest())
        self.assertIn("difficulty", rec1["data"]["missing"])  # backfilled steps never had one
        db.add_session({"id": "1128-rs0001", "provider": "claude", "model": "m", "project": "lab", "title": "t", "status": "paused",
                        "created": now, "updated": now, "archived": 0})
        self.m.emit("1128-rs0001", "user", {"text": "brief", "via": {"queue": True}})
        with self.assertRaises(ValueError):
            await self.m.send("1128-rs0001", "x", reason="vibes")
        await self.m.send("1128-rs0001", "use the other lemma", reason="redirect")  # paused: queued, recorded
        rq = {**base, "id": "rs000001", "status": "done", "closed": now, "difficulty": "hard", "session": "1128-rs0001", "added": now,
              "history": [{"ts": now, "status": "queued", "by": "1126-steward"}, {"ts": now, "status": "started", "note": "session 1128-rs0001"},
                          {"ts": now, "status": "held", "by": "director", "reason": "priority"}, {"ts": now, "status": "done"}]}
        rr = improve.record(rq, db)
        self.assertEqual((rr["data"]["difficulty"], sorted(rr["data"]["human"]["reasons"])), ("hard", ["priority", "redirect"]))
        self.assertNotIn("difficulty", rr["data"]["missing"])
        nq = {**base, "id": "nr000001", "status": "held", "history": [{"ts": now - 600, "status": "queued", "by": "director"},
                                                                        {"ts": time.time(), "status": "held", "by": "director"}]}
        db.set_state("work_queue", [nq])
        self.m.note_reason("nr000001", "scope")
        h2 = db.get_state("work_queue")[0]["history"]
        self.assertEqual((h2[-1].get("reason"), h2[0].get("reason")), ("scope", None))  # only the action just taken
        # research.db lives in private/, moved there from its first home with its WAL files
        self.assertTrue((home / "private" / "research.db").exists())
        old = self.tmp / "oldhome"
        old.mkdir()
        c0 = sqlite3.connect(old / "research.db"); c0.execute("create table t (x)"); c0.commit(); c0.close()
        from mc.db import DB
        DB(old / "mc.db")
        self.assertEqual(((old / "research.db").exists(), (old / "private" / "research.db").exists()), (False, True))
        self.assertIsNotNone(private_denial("Read", {"file_path": "C:/Users/<you>/.mission-control/private/research.db"}))
        self.assertIsNotNone(private_denial("Bash", {"command": "type C:/Users/<you>/.mission-control/research/BACKLOG.md"}))
        # the Codex boundary: where the sandbox group exists, the private folders deny it at the OS level
        if os.name == "nt" and subprocess.run(["net", "localgroup", "CodexSandboxUsers"], capture_output=True).returncode == 0:
            applied = improve.ensure_private(home)
            self.assertEqual(len(applied), 4)  # private/, exports/, research/ and push/ (the push-signing key, 2026-11-29)
            self.assertTrue(any(a.endswith("push") for a in applied))
            acl = lambda: subprocess.run(["icacls", str(home / "private")], capture_output=True, text=True).stdout  # noqa: E731
            self.assertEqual(acl().count("CodexSandboxUsers:(OI)(CI)(N)"), 1)  # an explicit deny-all for the sandbox group
            self.assertEqual(len(improve.ensure_private(home)), 4)
            self.assertEqual(acl().count("CodexSandboxUsers:(OI)(CI)(N)"), 1)  # idempotent: not added twice
        # a director's move of an experiment step is a recorded deviation; its arm stays
        q = {**base, "id": "dv000001", "status": "queued", "history": [], "arms": {"E-001": {"arm": "treatment", "from": "claude", "to": "codex"}}, "provider": "codex"}
        db.set_state("work_queue", [q])
        self.m.queue_act("provider", "dv000001", provider="claude")
        moved = db.get_state("work_queue")[0]
        self.assertEqual((moved["deviations"][0]["from"], moved["deviations"][0]["to"], moved["arms"]["E-001"]["arm"]), ("codex", "claude", "treatment"))

    async def test_phone_notifications(self):
        """Pushes to the director's phone (mc/push.py, mc/notify.py): the RFC 8291 encryption, what queues (decisions,
        discoveries, issues) and what doesn't, bursts merged into one push, quiet hours holding all but issues, a gone
        phone forgotten, and the page's API."""
        from datetime import datetime
        from types import SimpleNamespace
        from unittest import mock
        from cryptography.hazmat.primitives.asymmetric import ec
        from mc import push
        from mc.notify import in_quiet
        # RFC 8291's worked example, byte for byte
        body = push.encrypt(b"When I grow up, I want to be a watermelon",
                            push.unb64u("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"),
                            push.unb64u("BTBZMqHH6r4Tts7J_aSIgg"), push.private_from_raw(push.unb64u("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")),
                            push.unb64u("DGv6ra1nlYgDCS1FRnbzlw"))
        self.assertEqual(push.b64u(body), "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
                                          "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
        ua, secret = ec.generate_private_key(ec.SECP256R1()), os.urandom(16)
        sub = {"endpoint": "https://push.example/abc", "keys": {"p256dh": push.b64u(push._raw_public(ua)), "auth": push.b64u(secret)}}
        got, codes = [], [201]

        def service(s, msg, vapid, **kw):  # stands in for the push service: the phone's side decrypts what it relays
            enc = push.encrypt(json.dumps(msg).encode(), push.unb64u(s["keys"]["p256dh"]), push.unb64u(s["keys"]["auth"]))
            self.assertTrue(vapid.header(s["endpoint"]).startswith("vapid t="))
            got.append(json.loads(push.decrypt(enc, ua, secret)))
            return codes[0]
        n = self.ctx.notifier
        n.sender = service
        self.assertFalse(n.add("issue", "x"))  # nothing queues before a phone subscribes
        n.subscribe(sub, "iPhone")
        n.set_settings({"quiet": ""})
        # an issue: a session stopping with an error, pushed at once
        self.ctx.db.add_session({"id": "1128-nt0001", "provider": "claude", "project": "lab", "title": "x", "status": "idle",
                                 "created": time.time(), "updated": time.time(), "archived": 0})
        self.m.emit("1128-nt0001", "error", {"text": "Claude Code session stopped"})
        self.assertEqual(n.flush(), 1)
        self.assertEqual((got[-1]["title"], got[-1]["url"]), ("Issue", "/#s=1128-nt0001"))
        self.assertIn("Test Lab", got[-1]["body"])
        # the registry: the first look records where it stands; then a new inbox item, a claim reaching reviewed and a
        # release turning ready queue; a claim refuted doesn't
        snap = {"claims": {"Q-1:C1": "written", "Q-1:C2": "reviewed"}, "publications": {"r1": "draft"},
                "inbox": [{"status": "open", "title": "Old question"}]}
        labs = SimpleNamespace(spec=lambda pid: {"repo": "proj"} if pid == "lab" else None, snapshot=lambda pid: snap)
        with mock.patch("mc.notify.shutil.disk_usage", return_value=SimpleNamespace(free=500e9)):
            n.watch(labs, self.m, force=True)
            self.assertEqual(self.ctx.db.get_state("notify_pending"), [])
            snap = {"claims": {"Q-1:C1": "reviewed", "Q-1:C2": "refuted"}, "publications": {"r1": "ready"},
                    "inbox": [{"status": "open", "title": "Old question"}, {"status": "open", "title": "Which bound?"}]}
            n.watch(labs, self.m, force=True)
        pend = self.ctx.db.get_state("notify_pending")
        self.assertEqual(sorted(p["kind"] for p in pend), ["decision", "decision", "discovery"])
        self.assertIn("Test Lab: Q-1 C1 is now reviewed", [p["text"] for p in pend])
        self.assertEqual(n.flush(), 0)  # inside the gap after the last push
        self.ctx.db.set_state("notify_last", time.time() - 600)
        self.assertEqual(n.flush(), 1)  # the burst goes as one push
        self.assertEqual((got[-1]["title"], got[-1]["url"]), ("Spider Lab: 3 updates", "/#lab=lab"))
        with mock.patch("mc.notify.shutil.disk_usage", return_value=SimpleNamespace(free=500e9)):
            n.watch(labs, self.m, force=True)
        self.assertEqual(self.ctx.db.get_state("notify_pending"), [])  # nothing new: nothing again
        # quiet hours hold all but issues
        n.set_settings({"quiet": "00:00-23:59"})
        self.ctx.db.set_state("notify_last", 0)
        n.add("discovery", "held for the morning", key="k1")
        self.assertEqual(n.flush(), 0)
        n.add("issue", "the farm is down", key="k2")
        self.assertEqual(n.flush(), 1)
        self.assertEqual(got[-1]["body"], "the farm is down")
        self.assertEqual([p["text"] for p in self.ctx.db.get_state("notify_pending")], ["held for the morning"])
        self.assertTrue(in_quiet("23:00-07:00", datetime(2026, 11, 28, 2, 0).timestamp()))
        self.assertFalse(in_quiet("23:00-07:00", datetime(2026, 11, 28, 12, 0).timestamp()))
        self.assertFalse(in_quiet("", time.time()))
        # a kind switched off doesn't queue; a phone the service says is gone (410) is forgotten
        n.set_settings({"discovery": False, "quiet": ""})
        self.assertFalse(n.add("discovery", "off", key="k3"))
        codes[0] = 410
        self.ctx.db.set_state("notify_last", 0)
        n.add("issue", "gone", key="k4")
        n.flush()
        self.assertEqual(n.subscriptions(), [])
        # the page's API: the key to subscribe with, subscribing, settings, a test push
        codes[0] = 201
        h = {"Authorization": f"Bearer {self.ctx.cfg.token()}", "X-MC": "1"}
        st = await (await self.client.get("/api/push", headers=h)).json()
        r = await self.client.post("/api/push/subscribe", json={"subscription": sub}, headers=h)
        self.assertEqual(r.status, 403)  # (2026-11-29) the token, which agents can read, can't subscribe a device
        h = {"Cookie": f"mc_session={self.ctx.cfg.director_secret()}", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors",
             "X-MC": "1"}
        self.assertEqual(len(push.unb64u(st["key"])), 65)  # an uncompressed P-256 public key
        r = await self.client.post("/api/push/subscribe", json={"subscription": sub}, headers=h)
        self.assertEqual(len((await r.json())["devices"]), 1)
        r = await self.client.post("/api/push/settings", json={"quiet": "nonsense"}, headers=h)
        self.assertEqual(r.status, 400)
        r = await self.client.post("/api/push/test", json={}, headers=h)
        self.assertEqual((await r.json())["sent"], {"push.example …le/abc": 201})
        self.assertEqual(got[-1]["body"], "Notifications work on this device.")

    async def test_kernel_check_cut_off_by_restart_runs_again(self):
        """A restart during a formalization's kernel check (it runs in the server's process) left its verdict pending
        for good; at start-up Spider Lab runs it again, and only once."""
        sid, now = "1128-kc0001", time.time()
        self.ctx.db.add_session({"id": sid, "provider": "codex", "model": "x", "project": "lab", "title": "Formalization: Q-001 · C1",
                                 "status": "idle", "relation": "verify", "target": "lab:lab:Q-001", "verdict": "pending",
                                 "created": now, "updated": now, "archived": 0})
        self.m.emit(sid, "assistant", {"text": "Formalized part of C1.\n\nVERDICT: inconclusive"})
        self.m.emit(sid, "system", {"text": f"{self.m.KERNEL_START} (clean build, #print axioms)."})
        ran = []
        entry = {"claim": "Q-001:C1", "scope": "part", "part": "the base case", "theorem": "Lab.t", "module": "Lab.A",
                 "ok": True, "axioms": ["propext"], "problems": []}
        self.m.kernel_check = lambda s, pid, only=None: ran.append(s["id"]) or {"ok": True, "entries": [entry], "problems": [], "log": ""}
        self.assertEqual(self.m.resume_kernel_checks(), [sid])
        await self.until(lambda: self.ctx.db.session(sid)["verdict"] == "confirmed")
        self.assertEqual(ran, [sid])
        self.assertIn("running it again", " ".join(e["data"].get("text") or "" for e in self.ctx.db.events(sid)))
        self.assertEqual(self.m.resume_kernel_checks(), [])  # it has its verdict now

    async def test_kernel_check_memory_failure_is_retried_not_a_proof_failure(self):
        """A kernel check whose build ran out of memory or time is run again (one at a time), and if it still can't
        finish its verdict is inconclusive, never "problems found"; the summary says which commit it checked."""
        sid, now = "1128-kc0002", time.time()
        self.ctx.db.add_session({"id": sid, "provider": "codex", "model": "x", "project": "lab", "title": "Formalization: Q-001 · C1",
                                 "status": "idle", "relation": "verify", "target": "lab:lab:Q-001", "verdict": None,
                                 "created": now, "updated": now, "archived": 0})
        self.m.emit(sid, "assistant", {"text": "Formalized C1.\n\nVERDICT: confirmed"})
        entry = {"claim": "Q-001:C1", "scope": "full", "theorem": "Lab.t", "module": "Lab.A", "axioms": None}
        oom = {"ok": False, "resource": True, "commit": "0123456789abcdef", "dirty": False, "problems": [], "log": "",
               "entries": [{**entry, "ok": False, "problems": ["the build stopped for want of memory or time (exit 1), not because of a proof; see the log"]}]}
        good = {"ok": True, "resource": False, "commit": "0123456789abcdef", "dirty": False, "problems": [], "log": "",
                "entries": [{**entry, "ok": True, "axioms": ["propext"], "problems": []}]}
        runs = [oom, good]
        self.m.KERNEL_RETRY = (1,)
        self.m.kernel_check = lambda s, pid, only=None: runs.pop(0)
        self.m._lab_check_done(self.ctx.db.session(sid))
        await self.until(lambda: self.ctx.db.session(sid)["verdict"] == "confirmed")
        text = " ".join(e["data"].get("text") or "" for e in self.ctx.db.events(sid))
        self.assertIn("tries again", text)
        self.assertIn("Checked commit 0123456789ab", text)
        sid2 = "1128-kc0003"
        self.ctx.db.add_session({"id": sid2, "provider": "codex", "model": "x", "project": "lab", "title": "Formalization: Q-001 · C1",
                                 "status": "idle", "relation": "verify", "target": "lab:lab:Q-001", "verdict": None,
                                 "created": now, "updated": now, "archived": 0})
        self.m.emit(sid2, "assistant", {"text": "Formalized C1.\n\nVERDICT: confirmed"})
        self.m.kernel_check = lambda s, pid, only=None: oom
        self.m._lab_check_done(self.ctx.db.session(sid2))
        await self.until(lambda: self.ctx.db.session(sid2)["verdict"] == "inconclusive", timeout=15)
        self.assertIn("NOT COMPLETED", " ".join(e["data"].get("text") or "" for e in self.ctx.db.events(sid2)))
        # a formalization whose turn ended on a wake-up of its own (its Lean run isn't done) hasn't handed back: no kernel
        # check until a turn ends with no job of its own pending (2026-11-29: 18 checks in a morning, each a clean build)
        sid3, ran = "1129-kc0004", []
        self.ctx.db.add_session({"id": sid3, "provider": "codex", "model": "x", "project": "lab", "title": "Formalization: Q-001 · C1",
                                 "status": "idle", "relation": "verify", "target": "lab:lab:Q-001", "verdict": None,
                                 "created": now, "updated": now, "archived": 0})
        self.ctx.db.update_session(sid3, wake=[{"id": "W-1", "text": "inspect stage 28", "at": time.time() + 600}])
        self.m.kernel_check = lambda s, pid, only=None: ran.append(s["id"]) or good
        self.m._lab_check_done(self.ctx.db.session(sid3))
        await asyncio.sleep(0.2)
        self.assertEqual((ran, self.ctx.db.session(sid3)["verdict"]), ([], None))
        self.assertNotIn(self.m.KERNEL_START, " ".join(e["data"].get("text") or "" for e in self.ctx.db.events(sid3)))
        self.ctx.db.update_session(sid3, wake=[{"id": "W-2", "text": "daily look", "at": time.time() + 600, "every": 86400}])
        self.m._lab_check_done(self.ctx.db.session(sid3))  # a recurring rule isn't a job of its own: it hands back
        await self.until(lambda: self.ctx.db.session(sid3)["verdict"] == "confirmed")
        self.assertEqual(ran, [sid3])

    async def test_release_rules(self):
        """(2026-11-30) Publish does the whole release: the record's `release` names the result's own repository and tag,
        and while the tag isn't there Publish pushes the staged `release_tree` on top of `release_base` and tags it. In a
        lab that formalizes before publishing, the release carries a Lean project unless `formal_exception` says why
        not. GitHub's answer (asked without credentials) is cached and asked off the caller's thread. The README links
        the release without an "@", which the leak scan would read as an email."""
        import mc.labs as L
        from mc.labs import ReleaseCheck, github_release, lean_root, leak_scan, parse_release, public_readme, release_gate
        self.assertEqual(parse_release("someone/fractional-coloring-planar-graphs@v0.2.0"),
                         ("someone", "fractional-coloring-planar-graphs", "v0.2.0"))
        self.assertEqual(parse_release("https://github.com/o/r.git @ v1"), ("o", "r", "v1"))
        self.assertIsNone(parse_release("o/r"))
        self.assertEqual(lean_root(["README.md", "lean/lean-toolchain", "lean/lakefile.toml", "lean/P/Main.lean"]), "lean/")
        self.assertIsNone(lean_root(["lean/lean-toolchain", "lean/lakefile.toml"]))  # no Lean sources: not a project
        gh = {"public": True, "head": "", "tag": False, "lean": None, "why": ""}
        ask = lambda key: gh  # noqa: E731
        lean_tree = {"files": {"lean/lean-toolchain": ["100644", "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"]}, "lean": "lean/", "problems": []}
        pub = {"claims": ["Q-9:C1"]}
        self.assertIn("`release`", release_gate(pub, ask, None, True)[0])  # a Lean lab names its release
        self.assertEqual(release_gate(pub, ask, None, False), [])  # any other lab needn't
        self.assertEqual(release_gate({**pub, "formal_exception": "withheld until the paper's review"}, ask, None, True), [])
        self.assertEqual(release_gate({**pub, "kind": "remark"}, ask, None, True), [])  # private to the authors
        self.assertIn("isn't owner/repo@tag", release_gate({**pub, "release": "just-a-name"}, ask, None, True)[0])
        pub["release"] = "o/r@v0.2.0"
        self.assertIn("`release_tree`", release_gate(pub, ask, None, True)[0])  # no tag yet and nothing staged to push
        pub["release_tree"] = "lab/staging/r"
        self.assertEqual(release_gate(pub, ask, lean_tree, True), [])  # an empty repository: Publish pushes and tags
        self.assertIn("no Lean project", release_gate(pub, ask, {**lean_tree, "lean": None}, True)[0])
        self.assertEqual(release_gate(pub, ask, {**lean_tree, "lean": None}, False), [])  # not a Lean lab
        self.assertEqual(release_gate(pub, ask, {**lean_tree, "problems": ["release tree: x: an email address"]}, True),
                         ["release tree: x: an email address"])
        gh["head"] = "e8ba057f74dea940f6076049c1045940270e696f"
        self.assertIn("`release_base`", release_gate(pub, ask, lean_tree, True)[0])  # never over work it didn't start from
        pub["release_base"] = "e8ba057"
        self.assertEqual(release_gate(pub, ask, lean_tree, True), [])
        pub["release_base"] = "1234567"
        self.assertIn("restage it", release_gate(pub, ask, lean_tree, True)[0])  # the branch moved since staging
        from mc.labs import tree_sha
        gh.update(head="f" * 40, head_tree=tree_sha(lean_tree["files"]), head_parents=["1234567" + "0" * 33])
        self.assertEqual(release_gate(pub, ask, lean_tree, True), [])  # pushed on its base without its tag: a retry tags it
        gh["head_parents"] = ["9" * 40]
        self.assertIn("restage it", release_gate(pub, ask, lean_tree, True)[0])  # the same files on another base: no
        for k in ("head_tree", "head_parents"):
            gh.pop(k)
        gh.update(tag=True, lean=True)
        self.assertEqual(release_gate(pub, ask, None, True), [])  # released already: Publish links it
        gh["lean"] = False
        self.assertIn("without a Lean project", release_gate(pub, ask, None, True)[0])
        self.assertEqual(release_gate(pub, ask, None, False), [])
        gh.update(public=False)
        self.assertIn("create it there as a public repository", release_gate(pub, ask, None, True)[0])
        self.assertIn("asking GitHub", release_gate(pub, lambda key: dict(ReleaseCheck.ASKING), None, True)[0])
        api: dict = {}
        old, L._github = L._github, (lambda path: api.get(path, 404))
        try:
            self.assertFalse(github_release("o", "r", "v1")["public"])  # a private repository is a 404 to anyone
            api["/repos/o/r"] = {"private": False}
            api["/repos/o/r/git/ref/heads/main"] = 409  # an empty repository
            self.assertEqual({k: v for k, v in github_release("o", "r", "v1").items() if k != "why"},
                             {"public": True, "head": "", "tag": False, "lean": None})
            api["/repos/o/r/git/ref/heads/main"] = {"object": {"sha": "ABC1234"}}
            api["/repos/o/r/git/ref/tags/v1"] = {"ref": "refs/tags/v1"}
            api["/repos/o/r/git/trees/v1?recursive=1"] = {"tree": [{"path": "paper.pdf", "type": "blob"},
                                                                   {"path": "lean/lean-toolchain", "type": "blob"}]}
            self.assertEqual((github_release("o", "r", "v1")["head"], github_release("o", "r", "v1")["lean"]), ("abc1234", False))
            api["/repos/o/r/git/trees/v1?recursive=1"]["tree"] += [{"path": "lean/lakefile.toml", "type": "blob"},
                                                                    {"path": "lean/Proof/Main.lean", "type": "blob"}]
            self.assertTrue(github_release("o", "r", "v1")["lean"])
            api["/repos/o/r"] = 403
            self.assertIsNone(github_release("o", "r", "v1")["public"])  # rate-limited: not an answer
            self.assertIsNone(L.github_public("o/r"))
            self.assertFalse(L.github_public("o/private-notes"))
            api["/repos/o/r"] = {"private": False}
            self.assertTrue(L.github_public("o/r"))
        finally:
            L._github = old
        asked = []
        rc = ReleaseCheck(ask=lambda *key: asked.append(key) or {"public": True, "tag": True})
        self.assertIsNone(rc.get(("o", "r", "v1", "main"))["public"])  # answers at once, asks in the background
        await self.until(lambda: rc.get(("o", "r", "v1", "main"))["public"] is True)
        self.assertEqual(asked, [("o", "r", "v1", "main")])  # once, then kept
        broken = ReleaseCheck(ask=lambda *key: 1 / 0)
        broken.get(("o", "r", "v1", "main"))
        await self.until(lambda: "failed" in broken.get(("o", "r", "v1", "main"))["why"])  # doesn't stay "asking"
        readme = public_readme({"slug": "x", "title": "T", "release": "o/fractional-coloring@v0.2.0",
                                "sections": {"Public text": "Hi."}}, "Lab", "2026-11-30")
        self.assertIn("[o/fractional-coloring, tag v0.2.0](https://github.com/o/fractional-coloring/tree/v0.2.0)", readme)
        self.assertEqual(leak_scan(readme, []), [])

    async def test_formal_rules(self):
        """The kernel check's rules that don't need Lean: what counts as cheating in a source (prose doesn't), the pins,
        the registry of formalized claims, and how a claim's three verification axes are read."""
        from mc import formal
        from mc.labs import claim_axes, formal_gate
        qs = [{"id": "Q-9", "axes": {"C1": {"formal": "part"}, "C2": {"formal": "registered"}}}]
        self.assertIn("only in parts", formal_gate({"claims": ["Q-9:C1"]}, qs)[0])  # parts aren't the theorem
        self.assertEqual(formal_gate({"claims": ["Q-9:C1"], "formal_exception": "the planar drawing step: no Mathlib planarity"}, qs), [])
        qs[0]["axes"]["C3"] = {"formal": "full"}
        self.assertEqual(formal_gate({"claims": ["Q-9:C3"]}, qs), [])
        self.assertEqual([g.split(" ")[0] for g in formal_gate({"claims": ["Q-9:C1", "Q-9:C2"]}, qs)], ["Q-9:C1", "Q-9:C2"])  # listed isn't checked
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
        # a build that couldn't allocate memory is a resource failure, not a proof failure; the whole log is kept
        (wt / "lean" / "Lab").mkdir()
        (wt / "lean" / "Lab" / "A.lean").write_text("theorem t : 1 = 1 := rfl\n")
        from unittest import mock
        with mock.patch("mc.formal._run", return_value=(1, "error: Lab/A.lean:1:0: failed to allocate 631832 bytes for file 'x.olean'")):
            r = formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.99.0"}, log_file=self.tmp / "klogs" / "k.log")
        self.assertTrue(r["resource"])
        self.assertIn("memory or time", r["entries"][0]["problems"][0])
        self.assertIn("failed to allocate", (self.tmp / "klogs" / "k.log").read_text(encoding="utf-8"))
        # (2026-11-29) a ".gz" log is written compressed, with the same content
        with mock.patch("mc.formal._run", return_value=(1, "error: Lab/A.lean:1:0: failed to allocate 631832 bytes for file 'x.olean'")):
            r2 = formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.99.0"}, log_file=self.tmp / "klogs" / "k.log.gz")
        import gzip
        self.assertEqual(r2["log_file"], str(self.tmp / "klogs" / "k.log.gz"))
        self.assertEqual(gzip.decompress((self.tmp / "klogs" / "k.log.gz").read_bytes()).decode("utf-8"),
                         (self.tmp / "klogs" / "k.log").read_text(encoding="utf-8"))
        # (2026-11-29) a streamed run: all of it reaches the log, only the tail stays in memory, and a memory-failure line
        # that scrolled out of the tail still comes back; a run past its time limit is killed and reads as a resource stop
        import sys
        sink = formal._Log(self.tmp / "klogs" / "s.log.gz", "head\n")
        code, out = formal._run([sys.executable, "-c", "print('error: failed to allocate 8 bytes')\nfor _ in range(5000): print('x' * 99)"],
                                self.tmp, 60, sink=sink)
        sink.close()
        self.assertEqual(code, 0)
        self.assertLess(len(out), formal.TAIL + 200)
        self.assertTrue(out.startswith("error: failed to allocate"))
        body = gzip.decompress((self.tmp / "klogs" / "s.log.gz").read_bytes()).decode("utf-8")
        self.assertTrue(body.startswith("head\nerror: failed to allocate"))
        self.assertEqual(body.count("x" * 99), 5000)
        code, out = formal._run([sys.executable, "-c", "import time; print('start', flush=True); time.sleep(30)"], self.tmp, 2,
                                sink=formal._Log(None, ""))
        self.assertEqual(code, 124)
        self.assertTrue(formal.RESOURCE_RE.search(out))
        self.assertTrue(formal.summary(r).startswith("Kernel check: NOT COMPLETED"))
        with mock.patch("mc.formal._run", return_value=(1, "error: Lab/A.lean:3:2: unknown identifier 'foo'")):
            r = formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.99.0"})
        self.assertFalse(r["resource"])
        self.assertTrue(formal.summary(r).startswith("Kernel check: FAILED."))
        # (2026-11-28 review) Lean exiting with an error fails the axiom check, even when it printed the axioms it found
        (wt / "lean" / ".lake").mkdir(exist_ok=True)  # a real build makes it; the probe file goes there
        probe = lambda args, *a, **k: (1, "'Lab.A.t' depends on axioms: [propext]\nerror: unexpected token") if "env" in args else (0, "")
        with mock.patch("mc.formal._run", side_effect=probe):
            r = formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.99.0"})
        self.assertEqual(r["entries"][0]["problems"], ["the axiom check exited 1: see the log"])
        self.assertFalse(r["ok"])
        with mock.patch("mc.formal._run", side_effect=lambda args, *a, **k: (0, "'Lab.A.t' depends on axioms: [propext]") if "env" in args else (0, "")):
            self.assertTrue(formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.99.0"})["ok"])
        q = {"id": "Q-9", "standing": "reviewed", "sections": {"Claims": "C1: a\nC2: b\nC3: c",
             "Verification": "- C1: adversarial audit by Fable, confirmed\n- C2: evidence reproduction, confirmed\n"
                             "- C2: formalization (Lean kernel check), confirmed\n- C3: audit planned"}}
        fc = [{"claim": "Q-9:C2", "scope": "part"}, {"claim": "Q-9:C3", "scope": "full"}]
        # (2026-11-29) a confirmed kernel check without a confirmed statement audit is "kernel", not yet Lean-checked
        self.assertEqual(claim_axes(q, fc), {"C1": {"informal": True, "computational": False, "formal": None},
                                             "C2": {"informal": False, "computational": True, "formal": "kernel"},
                                             "C3": {"informal": False, "computational": False, "formal": "registered"}})
        q["sections"]["Verification"] += "\n- C2: statement audit (Claude), confirmed"
        self.assertEqual(claim_axes(q, fc)["C2"]["formal"], "part")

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

    async def test_page_classic_fallback_and_cheap_rereads(self):
        """The redesigned page at /, the page from before the 2026-11-29 redesign at /classic with its own scripts, both
        under the CSP; a lab's big reads answer 304 to a page that already holds them; the Compute poll reuses a recent
        reading instead of waiting a second for a new one, and polls that arrive together share one reading."""
        import re
        c = self.client
        for path in ("/", "/classic", "/classic/"):
            r = await c.get(path)
            self.assertEqual(r.status, 200, path)
            self.assertIn("script-src 'self'", r.headers.get("Content-Security-Policy", ""), path)
        old = await (await c.get("/classic")).text()
        for a in ("/classic/static/app.js", "/classic/static/lab.js", "/classic/static/app.css"):
            self.assertIn(a, old)
            self.assertEqual((await c.get(a)).status, 200, a)
        new = await (await c.get("/")).text()
        self.assertNotIn("/classic/static/", new)
        names = re.findall(r'(?:src|href)="(/static/[^"]+)"', new)
        self.assertTrue(any(n.endswith(".js") for n in names) and any(n.endswith(".css") for n in names))
        for n in names:  # everything the new page loads is served
            self.assertEqual((await c.get(n)).status, 200, n)
        self.assertEqual((await c.get("/sw.js")).status, 200)
        await c.post("/api/login", json={"token": self.ctx.cfg.token()})
        r = await c.get("/api/labs/lab")
        tag, body = r.headers.get("ETag"), await r.json()
        self.assertTrue(tag)
        self.assertEqual((await c.get("/api/labs/lab", headers={"If-None-Match": tag})).status, 304)
        r = await c.get("/api/labs/lab", headers={"If-None-Match": '"something-else"'})
        self.assertEqual((r.status, await r.json()), (200, body))
        comp, calls = self.ctx.compute, []

        def fake_read():
            calls.append(1)
            time.sleep(0.2)
            return {"available": True, "reading": len(calls)}
        comp._read, comp._status = fake_read, (0.0, None)
        a, b = await asyncio.gather(c.get("/api/compute"), c.get("/api/compute"))
        self.assertEqual(((await a.json())["reading"], (await b.json())["reading"], len(calls)), (1, 1, 1))
        self.assertEqual(((await (await c.get("/api/compute")).json())["reading"], len(calls)), (1, 1))  # fresh: reused
        comp._status = (time.time() - 6, comp._status[1])  # a few seconds old: answered at once, refreshed behind
        self.assertEqual((await (await c.get("/api/compute")).json())["reading"], 1)
        await self.until(lambda: comp._status[1]["reading"] == 2)
        self.assertEqual(len(calls), 2)

    # ---- lab management and the platform's limits (mc/manage.py) ------------------------------------------------
    def browser(self) -> dict:
        """The director's browser: his session secret as the cookie, same-origin fetch headers."""
        return {"Cookie": f"mc_session={self.ctx.cfg.director_secret()}", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "X-MC": "1"}

    async def test_limits_change_live_and_safely(self):
        """A limit takes effect at once (no restart), a bad value is refused with nothing written, each change keeps a
        dated backup and a new research-records context row, and only the director's browser can change them."""
        c, cfg, m = self.client, self.ctx.cfg, self.m
        tok = {"Authorization": f"Bearer {cfg.token()}", "X-MC": "1"}
        view = await (await c.get("/api/limits", headers=tok)).json()
        row = {x["key"]: x for x in view["limits"]}
        self.assertEqual((row["pace.hard_stop.claude"]["value"], row["gates.disk_gb"]["value"], row["autopilot.max_concurrent"]["value"]), (80, 20, 2))
        r = await c.post("/api/limits", json={"changes": {"pace.ahead_allowed.claude": 10}}, headers=tok)
        self.assertEqual(r.status, 403)  # the token (agents can read it) can't change limits
        now = time.time()
        self.ctx.db.set_usage("claude", {"info": {"status": "allowed", "rate_limit_type": "seven_day", "utilization": 0.74, "resets_at": now + 4.4 * 86400}})
        before = cfg.file.read_text(encoding="utf-8")
        r = await c.post("/api/limits", json={"changes": {"pace.hard_stop.claude": 150, "gates.disk_gb": 5}}, headers=self.browser())
        self.assertEqual(r.status, 400)
        self.assertIn("pace.hard_stop.claude", (await r.json())["fields"])
        self.assertEqual(cfg.file.read_text(encoding="utf-8"), before)  # nothing written, the good value included
        self.assertEqual(m.gate_value("disk_gb"), 20)
        r = await c.post("/api/limits", json={"changes": {"pace.ahead_allowed.claude": 50}}, headers=self.browser())
        self.assertEqual(r.status, 200)
        self.assertEqual(m.pace()["claude"]["state"], "on")  # 37 points ahead, 50 allowed
        contexts = len(self.ctx.db.rows("contexts"))
        r = await c.post("/api/limits", json={"changes": {"pace.ahead_allowed.claude": 0, "pace.hard_stop.codex": 85, "gates.disk_gb": 5,
                                                          "start_trouble.fails": 3, "autopilot.max_concurrent": 4}}, headers=self.browser())
        self.assertEqual(r.status, 200)
        self.assertEqual(m.pace()["claude"]["state"], "over")  # lowering the tolerance holds Claude's steps at once
        self.assertEqual((m.hard_stop("codex"), m.hard_stop("claude"), m.gate_value("disk_gb"), m._trouble()[0]), (85, 80, 5, 3))
        self.assertEqual(m.availability("lab")["max_concurrent"], 4)
        raw = json.loads(cfg.file.read_text(encoding="utf-8"))
        self.assertEqual((raw["pace"]["hard_stop"], raw["pace"]["ahead_allowed"]["claude"]), ({"codex": 85}, 0))
        self.assertGreaterEqual(len(list((cfg.dir / "config-backups").glob("config-*.json"))), 2)
        self.assertEqual(len(self.ctx.db.rows("contexts")), contexts + 1)  # the policy change is in the records at once
        r = await c.post("/api/limits", json={"changes": {"advisor.model": "bad model!", "lab_checks.audit.provider": "gemini"}}, headers=self.browser())
        self.assertEqual(set((await r.json())["fields"]), {"advisor.model", "lab_checks.audit.provider"})
        await c.post("/api/limits", json={"changes": {"gates.disk_gb": None}}, headers=self.browser())  # back to the default
        self.assertEqual(m.gate_value("disk_gb"), 20)
        self.assertEqual(set(view["models"]), {"claude", "codex"})  # the model settings pick from these lists
        # launches a day: 0 is no cap, like every count limit; a lab's own 0 overrides the platform's number
        self.assertEqual(m.availability("lab")["launches"]["cap"], 4)
        r = await c.post("/api/limits", json={"changes": {"autopilot.max_per_day": 0}}, headers=self.browser())
        self.assertEqual(r.status, 200)
        self.assertEqual((m.daily_cap("lab"), m.availability("lab")["launches"]["frees"]), (None, None))
        await c.post("/api/limits", json={"changes": {"autopilot.max_per_day": 3}}, headers=self.browser())
        cfg.data["projects"]["lab"].setdefault("lab", {})["max_per_day"] = 0
        self.assertIsNone(m.daily_cap("lab"))
        cfg.data["projects"]["lab"]["lab"].pop("max_per_day")
        self.assertEqual(m.daily_cap("lab"), 3)

    def _research_repo(self, name: str) -> Path:
        """Existing research elsewhere on the director's machine: a repository with content on `main`."""
        src = self.tmp / name
        src.mkdir()
        git(src, "init", "-q", "-b", "main")
        (src / "model.py").write_text("# a lattice predator-prey model\n")
        (src / "results").mkdir()
        (src / "results" / "sweep-01.csv").write_text("corridor,amplitude\n0.1,1.0\n0.4,0.5\n")
        git(src, "add", "-A")
        git(src, "commit", "-qm", "first sweep")
        return src

    def _steward_pushes_registry(self, origin: str, branch: str = "lab"):
        """What the steward does on bootstrap (simulated: the stand-in agents don't write files): build lab/ on its own
        branch from the research and push it."""
        w = self.tmp / f"steward-{int(time.time() * 1000)}"
        git(self.tmp, "clone", "-q", origin, str(w))
        git(w, "checkout", "-q", "-b", branch)
        (w / "lab" / "questions").mkdir(parents=True)
        (w / "lab" / "LAB.md").write_text("---\nname: Ecology Lab\ndiscipline: computational ecology\nobjective: Measure how habitat "
                                          "fragmentation changes predator-prey cycles.\nstages: [framing, modelling, simulation, validation, publication]\n---\n"
                                          "Simulated landscapes; every claim tied to its sweep.\n")
        (w / "lab" / "questions" / "Q-001.md").write_text(
            "---\nid: Q-001\ntitle: Do corridors damp predator-prey cycles?\nfield: Population dynamics\ndirection: Fragmentation\n"
            "priority: primary\nstage: simulation\nstanding: preliminary\nnext_milestone: Run the 40-landscape sweep\nupdated: 2026-11-29\n"
            "evidence:\n  - \"supports: First sweep | results/sweep-01.csv\"\n---\n## Milestones\n1. [done] Build the lattice model\n"
            "2. [next] Run the 40-landscape sweep\n\n## Claims\nC1: In the lattice model, corridor density above 0.3 halves the cycle amplitude.\n\n"
            "## Claim standing\nC1: preliminary\n\n## Statement\nCorridor density damps cycles.\n\n## Executive\nWe test whether corridors damp cycles.\n")
        (w / "lab" / "inbox.md").write_text("## [open] Approve the initial research plan?\n**What specifically are you asking me to approve?** "
                                            "One primary direction (Q-001) and its sweep.\n**Why do you recommend it?** The model is built.\n")
        git(w, "add", "-A")
        git(w, "commit", "-qm", "lab: registry")
        git(w, "push", "-q", "origin", branch)

    async def test_lab_onboarding_import_lifecycle(self):
        """A third lab from an unrelated discipline, imported from research already on the machine: checked first, created
        all or nothing (a failure keeps nothing), starting paused with its source untouched; the steward bootstraps it from
        the charter; while paused nothing dispatches and its steward doesn't wake; resumed, its queued step starts; its
        verification methods hold; its steps reach the research records and its claims the claim history; its settings
        change live; archived and unarchived with nothing lost. Every change is the director's only."""
        c, cfg, m, db = self.client, self.ctx.cfg, self.m, self.ctx.db
        src = self._research_repo("ecology-src")
        head = git(src, "rev-parse", "HEAD").strip()
        form = {"identity": {"name": "Ecology Lab", "id": "ecology", "discipline": "computational ecology",
                             "objective": "Measure how habitat fragmentation changes predator-prey cycles in simulated landscapes.",
                             "description": "Spatial predator-prey models.", "directions": "Corridors and cycle amplitude\nPatch size thresholds"},
                "repository": {"mode": "import", "url": str(src)},
                "methodology": {"stages": "framing, modelling, simulation, validation, publication",
                                "methods": ["derivation", "audit", "reproduction"], "evidence": "Every claim names its sweep and seed."},
                "resources": {"max_concurrent": 1}}
        tok = {"Authorization": f"Bearer {cfg.token()}", "X-MC": "1"}
        self.assertEqual((await c.post("/api/onboard", json=form, headers=tok)).status, 403)
        r = await c.post("/api/onboard/check", json={"identity": {"name": "", "objective": "short"}, "repository": {"mode": "import", "url": str(self.tmp / "nope")},
                                                     "methodology": {"stages": "one"}}, headers=self.browser())
        self.assertEqual(r.status, 400)
        self.assertTrue({"name", "objective", "url", "stages", "discipline"} <= set((await r.json())["fields"]))
        r = await c.post("/api/onboard/check", json=form, headers=self.browser())
        self.assertEqual(((await r.json())["plan"]["repo"]["base"]), "main")
        # a failure while saving: nothing is kept (no clone, no project folder, no config)
        real_edit = cfg.edit

        def broken(*a, **k):
            raise OSError("disk full")
        cfg.edit = broken
        r = await c.post("/api/onboard", json=form, headers=self.browser())
        cfg.edit = real_edit
        self.assertEqual(r.status, 502)
        self.assertIn("Nothing was kept", (await r.json())["error"])
        self.assertFalse((cfg.dir / "repos" / "ecology-src").exists() or (cfg.dir / "projects" / "ecology").exists() or "ecology" in cfg.projects)
        r = await c.post("/api/onboard", json=form, headers=self.browser())
        self.assertEqual(r.status, 200, await r.text())
        lab = cfg.projects["ecology"]["lab"]
        self.assertEqual((lab["paused"], lab["branch"], lab["methods"], lab["max_concurrent"]), (True, "lab", ["derivation", "audit", "reproduction"], 1))
        self.assertNotIn("ecology", (cfg.get("autopilot") or {}).get("labs") or [])
        self.assertTrue((cfg.dir / "repos" / "ecology-src" / ".git").exists())
        self.assertEqual((git(src, "rev-parse", "HEAD").strip(), git(src, "branch", "--format=%(refname:short)").split(),
                          git(src, "status", "--porcelain")), (head, ["main"], ""))  # the imported research untouched
        self.assertIn("Corridors and cycle amplitude", (cfg.dir / "projects" / "ecology" / "PROJECT.md").read_text(encoding="utf-8"))
        d = await (await c.get("/api/labs/ecology", headers=tok)).json()
        self.assertEqual((d["available"], d["state"], d["methods"]), (False, "paused", ["derivation", "audit", "reproduction"]))
        # the steward: from the director's click, briefed with the charter, proposing the plan as an inbox decision
        r = await c.post("/api/labs/ecology/steward", json={"provider": "claude"}, headers=tok)
        sid = (await r.json())["session"]
        brief = db.events(sid)[0]["data"]["text"]
        self.assertIn("initial research plan", brief)
        self.assertIn("learns computational ecology", brief)

        def settled():  # the stand-in agent asks to edit a file when its brief says "edit": approve, as the director would
            for a in [x for x in db.approvals() if x["session"] == sid]:
                m.resolve(a["id"], "accept")
            return db.session(sid)["status"] == "idle"
        await self.until(settled, 20)
        self._steward_pushes_registry(str(src))
        await c.post("/api/labs/ecology/refresh", headers=tok)
        d = await (await c.get("/api/labs/ecology", headers=tok)).json()
        self.assertTrue(d["available"])
        self.assertEqual([q["id"] for q in d["questions"]], ["Q-001"])
        # paused: a queued step waits, the steward's weekly update doesn't wake it
        q = m.queue_from_steward(sid, self.ctx.labs, "task", "Q-001", "Run the 40-landscape sweep with five seeds", why="the next milestone",
                                 done_when="the sweep's CSV committed")["queued"]
        with self.assertRaises(ValueError):  # not among this lab's verification methods
            m.queue_from_steward(sid, self.ctx.labs, "check", "Q-001", "formalize C1", mode="formalization")
        chk = m.queue_from_steward(sid, self.ctx.labs, "check", "Q-001", "re-run the first sweep", mode="reproduction")["queued"]
        self.assertIn("paused", m.gate("ecology"))
        await m.dispatch(self.ctx.labs)
        self.assertEqual(m.step(q["id"])["status"], "queued")
        rules = db.session(sid)["wake"]
        db.update_session(sid, wake=[{**rules[0], "at": time.time() - 5}])
        n = len(db.events(sid))
        await m.check_wakes()
        self.assertEqual(len(db.events(sid)), n)  # held while paused
        # resumed: the director's explicit switch; the step starts, the steward's update wakes
        self.assertEqual((await c.post("/api/labs/ecology/running", json={"on": True}, headers=tok)).status, 403)
        r = await c.post("/api/labs/ecology/running", json={"on": True}, headers=self.browser())
        self.assertEqual((await r.json())["state"], "autonomous")
        self.assertIn("ecology", cfg["autopilot"]["labs"])
        await m.dispatch(self.ctx.labs)
        started = m.step(q["id"])
        self.assertEqual(started["status"], "started")
        self.assertEqual(db.session(started["session"])["target"], "lab:ecology:Q-001")
        self.assertEqual(m.step(chk["id"])["status"], "queued")  # one at a time: the lab's own cap
        await m.check_wakes()
        await self.until(lambda: len(db.events(sid)) > n)
        # handed back and closed with its evidence: the records and the claim history have the lab
        await self.until(lambda: db.session(started["session"])["status"] == "idle")
        m._to_review(started["session"], "handed back")
        m.resolve_step(q["id"], "done", evidence="results/sweep-01.csv", note="sweep committed", by="director", pid="ecology")
        from mc import improve
        improve.sync(m)
        improve.claims_sync(m)
        self.assertTrue(any(r["lab"] == "ecology" for r in db.steps()))
        self.assertTrue(db.rows("claim_snapshots", "lab = ?", ("ecology",)))
        # settings: live, validated, the director's
        r = await c.post("/api/labs/ecology/settings", json={"changes": {"methods": ["statement"]}}, headers=self.browser())
        self.assertEqual(r.status, 400)
        r = await c.post("/api/labs/ecology/settings", json={"changes": {"max_concurrent": 2, "discipline": "spatial ecology",
                                                                          "checks": {"audit": {"provider": "codex", "model": "gpt-6.2-astra"}}}}, headers=self.browser())
        v = await r.json()
        self.assertEqual((v["own"]["max_concurrent"], v["own"]["discipline"]), (2, "spatial ecology"))
        self.assertEqual(m.lab_checks("ecology", "audit"), {"provider": "codex", "model": "gpt-6.2-astra"})
        self.assertEqual(m.availability("ecology")["max_concurrent"], 2)
        # archived: out of the lists, nothing runs, nothing lost; back, paused
        r = await c.post("/api/labs/ecology/archive", json={"archived": True}, headers=self.browser())
        self.assertEqual((await r.json())["state"], "archived")
        self.assertNotIn("ecology", [x["id"] for x in (await (await c.get("/api/labs", headers=tok)).json())["labs"]])
        every = (await (await c.get("/api/labs?all=1", headers=tok)).json())["labs"]
        self.assertTrue(next(x for x in every if x["id"] == "ecology")["archived"])
        self.assertNotIn("ecology", cfg["autopilot"]["labs"])
        self.assertTrue((cfg.dir / "repos" / "ecology-src" / ".git").exists() and db.session(sid) and any(r["lab"] == "ecology" for r in db.steps()))
        r = await c.post("/api/labs/ecology/archive", json={"archived": False}, headers=self.browser())
        self.assertEqual((await r.json())["state"], "paused")
        self.assertEqual(git(src, "rev-parse", "main").strip(), head)  # the research branch never written

    async def test_lab_onboarding_new_repository(self):
        """A lab with a new research repository: a local repository with a local bare origin under Spider Lab's home (no
        API keys: a GitHub remote is the director's own later step), its first commit on main, the registry branch free."""
        c, cfg = self.client, self.ctx.cfg
        form = {"identity": {"name": "Historical Linguistics", "discipline": "historical linguistics",
                             "objective": "Reconstruct sound changes between attested stages of a language family."},
                "repository": {"mode": "new"}, "methodology": {}, "resources": {}}
        r = await c.post("/api/onboard", json=form, headers=self.browser())
        out = await r.json()
        self.assertEqual((r.status, out.get("lab"), out.get("repo"), out.get("mode")), (200, "historical-linguistics", "historical-linguistics-research", "new"), out)
        origin = cfg.dir / "origins" / "historical-linguistics-research.git"
        self.assertTrue((origin / "HEAD").exists())
        self.assertIn("Historical Linguistics", git(cfg.dir / "repos" / out["repo"], "show", "origin/main:README.md"))
        self.assertEqual(cfg.projects["historical-linguistics"]["lab"]["methods"], ["derivation", "audit", "reproduction"])
        r = await c.post("/api/onboard", json=form, headers=self.browser())  # the same lab twice: refused, nothing changed
        self.assertEqual(r.status, 400)
        self.assertIn("id", (await r.json())["fields"])

    async def test_providers_recommended_not_required(self):
        """Both providers are recommended, neither is required. With one set up: every default runs on it with a note in
        the step's history; a step naming the other's model is held, with the reason; independent checks are same-family
        audits, marked in the title, the brief, the recorded verdict, the steward's record and the publication dialog;
        the advisor runs on either (on Codex: a read-only thread with the advisor's own tools); a routing experiment takes
        no steps. With both set up, nothing changes."""
        from mc import advisor as adv, agent_tools, improve
        from mc.core import SAME_FAMILY, SAME_FAMILY_NOTE
        labs, m, cfg, db = self.ctx.labs, self.m, self.ctx.cfg, self.ctx.db
        work = self.tmp / "pw"
        git(self.tmp, "clone", "-q", str(self.tmp / "proj.git"), str(work))
        (work / "lab" / "questions").mkdir(parents=True)
        (work / "lab" / "publications").mkdir(parents=True)
        (work / "lab" / "LAB.md").write_text("---\nname: Test Lab\nobjective: Settle Q-001.\n---\nOverview.\n")
        for qid in ("Q-001", "Q-002"):
            (work / "lab" / "questions" / f"{qid}.md").write_text(
                f"---\nid: {qid}\ntitle: Question {qid}\npriority: primary\nstage: proof\nstanding: written\n---\n"
                "## Claims\nC1: It holds.\n\n## Statement\nIt holds.\n")
        (work / "lab" / "publications" / "result.md").write_text("---\ntitle: It holds\nkind: result\nstatus: draft\nclaims: [Q-001:C1]\n---\n"
                                                                 "## Public text\nIt holds.\n")
        git(work, "add", "-A"); git(work, "commit", "-qm", "lab"); git(work, "push", "-q", "origin", "main")
        self.ctx.projects.clone("proj")
        prov = cfg.data["providers"]

        def only(name):  # "claude", "codex", or None for both
            prov["codex"]["enabled"], prov["claude"]["enabled"] = name in (None, "codex"), name in (None, "claude")
        run = lambda *a, **k: {x: m.step_runner("lab", *a, **k)[x] for x in ("provider", "model", "same_family", "held")}  # noqa: E731
        q1 = next(q for q in labs.read("lab")["questions"] if q["id"] == "Q-001")

        # both set up: exactly as before
        self.assertEqual(m.providers_on(), ["codex", "claude"])
        self.assertEqual(run("task", "Q-001"), {"provider": "codex", "model": None, "same_family": False, "held": None})
        self.assertEqual(run("check", "Q-001", "audit"), {"provider": "claude", "model": "claude-fable-5-2", "same_family": False, "held": None})
        # a retired model runs as its replacement: a step queued naming Fable 5.1, the configured list, a new step
        self.assertEqual(run("check", "Q-001", "audit", model="claude-fable-5-1")["model"], "claude-fable-5-2")
        claude = self.ctx.cfg.data["providers"]["claude"]
        kept, claude["models"] = claude.get("models"), ["default", "opus", "claude-fable-5-1"]  # a config from before 5.2
        self.assertEqual(self.m.models("claude"), ["opus", "claude-fable-5-2"])
        claude["models"] = kept
        self.assertEqual(self.m._step_model("claude", "claude-fable-5-1"), ("claude", "claude-fable-5-2"))
        self.assertEqual(m.default_provider("claude"), ("claude", ""))
        st = (await m.start_steward("lab", labs, "codex"))["session"]
        await self.until(lambda: self.status(st) == "idle")

        # Claude only
        only("claude")
        self.assertEqual(m.providers_on(), ["claude"])
        r = m.step_runner("lab", "task", "Q-001")
        self.assertEqual((r["provider"], r["model"], r["same_family"], r["held"]), ("claude", None, False, None))
        self.assertIn("ChatGPT isn't set up on this installation, so it runs on Claude", r["note"])
        self.assertEqual(run("check", "Q-001", "audit"), {"provider": "claude", "model": "claude-fable-5-2", "same_family": True, "held": None})
        it = m.queue_from_steward(st, labs, "task", "Q-001", "Write the section")["queued"]
        self.assertEqual(m.item_block("lab", it, q1, gate=False)[:2], (None, "claude"))
        named = m.queue_from_steward(st, labs, "task", "Q-002", "A proof consult", model="gpt-6.2-astra")["queued"]
        why = m.item_block("lab", named, next(q for q in labs.read("lab")["questions"] if q["id"] == "Q-002"), gate=False)[0]
        self.assertIn("it names gpt-6.2-astra, a ChatGPT model, and ChatGPT isn't set up", why)
        with self.assertRaises(ValueError):
            await m.start_item(named["id"], labs, by="director")  # held: the director's Start now says why, too
        sid = (await m.start_item(it["id"], labs, by="director"))["session"]
        self.assertEqual(db.session(sid)["provider"], "claude")
        self.assertTrue(any(e["data"].get("provider_note") for e in db.events(sid) if e["kind"] == "system"))
        started = next(h for h in next(i for i in m.queue("lab") if i["id"] == it["id"])["history"] if h["status"] == "started")
        self.assertIn("runs on Claude", started["provider_note"])
        chk = (await m.lab_check("lab", labs, "Q-001", "audit", focus="C1"))["session"]
        s = db.session(chk)
        self.assertEqual((s["provider"], s["model"]), ("claude", "claude-fable-5-2"))
        self.assertIn(SAME_FAMILY, s["title"])
        self.assertIn(SAME_FAMILY_NOTE, db.events(chk)[0]["data"]["text"])  # the brief
        await self.until(lambda: any(e["kind"] == "verdict" for e in db.events(chk)))
        v = next(e for e in db.events(chk) if e["kind"] == "verdict")
        self.assertTrue(v["data"]["same_family"])
        self.assertIn(SAME_FAMILY, v["data"]["text"])
        await self.until(lambda: any(f"This was a {SAME_FAMILY}" in (e["data"].get("text") or "") for e in db.events(st) if e["kind"] == "user"))
        lab = await (await self.client.get("/api/labs/lab", headers={"Authorization": f"Bearer {cfg.token()}", "X-MC": "1"})).json()
        pub = next(p for p in lab["publications"] if p["slug"] == "result")
        self.assertEqual(pub["same_family"], [s["title"]])  # the publication dialog names it
        # an experiment whose lever needs both plans takes no steps with one
        exp = improve.create(db, {"title": "Route to headroom", "hypothesis": "h", "lever": "routing", "unit": "step",
                                  "eligible": {"kinds": ["task"], "loads": ["tokens", "both"]},
                                  "arms": [{"name": "control", "description": "c"}, {"name": "treatment", "description": "t"}],
                                  "primary": {"metric": "first_pass", "kind": "non-inferiority", "margin": -0.10, "assumed_rate": 0.85},
                                  "min_per_arm": 12, "max_days": 21})
        step = {"lab": "lab", "question": "Q-1", "kind": "task", "load": "tokens", "by": st, "provider": "claude", "text": "write it", "id": "one00001"}
        improve.apply(m, step)
        self.assertNotIn("arms", step)
        self.assertEqual(db.rows("assignments", "experiment = ?", (exp["id"],)), [])

        # Codex only
        only("codex")
        self.assertEqual(m.providers_on(), ["codex"])
        r = m.step_runner("lab", "check", "Q-001", "audit")
        self.assertEqual((r["provider"], r["model"], r["same_family"], r["held"]), ("codex", None, True, None))
        self.assertIn("Claude isn't set up on this installation, so it runs on ChatGPT", r["note"])
        self.assertIn("it names claude-fable-5-2, a Claude model", run("check", "Q-001", "audit", model="claude-fable-5-1")["held"])
        self.assertEqual(m.default_provider("claude")[0], "codex")  # the steward's default
        a = await m.ask_advisor("How are the labs doing?")
        self.assertEqual((a["provider"], a["mode"], a["model"]), ("codex", "read-only", None))
        params = m.providers["codex"]._thread_params(db.session(a["id"]))
        self.assertEqual(params["sandbox"], "read-only")
        self.assertEqual([t["name"] for t in params["dynamicTools"]], adv.NAMES)
        self.assertIs(agent_tools.runner(m, a["id"]), adv.run)
        self.assertIs(agent_tools.runner(m, st), agent_tools.run)
        await self.until(lambda: self.status(a["id"]) == "idle")
        self.assertTrue(any(e["data"].get("provider_note") for e in db.events(a["id"]) if e["kind"] == "system"))

        # both again: the routing experiment takes steps once more, and checks are cross-family
        only(None)
        self.m.pace = lambda: {"claude": {"state": "on", "ahead": 12.0}, "codex": {"state": "under", "ahead": -9.0}}
        for i in range(30):
            step = {"lab": "lab", "question": f"Q-{i}", "kind": "task", "load": "tokens", "by": st, "provider": "claude", "text": "write it", "id": f"two{i:05d}"}
            improve.apply(m, step)
        del self.m.pace
        self.assertTrue(db.rows("assignments", "experiment = ?", (exp["id"],)))
        self.assertEqual(run("check", "Q-001", "audit")["same_family"], False)

    async def test_compute_desk_is_optional_and_portable(self):
        """The compute desk with nothing configured shows this machine and nothing else; `jobs` names the labs' local jobs
        (`math_jobs`, the older name, still the math lab's), and a launch or stop script runs natively on each OS."""
        from mc import compute
        c = self.ctx.compute
        self.ctx.cfg.data["compute"] = {}
        st = c.status()
        self.assertEqual((st["jobs"], st["worker"]["configured"], st["worker"]["running"]), ([], False, False))
        self.ctx.cfg.data["compute"] = {"jobs": [{"name": "sweep", "lab": "lab", "dir": str(self.tmp), "match": "no-such-process-xyz"}]}
        self.assertEqual([(j["name"], j["lab"]) for j in c.status()["jobs"]], [("sweep", "lab")])
        self.ctx.cfg.data["compute"] = {"math_jobs": [{"name": "search", "dir": str(self.tmp), "match": "no-such-process-xyz"}]}
        self.assertEqual([(j["name"], j["lab"]) for j in c.status()["jobs"]], [("search", "math")])
        self.assertEqual(compute._command("stop.ps1")[0], "powershell" if sys.platform == "win32" else compute.shutil.which("pwsh") or "pwsh")
        if sys.platform == "win32":
            self.assertEqual(compute._command("go.cmd"), ["cmd", "/c", "go.cmd"])
        else:
            self.assertEqual(compute._command(str(self.tmp / "go.sh")), ["sh", str(self.tmp / "go.sh")])
        with self.assertRaises(ValueError):
            c.act("worker_start")  # nothing configured: a plain refusal, nothing launched


    # ---- the 2026-11-29 review: each test below failed before its fix ---------------------------------------------
    async def test_restart_before_a_thread_opened_requeues_the_step(self):
        """A restart that cuts a step's session off while it is still starting (no provider thread yet) leaves it idle.
        The step goes round again in a new session with its brief, as a start failure: it isn't "resumed" with only the
        carry-on message (which the Claude agent got with no brief, and Codex refused), and spends no resume."""
        from unittest import mock
        db, now = self.ctx.db, time.time()
        for sid, prov in (("r-claude", "claude"), ("r-codex", "codex")):
            db.add_session({"id": sid, "provider": prov, "status": "starting", "project": "lab", "title": "t", "created": now,
                            "updated": now, "relation": "investigation", "target": "lab:lab:Q-001", "archived": 0})
        db.set_state("work_queue", [{"id": f"s-{p}", "lab": "lab", "question": "Q-001", "kind": "task", "text": "the brief",
                                     "status": "started", "session": f"r-{p}", "added": now, "history": []} for p in ("claude", "codex")])
        with mock.patch.object(self.m, "send", new=mock.AsyncMock()) as sent:
            self.m.recover()
            self.m.reconcile("lab", {})
            await asyncio.sleep(0.2)
        self.assertEqual(sent.await_count, 0)
        self.assertEqual([(i["status"], int(i.get("attempts") or 0), i.get("start_fails")) for i in self.m.queue("lab")],
                         [("queued", 0, 1), ("queued", 0, 1)])
        db.set_state("work_queue", [])

    async def test_codex_app_server_death_cuts_its_turns_off(self):
        """The Codex app-server dying mid-turn (a crash, an out-of-memory kill) left its sessions "running" for good and
        their steps never resumed. Now they error with the reason, their approvals are cancelled, the step is picked up
        again, and the next session gets a fresh app-server."""
        codex = self.m.providers["codex"]
        slow = (await self.m.create("codex", "HANG60: a long job", project="lab"))["id"]
        await self.until(lambda: codex.turns.get(slow) and self.status(slow) == "running", timeout=30)
        asks = (await self.m.create("codex", "run make check", project="lab"))["id"]  # (after: a new repository's first clone)
        await self.until(lambda: any(a["session"] == asks for a in self.ctx.db.approvals()), timeout=30)
        now = time.time()
        self.ctx.db.set_state("work_queue", [{"id": "cx1", "lab": "lab", "question": "Q-001", "kind": "task", "text": "x",
                                              "status": "started", "session": slow, "added": now, "history": []}])
        srv = codex.server
        if sys.platform == "win32":  # the fake runs under a .cmd shim: the process tree dies, as a real crash ends it
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(srv.proc.pid)], capture_output=True)
        else:
            srv.proc.kill()
        await self.until(lambda: self.status(slow) == "error" and self.status(asks) == "error", timeout=20)
        self.assertIn("app-server stopped", " ".join(e["data"].get("text") or "" for e in self.ctx.db.events(slow) if e["kind"] == "error"))
        self.assertFalse([a for a in self.ctx.db.approvals() if a["session"] == asks])
        self.assertEqual((codex.turns, codex.server), ({}, None))
        self.m.reconcile("lab", {})
        self.assertEqual(self.m.queue("lab")[0]["status"], "interrupted")  # and the next pass requeues it
        self.ctx.db.set_state("work_queue", [])
        nxt = (await self.m.create("codex", "hello again", project="lab"))["id"]
        await self.until(lambda: self.status(nxt) == "idle", timeout=20)
        self.assertIsNot(codex.server, srv)

    async def test_codex_reader_survives_malformed_lines(self):
        """One malformed line (JSON that isn't an object, bytes that aren't UTF-8, an error that's a plain string) used to
        kill the app-server's reader and silently stop every response. Now it's skipped, and when the stream ends every
        waiting request fails and the provider hears of it."""
        import types
        from mc.providers.codex import AppServer, RPCError

        async def nop(*a):
            return None
        exits = []
        srv = AppServer("codex", nop, nop, exits.append)
        rd = asyncio.StreamReader()
        srv.proc = types.SimpleNamespace(stdout=rd, returncode=None)
        loop = asyncio.get_running_loop()
        f1, f2, f3 = loop.create_future(), loop.create_future(), loop.create_future()
        srv.pending.update({1: f1, 2: f2, 3: f3})
        for line in (b"123\n", b"\xff\xfe not utf-8\n", b"not json\n", b'{"id": 1, "error": "plain string"}\n', b"[1, 2]\n",
                     b'{"method": "x/y", "params": {}}\n', b'{"id": 2, "result": {"ok": true}}\n'):
            rd.feed_data(line)
        rd.feed_eof()
        await srv._read()
        self.assertEqual(f2.result(), {"ok": True})
        with self.assertRaisesRegex(RPCError, "plain string"):
            f1.result()
        with self.assertRaisesRegex(RPCError, "exited"):
            f3.result()
        self.assertEqual((exits, srv.closed, srv.alive), ([srv], True, False))

    async def test_claude_stream_ending_marks_the_session_errored(self):
        """A Claude Code process that exits on its own ends the SDK's stream quietly: the dead client stayed live and the
        session's next message failed. Now the session errors (the queue picks its step up again) and the client goes."""
        sid = (await self.m.create("claude", "hello", project="lab"))["id"]
        await self.until(lambda: self.status(sid) == "idle")
        cp = self.m.providers["claude"]
        cp.live[sid]["client"].q.put_nowait(None)  # the fake's end of stream: the CLI process exited
        await self.until(lambda: self.status(sid) == "error")
        self.assertIn("its process exited", " ".join(e["data"].get("text") or "" for e in self.ctx.db.events(sid) if e["kind"] == "error"))
        self.assertNotIn(sid, cp.live)
        await self.m.send(sid, "carry on")  # a new message reconnects it
        await self.until(lambda: self.status(sid) == "idle")

    async def test_integrity_rules_2026_11_29(self):
        """Verification and publication rules the review found loose: a failed or inconclusive formalization never reads
        as Lean-checked, nor a kernel check without a confirmed statement audit; a verdict is the checker's own VERDICT
        line; a formalization is decided by its own question's theorems; a check's kind survives a rename; the kernel
        check notices untracked proof files, more ways to skip the kernel, the lakefile and a private Mathlib copy; the
        leak scan reads UTF-16 and gzip text and refuses archives; a publication's files can't overwrite each other."""
        from mc import formal
        from mc.labs import claim_axes, file_clashes, formal_gate, publication_leaks
        # -- verdicts
        self.assertEqual(verdict_of("I cannot give VERDICT: confirmed"), "no verdict given")
        self.assertEqual(verdict_of("Done.\n> **VERDICT: problems found**"), "problems found")
        self.assertEqual(verdict_of("Done.\n- VERDICT: confirmed"), "confirmed")
        # -- the Lean axis
        fc = [{"claim": "Q-9:C1", "scope": "full"}]

        def axis(ver, entries=fc):
            return claim_axes({"id": "Q-9", "standing": "reviewed", "sections": {"Claims": "C1: a", "Verification": ver}}, entries)["C1"]["formal"]
        self.assertEqual(axis("- C1: formalization (Codex): problems found; kernel check FAILED"), "registered")
        self.assertEqual(axis("- C1: formalization (Codex): inconclusive, nothing registered"), "registered")
        self.assertEqual(axis("- C1: formalization (Codex): confirmed, kernel check passed"), "kernel")
        both = "- C1: formalization (Codex): confirmed\n- C1: statement audit (Claude): confirmed"
        self.assertEqual(axis(both), "full")
        self.assertEqual(axis(both, [{"claim": "Q-9:C1"}]), "part")  # an entry that doesn't say its scope is a part
        self.assertEqual(axis("- C1: formalization (Codex): confirmed\n- C1: statement audit (Claude): problems found"), "kernel")
        qs = [{"id": "Q-9", "axes": {"C1": {"formal": "kernel"}}}]
        self.assertIn("statement audit", formal_gate({"claims": ["Q-9:C1"]}, qs)[0])
        # -- a formalization's verdict comes from its own question's theorems; its kind isn't read from the title
        sid, now = "1129-fz0001", time.time()
        self.ctx.db.add_session({"id": sid, "provider": "codex", "model": "x", "project": "lab", "title": "Renamed by someone",
                                 "status": "idle", "relation": "verify", "target": "lab:lab:Q-041", "created": now,
                                 "updated": now, "archived": 0, "check_kind": "formalization"})
        self.m.emit(sid, "assistant", {"text": "All done.\n\nVERDICT: confirmed"})
        other = {"claim": "Q-012:C1", "scope": "full", "theorem": "Lab.t", "module": "Lab.A", "ok": True, "axioms": [], "problems": []}
        self.m.kernel_check = lambda s, pid, only=None: {"ok": True, "entries": [other], "problems": [], "log": ""}
        self.m._lab_check_done(self.ctx.db.session(sid))
        await self.until(lambda: self.ctx.db.session(sid)["verdict"] not in (None, "pending"))
        self.assertEqual(self.ctx.db.session(sid)["verdict"], "inconclusive")  # not the agent's "confirmed"
        self.assertIn("None of the theorems it checked is registered for Q-041",
                      " ".join(e["data"].get("text") or "" for e in self.ctx.db.events(sid)))
        del self.m.kernel_check
        # -- the source scan: a char literal or raw string can't hide code; the kernel-skipping option by any spelling
        for src in ("def q := '\"'\ntheorem t : False := sorry\ndef r := \"x\"",
                    'def p := r"C:\\"\ntheorem t : False := sorry\ndef r := "x"'):
            self.assertIn("sorry", formal.scan(src), src)
        self.assertEqual(formal.scan("theorem h' : x = x := rfl\ntheorem g' : y = y := rfl"), [])  # primes are names
        self.assertIn("a way to skip the kernel's check", formal.scan("set_option «debug».skipKernelTC true in\ntheorem t : 1 = 1 := rfl"))
        self.assertIn("native_decide (trusts compiled code: adds Lean.ofReduceBool)", formal.scan("example : 2 ^ 10 = 1024 := by decide +native"))
        lean = self.tmp / "lw" / "lean"
        (lean / "Lab").mkdir(parents=True)
        (lean / "Lab" / "A.lean").write_text("public import Lab.B\nimport all Lab.C\n", encoding="utf-8")
        (lean / "Lab" / "B.lean").write_text("theorem b : True := trivial\n", encoding="utf-8")
        (lean / "Lab" / "C.lean").write_text("theorem c : True := trivial\n", encoding="utf-8")
        self.assertEqual(sorted(f.name for f in formal.project_files(lean, "Lab.A")), ["A.lean", "B.lean", "C.lean"])
        # -- dirty: an untracked proof file counts (ignored files such as .lake don't)
        wt = lean.parent
        git(wt, "init", "-q")
        (wt / ".gitignore").write_text("lean/.lake/\n")
        (lean / "Lab" / "C.lean").unlink()
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", "c")
        (lean / ".lake").mkdir()
        (lean / ".lake" / "probe.lean").write_text("x")
        self.assertFalse(formal._head(wt)[1])
        (lean / "Lab" / "C.lean").write_text("theorem c : True := trivial\n", encoding="utf-8")
        self.assertTrue(formal._head(wt)[1])
        # -- the lakefile and the shared packages
        (lean / "lakefile.toml").write_text('name = "lab"\n[leanOptions]\n"debug.skipKernelTC" = true\n', encoding="utf-8")
        (lean / "lean-toolchain").write_text("leanprover/lean4:v4.99.0\n")
        (lean / "lake-manifest.json").write_text(json.dumps({"packages": []}))
        res = formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.99.0"})
        self.assertTrue(any("lakefile.toml sets an option that weakens checking" in p for p in res["problems"]), res["problems"])
        (lean / "lakefile.toml").write_text('name = "lab"\n', encoding="utf-8")
        formal.store(self.tmp, {"packages": []}).mkdir(parents=True, exist_ok=True)
        (lean / ".lake" / "packages").mkdir()  # a copy of its own, not the store
        res = formal.check(self.tmp, wt, {"lean-toolchain": b"leanprover/lean4:v4.99.0"})
        self.assertTrue(any("isn't the shared, pinned Mathlib" in p for p in res["problems"]), res["problems"])
        # -- the leak scan reads more than plain UTF-8, and refuses what it can't read
        import gzip
        import io
        import zipfile
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("notes.txt", "mail me@example.org")
        pub = {"files": ["a.txt.gz", "b.txt", "c.zip", "d.png"]}
        leaks = publication_leaks(pub, [], {"a.txt.gz": gzip.compress(b"mail me@example.org"), "b.txt": "mail me@example.org".encode("utf-16"),
                                            "c.zip": z.getvalue(), "d.png": b"\x89PNG\r\n\x1a\n\x00\x00"})
        for f in ("a.txt.gz", "b.txt"):
            self.assertTrue(any(x.startswith(f + ":") and "email" in x for x in leaks), (f, leaks))
        self.assertTrue(any(x.startswith("c.zip: an archive") for x in leaks), leaks)
        self.assertFalse([x for x in leaks if x.startswith("d.png")])  # an image: type and size only
        # -- a publication's files side by side
        self.assertIn("x/check.py and y/check.py", file_clashes(["x/check.py", "y/check.py", "z.md"]))
        self.assertIn("README.md is generated", file_clashes(["notes/README.md"]))
        self.assertIsNone(file_clashes(["a/one.py", "b/two.py"]))

    async def test_one_server_per_data_folder(self):
        """A second server on the same data folder exits before its startup recovery: that recovery would mark the first
        one's running sessions idle, interrupt their steps and cancel their approvals."""
        import mc.__main__ as main
        home = self.tmp / "one-home"
        main.single_instance(home)
        held = main._INSTANCE
        try:
            self.assertIsNotNone(held)
            with self.assertRaises(SystemExit):
                main.single_instance(home)
            self.assertIs(main._INSTANCE, held)
        finally:
            held.close()
            main._INSTANCE = None
        main.single_instance(home)  # released when its holder goes: the next start takes it
        main._INSTANCE.close()
        main._INSTANCE = None


    async def test_the_directors_acts_need_the_directors_browser(self):
        """Approvals, a lab's decisions and the phone's notification settings are the director's: the token, which agents
        can read, can't do them (until 2026-11-29 it could: one agent could approve another's command, or its own)."""
        from unittest import mock
        tok = {"Authorization": f"Bearer {self.ctx.cfg.token()}", "X-MC": "1"}
        browser = {"Cookie": f"mc_session={self.ctx.cfg.director_secret()}", "Sec-Fetch-Site": "same-origin",
                   "Sec-Fetch-Mode": "cors", "X-MC": "1"}
        sid = (await self.m.create("codex", "run make check", project="lab"))["id"]
        await self.until(lambda: any(a["session"] == sid for a in self.ctx.db.approvals()), timeout=30)
        aid = next(a["id"] for a in self.ctx.db.approvals() if a["session"] == sid)
        for path, b in ((f"/api/approvals/{aid}", {"decision": "approve"}), ("/api/labs/lab/decide", {"title": "x", "answer": "yes"}),
                        ("/api/labs/lab/clarify", {"title": "x"}), ("/api/push/test", {}), ("/api/push/settings", {})):
            r = await self.client.post(path, json=b, headers=tok)
            self.assertEqual(r.status, 403, path)
        self.assertTrue(any(a["id"] == aid for a in self.ctx.db.approvals()))  # still pending
        r = await self.client.post(f"/api/approvals/{aid}", json={"decision": "approve"}, headers=browser)
        self.assertEqual(r.status, 200)
        await self.until(lambda: self.status(sid) == "idle", timeout=30)

    async def test_a_queued_message_survives_a_crash_mid_delivery(self):
        """A queued follow-up stays in the saved queue until the provider has it: a crash during the hand-off used to lose
        it (it was taken off first). After the restart it's sent again, once."""
        from unittest import mock
        sid = (await self.m.create("claude", "hello", project="lab"))["id"]
        await self.until(lambda: self.status(sid) == "idle")
        self.m.queues[sid] = [{"text": "the follow-up", "via": None, "ts": time.time()}]
        self.m._save_msgs()
        cp, hang = self.m.providers["claude"], asyncio.Event()

        async def stuck(s, text):
            await hang.wait()
        with mock.patch.object(cp, "send", side_effect=stuck):
            t = asyncio.create_task(self.m._send_queued(self.ctx.db.session(sid)))
            await asyncio.sleep(0.2)
            saved = self.ctx.db.get_state("msg_queue", {}).get(sid) or []
            self.assertEqual([m["text"] for m in saved], ["the follow-up"])  # still saved while it's being handed over
            self.assertTrue(await self.m._send_queued(self.ctx.db.session(sid)))  # a second pass doesn't send it twice
        # the process dies here: nothing after the hand-off runs. A new process (another _boot) reads the saved queue.
        t.cancel()
        self.m.queues = {sid: [dict(m, sending="an-earlier-process") for m in saved]}
        self.m._save_msgs()
        sent = []

        async def ok(s, text):
            sent.append(text)
        with mock.patch.object(cp, "send", side_effect=ok):
            self.ctx.db.update_session(sid, updated=time.time() - 120)
            await self.m.flush_queues()
        self.assertEqual(sent, ["the follow-up"])
        self.assertFalse(self.ctx.db.get_state("msg_queue", {}).get(sid))
        self.assertIn("cut off mid-delivery", " ".join(e["data"].get("text") or "" for e in self.ctx.db.events(sid)))

    async def test_a_restart_adopts_exactly_the_steps_own_session(self):
        """The launch reservation names the session id chosen before the launch, so a restart adopts exactly that session.
        It used to match by question, kind and time, so two steps on one question launched together could swap."""
        db, now = self.ctx.db, time.time()
        for sid, t in (("1129-bbbbbb", now + 1), ("1129-aaaaaa", now + 2)):  # B's session was created first
            db.add_session({"id": sid, "provider": "claude", "status": "idle", "project": "lab", "title": "t", "created": t,
                            "updated": t, "relation": "investigation", "target": "lab:lab:Q-001", "archived": 0, "ref": "r"})
        db.set_state("work_queue", [
            {"id": "A", "lab": "lab", "question": "Q-001", "kind": "task", "text": "a", "status": "queued", "added": now,
             "history": [], "launching": {"ts": now, "by": "queue", "session": "1129-aaaaaa"}},
            {"id": "B", "lab": "lab", "question": "Q-001", "kind": "task", "text": "b", "status": "queued", "added": now,
             "history": [], "launching": {"ts": now, "by": "queue", "session": "1129-bbbbbb"}}])
        self.m.recover()
        got = {i["id"]: i.get("session") for i in self.m.queue("lab")}
        self.assertEqual(got, {"A": "1129-aaaaaa", "B": "1129-bbbbbb"})
        # the archive keeps every step (it was capped at 5,000, though "steps are never deleted")
        old = time.time() - 30 * 86400
        db.set_state("work_archive", [{"id": f"x{k}", "status": "done", "closed": old, "added": old} for k in range(5000)])
        db.set_state("work_queue", [{"id": "late", "lab": "lab", "question": "Q-001", "kind": "task", "text": "c", "status": "done",
                                     "added": old, "closed": old, "history": []}])
        self.m._save_queue(db.get_state("work_queue", []))
        self.assertEqual(len(db.get_state("work_archive", [])), 5001)
        db.set_state("work_queue", [])
        db.set_state("work_archive", [])

    async def test_kernel_check_commits_lean_first_and_old_logs_go(self):
        """Before a kernel check Spider Lab commits the formalization's lean/ files, so the verdict names a commit holding
        them; a check whose lean/ still has uncommitted changes isn't confirmed. Old logs go, each session's newest stays."""
        from mc import formal
        wt = self.tmp / "klean"
        (wt / "lean" / "Lab").mkdir(parents=True)
        git(wt, "init", "-q")
        (wt / ".gitignore").write_text("lean/.lake/\n")
        (wt / "lean" / "Lab" / "A.lean").write_text("theorem a : True := trivial\n")
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", "start")
        (wt / "lean" / "Lab" / "B.lean").write_text("theorem b : True := trivial\n")  # never git-added by the agent
        (wt / "lean" / ".lake").mkdir()
        (wt / "lean" / ".lake" / "build.olean").write_text("x")
        (wt / "notes.md").write_text("outside lean/: not Spider Lab's to commit\n")
        self.assertTrue(formal._lean_dirty(wt))
        self.assertTrue(formal.commit_lean(wt))
        self.assertFalse(formal._lean_dirty(wt))
        self.assertIn("lean/Lab/B.lean", git(wt, "show", "--name-only", "--format=", "HEAD"))
        self.assertNotIn("notes.md", git(wt, "show", "--name-only", "--format=", "HEAD"))
        self.assertIsNone(formal.commit_lean(wt))  # nothing left to commit
        logs = self.tmp / "klogs"
        logs.mkdir()
        old = time.time() - 20 * 86400
        for name, t in (("1128-aaaaaa-20261109-010101.log.gz", old), ("1128-aaaaaa-20261110-010101.log.gz", old + 10),
                        ("1128-bbbbbb-20261109-010101.log.gz", old), ("1129-cccccc-20261129-010101.log.gz", time.time())):
            (logs / name).write_text("x")
            os.utime(logs / name, (t, t))
        self.assertEqual(formal.prune_logs(logs, 14), ["1128-aaaaaa-20261109-010101.log.gz"])
        self.assertEqual(sorted(x.name for x in logs.iterdir()), ["1128-aaaaaa-20261110-010101.log.gz",
                                                                  "1128-bbbbbb-20261109-010101.log.gz", "1129-cccccc-20261129-010101.log.gz"])
        # a check that passed while lean/ had changes no commit holds isn't confirmed
        sid, now = "1129-fz0002", time.time()
        self.ctx.db.add_session({"id": sid, "provider": "codex", "model": "x", "project": "lab", "title": "Formalization: Q-001",
                                 "status": "idle", "relation": "verify", "target": "lab:lab:Q-001", "created": now, "updated": now,
                                 "archived": 0, "check_kind": "formalization"})
        self.m.emit(sid, "assistant", {"text": "Done.\n\nVERDICT: confirmed"})
        mine = {"claim": "Q-001:C1", "scope": "full", "theorem": "Lab.a", "module": "Lab.A", "ok": True, "axioms": [], "problems": []}
        self.m.kernel_check = lambda s, pid, only=None: {"ok": True, "entries": [mine], "problems": [], "log": "", "lean_dirty": True}
        self.m._lab_check_done(self.ctx.db.session(sid))
        await self.until(lambda: self.ctx.db.session(sid)["verdict"] not in (None, "pending"))
        self.assertEqual(self.ctx.db.session(sid)["verdict"], "inconclusive")
        del self.m.kernel_check


    async def test_a_login_link_goes_only_to_the_directors_devices(self):
        """The login screen's "send a login link": a one-time link, by push, only to the registered devices; it logs that
        device in as the director once, within ten minutes, and at most one goes out a minute."""
        import re as re_
        n, got = self.ctx.notifier, []
        n.sender = lambda s, msg, vapid, **kw: got.append(msg) or 201
        plain = {"X-MC": "1"}
        r = await self.client.post("/api/login/link", json={}, headers=plain)
        self.assertEqual(r.status, 400)  # no device registered: nowhere to send it
        n.subscribe({"endpoint": "https://push.example/phone", "keys": {"p256dh": "x", "auth": "y"}}, "iPhone")
        n.subscribe({"endpoint": "https://push.example/phone2", "keys": {"p256dh": "x", "auth": "y"}}, "iPhone")
        r = await self.client.post("/api/login/link", json={}, headers=plain)  # no login needed to ask for one
        self.assertEqual((r.status, (await r.json())["devices"]), (200, 2))  # two devices on one push host: both counted
        self.assertNotIn("login=", await r.text())  # the link only goes to the device, never back to whoever asked
        code = re_.search(r"#login=([\w-]+)", got[-1]["url"]).group(1)
        r = await self.client.post("/api/login/link", json={}, headers=plain)
        self.assertEqual(r.status, 429)  # one a minute
        r = await self.client.post("/api/login", json={"link": "not-the-code"}, headers=plain)
        self.assertEqual(r.status, 401)
        r = await self.client.post("/api/login", json={"link": code}, headers=plain)
        self.assertEqual((r.status, (await r.json())["director"]), (200, True))
        self.assertEqual(r.cookies["mc_session"].value, self.ctx.cfg.director_secret())
        r = await self.client.post("/api/login", json={"link": code}, headers=plain)
        self.assertEqual(r.status, 401)  # once only
        n.unsubscribe("https://push.example/phone")
        n.unsubscribe("https://push.example/phone2")


    async def test_pushes_record_what_the_service_said(self):
        """Every push records what the push service answered (the Notifications panel shows it), a subscription the
        service calls gone is forgotten, and each push has its own tag, so it alerts instead of silently replacing an
        earlier one of its kind."""
        n, sent = self.ctx.notifier, []
        n.sender = lambda s, msg, vapid, **kw: sent.append((s["endpoint"], msg["tag"])) or (410 if s["endpoint"].endswith("old") else 201)
        for ep in ("https://web.push.apple.com/old", "https://web.push.apple.com/new"):
            n.subscribe({"endpoint": ep, "keys": {"p256dh": "x", "auth": "y"}}, "iPhone")
        self.assertEqual(n.deliver({"title": "One", "tag": "decision"}),  # each device on its own, though they share a host
                         {"web.push.apple.com …om/old": 410, "web.push.apple.com …om/new": 201})
        self.assertEqual([x["endpoint"] for x in n.subscriptions()], ["https://web.push.apple.com/new"])  # the gone one is dropped
        n.deliver({"title": "Two", "tag": "decision"})
        tags = [t for ep, t in sent if ep.endswith("new")]
        self.assertEqual(len(set(tags)), 2)  # two decisions, two tags
        self.assertTrue(all(t.startswith("decision-") for t in tags))
        res = n.status()["results"]
        self.assertEqual([(r["what"], r["code"]) for r in res], [("One", 410), ("One", 201), ("Two", 201)])
        n.unsubscribe("https://web.push.apple.com/new")


    async def test_the_database_is_backed_up_daily(self):
        """mc.db and research.db are snapshotted once a day (consistent, integrity-checked, gzipped; three of each kept
        in private/) and copied to the
        remote folder with its hash checked there (the newest 14 plus one a week for 8 weeks kept); a failure is pushed
        to the director once a day and retried after a few hours, and the local copies stay."""
        import gzip as gzip_
        import sqlite3 as sqlite3_
        from mc import backup

        class Folder:  # stands in for the SSH remote
            def __init__(s):
                s.files, s.fail = {}, None

            def put(s, path, sha):
                if s.fail:
                    raise RuntimeError(s.fail)
                s.files[path.name] = sha

            def list(s):
                return list(s.files)

            def remove(s, names):
                for n in names:
                    s.files.pop(n)
        far, db, home = Folder(), self.ctx.db, self.ctx.cfg.dir
        local = home / "private" / "backups"
        db.set_state("probe", {"x": 1})
        t0 = time.mktime((2026, 11, 2, 12, 0, 0, 0, 0, -1))  # a Monday, noon
        res = backup.tick(self.ctx.cfg, db, None, now=t0, remote=far)
        self.assertTrue(res["ok"], res)
        raw = self.tmp / "restored.db"
        mc_file = next(f for f in res["files"] if f.startswith("mc-"))
        self.assertEqual(sorted(f[:f.index("-")] for f in res["files"]), ["mc", "research"])
        raw.write_bytes(gzip_.decompress((local / mc_file).read_bytes()))
        c = sqlite3_.connect(raw)
        self.assertIn('"x": 1', c.execute("select value from state where key='probe'").fetchone()[0])  # it restores
        c.close()
        self.assertEqual(far.files, {f: x["sha256"] for f, x in res["files"].items()})
        self.assertIsNone(backup.tick(self.ctx.cfg, db, None, now=t0 + 3600, remote=far))  # once a day
        for day in range(1, 60):  # to Thursday 31 December
            self.assertTrue(backup.tick(self.ctx.cfg, db, None, now=t0 + day * 86400, remote=far)["ok"])
        self.assertEqual((len(list(local.glob("mc-*.db.gz"))), len(list(local.glob("research-*.db.gz")))), (3, 3))
        self.assertEqual(len([n for n in far.files if n.startswith("research-")]), 19)
        days = sorted(n[3:11] for n in far.files if n.startswith("mc-"))
        self.assertEqual(days[-14:], [f"202612{d:02d}" for d in range(18, 32)])  # the newest 14
        self.assertEqual(days[:-14], ["20261115", "20261122", "20261129", "20261206", "20261213"])  # weeks' last, 8 weeks
        # a failure: pushed once (today), retried after three hours, the local copies kept
        n, got = self.ctx.notifier, []
        n.sender = lambda s, msg, vapid, **kw: got.append(msg) or 201
        n.subscribe({"endpoint": "https://push.example/backup", "keys": {"p256dh": "x", "auth": "y"}}, "iPhone")
        far.fail, t1 = "ssh 10.0.0.9: Connection timed out", t0 + 61 * 86400
        res = backup.tick(self.ctx.cfg, db, n, now=t1, remote=far)
        self.assertFalse(res["ok"])
        self.assertIn("Connection timed out", res["error"])
        self.assertIsNone(backup.tick(self.ctx.cfg, db, n, now=t1 + 3600, remote=far))  # not again within 3 hours
        self.assertFalse(backup.tick(self.ctx.cfg, db, n, now=t1 + 4 * 3600, remote=far)["ok"])
        issues = [p for p in db.get_state("notify_pending", []) if "backup failed" in p["text"]]
        self.assertEqual(len(issues), 1)  # one push for the day, not one per try
        self.assertEqual(len(list(local.glob("mc-*.db.gz"))), 3)
        far.fail = None
        self.assertTrue(backup.tick(self.ctx.cfg, db, n, now=t1 + 8 * 3600, remote=far)["ok"])
        self.assertEqual(db.get_state("backup_status")["ok"], True)
        n.unsubscribe("https://push.example/backup")
        self.assertEqual(backup.keep(["notes.txt", "mc-20261101-0300.db.gz"], 14, 8), {"mc-20261101-0300.db.gz"})
        with self.assertRaises(ValueError):
            backup.SSHRemote("host:relative/dir")


if __name__ == "__main__":
    unittest.main()
