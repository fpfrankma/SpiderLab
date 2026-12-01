"""Research labs: the research itself as the director needs to see it, read from each lab's repository.

A lab keeps a small registry in its own repository, under `lab/` on the lab's coordination branch (the
repository's base branch unless the lab names another). A steward agent maintains it; Spider Lab only reads it. GitHub stays
the authority, and every status links to the evidence behind it. All files are `docs.parse` documents:

    lab/LAB.md                 header: name, objective, team (list of "Name: role"); body: overview
    lab/questions/<ID>.md      one research question (header and sections below)
    lab/glossary/<slug>.md     header: term, aliases, field; sections: Definition, Example, Why it matters here
    lab/inbox.md               decisions for the director: "## [open] Title" or "## [decided YYYY-MM-DD] Title"
    lab/briefings/<YYYY-MM-DD>.md   the weekly briefing

The format is discipline-neutral. A lab names its own pipeline stages and terms in LAB.md; the evidence
standing of a claim, its novelty, significance and reproducibility are separate axes, never a percentage: a correct
result may be known, a new one may be wrong, a verified one may be insignificant.
"""
from __future__ import annotations

import collections
import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from . import docs
from .config import git

# Default pipeline; a lab sets its own in LAB.md (`stages:`), e.g. a proof pipeline for mathematics.
STAGES = ["discovery", "screening", "investigation", "construction", "verification", "novelty", "publication"]
# How well supported the main claim is, weakest to strongest; `refuted` and `superseded` end a line of work
# without erasing it.
STANDING = ["speculation", "hypothesis", "preliminary", "computational", "candidate", "written", "reviewed",
            "reproduced", "formalized", "external", "refuted", "superseded"]

FORMAT = """\
Lab registry format (Spider Lab renders it; the repository is the authority). Every file is Markdown with a
small header between `---` fences: `key: value` lines, `[a, b]` or `- item` lists. Discipline-neutral: the lab names
its own stages and terms.

lab/LAB.md
  ---
  name: Mathematics Laboratory
  discipline: mathematics
  objective: <one sentence: what the lab exists to produce>
  stages: [discovery, screening, exploration, proof, verification, novelty, publication]
  max_primary: 1             (how many primary and secondary directions at once; default 1 and 1)
  max_secondary: 1
  team:
    - "Opus: literature and discovery"
    - "The director: principal investigator"
  resources:
    - "M1 MacBook: dedicated compute"
  steward_permissions: <what the steward may write and where, quoting the record that authorizes it, e.g. "lab/ on
    origin/lab, fast-forward only; authorized in HANDOFF.md rule 6 (director, 2026-11-26)">
  ---
  <overview: fields and directions, how the lab works, binding rules (link the protocol files)>

Three levels, kept distinct:
  DIRECTION  a line of research the lab commits to: a question file whose priority is primary or secondary
  MILESTONE  a checkable step within a direction, in that file's `## Milestones` section, ordered
  TASK       a concrete assignment to one researcher toward a milestone: a Spider Lab investigation session,
             listed in `## Tasks` with its session id; tasks are not registry entries of their own

lab/questions/<ID>.md   (one research question; the ID is stable forever, e.g. Q-042; never delete, close instead)
  ---
  id: Q-042
  title: <short human title>
  field: <e.g. Graph theory>
  direction: <e.g. Fractional colouring bounds>
  priority: primary | secondary | backlog | paused | closed
            (at most one primary and one secondary direction at a time; the backlog is ranked with `rank: 1, 2, ...`)
  rank: <backlog rank, 1 = next>
  stage: <one of the lab's stages>
  standing: speculation | hypothesis | preliminary | computational | candidate | written | reviewed | reproduced
            | formalized | external | refuted | superseded      (the main claim's evidence, weakest to strongest)
  verified_by: <who checked it independently; required for reviewed and above>
  novelty: <the lab's own classes, e.g. SPECULATIVE | SUSPECTED-OPEN | VERIFIED-OPEN | POTENTIALLY-NOVEL | REDISCOVERED>
  novelty_checked: YYYY-MM-DD   (novelty is a dated literature check that can be revoked, never permanent)
  significance: <one line: why a specialist would care>
  reproducibility: not-attempted | reproduced | failed | n/a
  owners: [Sol, Astra]
  next_milestone: <concrete and checkable; never a percentage>
  obstacle: <the current obstacle, one line>
  decision: <a decision this question waits on, if any>
  updated: YYYY-MM-DD
  evidence:                  (optionally typed: "supports:" or "challenges:"; raw data and logs pinned by path)
    - "supports: Proof manuscript | manuscripts/42-fractional-obstruction.md"
    - "challenges: Counterexample search log | logs/42-search.txt"
    - "Source | https://arxiv.org/abs/..."
  terms: [fractional chromatic number, outerplanar graph]
  ---
  ## Milestones           required for a direction: ordered list, each `[done]`, `[next]` or `[later]`, with its
                          dependency, testing requirement and evidence; `next_milestone` names the [next] one
  ## Tasks                current assignments toward the next milestone: researcher, what counts as done, session id
  ## Claims               each claim the lab makes about this question as a precise statement only, numbered C1,
                          C2, ...: no proof, no method (a blind derivation receives exactly this)
  ## Claim standing       one line per claim, kept out of Claims so a blind derivation never sees it:
                          `C1: reviewed | verified_by: <checker, mode, Spider Lab session> | evidence: <path>`.
                          The header's `standing` is C1's; reviewed and above need verified_by and a completed
                          Verification entry that names the claim
  ## Statement            exact statement or hypothesis (TeX in \\( \\) or $ $)
  ## Executive            what we're researching, why, what changed: for the director in a minute
  ## Non-specialist       the concepts, for an educated reader outside this field
  ## Technical            precise definitions, assumptions, methods, limitations, for a specialist
  ## Why it matters
  ## Established before us   prior results, with citations
  ## Our results          each marked with its standing and evidence; agent-reported claims say so; record how
                          many attempts or runs there were and how the reported one was selected
  ## Preregistration     for hypotheses and experiments: the plan, guards and analysis, written before the run;
                          changes are dated amendments with reasons, never edits
  ## Verification         independent checks, each: its MODE, who checked (a different agent or human than the
                          author; name the model), which claims, how, result, evidence. Three modes are different
                          evidence and are never conflated: blind derivation (statement and background only, no
                          proof), adversarial audit (the proof, attacked for errors), evidence reproduction (artifacts
                          re-run, certificates re-validated). A clean audit supports `reviewed`; an agreeing derivation
                          or reproduction supports `reproduced`; none alone is `formalized` or `external`. Blind attempts,
                          adversarial review, replication, counterexample search, formalization (a Lean proof also
                          needs its statement checked against the informal one and its axioms audited: record "compiles"
                          and "statement checked by X on date" separately), null-model or regime-shift checks for
                          computational claims, external review; verifier and scoring code count as artifacts to review
  ## Obligations          open steps still to prove, run or check, as a checklist
  ## Failed approaches    kept, with why they failed
  ## Literature           key sources, one line each on what they establish
  ## Prerequisites        concepts the director needs, in learning order
  ## History              append-only, dated: status changes, errors found, claims withdrawn (never rewritten)

lab/glossary/<slug>.md
  ---
  term: fractional chromatic number
  aliases: [fractional colouring number]
  field: Graph theory
  ---
  ## Definition  ## Example  ## Why it matters here  ## Related

lab/inbox.md   only decisions that need the director's judgement; nothing routine
  ## [open] Prioritize independent verification of Q-042?
  **What are we trying to accomplish?** ...
  **Why is this mathematically interesting?** ...   (in another field: why it is interesting to that field)
  **What have we accomplished so far?** ...
  **What specifically are you asking me to approve?** ...
  **Why do you recommend it?** ...
  **What are the costs, risks, and alternatives?** ...
  **What would success look like?** ...
  ### Technical details
  <the full technical recommendation, terminology, verification criteria and supporting evidence links>
  ## [decided 2026-11-27] ...   <the decision, and who it was routed to>
  The seven questions are the director's brief: written for an educated non-specialist, about one minute to read,
  explaining an unfamiliar concept when the decision depends on it. A decision about research strategy or resources
  must not need specialist knowledge. All the technical rigor stays, under "### Technical details".

lab/publications/<slug>.md   a result prepared for the director to publish (agents never publish, post or write to anyone)
  ---
  title: A 29/9 lower bound for 4-cycle-free planar graphs
  kind: result | note | remark | correction   (result/note: public on GitHub; remark/correction: privately to a paper's authors)
  claims: [Q-042:C1]          the claims it makes, by question and claim id
  files: [certificates/f0.json, tools/check_f0.py]   from the research repository, published alongside
  novelty_checked: 2026-11-27   the date of the novelty search behind it
  release: owner/repo@v0.2.0   the result's own public repository (the director creates it, public) and this version's
                               tag; the published entry links it. A lab that formalizes before publishing needs it, and
                               the release carries the Lean project unless `formal_exception` says why not
  release_tree: lab/staging/<slug>/release   the staged folder, laid out exactly as the repository should be: Publish
                               pushes it as one commit and tags it (nothing to stage once the tag is public)
  release_base: <commit>       the commit of the repository's main the folder was staged on (leave out for an empty
                               repository); Publish refuses if main has moved since
  status: draft | ready | published | withdrawn
  url: <the director's published link, recorded after publishing>
  author_email: <for a remark or correction>
  ---
  ## Public text     what readers see: the statement, why it matters, how it was checked, honest limits; no internal notes
  ## Post           for X, at most about 250 characters, accurate and modest; the link is added
  ## Author note    for a remark or correction: the email the director sends
  ## Checklist      the lab's contribution standard, item by item
  Keep internal paths, session ids, email addresses, hosts and anything LAB.md lists under `private:` out of public
  text and files; Spider Lab scans for them and blocks publishing until they're gone. LAB.md's optional
  `private: [unreleased-study, results/private/]` names phrases and path prefixes that must never go public.
  Mark it `ready` only when it clears the contribution standard. Spider Lab lets the director publish a ready
  result only when every claim is reviewed or better, with verified_by and a completed Verification entry naming it,
  the novelty check is dated, and every file exists.

lab/briefings/YYYY-MM-DD.md   (the chief of staff's weekly briefing: short, plain, every claim linked; written for an
                                educated non-specialist, technical detail left to the question pages it links to)
  ## Where we are going            the lab's direction in two or three sentences
  ## Why these directions          why the current directions are worth pursuing
  ## What changed                  since the last briefing
  ## What is established           only with its standing and evidence
  ## What remains uncertain
  ## Are the directions still promising   honest assessment; stalled or duplicated work; consolidation options
  ## What to learn                 one or two concepts the director should study next, from the glossary
  ## Decisions for the director    the open inbox items, most important first

Integrity: the author of a result never verifies it. Link every status and claim to a file, commit or source. Mark what agents report versus what was
independently checked. Never raise a claim's standing without the evidence, never overwrite a failed claim with a
repaired one (record both in History), keep negative results, and say plainly when something is unknown.
"""


class Labs:
    def __init__(self, cfg, projects):
        self.cfg, self.projects = cfg, projects
        self._cache: dict[str, tuple[str, dict]] = {}
        self._stranded: dict[str, tuple[float, list]] = {}
        self._snaps: dict[tuple, dict] = {}
        self.releases = ReleaseCheck()

    def spec(self, pid: str) -> dict | None:
        p = self.cfg.projects.get(pid)
        if not p or p.get("lab") is False:  # `"lab": false` keeps a project out of the Lab view
            return None
        lab = dict(p.get("lab") or {})
        repo = lab.get("repo") or p.get("default_repo")
        if not repo or repo not in self.cfg.repos:
            return None
        base = lab.get("base") or self.cfg.repos[repo].get("base", "main")
        return {"repo": repo, "branch": lab.get("branch") or base, "path": lab.get("path", "lab").strip("/"),
                "base": base, "name": p.get("name", pid),
                # `"lab": {"require_formal": true}`: Lean is the last step before a result goes public (formal_gate)
                "require_formal": bool(lab.get("require_formal"))}

    def list(self, include_archived: bool = False) -> list[dict]:
        """Every lab with a repository; an archived one (the director archived it: kept, nothing runs) only on request."""
        out = []
        for pid in self.cfg.projects:
            conf = (self.cfg.projects[pid].get("lab") or {}) if isinstance(self.cfg.projects[pid].get("lab"), dict) else {}
            if conf.get("archived") and not include_archived:
                continue
            s = self.spec(pid)
            if s:
                lab = self.read(pid)
                out.append({"id": pid, "name": s["name"], "available": lab["available"],
                            "objective": (lab.get("lab") or {}).get("objective"), "updated": lab.get("updated"),
                            "archived": bool(conf.get("archived")), "paused": bool(conf.get("paused") or conf.get("archived"))})
        return out

    def read(self, pid: str) -> dict:
        s = self.spec(pid)
        if not s:
            return {"available": False, "reason": "this project has no repository for a lab"}
        clone = self.cfg.dir / "repos" / s["repo"]
        if not (clone / ".git").exists():
            return {"available": False, "spec": s, "reason": "the repository isn't cloned yet"}
        ref = f"origin/{s['branch']}"
        r = git(clone, "rev-parse", "--verify", "--quiet", ref, check=False)
        if r.returncode != 0:
            return {"available": False, "spec": s, "reason": f"no `{s['branch']}` branch yet: start the lab steward to build it"}
        sha = r.stdout.strip()
        hit = self._cache.get(pid)
        if hit and hit[0] == sha:
            return self._with_releases(hit[1])
        names = [n for n in git(clone, "ls-tree", "-r", "--name-only", ref, "--", s["path"] + "/").stdout.splitlines()
                 if n.endswith(".md")]
        if not names:
            return {"available": False, "spec": s, "reason": f"no `{s['path']}/` registry on `{s['branch']}` yet: start the lab steward to build it"}
        files = _cat(clone, ref, names)
        rel = lambda n: n[len(s["path"]) + 1:]  # noqa: E731
        lab_meta, overview = _parse(files.get(f"{s['path']}/LAB.md", ""))
        questions, glossary, briefings, publications = [], [], [], []
        for n, text in files.items():
            r_ = rel(n)
            if r_.startswith("questions/"):
                meta, body = _parse(text)
                meta.setdefault("id", Path(r_).stem)
                questions.append({**meta, "file": n, "sections": sections(body)})
            elif r_.startswith("glossary/"):
                meta, body = _parse(text)
                meta.setdefault("term", Path(r_).stem.replace("-", " "))
                glossary.append({**meta, "slug": Path(r_).stem, "file": n, "sections": sections(body)})
            elif r_.startswith("publications/"):
                meta, body = _parse(text)
                publications.append({**meta, "slug": Path(r_).stem, "file": n, "sections": sections(body)})
            elif r_.startswith("briefings/"):
                briefings.append({"date": Path(r_).stem, "file": n, "body": _parse(text)[1]})
        briefings.sort(key=lambda b: b["date"], reverse=True)
        formal_claims = []
        for r_ in (ref, f"origin/{s['base']}"):  # what the repository says is formalized (formal.py), lab branch first
            raw = _cat(clone, r_, ["lean/formal-claims.json"]).get("lean/formal-claims.json")
            if raw:
                try:
                    formal_claims = [e for e in json.loads(raw) if isinstance(e, dict)]
                except (ValueError, TypeError):
                    formal_claims = []
                break
        for q in questions:
            q["axes"] = claim_axes(q, formal_claims)
        found = _exists(clone, [ref, f"origin/{s['base']}"], [str(f) for p in publications for f in (p.get("files") or [])])
        private = [str(x) for x in (lab_meta.get("private") or [])]
        for p in publications:
            p["claim_info"] = [_claim(questions, c) for c in (p.get("claims") or [])]
            p["gate"] = publication_gate(p, found) + (formal_gate(p, questions) if s.get("require_formal") else [])
            # the exact blobs the checks read; publish() writes these and nothing else
            p["file_blobs"] = file_blobs(clone, [ref, f"origin/{s['base']}"], p.get("files") or [])
            if str(p.get("kind", "result")).lower() in ("result", "note"):
                p["gate"] += publication_leaks(p, private, {f: (blob_bytes(clone, b) if b else None) for f, b in p["file_blobs"].items()})
            p["preview"] = public_readme(p, lab_meta.get("name") or pid, "(publication date)")
            # the README Spider Lab writes carries claim text, who verified each claim and the lab's name: scanned too
            p["gate"] += [f"public README: {x}" for x in leak_scan(p["preview"], private)]
            if str(p.get("release_tree") or "").strip():  # the staged folder Publish pushes to the result's own repository
                p["release_tree_info"] = release_tree(clone, [ref, f"origin/{s['base']}"], p["release_tree"], private)
            p["manifest"] = manifest_sha(p)
            p["gate_base"] = p["gate"]  # what the registry alone decides; _with_releases adds GitHub's answer on each read
        when = git(clone, "log", "-1", "--format=%cI", ref, check=False).stdout.strip()
        out = {"available": True, "spec": s, "sha": sha[:9], "updated": when, "lab": lab_meta, "overview": overview,
               "formal_claims": formal_claims,
               "questions": sorted(questions, key=_qorder), "glossary": sorted(glossary, key=lambda g: str(g["term"]).lower()),
               "inbox": inbox(_parse(files.get(f"{s['path']}/inbox.md", ""))[1]),
               "briefing": briefings[0] if briefings else None, "briefings": [b["date"] for b in briefings],
               "publications": sorted(publications, key=lambda p: (["ready", "draft", "published", "withdrawn"].index(str(p.get("status", "draft")).lower())
                                                                   if str(p.get("status", "draft")).lower() in ("ready", "draft", "published", "withdrawn") else 1, p["slug"]))}
        self._cache[pid] = (sha, out)
        return self._with_releases(out)

    def _with_releases(self, d: dict) -> dict:
        """Each publication's gate with GitHub's current answer about its release (release_gate) and what Publish will
        do with it (release_plan). Added on every read rather than kept with the registry snapshot: GitHub changes
        without a registry commit (a repository made public, a tag pushed). A published or withdrawn record is done."""
        need = bool((d.get("spec") or {}).get("require_formal"))
        for p in d.get("publications") or []:
            done = str(p.get("status", "")).lower() in ("published", "withdrawn")
            p["gate"] = list(p.get("gate_base") or []) + ([] if done else release_gate(p, self.releases.get, p.get("release_tree_info"), need))
            p["release_plan"] = None if done else release_plan(p, self.releases.get, p.get("release_tree_info"))
        return d

    def snapshot(self, pid: str, when: float | None = None) -> dict | None:
        """The registry as of a time, for the scorecard: each claim's standing, each publication's status and the inbox,
        from the lab branch's last registry commit before then (its first one, if the registry is younger). None: no
        registry yet."""
        s = self.spec(pid)
        clone = self.cfg.dir / "repos" / s["repo"] if s else None
        if not s or not (clone / ".git").exists():
            return None
        ref, where = f"origin/{s['branch']}", s["path"] + "/"
        before = [f"--before={datetime.fromtimestamp(when, timezone.utc).isoformat()}"] if when else []
        sha = git(clone, "rev-list", "-1", *before, ref, "--", where, check=False).stdout.strip()
        if not sha:
            sha = (git(clone, "rev-list", "--reverse", ref, "--", where, check=False).stdout.split() or [""])[0]
        if not sha:
            return None
        hit = self._snaps.get((pid, sha))
        if hit:
            return hit
        names = [n for n in git(clone, "ls-tree", "-r", "--name-only", sha, "--", where).stdout.splitlines() if n.endswith(".md")]
        files = _cat(clone, sha, names)
        claims, pubs = {}, {}
        for n, text in files.items():
            r_ = n[len(where):]
            if r_.startswith("questions/"):
                meta, body = _parse(text)
                qid = Path(r_).stem  # keyed by file, as the git history (claims_first_seen) sees it
                table = claim_standing(sections(body).get("Claim standing", ""))
                claims.update({f"{qid}:{c}": st for c, (st, _) in table.items()})
                if not table and meta.get("standing"):
                    claims[f"{qid}:C1"] = str(meta["standing"]).lower()
            elif r_.startswith("publications/"):
                pubs[Path(r_).stem] = str(_parse(text)[0].get("status", "draft")).lower()
        out = {"sha": sha, "claims": claims, "publications": pubs, "inbox": inbox(_parse(files.get(f"{where}inbox.md", ""))[1])}
        self._snaps[(pid, sha)] = out
        return out

    def claims_first_seen(self, pid: str, t0: float, t1: float) -> dict:
        """Each claim's first standing written between two times, from the questions' git history: {"Q-012:C1":
        "candidate"}. A claim created and raised inside a window counts from where it entered."""
        s = self.spec(pid)
        clone = self.cfg.dir / "repos" / s["repo"] if s else None
        if not s or not (clone / ".git").exists():
            return {}
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()  # noqa: E731
        log = git(clone, "log", "--reverse", f"--since={iso(t0)}", f"--until={iso(t1)}", "--format=%x01", "-p", "--unified=0",
                  f"origin/{s['branch']}", "--", f"{s['path']}/questions/", check=False).stdout
        seen, q = {}, None
        for line in log.splitlines():
            if line.startswith("+++ "):
                q = Path(line[4:].strip()).stem if line[4:].strip() != "/dev/null" else None
            elif q and line.startswith("+") and not line.startswith("+++"):  # a Claims line ("C1: Every graph") isn't one
                m = CLAIM_LINE.match(line[1:])
                if m and m.group(2).lower() in STANDING:
                    seen.setdefault(f"{q}:{m.group(1)}", m.group(2).lower())
                elif (h := re.match(r"""^standing\s*:\s*["']?([A-Za-z-]+)""", line[1:])) and h.group(1).lower() in STANDING:
                    seen.setdefault(f"{q}:C1", h.group(1).lower())
        return seen

    def inbox_opened(self, pid: str, days: int = 60) -> dict:
        """When each inbox item was first written as open, from the inbox's git history: {title: unix time}."""
        s = self.spec(pid)
        clone = self.cfg.dir / "repos" / s["repo"] if s else None
        if not s or not (clone / ".git").exists():
            return {}
        log = git(clone, "log", f"--since={days} days ago", "--reverse", "--format=%x01%ct", "-p", "--unified=0",
                  f"origin/{s['branch']}", "--", f"{s['path']}/inbox.md", check=False).stdout
        opened, ts = {}, None
        for line in log.splitlines():
            if line.startswith("\x01"):
                ts = float(line[1:].strip() or 0)
            elif ts and (m := re.match(r"^\+##\s*\[open\]\s*(.+?)\s*$", line, re.I)):
                opened.setdefault(m.group(1), ts)
        return opened

    def _unpushed(self, repo: str) -> list[dict]:
        """Work in this repository's session worktrees that GitHub doesn't have (commits on no origin branch, uncommitted
        or untracked files): the registry reads GitHub, so this work is invisible to it until pushed. Cached briefly."""
        hit = self._stranded.get(repo)
        if hit and time.time() - hit[0] < 120:
            return hit[1]
        out = []
        root = self.cfg.dir / "worktrees" / repo
        for wt in sorted(root.glob("*")) if root.is_dir() else []:
            if not (wt / ".git").exists():
                continue
            ahead = git(wt, "rev-list", "--count", "HEAD", "--not", "--remotes=origin", check=False, timeout=30).stdout.strip()
            dirty = [x for x in git(wt, "status", "--porcelain", check=False, timeout=30).stdout.splitlines() if x.strip()]
            n = int(ahead) if ahead.isdigit() else 0
            if n or dirty:
                last = git(wt, "log", "-1", "--format=%s", check=False, timeout=30).stdout.strip()[:70] if n else ""
                parts = ([f"{n} commit{'s' if n != 1 else ''} not on GitHub (latest: {last})"] if n else []) + \
                        ([f"{len(dirty)} uncommitted or untracked file{'s' if len(dirty) != 1 else ''}"] if dirty else [])
                out.append({"where": f"unpushed: session {wt.name}", "text": "; ".join(parts)})
        self._stranded[repo] = (time.time(), out)
        return out

    def audit(self, pid: str, checks: list[dict]) -> list[dict]:
        """Rules for the registry checked by code, not by another model: what a steward can get wrong (dead
        evidence, unearned standing, a silent standing change, an unrecorded or dropped check) is caught here.
        `checks` are Spider Lab's own records of the lab's independent checks."""
        d = self.read(pid)
        if not d.get("available"):
            return []
        s, qs = d["spec"], d["questions"]
        clone = self.cfg.dir / "repos" / s["repo"]
        ref = f"origin/{s['branch']}"
        issues: list[dict] = []

        def add(where, text):
            issues.append({"where": where, "text": text})
        by_id = {str(q.get("id")): q for q in qs}
        pri = collections.Counter(str(q.get("priority", "")).lower() for q in qs)
        lab = d.get("lab") or {}
        mp = lab.get("max_primary") if isinstance(lab.get("max_primary"), int) else 1
        ms = lab.get("max_secondary") if isinstance(lab.get("max_secondary"), int) else 1
        if pri["primary"] > mp:
            add("lab", f"{pri['primary']} primary directions; LAB.md allows {mp}")
        if pri["secondary"] + pri["active"] > ms:
            add("lab", f"{pri['secondary'] + pri['active']} secondary directions; LAB.md allows {ms}")
        wanted = {}
        for q in qs:
            if q.get("format_error"):
                add(q["id"], f"header doesn't parse: {q['format_error']}")
            ev = q.get("evidence") or []
            for e in ([ev] if isinstance(ev, str) else ev):
                t = re.sub(r"^\s*(supports|challenges)\s*:\s*", "", str(e), flags=re.I)
                t = (t.split("|", 1)[1] if "|" in t else t).strip().split("#")[0].lstrip("/")
                if t and not re.match(r"https?://", t):
                    wanted.setdefault(t, []).append(q["id"])
        found = _exists(clone, [ref, f"origin/{s['base']}"], list(wanted))
        for t, ids in wanted.items():
            if t not in found:
                add(", ".join(sorted(set(ids))), f"evidence not found in the repository: {t}")
        for item in d.get("inbox") or []:
            if item["status"] != "open":
                continue
            brief, tech = split_brief(item["body"])
            where = "inbox: " + (item["title"][:60] + "…" if len(item["title"]) > 60 else item["title"])
            missing = [name for key, name in BRIEF if key not in brief.lower()]
            if missing:
                add(where, "the director's brief doesn't say " + ", ".join(missing))
            if tech is None:
                add(where, "no `### Technical details` section under the brief")
            words = len(brief.split())
            if words > 400:
                add(where, f"the director's brief is {words} words; it should read in about a minute (around 250)")
        reviewed = STANDING.index("reviewed")
        for q in qs:  # each claim's own standing, which the header can't carry when a question holds several claims
            sec, p = q.get("sections") or {}, str(q.get("priority", "")).lower()
            claims, table = list(dict.fromkeys(CLAIM_ID.findall(sec.get("Claims", "")))), claim_standing(sec.get("Claim standing", ""))
            if claims and not table and p in ("primary", "secondary", "active"):
                add(q["id"], "claims without a `Claim standing` section (each claim's own standing and verified_by)")
            for c in claims:
                if table and c not in table:
                    add(q["id"], f"{c} has no line in Claim standing")
            for c, (cst, rest) in table.items():
                if cst not in STANDING:
                    add(q["id"], f"{c}: unknown standing `{cst}`")
                elif STANDING.index(cst) >= reviewed and cst not in ("refuted", "superseded"):
                    if not re.search(r"verified_by\s*:\s*\S", rest, re.I):
                        add(q["id"], f"{c} is `{cst}` without verified_by")
                    if not any(completed_line(x, c) for x in sec.get("Verification", "").splitlines()):
                        add(q["id"], f"{c} is `{cst}` but no Verification line for {c} records a completed check")
            head = str(q.get("standing", "")).lower()
            if "C1" in table and head and table["C1"][0] != head:
                add(q["id"], f"header standing `{head}` differs from C1's `{table['C1'][0]}`")
        issues.extend(self._unpushed(s["repo"]))
        for q in qs:
            sec, p, st = q.get("sections") or {}, str(q.get("priority", "")).lower(), str(q.get("standing", "")).lower()
            if p in ("primary", "secondary", "active"):
                for k in ("next_milestone", "obstacle"):
                    if not q.get(k):
                        add(q["id"], f"active question without `{k}`")
                for k in ("Executive", "Claims", "Milestones"):
                    if not sec.get(k):
                        add(q["id"], f"direction without a {k} section")
            if st and st not in STANDING:
                add(q["id"], f"unknown standing `{st}`")
            elif st in STANDING and STANDING.index(st) >= reviewed and st not in ("refuted", "superseded"):
                if not q.get("verified_by"):
                    add(q["id"], f"standing `{st}` without `verified_by`")
                if not any(completed_line(x) for x in sec.get("Verification", "").splitlines()):
                    add(q["id"], f"standing `{st}` but no Verification entry names its mode")
        vfiles = " ".join(n for n in git(clone, "ls-tree", "-r", "--name-only", ref, "--", s["path"] + "/verifications/",
                                         check=False).stdout.splitlines())
        for c in checks:
            qid = str(c.get("target", "")).split(":", 2)[-1]
            q = by_id.get(qid)
            text = " ".join(str(v) for v in (q.get("sections") or {}).values()) if q else ""
            if q and c["id"] not in text and c["id"] not in vfiles:
                add(qid, f"Spider Lab's check {c['id']} ({c.get('title')}: {c.get('verdict')}) isn't recorded in the registry")
        # `formalized` means Lean's kernel (Spider Lab's own check, formal.py) and a statement audit by another family
        def passed(qid: str, name: str) -> bool:
            return any(str(c.get("target", "")).endswith(":" + qid) and str(c.get("title") or "").startswith(name)
                       and str(c.get("verdict") or "").startswith("confirmed") for c in checks)
        for q in qs:
            table = claim_standing((q.get("sections") or {}).get("Claim standing", ""))
            fz = [c for c, (cst, _) in table.items() if cst == "formalized"] or (
                ["C1"] if not table and str(q.get("standing", "")).lower() == "formalized" else [])
            if fz and not passed(q["id"], "Formalization"):
                add(q["id"], f"{', '.join(fz)} `formalized` without a passing Spider Lab kernel check")
            if fz and not passed(q["id"], "Statement audit"):
                add(q["id"], f"{', '.join(fz)} `formalized` without a confirmed statement audit")
        prev = _cat(clone, f"{ref}~1", [q["file"] for q in qs if q.get("file")])
        for q in qs:
            if q.get("file") not in prev:
                continue
            pm, pbody = _parse(prev[q["file"]])
            before, now = str(pm.get("standing", "")).lower(), str(q.get("standing", "")).lower()
            if before and before != now and len((q.get("sections") or {}).get("History", "")) <= len(sections(pbody).get("History", "")):
                add(q["id"], f"standing changed {before} → {now} without a new History entry")
        return issues

    def file(self, pid: str, path: str) -> dict:
        """A file the lab links as evidence: from the lab branch, else the research branch. A path is tried from the
        repository's root, then from the lab's folder: the lab's own pages (its overview, briefings) link files
        relative to that folder, e.g. `briefings/2026-11-26.md` for `lab/briefings/2026-11-26.md`."""
        s = self.spec(pid)
        if not s:
            raise ValueError("no lab")
        path = path.strip().lstrip("/").replace("\\", "/")
        if ".." in path.split("/"):
            raise ValueError("bad path")
        clone = self.cfg.dir / "repos" / s["repo"]
        tries = [path] + ([f"{s['path']}/{path}"] if s["path"] and not path.startswith(s["path"] + "/") else [])
        for p in tries:
            for branch in (s["branch"], s["base"]):
                r = git(clone, "show", f"origin/{branch}:{p}", check=False)
                if r.returncode == 0:
                    return {"path": p, "branch": branch, "text": r.stdout[:400_000], "markdown": p.lower().endswith(".md")}
        raise ValueError(f"{path} isn't in the lab's repository")


def steward_workflow(s: dict) -> str:
    """How the steward commits: on the lab's coordination branch (fast-forward only), or on its own branch."""
    auth = (f"- The director started this steward from Spider Lab, which authorizes it to commit and push changes "
            f"under `{s['path']}/` to `{s['branch']}`, and nothing else. If the repository's own rules seem to forbid that, "
            "stop and ask the director rather than working around them. Git commands that write the repository's "
            "metadata or use the network may need a sandbox escalation: request it.\n")
    if s["branch"] == s["base"]:
        return auth + (f"- Commit only `{s['path']}/` changes in your worktree, then `git fetch origin`, `git rebase "
                       f"origin/{s['base']}`, and `git push origin HEAD:{s['base']}` (fast-forward only; if it's rejected "
                       "because another researcher pushed first, fetch, rebase and push again). Never force-push, never "
                       "merge, never touch other branches.")
    return auth + (f"- Read the research from `origin/{s['base']}`; never modify research artifacts, never merge into "
                   f"`{s['base']}`, never overwrite other researchers' work. Work on branch `{s['branch']}`, kept separate: `git "
                   f"fetch origin`; if `origin/{s['branch']}` exists, `git checkout -B {s['branch']} origin/{s['branch']}` then `git "
                   f"merge --no-edit origin/{s['base']}` (research into the lab branch only); otherwise `git checkout -B "
                   f"{s['branch']} origin/{s['base']}`. Commit only `{s['path']}/` changes and `git push origin {s['branch']}`, "
                   "fast-forward only: never force-push.")


def sections(body: str) -> dict:
    """`## Heading` sections of a body, in order; text before the first heading is under ''."""
    out, cur, buf = {}, "", []
    for line in body.replace("\r\n", "\n").split("\n"):
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            if "\n".join(buf).strip():
                out[cur] = "\n".join(buf).strip()
            cur, buf = m.group(1).strip(), []
        else:
            buf.append(line)
    if "\n".join(buf).strip():
        out[cur] = "\n".join(buf).strip()
    return out


# The director's brief that opens every open inbox item (key phrase, what it answers), and its technical section.
BRIEF = [("trying to accomplish", "what we are trying to accomplish"), ("interesting", "why it is interesting"),
         ("accomplished so far", "what has been accomplished so far"), ("approve", "what exactly is to be approved"),
         ("recommend", "why it is recommended"), ("risk", "the costs, risks and alternatives"),
         ("success", "what success would look like")]
TECHNICAL = re.compile(r"^#{3,4}[ \t]*technical details?\b.*$", re.I | re.M)


# A Verification line that names a mode, and words that mean the check hasn't actually happened.
MODE = re.compile(r"derivation|audit|reproduc|formali[sz]|external", re.I)
PENDING = re.compile(r"\b(pending|planned|proposed|requested|queued|awaiting|to do|todo|not (yet )?(run|started|done|performed))\b", re.I)
# A verdict or completion word: the check happened, even if the line also says what it didn't cover ("it did not run a
# computational cross-check" describes an audit's scope, not a check still to come).
COMPLETED = re.compile(r"\b(completed?|confirmed|problems found|refuted|inconclusive)\b", re.I)


def completed_line(line: str, claim: str | None = None) -> bool:
    """A Verification line recording a check that happened: it names a mode (and the claim, if given), and either
    carries a verdict or completion word or has no words saying the check is still to come."""
    if claim and not re.search(rf"\b{re.escape(claim)}\b", line):
        return False
    return bool(MODE.search(line)) and (bool(COMPLETED.search(line)) or not PENDING.search(line))


# One claim's own standing: "C1: reviewed | verified_by: ... | evidence: ...".
CLAIM_ID = re.compile(r"(?m)^\s*(?:[-*]\s*)?[*`]*(C\d+)\b")
CLAIM_LINE = re.compile(r"^\s*(?:[-*]\s*)?[*`]*(C\d+)[*`]*\s*[:|\u2013-]\s*[*`]*([A-Za-z-]+)[*`]*(.*)$")


def claim_standing(text: str) -> dict:
    """Each claim's standing (lower case) and the rest of its line, from a `Claim standing` section."""
    out = {}
    for line in (text or "").splitlines():
        m = CLAIM_LINE.match(line)
        if m:
            out[m.group(1)] = (m.group(2).lower(), m.group(3))
    return out


def formal_gate(pub: dict, questions: list[dict]) -> list[str]:
    """For a lab that requires Lean before publishing: each claim a result publishes must be formalized in full (kernel
    check and statement audit recorded for a theorem stating the whole claim). A claim formalized only in parts, or not
    at all, passes only when the record's `formal_exception` names exactly what isn't formalized and why, which the
    director reads in the publish dialog (the director's rule, 2026-11-28: hundreds of kernel-checked parts must not
    read as the theorem)."""
    if str(pub.get("kind", "result")).lower() not in ("result", "note") or str(pub.get("formal_exception") or "").strip():
        return []
    out, by_id = [], {str(q.get("id")): q for q in questions}
    for ref in pub.get("claims") or []:
        qid, _, cid = str(ref).partition(":")
        axis = ((by_id.get(qid.strip()) or {}).get("axes") or {}).get(cid.strip() or "C1", {})
        if axis.get("formal") == "part":
            out.append(f"{ref} is formalized in Lean only in parts: publishing it needs the record's `formal_exception` "
                       "to name exactly what isn't formalized")
        elif axis.get("formal") == "kernel":
            out.append(f"{ref} is kernel-checked in Lean, but no statement audit is recorded as confirmed: the Lean "
                       "statement may not say what the claim says (or the record's `formal_exception` says why)")
        elif axis.get("formal") != "full":
            out.append(f"{ref} isn't formalized in Lean yet: this lab formalizes before publishing (or the record's "
                       "`formal_exception` says why it can't be)")
    return out


RELEASE = re.compile(r"^\s*(?:https?://github\.com/)?([A-Za-z0-9][\w.-]*)/([\w.-]+?)(?:\.git)?\s*@\s*(\w[\w./+-]*)\s*$")


def parse_release(value) -> tuple[str, str, str] | None:
    """A record's `release: owner/repo@tag` (the repository may be written as its GitHub URL): its three parts, or None."""
    m = RELEASE.match(str(value or ""))
    return (m[1], m[2], m[3]) if m else None


def _github(path: str):
    """GitHub's REST API asked without credentials: the parsed answer, or the HTTP status when it refused."""
    req = urllib.request.Request("https://api.github.com" + path, headers={"User-Agent": "spiderlab", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code


def github_public(full: str) -> bool | None:
    """Whether `owner/repo` is public on GitHub, asked without credentials: True, False (private, or not there at all),
    None (GitHub didn't answer). publish() refuses a private destination: on 2026-11-30 the configured research-notes
    was private, so a click would have "published" where nobody could see it."""
    try:
        r = _github(f"/repos/{full}")
    except (OSError, ValueError):
        return None
    if r == 404:
        return False
    return (r.get("private") is False) if isinstance(r, dict) else None


def lean_root(paths) -> str | None:
    """The folder holding a Lean project among these file paths ("" for the top folder, else "lean/" and the like): a
    `lean-toolchain`, a lakefile beside it and at least one Lean source in or below it. None when there is none."""
    paths = set(paths)
    for p in sorted(paths):
        if p == "lean-toolchain" or p.endswith("/lean-toolchain"):
            root = p[:-len("lean-toolchain")]
            lake = {root + "lakefile.toml", root + "lakefile.lean"} & paths
            if lake and any(x.startswith(root) and x.endswith(".lean") and x not in lake for x in paths):
                return root
    return None


def tree_sha(files: dict) -> str:
    """The git tree id these files make, {path: [mode, blob id]}, computed as git does (no repository touched): what a
    release commit holds, so a retry can tell that the branch already carries exactly this release."""
    import hashlib

    def build(entries: dict) -> str:
        items = []
        for name, v in entries.items():
            if isinstance(v, dict):
                items.append((name + "/", b"40000 " + name.encode() + b"\0" + bytes.fromhex(build(v))))
            else:
                items.append((name, f"{v[0]} ".encode() + name.encode() + b"\0" + bytes.fromhex(v[1])))
        body = b"".join(raw for _, raw in sorted(items, key=lambda x: x[0].encode()))  # git's order: a tree as "name/"
        return hashlib.sha1(b"tree %d\0" % len(body) + body).hexdigest()
    root: dict = {}
    for path, v in files.items():
        *dirs, name = str(path).split("/")
        node = root
        for d in dirs:
            node = node.setdefault(d, {})
        node[name] = v
    return build(root)


def github_release(owner: str, repo: str, tag: str, branch: str = "main") -> dict:
    """What anyone can see of a release on GitHub, asked without credentials: `public` (the repository is), `head` (the
    branch's commit; "" for an empty repository or no such branch), `tag` (it exists), `lean` (the tag carries a Lean
    project, lean_root) and `why` when GitHub didn't answer. True/False/"" are answers; None means GitHub didn't say."""
    out = {"public": None, "head": None, "tag": None, "lean": None, "why": ""}

    def unknown(what: str, r) -> dict:
        out["why"] = f"GitHub didn't answer about {what} ({f'HTTP {r}' if isinstance(r, int) else r}); Spider Lab asks again in a few minutes"
        return out
    try:
        r = _github(f"/repos/{owner}/{repo}")
        if r == 404 or (isinstance(r, dict) and r.get("private") is not False):
            out["public"] = False  # a private repository is a 404 to anyone without credentials
            return out
        if not isinstance(r, dict):
            return unknown(f"{owner}/{repo}", r)
        out["public"] = True
        h = _github(f"/repos/{owner}/{repo}/git/ref/heads/{quote(branch, safe='/')}")
        if isinstance(h, dict):
            out["head"] = str((h.get("object") or {}).get("sha") or "").lower()
        elif h in (404, 409):  # no such branch, or an empty repository (409)
            out["head"] = ""
        else:
            return unknown(f"its {branch} branch", h)
        t = quote(tag, safe="/")
        ref = _github(f"/repos/{owner}/{repo}/git/ref/tags/{t}")
        if ref in (404, 409):
            out["tag"] = False
            if out["head"]:  # the branch's tree and parents: a push that went out without its tag can be finished
                c = _github(f"/repos/{owner}/{repo}/git/commits/{out['head']}")
                if isinstance(c, dict):
                    out["head_tree"] = str((c.get("tree") or {}).get("sha") or "").lower()
                    out["head_parents"] = [str(p.get("sha") or "").lower() for p in c.get("parents") or []]
            return out
        if not isinstance(ref, dict):
            return unknown(f"tag {tag}", ref)
        out["tag"] = True
        tree = _github(f"/repos/{owner}/{repo}/git/trees/{t}?recursive=1")
        if not isinstance(tree, dict):
            return unknown(f"the files at tag {tag}", tree)
        if lean_root(str(x.get("path")) for x in tree.get("tree") or [] if x.get("type") == "blob") is not None:
            out["lean"] = True
        elif tree.get("truncated"):
            out["why"] = f"tag {tag} is too large for GitHub to list in one answer: its Lean project can't be confirmed"
        else:
            out["lean"] = False
    except (OSError, ValueError) as e:
        out["why"] = f"GitHub couldn't be reached ({type(e).__name__}); Spider Lab asks again in a few minutes"
    return out


class ReleaseCheck:
    """GitHub's answer about each named release (github_release), kept a while and refreshed off the caller's thread:
    the Lab page and the gate read it without waiting on the network (Labs.read runs on the event loop in places). A
    release whose tag is public is kept six hours, any other answer ten minutes. publish() asks afresh (check_now)
    before anything goes out. Keys are (owner, repo, tag, branch)."""
    KEEP_OK, KEEP_OTHER = 6 * 3600, 600
    ASKING = {"public": None, "head": None, "tag": None, "lean": None, "why": "Spider Lab is asking GitHub about it; look again in a moment"}

    def __init__(self, ask=github_release):
        self.ask, self._seen, self._busy, self._lock = ask, {}, set(), threading.Lock()

    def check_now(self, key: tuple) -> dict:
        ans = None
        try:
            ans = self.ask(*key)
            return ans
        finally:
            with self._lock:
                if ans is not None:
                    self._seen[key] = (time.time(), ans)
                self._busy.discard(key)

    def get(self, key: tuple) -> dict:
        with self._lock:
            hit = self._seen.get(key)
            fresh = hit is not None and time.time() - hit[0] < (self.KEEP_OK if hit[1].get("tag") is True else self.KEEP_OTHER)
            start = not fresh and key not in self._busy
            if start:
                self._busy.add(key)
        if start:
            threading.Thread(target=self._refresh, args=(key,), daemon=True, name="release-check").start()
        return hit[1] if hit else dict(self.ASKING)

    def _refresh(self, key: tuple):
        try:
            self.check_now(key)
        except Exception as e:  # never leave the release marked busy, or it would never be asked again
            with self._lock:
                self._seen[key] = (time.time(), {**self.ASKING, "why": f"the check failed ({type(e).__name__}); Spider Lab asks again in a few minutes"})


MAX_RELEASE_FILES, MAX_RELEASE = 5000, 200 * 2**20


def _blob_batch(clone: Path, shas: list[str]) -> dict:
    """Many blobs' bytes in one git process, by id (None for one git doesn't have)."""
    shas = list(dict.fromkeys(shas))
    if not shas:
        return {}
    p = subprocess.run(["git", "cat-file", "--batch"], cwd=str(clone), input="".join(s + "\n" for s in shas).encode(),
                       capture_output=True, timeout=600)
    out, data, i = {}, p.stdout, 0
    for s in shas:
        nl = data.index(b"\n", i)
        head = data[i:nl].decode(errors="replace").split()
        i = nl + 1
        if len(head) < 3 or head[1] == "missing":
            out[s] = None
            continue
        size = int(head[2])
        out[s] = data[i:i + size]
        i += size + 1
    return out


def release_tree(clone: Path, refs: list[str], path, private: list) -> dict:
    """A staged release folder in the lab's repository (the record's `release_tree`), exactly as Publish would push it:
    each file's mode and blob id by its path inside the folder (from the first ref that has the folder), where its Lean
    project is (lean_root), and what keeps it from going public: the checks a publication's files get (type, size, the
    leak scan, archives), plus links, submodules and the folder's size."""
    path = str(path or "").strip().replace("\\", "/").strip("/")
    out = {"path": path, "files": {}, "lean": None, "problems": []}
    if not path or ".." in path.split("/"):
        out["problems"].append(f"`release_tree: {path}` isn't a folder in the lab's repository")
        return out
    entries = []
    for ref in refs:
        r = subprocess.run(["git", "ls-tree", "-r", "-z", ref, "--", path + "/"], cwd=str(clone), capture_output=True, timeout=120)
        entries = [e for e in r.stdout.split(b"\0") if e] if r.returncode == 0 else []
        if entries:
            break
    if not entries:
        out["problems"].append(f"`release_tree: {path}` isn't on the lab's branches yet")
        return out
    for e in entries:
        meta, name = e.split(b"\t", 1)
        mode, kind, sha = meta.decode().split()
        rel = name.decode("utf-8", errors="replace")[len(path) + 1:]
        if kind != "blob" or mode == "120000":
            out["problems"].append(f"release tree: {rel} is a {'symbolic link' if mode == '120000' else 'submodule'}, which never goes public")
            continue
        out["files"][rel] = [mode, sha]
    if len(out["files"]) > MAX_RELEASE_FILES:
        out["problems"].append(f"release tree: {len(out['files'])} files, over the {MAX_RELEASE_FILES} a release may hold")
        return out
    data = _blob_batch(clone, [sha for _, sha in out["files"].values()])
    if sum(len(v or b"") for v in data.values()) > MAX_RELEASE:
        out["problems"].append(f"release tree: over {MAX_RELEASE // 2**20} MB in all")
    out["problems"] += [f"release tree: {x}" for x in
                        publication_leaks({"files": list(out["files"])}, private, {rel: data.get(sha) for rel, (_, sha) in out["files"].items()})]
    out["lean"] = lean_root(out["files"])
    return out


def release_gate(pub: dict, ask, tree: dict | None = None, need_lean: bool = False) -> list[str]:
    """What keeps a publication's release from going out. Publish does the whole release: it pushes, tags and then links
    the release from the index (the director's decision, 2026-11-30; the director's part is creating the result's public
    repository). The record's `release: owner/repo@tag` names the result's own repository. While the tag isn't there,
    Publish pushes the staged folder `release_tree` as one commit on top of `release_base`, the commit of the branch it
    was staged on (so it never overwrites work it didn't start from; none for an empty repository), and tags it; once
    the tag exists, Publish only links it. In a lab that formalizes before publishing (need_lean) the release carries a
    Lean project (the director's rule, 2026-11-30: every math publication ships its Lean proof unless it is explicitly
    left out); `formal_exception`, which the director reads in the dialog, is that explicit exclusion. `ask` gives
    GitHub's answer (ReleaseCheck.get) by (owner, repo, tag, branch); `tree` is release_tree's reading of the folder."""
    if str(pub.get("kind", "result")).lower() not in ("result", "note"):
        return []
    need_lean = need_lean and not str(pub.get("formal_exception") or "").strip()
    raw = str(pub.get("release") or "").strip()
    if not raw:
        return (["this lab's results go public with their Lean proof: name the result's own repository and tag in the "
                 "record's `release` (owner/repo@tag) and the staged folder Publish pushes in `release_tree`, or say in "
                 "`formal_exception` why it's left out"] if need_lean else [])
    rel = parse_release(raw)
    if not rel:
        return [f"the record's `release: {raw}` isn't owner/repo@tag"]
    o, r, t = rel
    branch = str(pub.get("release_branch") or "main")
    name, a = f"release {o}/{r} {t}", ask((o, r, t, branch))
    if a.get("public") is False:
        return [f"{name}: {o}/{r} isn't public on GitHub (or doesn't exist yet): create it there as a public repository"]
    if a.get("public") is None or a.get("tag") is None or (a.get("tag") is False and a.get("head") is None):
        return [f"{name}: {a.get('why') or 'Spider Lab is asking GitHub about it'}"]
    if a["tag"]:  # released already: Publish links it
        if need_lean and a.get("lean") is not True:
            return [f"{name}: " + ("tag is public without a Lean project (a folder with lean-toolchain, a lakefile and Lean "
                                   "sources)" if a.get("lean") is False else a.get("why") or "its Lean project can't be confirmed yet")]
        return []
    if not str(pub.get("release_tree") or "").strip():
        return [f"{name}: the tag doesn't exist yet: name the staged release folder in the record's `release_tree`, which "
                "Publish pushes and tags"]
    out = list((tree or {}).get("problems") or [])
    if need_lean and (tree or {}).get("files") and (tree or {}).get("lean") is None:
        out.append("`release_tree` has no Lean project (a folder with lean-toolchain, a lakefile and Lean sources)")
    base, head = str(pub.get("release_base") or "").strip().lower(), a["head"]
    if head and finished_push(a.get("head_tree"), a.get("head_parents"), (tree or {}).get("files"), base):
        return out  # a push that went out without its tag (it died between the two): Publish tags what's there
    if head and not base:
        out.append(f"{name}: {o}/{r} {branch} already has commits (now {head[:12]}): name the commit the release was "
                   "staged on in the record's `release_base`")
    elif head and not (len(base) >= 7 and head.startswith(base)):
        out.append(f"{name}: {o}/{r} {branch} is at {head[:12]}, not {base[:12]} where the release was staged: restage it "
                   f"on the current {branch}")
    elif not head and base:
        out.append(f"{name}: {o}/{r} has no {branch} branch yet, but the record says the release was staged on {base[:12]}")
    return out


def finished_push(head_tree, head_parents, files, base: str) -> bool:
    """Whether a branch already holds exactly this release, pushed on top of `base` (or as the first commit of an empty
    repository) but never tagged: the release push died between the branch and the tag. Then a retry only tags it."""
    if not head_tree or head_parents is None or not files:
        return False
    if str(head_tree).lower() != tree_sha(files):
        return False
    parents = [str(p).lower() for p in head_parents]
    return parents == [] if not base else (len(base) >= 7 and len(parents) == 1 and parents[0].startswith(base))


def release_plan(pub: dict, ask, tree: dict | None) -> dict | None:
    """What Publish will do with a record's release, for the dialog: push and tag it, or link the tag already public."""
    rel = parse_release(pub.get("release"))
    if not rel:
        return None
    branch = str(pub.get("release_branch") or "main")
    a = ask((*rel, branch))
    return {"repo": f"{rel[0]}/{rel[1]}", "tag": rel[2], "branch": branch, "push": a.get("tag") is False,
            "files": len((tree or {}).get("files") or {}), "base": str(pub.get("release_base") or "")[:12]}


# A Verification line recording a check that passed: it says confirmed, and nothing that means it didn't pass.
NOT_PASSED = re.compile(r"\b(problems?\s+found|refuted|inconclusive|fail(?:ed|s|ure)?|not\s+(?:yet\s+)?confirmed|unconfirmed|"
                        r"not\s+(?:yet\s+)?(?:passed|checked))\b", re.I)


def passed_line(line: str) -> bool:
    return bool(re.search(r"\bconfirmed\b", line, re.I)) and not NOT_PASSED.search(line)


def _not_yet(c: str, axes: dict) -> str:
    return c + (" (kernel-checked; statement audit to come)" if (axes.get(c) or {}).get("formal") == "kernel" else "")


def claim_axes(q: dict, formal_claims: list[dict]) -> dict:
    """How each of a question's claims has been verified, on three separate axes, from its completed Verification lines
    and the repository's formal-claims.json: `informal` (a blind derivation or adversarial audit), `computational` (an
    evidence reproduction), `formal`: for a claim with a theorem listed in formal-claims.json, "full" or "part" (its
    entries' scope; an entry without one is a part) once a formalization is recorded as confirmed and a statement audit
    as confirmed (FORMAL.md: both, or it proves little), "kernel" when only the formalization is, "registered" when
    neither is, else None. A formalization or statement audit recorded with problems found, inconclusive or failed
    never counts (until 2026-11-29 any completed line did, so a failed kernel check read as "✓ Lean")."""
    sec = q.get("sections") or {}
    qid = str(q.get("id"))
    claims = list(dict.fromkeys(CLAIM_ID.findall(sec.get("Claims", "")))) or (["C1"] if q.get("standing") else [])
    lines = [x for x in sec.get("Verification", "").splitlines() if x.strip()]
    out = {}
    for c in claims:
        done = [x for x in lines if completed_line(x, c) or (len(claims) == 1 and completed_line(x))]
        reg = [e for e in formal_claims if str(e.get("claim", "")).strip() == f"{qid}:{c}"]
        kernel = any(re.search(r"formali[sz]", x, re.I) and passed_line(x) for x in done)
        stated = any(re.search(r"statement audit", x, re.I) and passed_line(x) for x in done)
        scope = "full" if any(str(e.get("scope") or "").strip().lower() == "full" for e in reg) else "part" if reg else None
        out[c] = {"informal": any(re.search(r"derivation|audit", x, re.I) and not re.search(r"statement audit", x, re.I) for x in done),
                  "computational": any(re.search(r"reproduc", x, re.I) for x in done),
                  "formal": ((scope if stated else "kernel") if kernel else "registered") if reg else None}
    return out


def _claim(questions: list, ref) -> dict | None:
    """'Q-042:C1' -> that claim's statement, standing, verified_by, and whether a completed Verification entry names it."""
    qid, _, cid = str(ref).partition(":")
    qid, cid = qid.strip(), cid.strip()
    q = next((x for x in questions if str(x.get("id")) == qid), None)
    if not q or not cid:
        return None
    sec = q.get("sections") or {}
    text = next((m.group(1).strip() for line in sec.get("Claims", "").splitlines()
                 if (m := re.match(rf"^\s*(?:[-*]\s*)?[*`]*{re.escape(cid)}\b[*`]*[.:)]?\s*(.*)$", line))), None)
    st, rest = claim_standing(sec.get("Claim standing", "")).get(cid, ("", ""))
    by = re.search(r"verified_by\s*:\s*([^|]+)", rest, re.I)
    done = any(completed_line(x, cid) for x in sec.get("Verification", "").splitlines())
    return {"ref": str(ref), "question": qid, "claim": cid, "text": text, "standing": st, "verified_by": by.group(1).strip() if by else "",
            "verified": done}


def file_clashes(files: list) -> str | None:
    """Files a publication can't carry side by side: its folder keeps only each file's name, so two of one name would
    overwrite each other, and a README.md would be overwritten by the generated one."""
    names: dict[str, list[str]] = {}
    for f in files or []:
        names.setdefault(Path(str(f).replace("\\", "/")).name.lower(), []).append(str(f))
    clash = [" and ".join(v) for v in names.values() if len(v) > 1]
    clash += [f"{v[0]} (the folder's README.md is generated)" for k, v in names.items() if k == "readme.md" and len(v) == 1]
    return ("files that would overwrite each other in the published folder, which keeps only their names: " + "; ".join(clash)
            + " (rename one in the record's files)") if clash else None


def publication_gate(pub: dict, found: set) -> list[str]:
    """What keeps a publication from going public, checked by code (empty: the director may publish it)."""
    kind, out = str(pub.get("kind", "result")).lower(), []
    if str(pub.get("status", "")).lower() != "ready":
        out.append(f"marked {pub.get('status') or 'draft'}: the steward marks it ready")
    if kind not in ("result", "note"):
        return out + [f"a {kind} goes privately to the authors, not to GitHub"]
    if not (pub.get("sections") or {}).get("Public text"):
        out.append("it has no public text yet")
    if not pub.get("claims"):
        out.append("it names no claims")
    reviewed = STANDING.index("reviewed")
    for ref, c in zip(pub.get("claims") or [], pub.get("claim_info") or []):
        if not c or not c["text"]:
            out.append(f"claim {ref} isn't in the registry")
        elif c["standing"] not in STANDING or STANDING.index(c["standing"]) < reviewed or c["standing"] in ("refuted", "superseded"):
            out.append(f"{ref} is only {c['standing'] or 'unrecorded'}; publishing needs reviewed or better")
        elif not c["verified_by"]:
            out.append(f"{ref} has no verified_by")
        elif not c["verified"]:
            out.append(f"no completed Verification entry names {ref}")
    if not re.match(r"\d{4}-\d{2}-\d{2}", str(pub.get("novelty_checked") or "")):
        out.append("no dated novelty check")
    missing = [str(f) for f in (pub.get("files") or []) if str(f) not in found]
    if clash := file_clashes(pub.get("files") or []):
        out.append(clash)
    if missing:
        out.append(f"{len(missing)} of its files aren't on the lab's branches yet: {', '.join(missing)}" if len(missing) > 1
                   else f"its file {missing[0]} isn't on the lab's branches yet")
    return out


# What must never leave the lab in public text or files: each pattern and what it looks like.
LEAKS = [(re.compile(p, f), what) for p, f, what in [
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bghp_[A-Za-z0-9]{20,}|\bgithub_pat_\w{20,}|\bsk-[A-Za-z0-9_-]{20,}|\bAKIA[0-9A-Z]{16}\b|\bxox[abpr]-[\w-]{10,}",
     0, "something that looks like a key or token"),
    (r"\b(api[_-]?key|secret|token|password|passwd)\s*[:=]\s*\S{6,}", re.I, "something that looks like a credential"),
    (r"[A-Za-z]:\\(Users|Documents and Settings)\\|/(home|Users)/[\w.-]+/", 0, "a local file path"),
    (r"\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b|\b192\.168\.\d{1,3}\.\d{1,3}\b|\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b|\.ts\.net\b|\blocalhost:\d+",
     0, "a private network address"),
    (r"[\w.+-]+@[\w-]+(\.[\w-]+)+", 0, "an email address"),
    (r"\b\d{4}-[0-9a-f]{6}\b", 0, "a Spider Lab session id"),
    (r"\b(do not publish|not for publication|confidential|internal only|under embargo)\b", re.I, "text marked private"),
    (r"\bHANDOFF[\w.-]*\.md\b|\blab/(questions|inbox|briefings)\b|\bworktree\b", re.I, "an internal record or path"),
]]
RISKY_FILES = re.compile(r"(^|/)(\.env[\w.]*|id_[rd]sa\w*|[\w.-]+\.(pem|key|p12|pfx|sqlite3?|db|kdbx))$", re.I)
MAX_FILE = 10 * 2**20
ARCHIVE_FILES = re.compile(r"\.(zip|7z|rar|tar|tgz|gz|bz2|xz|zst|lz4)$", re.I)


def readable_text(data: bytes) -> str | None:
    """A file's text for the leak scan: UTF-8 (a BOM aside), UTF-16 with its BOM, or gzip-compressed text (until
    2026-11-29 only plain UTF-8 was read, so an email inside a .gz or a UTF-16 file went out unscanned). None when it
    isn't text."""
    import codecs
    import gzip
    import io
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as g:
                data = g.read(MAX_FILE + 1)
        except (OSError, EOFError):
            return None
        if len(data) > MAX_FILE:
            return None
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def leak_scan(text: str, private: list) -> list[str]:
    """What in a piece of public text must not go public: the kinds of leak found, each with a masked excerpt."""
    out, low = [], (text or "").lower()
    for rx, what in LEAKS:
        m = rx.search(text or "")
        if m:
            out.append(f"{what} (“{m.group(0)[:5]}…”)")
    out += [f"a phrase on the lab's private list (“{p}”)" for p in private if str(p).strip() and str(p).lower() in low]
    return out


def publication_leaks(pub: dict, private: list, files: dict) -> list[str]:
    """Everything that blocks a publication for leaking: in its title, public text and post, and in each file (which
    must not be a risky type, on the private list, or over 10 MB). `files` maps each path to its bytes (None: missing)."""
    sec, out = pub.get("sections") or {}, []
    for label, text in (("title", str(pub.get("title") or "")), ("public text", sec.get("Public text", "")), ("post", sec.get("Post", ""))):
        out += [f"{label}: {x}" for x in leak_scan(text, private)]
    post = str(sec.get("Post", "")).strip()
    if post and len(post) + 24 > 280:
        out.append(f"post: {len(post)} characters plus the link is over X's 280")
    for f in pub.get("files") or []:
        f, data = str(f), files.get(str(f))
        if RISKY_FILES.search(f):
            out.append(f"{f}: a file of a kind that never goes public")
        if any(str(p).strip("/") and f.lower().startswith(str(p).strip("/").lower()) for p in private if "/" in str(p)):
            out.append(f"{f}: under a path on the lab's private list")
        if data is not None and len(data) > MAX_FILE:
            out.append(f"{f}: {len(data) // 2**20} MB, over the 10 MB limit")
        elif data is not None:
            text = readable_text(data)
            if text is None and (ARCHIVE_FILES.search(f) or data[:4] in (b"PK\x03\x04", b"7z\xbc\xaf") or data[:2] == b"\x1f\x8b"):
                out.append(f"{f}: an archive or compressed file whose contents can't be scanned: publish the files themselves")
                continue
            if text is None:
                continue  # binary (an image, a PDF): type and size checked above
            out += [f"{f}: {x}" for x in leak_scan(text, private)]
    return out


def file_blobs(clone: Path, refs: list[str], paths: list) -> dict:
    """Each path's git blob id from the first ref that has it (None if none does). A publication's files are scanned
    and published by these ids, so what goes public is exactly what passed the checks, byte for byte."""
    out = {}
    for p in paths:
        out[str(p)] = None
        for ref in refs:
            r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}:{p}"], cwd=str(clone), capture_output=True, text=True)
            if r.returncode == 0 and r.stdout.strip():
                out[str(p)] = r.stdout.strip()
                break
    return out


def blob_bytes(clone: Path, blob: str) -> bytes | None:
    r = subprocess.run(["git", "cat-file", "blob", blob], cwd=str(clone), capture_output=True)
    return r.stdout if r.returncode == 0 else None


def file_bytes(clone: Path, refs: list[str], paths: list) -> dict:
    """Each path's bytes from the first ref that has it (None if none does)."""
    return {p: (blob_bytes(clone, b) if b else None) for p, b in file_blobs(clone, refs, paths).items()}


def manifest_sha(pub: dict) -> str:
    """A fingerprint of exactly what a publication puts in public: its title, the README as the dialog previews it, and
    each file's git blob. The director's Publish names it, and publish() refuses if the record changed since."""
    import hashlib
    return hashlib.sha256(json.dumps({"slug": pub.get("slug"), "title": pub.get("title"), "readme": pub.get("preview"),
                                      "files": pub.get("file_blobs") or {},
                                      # the release Publish pushes and tags: where, on what, and every file of it
                                      "release": [pub.get("release"), pub.get("release_branch"), pub.get("release_base"),
                                                  (pub.get("release_tree_info") or {}).get("files")]},
                                     sort_keys=True).encode()).hexdigest()[:16]


def public_readme(pub: dict, lab_name: str, date: str) -> str:
    """What the public repository shows for one publication: its public text, its claims and how each was checked, files."""
    lines = [f"# {pub.get('title') or pub['slug']}", "", f"*{date} · {lab_name}*", "", str((pub.get("sections") or {}).get("Public text", "")).strip(), ""]
    infos = [c for c in pub.get("claim_info") or [] if c]
    if infos:
        lines += ["## Claims and how each was checked", "",
                  "*Standing: reviewed means checked by one independent reader; reproduced, that its computations were re-run "
                  "independently; formalized, machine-checked; external, confirmed outside the lab. None of this is peer review.*", ""] + [f"- **{c['claim']}** ({c['question']}): {c['text']} *Standing: {c['standing']}; verified by {c['verified_by']}.*"
                                                               for c in infos] + [""]
    if rel := parse_release(pub.get("release")):  # (no "repo@tag" in the text: the leak scan reads that as an email)
        o, r, t = rel
        lines += ["## Release", "", f"The full release, with everything needed to check it: [{o}/{r}, tag {t}](https://github.com/{o}/{r}/tree/{t})", ""]
    if pub.get("files"):
        lines += ["## Files", ""] + [f"- [{Path(str(f)).name}]({Path(str(f)).name})" for f in pub["files"]] + [""]
    return "\n".join(lines)


def split_brief(body: str) -> tuple[str, str | None]:
    """An inbox item's brief and its technical section (None when the item has no technical section)."""
    m = TECHNICAL.search(body)
    return (body[:m.start()].strip(), body[m.end():].strip()) if m else (body.strip(), None)


def inbox(body: str) -> list[dict]:
    items = []
    for head, text in sections(body).items():
        m = re.match(r"^\[(open|decided)(?:\s+([\d-]+))?\]\s*(.+)$", head, re.I)
        if m:
            items.append({"status": m.group(1).lower(), "date": m.group(2), "title": m.group(3).strip(), "body": text})
    return items


def _parse(text: str) -> tuple[dict, str]:
    try:
        return docs.parse(text)
    except docs.FormatError as e:  # a broken header still shows, with the problem named
        return {"format_error": str(e)}, text


def _qorder(q: dict):
    pr = {"primary": 0, "secondary": 1, "active": 1, "backlog": 2, "paused": 3, "closed": 4}.get(str(q.get("priority", "backlog")).lower(), 2)
    rank = q.get("rank") if isinstance(q.get("rank"), int) else 999
    return (pr, rank, str(q.get("id")))


def _exists(clone: Path, refs: list[str], paths: list[str]) -> set:
    """Which paths exist in any of the refs, in one git process."""
    if not paths:
        return set()
    lines = [f"{r}:{p}" for p in paths for r in refs]
    out = subprocess.run(["git", "cat-file", "--batch-check"], cwd=str(clone), input="\n".join(lines) + "\n",
                         capture_output=True, text=True, timeout=120).stdout.splitlines()
    return {lines[i].split(":", 1)[1] for i, o in enumerate(out) if i < len(lines) and not o.endswith("missing")}


def _cat(clone: Path, ref: str, names: list[str]) -> dict:
    """Read many files from one commit in a single git process."""
    if not names:
        return {}
    p = subprocess.run(["git", "cat-file", "--batch"], cwd=str(clone), input="".join(f"{ref}:{n}\n" for n in names).encode(),
                       capture_output=True, timeout=120)
    out, data, i = {}, p.stdout, 0
    for n in names:
        nl = data.index(b"\n", i)
        head = data[i:nl].decode(errors="replace").split()
        i = nl + 1
        if len(head) < 3 or head[1] == "missing":
            continue
        size = int(head[2])
        out[n] = data[i:i + size].decode("utf-8", errors="replace")
        i += size + 1
    return out


def publication_road(pid: str, d: dict, sessions: list[dict], stranded: set) -> list[dict]:
    """For each primary and secondary direction, what still stands between it and a publication the director can review
    and push, read from the registry and the publication gate: its claims' independent checks, re-run computations, the
    dated novelty check, the evidence on GitHub, and the publication record. `stranded` holds the session ids whose work
    GitHub doesn't have yet."""
    out, reviewed = [], STANDING.index("reviewed")
    pubs = d.get("publications") or []
    for q in d.get("questions") or []:
        if str(q.get("priority", "")).lower() not in ("primary", "secondary", "active"):
            continue
        qid, sec = str(q.get("id")), q.get("sections") or {}
        table = claim_standing(sec.get("Claim standing", ""))
        claims = list(dict.fromkeys(CLAIM_ID.findall(sec.get("Claims", ""))))
        ok_c, open_c = [], []
        for c in claims:
            st, rest = table.get(c, (str(q.get("standing", "")).lower() if c == "C1" else "", ""))
            if st in ("refuted", "superseded"):
                continue
            good = (st in STANDING and STANDING.index(st) >= reviewed and re.search(r"verified_by\s*:\s*\S", rest, re.I)
                    and any(completed_line(x, c) for x in sec.get("Verification", "").splitlines()))
            (ok_c if good else open_c).append((c, st or "unrecorded"))
        steps = []
        if ok_c:
            steps.append({"ok": True, "text": "independently checked: " + ", ".join(c for c, _ in ok_c)})
        if open_c:
            steps.append({"ok": False, "text": "not independently checked yet: " + ", ".join(f"{c} ({st})" for c, st in open_c)})
        if not claims:
            steps.append({"ok": False, "text": "no claims stated yet"})
        rep = str(q.get("reproducibility") or "").lower()
        steps.append({"ok": rep in ("reproduced", "n/a"), "optional": True,
                      "text": "computations re-run" if rep == "reproduced" else "nothing to re-run" if rep == "n/a"
                      else "computations not re-run yet" + ("" if rep in ("", "not-attempted") else f" ({rep})")})
        when = str(q.get("novelty_checked") or "")
        steps.append({"ok": bool(re.match(r"\d{4}-\d{2}-\d{2}", when)),
                      "text": f"novelty checked {when} ({q.get('novelty') or 'no class'})" if when else "no dated novelty check"})
        unp = [s["id"] for s in sessions if s["id"] in stranded and (s.get("target") == f"lab:{pid}:{qid}" or s["id"] in sec.get("Tasks", ""))]
        steps.append({"ok": not unp, "text": "evidence on GitHub" if not unp
                      else f"work from {len(unp)} session{'s' if len(unp) != 1 else ''} not on GitHub yet (pushed automatically when committed)"})
        # Lean: the last check before the record (required where the lab says so, otherwise it strengthens the result)
        axes, allc = q.get("axes") or {}, [c for c, _ in ok_c + open_c]
        fz = [c for c in allc if (axes.get(c) or {}).get("formal") in ("full", "part")]
        if allc:
            steps.append({"ok": all(axes[c]["formal"] == "full" for c in allc if c in fz) and len(fz) == len(allc), "optional": not (d.get("spec") or {}).get("require_formal"),
                          "text": ("formalized in Lean: " + ", ".join(c + (" (part)" if axes[c]["formal"] == "part" else "") for c in fz)
                                   + (f"; not yet: {', '.join(_not_yet(c, axes) for c in allc if c not in fz)}" if len(fz) < len(allc) else ""))
                          if fz else "not formalized in Lean yet (kernel check and statement audit)"
                          + (f": kernel-checked, statement audit to come: {', '.join(c for c in allc if (axes.get(c) or {}).get('formal') == 'kernel')}"
                             if any((axes.get(c) or {}).get("formal") == "kernel" for c in allc) else "")})
        recs = [p for p in pubs if any(str(c).split(":")[0].strip() == qid for c in p.get("claims") or [])
                and str(p.get("status", "draft")).lower() in ("draft", "ready", "published")]
        eligible = [c for c, _ in ok_c]
        ready = published = False
        if not recs:
            steps.append({"ok": False, "text": "publication record not drafted yet" + (f": {', '.join(eligible)} qualify now" if eligible else "")})
        else:
            p = recs[0]
            st = str(p.get("status", "draft")).lower()
            ready, published = st in ("ready", "published") and not p.get("gate"), st == "published"
            steps.append({"ok": ready, "slug": p.get("slug"), "text": "published" if st == "published" else
                          f"record ready for your review: {p.get('title') or p.get('slug')}" if ready else
                          "publication record: " + ("; ".join(g.split(": ")[0] if "files aren't" in g else g for g in (p.get("gate") or [])[:3])
                                                     or "the steward marks it ready when the lab's standard is met")})
        out.append({"question": qid, "title": q.get("title", ""), "steps": steps, "eligible": eligible, "record": bool(recs), "ready": ready,
                    "published": published})
    return out


def road_text(road: list[dict]) -> str:
    """The road to publication in a few lines, for the steward."""
    return "\n".join(f"{r['question']} ({r['title']}): " + "; ".join(("done: " if s["ok"] else "open: ") + s["text"] for s in r["steps"])
                     for r in road) or "(no primary or secondary direction)"
