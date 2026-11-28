"""A synthetic Spider Lab home for screenshots and a self-contained demo: two invented labs with registries (in real
git repositories whose history spans two weeks), sessions with transcripts, verdicts, a work queue in every state,
plan usage, a token ledger and the director's view time. Nothing in it is a real result or a real lab.

    python tools/synthetic_lab.py [home]        (default ~/.spiderlab-synthetic; rebuilt from scratch each time)
    python tools/demo.py --synthetic [port]     serves it (builds it first if missing)
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DAY = 86400.0


def _git(cwd: Path, *args: str, when: float | None = None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "Synthetic Steward", "GIT_AUTHOR_EMAIL": "steward@example.org",
           "GIT_COMMITTER_NAME": "Synthetic Steward", "GIT_COMMITTER_EMAIL": "steward@example.org"}
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{int(when)} +0000"
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, env=env)


def _rmtree(path: Path):
    """Delete a folder, git's read-only object files included (Windows refuses those otherwise)."""
    def clear(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if path.exists():
        shutil.rmtree(path, onerror=clear)


def _date(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _question(meta: dict, sections: dict) -> str:
    head = []
    for k, v in meta.items():
        if isinstance(v, list):
            head.append(f"{k}:" + "".join(f'\n  - "{x}"' for x in v) if k == "evidence" else f"{k}: [{', '.join(v)}]")
        else:
            head.append(f"{k}: {v}")
    return "---\n" + "\n".join(head) + "\n---\n" + "".join(f"## {h}\n{b.strip()}\n\n" for h, b in sections.items() if b.strip())


# When each registry commit happened (days ago) and what it records; the checks it cites are the sessions built later.
STAGES = [16, 10, 5, 3.6, 2, 0.5]


def comb_q1(stage: int, now: float, ids: dict) -> str:
    c1 = ["candidate", "written", "reviewed", "reviewed", "reviewed", "reviewed"][stage]
    c2 = ["computational"] * 4 + ["reproduced", "reproduced"]
    c2 = c2[stage]
    ver, hist = [], [f"- {_date(now - 16 * DAY)} opened: n ≤ 40 searched, C1 candidate"]
    if stage >= 1:
        ver.append(f"- C1: adversarial audit by Claude Opus 5.5 (Spider Lab session {ids['chk_a']}): problems found, case n = 43 used an "
                   "unstated monotonicity step; the manuscript now proves it.")
        hist.append(f"- {_date(now - 10 * DAY)} C1 written; the audit's gap fixed")
    if stage >= 2:
        ver.append(f"- C1: adversarial audit by Claude Opus 5.5 (session {ids['chk_b']}): confirmed, no gap in the pruning argument or the case table.")
        hist.append(f"- {_date(now - 5 * DAY)} C1 reviewed after a second adversarial audit")
    if stage >= 3:
        ver.append(f"- C1: blind derivation by Claude Opus 5.5 (session {ids['chk_c']}), time-boxed: inconclusive, re-derived the cases n ≤ 36 only.")
    if stage >= 4:
        ver.append(f"- C2: evidence reproduction by Claude Fable 5.1 (session {ids['chk_d']}): confirmed, every certificate re-validated with an independent checker.")
        hist.append(f"- {_date(now - 2 * DAY)} C2 reproduced")
    if stage >= 5:
        ver.append(f"- C1: formalization of the cases n ≤ 30 (Lean kernel check, session {ids['fz0']}): confirmed; statement checked by Claude Opus 5.5 "
                   f"(statement audit, session {ids['sa0']}) on {_date(now - 0.6 * DAY)}: confirmed.")
        hist.append(f"- {_date(now - 0.5 * DAY)} C1 formalized in Lean for n ≤ 30 (part); the cases up to 44 in progress")
    verified = "Claude Opus 5.5, adversarial audit" if c1 == "reviewed" else ""
    return _question({
        "id": "Q-001", "title": "Sidon sets in short intervals", "field": "Additive combinatorics",
        "direction": "Extremal Sidon sets", "priority": "primary", "stage": "verification", "standing": c1,
        **({"verified_by": verified} if verified else {}), "novelty": "SUSPECTED-OPEN", "novelty_checked": _date(now - 3 * DAY),
        "significance": "Exact small values are the test bed for conjectures on how Sidon sets grow.",
        "reproducibility": "reproduced" if c2 == "reproduced" else "not-attempted", "owners": ["GPT-6.2 Sol", "Claude Opus 5.5"],
        "next_milestone": "Formalize the n ≤ 44 table in Lean and pass a statement audit",
        "obstacle": "Each exhaustive case needs a certificate the Lean kernel can check",
        "evidence": ["supports: Search manuscript | manuscripts/q001-sidon.md", "supports: Certificates | results/sidon-n44.json"],
        "terms": ["Sidon set", "exhaustive search", "symmetry breaking"],
    }, {
        "Milestones": "1. [done] Exhaustive search for n ≤ 40, re-run independently\n2. [done] Extend to n ≤ 44 with symmetry breaking; adversarial audit\n"
                      "3. [next] Formalize the n ≤ 44 table in Lean; statement audit\n4. [later] Publication record and release",
        "Tasks": "- GPT-6.2 Astra: Lean formalization of the n ≤ 44 table; done when the kernel check passes",
        "Claims": "C1: For every n ≤ 44, the largest Sidon subset of {1, …, n} has the size given in Table 1 of the manuscript.\n"
                  "C2: The certificate for each n ≤ 44 is complete: every branch of the search is closed by a recorded witness or by the bound.",
        "Claim standing": f"C1: {c1}" + (f" | verified_by: {verified} | evidence: manuscripts/q001-sidon.md" if verified else "")
                          + f"\nC2: {c2}" + (" | verified_by: Claude Fable 5.1, evidence reproduction | evidence: results/sidon-n44.json" if c2 == "reproduced" else ""),
        "Statement": "For \\(n \\le 44\\), determine \\(F(n) = \\max\\{|A| : A \\subseteq [n],\\ A \\text{ a Sidon set}\\}\\).",
        "Executive": "We are tabulating the largest Sidon sets (all pairwise sums distinct) inside each interval up to 44, by exhaustive "
                     "search with certificates. An adversarial audit and an independent re-validation agree, and the cases up to 30 are "
                     "already proved in Lean. Synthetic demo data: not a real result.",
        "Non-specialist": "A Sidon set is a set of whole numbers in which no two pairs add up to the same total. How large such a set can be "
                          "inside 1 to n is a classic question; exact answers for small n guide the theory for large n.",
        "Technical": "Branch-and-bound over increasing sequences with difference-set pruning; symmetry breaking by the reflection x ↦ n + 1 − x. "
                     "Each case emits a certificate: the optimal set and a closed search tree for the bound.",
        "Why it matters": "Small exact values test the conjectured \\(F(n) \\sim \\sqrt{n}\\) behaviour and catch errors in published tables.",
        "Our results": f"- C1 ({c1}): the table for n ≤ 44, computed by GPT-6.2 Sol; three runs, identical.\n- C2 ({c2}): certificates for every n ≤ 44.",
        "Verification": "\n".join(ver),
        "Obligations": "- [ ] Lean: the cases 31 ≤ n ≤ 44 (kernel check)\n- [ ] Statement audit of the full formal statement",
        "Failed approaches": "- A SAT encoding without symmetry breaking timed out beyond n = 38.",
        "History": "\n".join(hist),
    })


def comb_q2(stage: int, now: float, ids: dict) -> str:
    standing = "hypothesis" if stage < 2 else "preliminary"
    ver = f"- C1: evidence reproduction by GPT-6.2 Sol (session {ids['chk_e']}): confirmed for n ≤ 6." if stage >= 5 else ""
    hist = [f"- {_date(now - 16 * DAY)} opened"] + ([f"- {_date(now - 5 * DAY)} preliminary: n ≤ 6 enumerated"] if stage >= 2 else []) \
        + ([f"- {_date(now - 0.5 * DAY)} the n ≤ 6 enumeration reproduced independently"] if stage >= 5 else [])
    return _question({
        "id": "Q-002", "title": "Longest zero-sum-free sequences in small groups", "field": "Additive combinatorics",
        "direction": "Zero-sum theory", "priority": "secondary", "stage": "exploration", "standing": standing, "novelty": "SPECULATIVE",
        "significance": "A structure statement would explain the extremal examples found so far.", "reproducibility": "not-attempted",
        "owners": ["GPT-6.2 Sol"], "next_milestone": "Classify the extremal sequences for n = 7 and compare with the conjectured form",
        "obstacle": "The search space grows quickly beyond n = 7", "terms": ["zero-sum-free sequence"],
    }, {
        "Milestones": "1. [done] Enumerate extremal sequences for n ≤ 6\n2. [next] n = 7 with orbit reduction\n3. [later] A proof attempt for the general form",
        "Claims": "C1: For 3 ≤ n ≤ 7, every longest zero-sum-free sequence in the group has the form described in Conjecture 2 of the notes.",
        "Claim standing": f"C1: {standing}",
        "Statement": "Describe the longest zero-sum-free sequences in \\(\\mathbb{Z}_n \\oplus \\mathbb{Z}_n\\) for small n.",
        "Executive": "An exploratory direction: we enumerate extremal sequences in small groups to see whether one shape explains them all. Synthetic demo data.",
        "Verification": ver, "History": "\n".join(hist),
    })


def comb_backlog() -> dict[str, str]:
    def mk(qid, title, field, direction, standing, prio, rank=None, sec=None):
        return _question({"id": qid, "title": title, "field": field, "direction": direction, "priority": prio, **({"rank": rank} if rank else {}),
                          "stage": "screening", "standing": standing, "novelty": "SPECULATIVE"},
                         sec or {"Claims": "C1: (to be stated once screening finishes)", "Claim standing": f"C1: {standing}",
                                 "Executive": "A backlog question awaiting screening. Synthetic demo data."})
    return {
        "Q-003.md": mk("Q-003", "Lonely runners: small velocity sets", "Diophantine approximation", "Lonely runner", "hypothesis", "backlog", 1),
        "Q-004.md": mk("Q-004", "Union-closed families on small universes", "Extremal set theory", "Frankl's conjecture", "speculation", "backlog", 2),
        "Q-005.md": mk("Q-005", "A greedy bound for caps in small dimension", "Additive combinatorics", "Cap sets", "refuted", "closed", sec={
            "Claims": "C1: The greedy construction is optimal in dimension 5.", "Claim standing": "C1: refuted",
            "Executive": "Closed: an independent search found a larger cap. Kept as a negative result. Synthetic demo data.",
            "Failed approaches": "- The greedy construction: beaten by a cap found in the reproduction run."}),
    }


def comb_inbox(stage: int, now: float) -> str:
    if stage < 3:
        return "# Decisions for the director\n"
    lean = "## [{}] Start the Lean formalization of the n ≤ 44 table\n".format("open" if stage == 3 else f"decided {_date(now - 3.2 * DAY)}")
    lean += ("**What specifically are you asking me to approve?** Formalizing the table in Lean before it is published.\n" if stage == 3
             else "Approved: formalize first, then publish. Routed to the steward.\n")
    if stage == 3:
        return lean
    return ("## [open] Extend the exhaustive search to n = 48 (about 400 CPU-hours)?\n"
            "**What are we trying to accomplish?** Push the exact table of largest Sidon sets four steps further.\n\n"
            "**Why is this mathematically interesting?** Each new exact value is a hard data point for conjectures about how these sets grow.\n\n"
            "**What have we accomplished so far?** The table up to 44 is audited and its certificates re-validated; its Lean proof is in progress.\n\n"
            "**What specifically are you asking me to approve?** About 400 CPU-hours on this PC over two weeks, at low priority.\n\n"
            "**Why do you recommend it?** The symmetry-breaking search scales well, and the certificates would feed straight into the Lean proof.\n\n"
            "**What are the costs, risks, and alternatives?** CPU the farm could use; the run may not finish at n = 48. Alternative: stop at 44 and publish.\n\n"
            "**What would success look like?** Certified exact values for n = 45 to 48, independently re-validated.\n\n"
            "### Technical details\nEstimated node counts from the n ≤ 44 runs grow by about 1.9× per step; checkpointing every hour.\n\n" + lean)


def comb_files(stage: int, now: float, ids: dict) -> dict[str, str]:
    files = {"lab/LAB.md": "---\nname: Combinatorics Lab\ndiscipline: mathematics\nobjective: Produce independently verified, formally checked "
                           "results in additive combinatorics. (A synthetic lab for demonstrating Spider Lab: nothing here is a real result.)\n"
                           "stages: [discovery, screening, exploration, proof, verification, novelty, publication]\nteam:\n"
                           '  - "GPT-6.2 Sol: search and proofs"\n  - "GPT-6.2 Astra: formalization"\n  - "Claude Opus 5.5: audits"\n'
                           '  - "The director: principal investigator"\n---\nA synthetic lab used for Spider Lab\'s screenshots and demo.\n',
             "lab/questions/Q-001.md": comb_q1(stage, now, ids), "lab/questions/Q-002.md": comb_q2(stage, now, ids),
             "lab/inbox.md": comb_inbox(stage, now)}
    if stage >= 2:
        files.update({f"lab/questions/{k}": v for k, v in comb_backlog().items()})
    if stage >= 4:
        files.update({
            "lab/glossary/sidon-set.md": "---\nterm: Sidon set\nfield: Additive combinatorics\n---\n## Definition\nA set of integers in which all pairwise sums a + b (a ≤ b) are distinct.\n\n## Example\n{1, 2, 5, 7} is a Sidon set: its sums 2, 3, 4, 6, 7, 8, 9, 10, 12, 14 are all different.\n",
            "lab/glossary/exhaustive-search.md": "---\nterm: exhaustive search\n---\n## Definition\nA search that examines every candidate, so a negative answer is a proof once its completeness is certified.\n",
            "lab/glossary/symmetry-breaking.md": "---\nterm: symmetry breaking\n---\n## Definition\nSearching only one representative of each family of equivalent candidates, here sets and their reflections.\n",
            "lab/glossary/zero-sum-free-sequence.md": "---\nterm: zero-sum-free sequence\n---\n## Definition\nA sequence of group elements with no non-empty subsequence summing to zero.\n",
            f"lab/briefings/{_date(now - 1 * DAY)}.md": "## Where we are going\nThe exact Sidon table up to 44 is audited and re-validated; the lab is formalizing it in Lean before publishing.\n\n"
                "## What changed\nC1 reached reviewed after an adversarial audit; C2 was reproduced by an independent checker.\n\n"
                "## What remains uncertain\nWhether the Lean certificates stay small enough for the kernel at n = 44.\n\n"
                "## Decisions for the director\nWhether to extend the search to n = 48.\n",
            "lab/publications/sidon-small-cases.md": "---\ntitle: Exact small Sidon numbers up to 44\nkind: result\nclaims: [Q-001:C1, Q-001:C2]\n"
                f"files: [results/sidon-n44.json, tools/search_sidon.py]\nnovelty_checked: {_date(now - 3 * DAY)}\nstatus: draft\n---\n"
                "## Public text\nWe give exact values of the largest Sidon subset of {1, …, n} for every n ≤ 44, with certificates.\n\n"
                "## Post\nExact small Sidon numbers up to 44, certified and independently re-validated.\n",
        })
    if stage >= 5:
        files["lean/formal-claims.json"] = json.dumps([{"claim": "Q-001:C1", "part": "the cases n ≤ 30", "scope": "part",
                                                        "theorem": "Lab.Q001.sidon_table_le_30", "module": "Lab.Q001.SidonTable"}], indent=2) + "\n"
    return files


def games_files(stage: int, now: float, ids: dict) -> dict[str, str]:
    rep = stage >= 1
    q1 = _question({
        "id": "Q-001", "title": "Exploitability of depth-limited search", "field": "Computational game theory",
        "direction": "Search in imperfect-information games", "priority": "primary", "stage": "analysis",
        "standing": "reproduced" if rep else "computational", **({"verified_by": "Claude Opus 5.5, evidence reproduction"} if rep else {}),
        "novelty": "SUSPECTED-OPEN", "novelty_checked": _date(now - 6 * DAY), "reproducibility": "reproduced" if rep else "not-attempted",
        "owners": ["GPT-6.2 Sol"], "next_milestone": "Preregister the depth-5 experiment", "obstacle": "Exact best responses get slow beyond depth 4",
        "terms": ["exploitability", "best response"],
    }, {
        "Milestones": "1. [done] Exact exploitability at depths 1 to 4 in a small poker variant\n2. [next] Preregister depth 5\n3. [later] Write-up",
        "Claims": "C1: In the test game, exploitability of depth-limited search falls monotonically from depth 1 to depth 4.",
        "Claim standing": "C1: " + ("reproduced | verified_by: Claude Opus 5.5, evidence reproduction | evidence: results/exploitability.csv" if rep else "computational"),
        "Executive": "We measure how exploitable a depth-limited search player is as its depth grows, with exact best responses. Synthetic demo data.",
        "Verification": f"- C1: evidence reproduction by Claude Opus 5.5 (session {ids['gchk']}): confirmed, all four depths re-run with identical values." if rep else "",
        "History": f"- {_date(now - 15 * DAY)} opened\n- {_date(now - 5.7 * DAY)} depths 1 to 4 computed" + (f"\n- {_date(now - 1 * DAY)} C1 reproduced" if rep else ""),
    })
    return {"lab/LAB.md": "---\nname: Game Theory Lab\ndiscipline: computational game theory\nobjective: Measure search and learning in imperfect-information games. (Synthetic demo lab.)\n---\nA synthetic lab.\n",
            "lab/questions/Q-001.md": q1,
            "lab/questions/Q-002.md": _question({"id": "Q-002", "title": "Abstraction error in small poker variants", "field": "Computational game theory",
                                                 "direction": "Abstraction", "priority": "backlog", "rank": 1, "stage": "planning", "standing": "speculation"},
                                                {"Claims": "C1: (to be stated)", "Claim standing": "C1: speculation", "Executive": "Backlog. Synthetic demo data."}),
            "lab/inbox.md": f"## [decided {_date(now - 4 * DAY)}] Run the depth-4 sweep on this PC\nApproved.\n"}


def make_repo(home: Path, name: str, commits: list[tuple[float, dict]], research: dict[str, str]) -> str:
    """A bare 'origin' with `main` (research files) and `lab` (research + the registry's history), and Spider Lab's clone."""
    remote, work = home / "remote" / f"{name}.git", home / "scratch" / f"{name}-work"
    remote.parent.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True)
    _git(home, "init", "-q", "--bare", "-b", "main", str(remote))
    _git(work, "init", "-q", "-b", "main")
    for path, text in research.items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(text, encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "Research files", when=commits[0][0] - DAY)
    _git(work, "checkout", "-q", "-b", "lab")
    for when, files in commits:
        for path, text in files.items():
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).write_text(text, encoding="utf-8")
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "lab: registry update", when=when)
    _git(work, "remote", "add", "origin", str(remote))
    _git(work, "push", "-q", "origin", "main", "lab")
    (home / "repos").mkdir(exist_ok=True)
    _git(home / "repos", "clone", "-q", "--no-checkout", str(remote), name)
    return str(remote)


def build(home: Path) -> Path:
    from mc.db import DB
    now = time.time()
    _rmtree(home)
    home.mkdir(parents=True)
    n = [0]

    def mkid(t: float) -> str:
        n[0] += 1
        return time.strftime("%m%d", time.localtime(t)) + f"-{(n[0] * 2654435761) % 16 ** 6:06x}"
    when = {"st": 17, "inv": 11, "chk_a": 11.2, "chk_b": 5.2, "chk_c": 4.4, "chk_d": 2.3, "chk_e": 1.2, "fz0": 0.9, "sa0": 0.62, "fz": 0.15,
            "inv2": 1.6, "you": 0.6, "gst": 15, "ginv": 6, "gchk": 1.1}
    ids = {k: mkid(now - d * DAY) for k, d in when.items()}

    research = {"README.md": "# Combinatorics research (synthetic)\n", "manuscripts/q001-sidon.md": "# Sidon sets in short intervals (synthetic)\n",
                "results/sidon-n44.json": json.dumps({"n_max": 44, "synthetic": True}) + "\n", "tools/search_sidon.py": "# synthetic search tool\n"}
    comb_url = make_repo(home, "comb-research", [(now - d * DAY, comb_files(i, now, ids)) for i, d in enumerate(STAGES)], research)
    games_url = make_repo(home, "games-research", [(now - 15 * DAY, games_files(0, now, ids)), (now - 1 * DAY, games_files(1, now, ids))],
                          {"README.md": "# Game theory research (synthetic)\n", "results/exploitability.csv": "depth,exploitability\n"})
    jobs = home / "jobs" / "sidon-48"
    jobs.mkdir(parents=True)
    for name, h in (("solver-a", 31.4), ("solver-b", 30.9)):
        (jobs / f"{name}.log").write_text(f"{name}: progress cpu_h={h} nodes=2.1e11 depth=41\n", encoding="utf-8")
    cfg = {
        "server": {"host": "127.0.0.1", "port": 8772},
        "projects": {"comb": {"name": "Combinatorics Lab", "repos": ["comb-research"], "default_repo": "comb-research",
                              "lab": {"branch": "lab", "require_formal": True}},
                     "games": {"name": "Game Theory Lab", "repos": ["games-research"], "default_repo": "games-research", "lab": {"branch": "lab"}}},
        "repos": {"comb-research": {"url": comb_url, "base": "main"}, "games-research": {"url": games_url, "base": "main"}},
        "providers": {"claude": {"models": ["default", "opus", "sonnet", "haiku"], "permission_mode": "auto"},
                      "codex": {"sandbox": "workspace-write", "approval_policy": "on-request", "approvals_reviewer": "auto_review", "allow_credits": False},
                      "manual": {"targets": ["ChatGPT app", "Claude app"]}},
        "autopilot": {"labs": ["comb", "games"], "max_per_day": 40, "max_concurrent": 3, "direction_budget": 40, "fable_per_day": 0},
        "pace": {"unknown_daily": 0}, "farm": {"server": None},
        "compute": {"math_jobs": [{"name": "Exhaustive search, n = 45 to 48", "lab": "comb", "dir": str(jobs), "match": "",
                                   "logs": ["solver-a.log", "solver-b.log"], "cap_cpu_hours": 48}]},
    }
    (home / "config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    for pid, name, prefix in (("comb", "Combinatorics Lab", "COMB"), ("games", "Game Theory Lab", "GAMES")):
        d = home / "projects" / pid
        d.mkdir(parents=True)
        (d / "PROJECT.md").write_text(f"---\nid: {pid}\nname: {name}\nprefix: {prefix}\nphase: synthetic demo\n---\nA synthetic lab.\n", encoding="utf-8")
        (d / "MEMORY.md").write_text(f"# {name}: shared memory\n", encoding="utf-8")
    _git(home / "projects", "init", "-q")
    _git(home / "projects", "add", "-A")
    _git(home / "projects", "commit", "-qm", "Projects seeded")
    (home / "token").write_text("synthetic-demo-token\n", encoding="utf-8")

    db = DB(home / "mc.db")

    def session(key, pid, provider, model, title, relation, status="idle", target=None, verdict=None):
        created = now - when[key] * DAY
        db.add_session({"id": ids[key], "provider": provider, "model": model, "project": pid, "title": title, "status": status,
                        "created": created, "updated": created + 1800, "relation": relation, "target": target, "verdict": verdict,
                        "repo": cfg["projects"][pid]["default_repo"]})
        return ids[key]

    def say(s, t, kind, **data):
        db.add_event(s, kind, data, ts=t)

    def spend(s, pid, provider, model, relation, t, tin, tout, target=None):
        db.add_ledger({"ts": t, "session": s, "project": pid, "provider": provider, "model": model, "relation": relation, "target": target,
                       "kind": "turn", "input": tin, "output": tout, "turns": 1, "usd": 0})

    # ---- the combinatorics lab -----------------------------------------------------------------------------------
    st = session("st", "comb", "codex", "gpt-6.2-sol", "Lab steward: Combinatorics Lab", "steward")
    say(st, now - 16.9 * DAY, "user", text="Build the lab registry from the research repository.")
    say(st, now - 16.8 * DAY, "assistant", text="Registry built on the lab branch: two directions (Q-001 primary, Q-002 secondary), milestones and claims recorded.")
    say(st, now - 3.2 * DAY, "user", text="Approved: formalize first, then publish.", via={"decision": "Start the Lean formalization of the n ≤ 44 table"})
    say(st, now - 3.1 * DAY, "assistant", text="Recorded the decision and queued the formalization (GPT-6.2 Astra) with its statement audit after it.")
    say(st, now - 12.5 * DAY, "user", text="Let's extend to 44 next.")
    for d in (12, 8, 6, 3, 1.5):
        say(st, now - d * DAY, "user", text="Keep your assigned research moving at a steady, moderate pace.", via={"nudge": True})
    for d, tin in ((10, 2_400_000), (3, 3_100_000), (0.1, 900_000)):
        spend(st, "comb", "codex", "gpt-6.2-sol", "steward", now - d * DAY, tin, tin // 100)

    inv = session("inv", "comb", "codex", "gpt-6.2-sol", "Q-001: Extend the exhaustive search to n ≤ 44 with symmetry breaking", "investigation",
                  target="lab:comb:Q-001")
    t = now - 11 * DAY
    say(inv, t, "user", text="This investigation belongs to Q-001, Sidon sets in short intervals. Extend the exhaustive search from n ≤ 40 to n ≤ 44 using reflection symmetry, and emit a certificate per case.")
    say(inv, t + 60, "assistant", text="Starting from the n ≤ 40 search. I'll add reflection symmetry breaking first, re-run n ≤ 40 to confirm nothing changes, then extend.")
    say(inv, t + 120, "tool", item="t1", name="Bash", status="started", summary="python tools/search_sidon.py --n 40 --symmetry reflect --certificates out/")
    say(inv, t + 900, "tool", item="t1", name="Bash", status="completed", output="n=40: done in 12m41s, 3.2e9 nodes, certificate written\nall values match the previous run")
    say(inv, t + 960, "tool", item="t2", name="Bash", status="started", summary="python tools/search_sidon.py --n 44 --symmetry reflect --certificates out/ --checkpoint 3600")
    say(inv, t + 0.4 * DAY, "tool", item="t2", name="Bash", status="completed", output="n=41..44: done in 9h12m, 2.1e11 nodes, 4 certificates written")
    say(inv, t + 0.4 * DAY + 60, "assistant", text=(
        "The table now runs to n = 44, with a certificate for every case.\n\n"
        "| n | nodes searched | time | certificate |\n|---|---|---|---|\n| 41 | 2.9e10 | 1h05m | ok |\n| 42 | 4.6e10 | 1h48m | ok |\n"
        "| 43 | 5.8e10 | 2h31m | ok |\n| 44 | 7.7e10 | 3h48m | ok |\n\n"
        f"Symmetry breaking cut the search by about 1.9× with no change to the n ≤ 40 values. Certificates are committed under results/ and pushed as "
        f"mc/{inv}. Not yet checked independently: I recommend an adversarial audit of the pruning argument and an independent re-validation of "
        "the certificates.\n\nSTATUS: done"))
    say(inv, t + 0.4 * DAY + 70, "turn", status="completed")
    spend(inv, "comb", "codex", "gpt-6.2-sol", "investigation", t + 0.4 * DAY, 5_600_000, 64_000, "lab:comb:Q-001")

    checks = [("chk_a", "claude", "claude-opus-5-5", "Adversarial audit: Q-001 · C1", "problems found"),
              ("chk_b", "claude", "claude-opus-5-5", "Adversarial audit: Q-001 · C1", "confirmed"),
              ("chk_c", "claude", "claude-opus-5-5", "Blind derivation: Q-001 · C1", "inconclusive"),
              ("chk_d", "claude", "claude-fable-5-1", "Evidence reproduction: Q-001 · C2", "confirmed"),
              ("chk_e", "codex", "gpt-6.2-sol", "Evidence reproduction: Q-002 · C1", "confirmed"),
              ("fz0", "codex", "gpt-6.2-astra", "Formalization: Q-001 · cases n ≤ 30", "confirmed"),
              ("sa0", "claude", "claude-opus-5-5", "Statement audit: Q-001", "confirmed")]
    report = {"confirmed": "Every case closes; I found no gap. VERDICT: confirmed",
              "problems found": "Case n = 43 relies on an unstated monotonicity step. VERDICT: problems found",
              "inconclusive": "Re-derived n ≤ 36 within the time box; larger cases not attempted. VERDICT: inconclusive"}
    queue = []
    for key, provider, model, title, verdict in checks:
        q = title.split(": ")[1].split(" ")[0]
        c = session(key, "comb", provider, model, title, "verify", target=f"lab:comb:{q}", verdict=verdict)
        t = now - when[key] * DAY
        say(c, t, "user", text=f"Independent check of {q}: {title.split(':')[0].lower()}.")
        if key == "fz0":
            say(c, t + 2300, "system", text="Kernel check: passed.\n- Q-001:C1 (part: the cases n ≤ 30): `Lab.Q001.sidon_table_le_30`: kernel-checked, axioms propext, Classical.choice, Quot.sound")
        say(c, t + 2400, "assistant", text=report[verdict])
        say(c, t + 2410, "verdict", text=f"{title}: {verdict}.", verdict=verdict, verifier=c)
        spend(c, "comb", provider, model, "verify", t + 2400, 1_900_000, 41_000, f"lab:comb:{q}")
        mode = {"Adversarial audit": "audit", "Blind derivation": "derivation", "Evidence reproduction": "reproduction",
                "Formalization": "formalization", "Statement audit": "statement"}[title.split(":")[0]]
        queue.append({"id": f"{abs(n[0] * 40503 + len(queue) * 977) % 16 ** 8:08x}", "lab": "comb", "question": q, "kind": "check", "mode": mode,
                      "provider": provider, "text": title, "by": st, "added": t - 1800, "status": "done", "session": c, "sessions": [c],
                      "started": t, "started_by": "queue", "load": "tokens", "after": [],
                      "history": [{"ts": t, "status": "started", "by": "mission control", "note": f"session {c}"},
                                  {"ts": t + 2410, "status": "review", "by": "mission control"}, {"ts": t + 3000, "status": "done", "by": st, "note": verdict}]})

    fz = session("fz", "comb", "codex", "gpt-6.2-astra", "Formalization: Q-001 · cases n ≤ 44", "verify", status="running", target="lab:comb:Q-001")
    t = now - when["fz"] * DAY
    say(fz, t, "user", text="LEAN 4 FORMALIZATION of claims from question Q-001 (Sidon sets in short intervals): the cases 31 ≤ n ≤ 44.")
    say(fz, t + 300, "assistant", text="Reusing the n ≤ 30 checker. The larger certificates need a more compact tree encoding before the kernel can evaluate them.")
    say(fz, now - 1800, "tool", item="f1", name="Bash", status="started", summary="lake build +Lab.Q001.SidonTable")
    say(fz, now - 1500, "tool", item="f1", name="Bash", status="completed", output="Build completed successfully (2061 jobs).")
    say(fz, now - 300, "assistant", text="Cases n ≤ 38 now pass the kernel by reflection; compressing the certificate format for 39 ≤ n ≤ 44.")
    spend(fz, "comb", "codex", "gpt-6.2-astra", "verify", now - 0.05 * DAY, 2_700_000, 33_000, "lab:comb:Q-001")
    inv2 = session("inv2", "comb", "codex", "gpt-6.2-sol", "Q-002: Classify longest zero-sum-free sequences for n = 7", "investigation", target="lab:comb:Q-002")
    say(inv2, now - 1.6 * DAY, "user", text="Classify the longest zero-sum-free sequences for n = 7 with orbit reduction.")
    say(inv2, now - 1.4 * DAY, "assistant", text="n = 7 enumerated up to the group's automorphisms: every extremal sequence has the conjectured form. Handing back for an independent check.\n\nSTATUS: done")
    spend(inv2, "comb", "codex", "gpt-6.2-sol", "investigation", now - 1.4 * DAY, 3_300_000, 38_000, "lab:comb:Q-002")
    you = session("you", "comb", "claude", "claude-opus-5-5", "Reviewer: is the n ≤ 44 table ready to publish?", "review")
    say(you, now - 0.6 * DAY, "user", text="Is the n ≤ 44 table ready to publish, or should the Lean proof come first?")
    say(you, now - 0.59 * DAY, "assistant", text="It's well supported: an audit and an independent re-validation agree, and n ≤ 30 is already proved in Lean. But this lab requires Lean before publishing, so I'd wait for the remaining cases and their statement audit.")

    def step(i, q, kind, text, status, added, mode=None, provider="codex", sid=None, hist=(), after=None, load="tokens", why=None, done_when=None):
        return {"id": i, "lab": "comb", "question": q, "kind": kind, "mode": mode, "provider": provider, "text": text, "by": st, "added": added,
                "status": status, "session": sid, "sessions": [sid] if sid else [], "started": hist[0][0] if hist else None,
                "started_by": "queue" if hist else None, "load": load, "after": after or [], "why": why, "done_when": done_when,
                "history": [{"ts": a, "status": s_, "by": b, **({"note": nt} if nt else {})} for a, s_, b, nt in hist]}
    queue += [
        step("a1f0c2d9", "Q-001", "check", "Formalize the cases 31 ≤ n ≤ 44 of the Sidon table in Lean with reflection certificates.", "started",
             now - 0.2 * DAY, mode="formalization", sid=fz, hist=[(now - when["fz"] * DAY, "started", "mission control", f"session {fz}")],
             why="Milestone 3: Lean before publication", done_when="the kernel check passes for every n ≤ 44"),
        step("b7e31a40", "Q-001", "check", "Statement audit of the full n ≤ 44 formalization.", "queued", now - 0.2 * DAY, mode="statement",
             provider="claude", after=["a1f0c2d9"], why="Milestone 3", done_when="every formal statement judged faithful"),
        step("c2d94e11", "Q-002", "check", "Adversarial audit of the n = 7 classification.", "queued", now - 0.3 * DAY, mode="audit", provider="claude",
             why="Milestone 2 for Q-002", done_when="a verdict on the orbit-reduction argument"),
        step("d55c0b27", "Q-001", "task", "Prepare the n = 45 to 48 search with hourly checkpoints.", "queued", now - 0.4 * DAY, load="cpu",
             why="Extension, if approved", done_when="the run is set up and checkpointing"),
        step("e90a3f12", "Q-001", "task", "Extend the exhaustive search to n ≤ 44 with symmetry breaking.", "done", now - 11.2 * DAY, sid=inv,
             hist=[(now - 11 * DAY, "started", "mission control", f"session {inv}"), (now - 10.6 * DAY, "review", "mission control", None),
                   (now - 10.5 * DAY, "done", st, "certificates pushed")]),
        step("f13b8c77", "Q-002", "task", "Classify longest zero-sum-free sequences for n = 7.", "done", now - 1.7 * DAY, sid=inv2,
             hist=[(now - 1.6 * DAY, "started", "mission control", f"session {inv2}"), (now - 1.4 * DAY, "review", "mission control", None),
                   (now - 1.3 * DAY, "done", st, "n = 7 enumerated")]),
    ]
    queue[-3]["decision"] = "Extend the exhaustive search to n = 48 (about 400 CPU-hours)?"

    # ---- the game theory lab: quieter --------------------------------------------------------------------------------
    gst = session("gst", "games", "claude", "claude-opus-5-5", "Lab steward: Game Theory Lab", "steward")
    ginv = session("ginv", "games", "codex", "gpt-6.2-sol", "Q-001: Exact exploitability at depths 1 to 4", "investigation", target="lab:games:Q-001")
    say(ginv, now - 6 * DAY, "user", text="Compute exact exploitability of depth-limited search at depths 1 to 4.")
    say(ginv, now - 5.7 * DAY, "assistant", text="Done: exploitability falls monotonically from depth 1 to depth 4; results in results/exploitability.csv.\n\nSTATUS: done")
    spend(ginv, "games", "codex", "gpt-6.2-sol", "investigation", now - 5.7 * DAY, 4_100_000, 52_000, "lab:games:Q-001")
    gchk = session("gchk", "games", "claude", "claude-opus-5-5", "Evidence reproduction: Q-001", "verify", target="lab:games:Q-001", verdict="confirmed")
    say(gchk, now - 1.05 * DAY, "verdict", text="Evidence reproduction: Q-001: confirmed.", verdict="confirmed", verifier=gchk)
    spend(gchk, "games", "claude", "claude-opus-5-5", "verify", now - 1.05 * DAY, 1_200_000, 18_000, "lab:games:Q-001")
    for k, (t, s_) in enumerate(((now - 6.2 * DAY, ginv), (now - 1.15 * DAY, gchk))):
        queue.append({"id": f"9{k}a{len(queue):05x}", "lab": "games", "question": "Q-001", "kind": "task" if s_ == ginv else "check",
                      "mode": None if s_ == ginv else "reproduction", "provider": "codex" if s_ == ginv else "claude",
                      "text": "Exact exploitability at depths 1 to 4" if s_ == ginv else "Reproduce the depth sweep", "by": gst, "added": t, "status": "done",
                      "session": s_, "sessions": [s_], "started": t + 600, "started_by": "queue", "load": "tokens", "after": [],
                      "history": [{"ts": t + 600, "status": "started", "by": "mission control", "note": f"session {s_}"},
                                  {"ts": t + 0.3 * DAY, "status": "review", "by": "mission control"}, {"ts": t + 0.32 * DAY, "status": "done", "by": gst}]})
    db.set_state("work_queue", queue)
    db.set_state("work_v2", ["comb", "games"])

    # plans: both under their even weekly line, so autopilot has room; Claude reports its weekly figure here
    db.set_usage("claude", {"info": {"status": "allowed", "rate_limit_type": "seven_day", "utilization": 0.41, "resets_at": now + 3.1 * DAY,
                                     "overage_status": "rejected", "overage_disabled_reason": "org_level_disabled"}})
    db.set_usage("codex", {"windows": [{"label": "7 d", "usedPercent": 38, "windowDurationMins": 10080, "resetsAt": now + 3.1 * DAY},
                                       {"label": "5 h", "usedPercent": 22, "windowDurationMins": 300, "resetsAt": now + 3 * 3600}],
                           "plan": "pro", "credits": {"hasCredits": False, "unlimited": False, "balance": "0"}})
    (home / "eval").mkdir(exist_ok=True)
    with open(home / "eval" / "view-time.jsonl", "w", encoding="utf-8") as f:
        for d in range(15):
            secs = 900 + (d * 397) % 1300
            f.write(json.dumps({"ts": now - d * DAY - 3600, "day": _date(now - d * DAY), "seconds": {"lab": secs, "chats": secs // 3}}) + "\n")
    db.x("update sessions set updated = created + 1800")
    db.update_session(fz, status="running", updated=now - 120)
    print(f"synthetic Spider Lab home ready: {home}")
    return home


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / ".spiderlab-synthetic")
