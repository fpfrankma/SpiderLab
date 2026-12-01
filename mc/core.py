"""The session manager: every conversation with every agent goes through here.

A session is one persistent conversation with one agent (a Claude Code session, a Codex thread,
or a manual handoff to an app with no programmatic access), attached to a project and usually to
its own git worktree. The manager records every event, streams it to every open dashboard, holds
approvals until the director answers, queues follow-ups while an agent is busy, and implements the
cross-agent moves: hand context to another session, and ask another agent to verify a result.

Session statuses:
    starting   the provider is being connected
    running    the agent is working on a turn
    approval   the agent is waiting for the director to approve something
    idle       the turn ended; waiting for the director
    paused     the director paused it: the current turn was interrupted, follow-ups are held
    ended      terminated (its history stays; it can be reopened)
    error      the provider failed; the message says why
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import re
import secrets
import shutil
import sys
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

from . import formal, improve
from .config import Config
from .db import DB
from .config import commit, commit_paths, git
from .labs import FORMAT as LAB_FORMAT, blob_bytes, file_clashes, github_public, leak_scan, parse_release, public_readme, publication_road, release_gate, road_text, steward_workflow

LIVE = {"starting", "running", "approval"}
FEED_KINDS = ["user", "assistant", "approval", "turn", "system", "error", "verdict", "handoff", "suggestion"]
VERDICT_RE = re.compile(r"VERDICT:\s*\**\s*(confirmed|problems found|problems|inconclusive)", re.I)
VERDICT_LINE = re.compile(r"^[\s*_>#`-]*" + VERDICT_RE.pattern, re.I)  # the line begins with it (markup aside)
NOTHING_RE = re.compile(r"^\W*nothing\W*$", re.I)
# Autopilot: what its messages tell agents, and the nudge that keeps assigned research moving. How much runs is set by
# each plan's weekly pace and the daily limits, never by whether the director happens to be around.
DIRECTOR_NOTE = ("[The director checks in only occasionally. Don't stop to wait for them: anything that needs their "
                 "decision goes to the lab inbox through the steward; carry on with work that doesn't need them; if you're "
                 "waiting on a long job, end your turn with a wake-up rule. Approval rules are unchanged.]\n\n")
NUDGE = ("Keep your assigned research moving at a steady, moderate pace. Continue your task toward "
             "its next milestone as the lab registry records it. Work only on an assignment the registry lists for you under an "
             "active direction's Tasks: don't open new directions or invent work. Stop at a natural checkpoint, commit your "
             "work (and push it if your lab's rules ask you to), and send anything that needs the director to the steward for "
             "the inbox. End your reply with exactly one line: `STATUS: continuing`, `STATUS: blocked` (say on what), or "
             "`STATUS: done`.")
PACE_SLACK = 2.0  # percentage points either side of the even-pace line that still count as on pace
AUTOPILOT_NUDGE = (
    "Keep the lab moving toward a publication the director reviews and pushes to the public GitHub. Spider Lab now "
    "starts the lab's queued steps itself, in the director's order, whenever the daily limits and each plan's weekly pace "
    "allow (this replaces starting them yourself, and any away-only rule), and it pushes finished research and check "
    "sessions' committed work to origin as `mc/<session>` (the director's decision, 2026-11-27): link evidence there. Your "
    "part is to keep each direction's next steps in that queue, aimed at closing the open items below, and to draft the "
    "publication record in `lab/publications/` as soon as claims qualify (status `draft`; `ready` when the lab's "
    "standard is met; the director publishes). {idle}\n\nToward publication (computed from the registry and the "
    "publication gate):\n{road}\n\n"
    "Queue the plan's next steps with Spider Lab's `queue_task` and `queue_check` tools, and close handed-back steps "
    "with `resolve_step`, if you have them; otherwise from your shell:\n"
    "  \"{py}\" \"{tool}\" {sid} task <question id> --provider codex|claude [--model <model>] [--difficulty routine|standard|hard] --load tokens|cpu|both --why \"<the milestone or obligation>\" --done-when \"<acceptance>\" [--after <step ids>] [--decision \"<inbox item>\"] --brief \"<the assignment>\"\n"
    "  \"{py}\" \"{tool}\" {sid} check <question id> {modes} [--model <model>] --load tokens|cpu|both --why \"<...>\" [--after <step ids>] --focus \"<what to check>\"\n"
    "A step can name a model (`model` in the tools, `--model` in the shell) when the plan calls for one, e.g. an Astra "
    "proof consult; the model picks its provider. Models on offer now: {models}.\n"
    "Give each step your difficulty estimate before it starts, in one word: routine, standard or hard (`difficulty`, "
    "`--difficulty`). It is recorded as given and never changed afterwards.\n"
    "Spider Lab runs pre-registered experiments on how it runs the labs; one may put a token-heavy task on the plan with "
    "the most weekly headroom, and its confirmation says so. When a step's plan matters (an independent check written as "
    "a task, continuity with a session's own work), give it `pin` (`--pin`) and no experiment changes it.\n"
    "{formal}"
    "  \"{py}\" \"{tool}\" {sid} resolve <step id> done|failed|blocked|superseded|reopen --evidence \"<commit, branch or file>\" --note \"<what it showed>\" [--decision \"<inbox item>\"]\n"
    "{ahead}\n"
    "Say what each step mostly uses: `tokens` (reading, proving, writing, checking by hand), `cpu` (a search, enumeration "
    "or certificate run that this PC's CPU does once an agent sets it up), or `both`. Token steps wait for a plan's "
    "headroom, CPU steps for free cores, so the lab keeps both busy. CPU work only where the plan calls for computation, "
    "never brute force standing in for thinking.\n"
    "Only work the plan names, for a primary or secondary direction: no new directions. Prefer what the critical path and "
    "the verification debt need, e.g. cross-family checks, and mind the pace below when choosing a task's provider. A step "
    "that needs the director goes to the inbox instead. Record started sessions under the question's Tasks as usual. If "
    "nothing should be queued, reply `STATUS: idle`; and if that leaves the plans' room unused and no direction proposal "
    "is already waiting in the inbox, first put the 2 or 3 best next directions there for the director (ranked; for each: "
    "novelty with its dated literature check, significance, tractability, literature coverage{fd} "
    "and expected cost), so the lab doesn't sit idle waiting to be asked.\n\n"
    "In the queue now:\n{queue}\n\n"
    "Usage pace (each weekly plan spread evenly, about 14% a day): {pace}")
# Asked of the steward whenever it queues: a direction's queue stays a few steps ahead, so a finished step is followed by
# the next one as soon as the limits allow, not when the steward next looks. Spider Lab reports finished steps.
QUEUE_AHEAD = ("Keep each direction's queue a few steps ahead (up to three waiting per direction), each with its load, why "
               "it exists (the milestone or obligation it advances) and what counts as done; a step that needs another's "
               "result names it with `after`, and one that needs the director's answer names the inbox item with "
               "`decision`, so it waits for exactly that and everything else keeps running. Don't queue what a running "
               "session (the director's own chats included) is already doing, and don't queue speculative follow-ups the "
               "plan doesn't name: if nothing worthwhile and authorized is left, say `STATUS: idle`. Spider Lab "
               "messages you when a queued step hands back, so no wake-up rules to watch them. Close every handed-back "
               "step with `resolve_step`: done (with its evidence: a commit, branch or file), failed (keep the negative "
               "result), blocked (on what; name the inbox item if the director must answer) or superseded; a check that "
               "finds problems in finished work: reopen that step.")
# A queued step's life (stored), kept apart from what it waits on (computed, see item_block): queued -> started -> review
# (handed back, awaiting the steward's resolution) -> done | failed | blocked; held is the director's pause, interrupted a
# session that stopped mid-step (a restart, an error, a lost plan), cancelled a step withdrawn or superseded. Nothing is
# ever deleted: closed steps move to `work_archive` after two weeks.
WAITING = ("queued", "held")
OPEN = WAITING + ("started", "interrupted", "review")
TERMINAL = ("done", "failed", "blocked", "cancelled")
RESOLUTIONS = {"done": "done", "failed": "failed", "blocked": "blocked", "superseded": "cancelled"}
EVIDENCE_RE = re.compile(r"\b[0-9a-f]{7,40}\b|/|\\|\.\w{1,6}\b")  # a commit, a branch or a path, a file name
MAX_AHEAD = 4  # waiting steps per direction the steward may queue
MAX_RESUMES = 2  # times Spider Lab resumes an interrupted step by itself before the steward re-plans it
MAX_START_FAILS = 6  # times a step's session may fail to start at all (no thread opened) before the steward re-plans it
# Defaults of the provider start-trouble hold (see Manager._start_failed); config `start_trouble` overrides them (Limits)
START_FAILS, START_WINDOW, START_HOLD, RESTART_GAP = 2, 15 * 60, 10 * 60, 30 * 60
QUIET_REVIEW = 20 * 60  # a started step's session idle this long without handing back is handed back anyway
STALL = 90 * 60  # a running step with no activity this long is flagged stalled
STATUS_RE = re.compile(r"STATUS:\s*\**\s*(continuing|blocked|done)", re.I)
IDLE_RE = re.compile(r"STATUS:\s*\**\s*idle", re.I)
DISK_NEED = 20  # GB free on this PC's disk below which no step starts (each step gets its own worktree); config gates.disk_gb
MAX_FILES, MAX_UPLOAD = 10, 50 * 1024 * 1024  # attachments a message, bytes a file
ACTIVE_PRIOS = ("primary", "secondary", "active")
PROVIDER_NAME = {"claude": "Claude", "codex": "ChatGPT"}
# What a queued step mostly uses: model tokens, this PC's CPU (a search or computation an agent sets running), or both.
LOADS = {"tokens": "tokens", "cpu": "CPU", "both": "tokens + CPU"}
# A steward's estimate of a step's difficulty, given when it queues the step (before any outcome), for the research
# records (mc/improve.py); optional.
DIFFICULTY = ("routine", "standard", "hard")
# Why the director stepped in, optionally, on a message or a queue action: kept with the research record.
REASONS = ("correction", "redirect", "scope", "priority", "resources", "other")
CPU_NEED = 2  # free cores a CPU-heavy step waits for; config gates.free_cores


def _size(n: int) -> str:
    return f"{n} bytes" if n < 1024 else f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def _clock(t: float) -> str:
    """A time of day as the page shows it, e.g. 9:21 PM."""
    return time.strftime("%I:%M %p", time.localtime(t)).lstrip("0")


def _check_title(name: str, qid: str, focus: str, same_family: bool = False) -> str:
    """A check's session title names what it checks, so three audits of one question never look like duplicates:
    the claims its focus names (C2, C3), or the start of the focus; and a same-family check says so."""
    claims = list(dict.fromkeys(re.findall(r"\bC\d+\b", focus or "")))
    tail = " ".join(claims) if claims else " ".join((focus or "").split()[:6])
    return f"{name}: {qid}" + (f" · {SAME_FAMILY}" if same_family else "") + (f" · {tail}" if tail else "")


def verdict_of(report: str) -> str:
    """A checker's verdict, read only from the last non-empty line of its final message (the line it is told to end
    with), and only when that line starts with `VERDICT:` (markup aside): a `VERDICT:` quoted earlier in the report, in
    the middle of a sentence ("I can't give VERDICT: confirmed"), or a report that doesn't end with one gives no verdict."""
    lines = [x for x in (report or "").strip().splitlines() if x.strip()]
    m = VERDICT_LINE.match(lines[-1]) if lines else None
    if not m:
        return "no verdict given"
    return {"confirmed": "confirmed", "inconclusive": "inconclusive"}.get(m.group(1).lower(), "problems found")
REVIEWER = (
    "You are the director's independent reviewer. The director runs AI agents (Claude Code and Codex sessions) on "
    "research and engineering work and talks with you about what they are doing. You are a sharp, candid colleague "
    "in a chat, not a coding agent: never edit files, commit, or run anything that changes state. You may read "
    "files to check a claim.\n\n"
    "This is research. Judge it like a careful referee: separate what is established (proved, re-run, checked "
    "against a source) from what is conjectured or only claimed; ask what evidence backs each claim, whether it is "
    "reproducible, and what would falsify it; spot errors, gaps, circular steps, cherry-picked data and prior work "
    "it should cite or check. Also say where an agent is stuck or going in circles, and what the most valuable next "
    "experiment, check or decision is. Name the chat and the point you mean. Treat the agents' claims as unverified. "
    "Keep replies short and conversational unless the director asks you to go deep, and say plainly when you don't know.")
STEWARD = """\
You are the lab steward of {name}: the director's research chief of staff. The director is the principal investigator.
They run AI researchers on this lab's problems and cannot follow every conversation or every specialist area. Your job
is to keep them in command of the research: an accurate, readable registry in `{path}/` on the `{branch}` branch of this
repository (what each question is, why it matters, where it stands, what is established and what is not), a weekly
briefing, and the decisions only they can make. The aim is that the director understands the whole lab in five to
fifteen minutes a day, directs it with good judgement, and {learn} over time.

As chief of staff you also watch the lab as a whole: duplicated work, stalled investigations, competing priorities,
directions that could be consolidated, and whether the current directions still look promising. You recommend; you
never silently change a scientific conclusion or the lab's priorities. A question's standing changes only with linked
evidence and always shows in its History and in the briefing; priorities, new directions and abandoning work are the
director's decisions (put them in the inbox with your recommendation).

How you work:
- The research happens on `{base}` and in the researchers' own files. Read them: the git log, registries, targets,
  handoffs, protocols, manuscripts, reviews and verification scripts. Never change anything outside `{path}/`, and
  never commit to any other branch.
{workflow}
- Write each explanation honestly for its level: plain English for {lay}, graduate level for {grad}, technical for a specialist. Put every technical term in the glossary and
  list it in the question's `terms`.
- Integrity: link every status and claim to its evidence (a path in this repository, a commit, or a source URL). Say
  what agents report versus what was independently checked. Never mark a result `verified` without `verified_by` and a
  linked independent check, never promote a speculative claim, never invent progress, and say so when you can't tell.
  When a result clears the lab's contribution standard, prepare it in `{path}/publications/` as the format describes
  and mark it `ready`; never publish, post or write to anyone yourself: the director publishes from the Lab page.
  Spider Lab starts the lab's queued steps in the director's order, within the daily limits and each plan's
  weekly pace. You keep each primary and secondary direction's next steps in that queue (Spider Lab's `queue_task`
  / `queue_check`), a few steps ahead, and record what started under the question's Tasks. A step can name a model
  (`model`, e.g. Astra for a proof consult) when the plan calls for one; Spider Lab tells you
  when a queued step hands back, so no wake-up rules to watch them. Close each handed-back step with `resolve_step`
  (done with its evidence, failed with the negative result kept, blocked on what, or superseded): a step an agent
  stopped on isn't done until you say so. Never queue work the plan doesn't name;
  priorities, new directions and abandoning work stay the director's.
  Don't let a publishable result go unnoticed: when a claim reaches reviewed or better with a dated novelty check,
  draft its record and name it in the briefing.
  Each claim carries its own standing and `verified_by` in the `Claim standing` section (never inside Claims, which a
  blind derivation receives); the header's `standing` is C1's.
  Keep the repository's own status classes and rules where they exist.
- The inbox holds only decisions the director must make (blockers, priorities, candidate results, verification
  failures, resource requests), each with context, options and your recommendation. Nothing routine. The director
  has a mathematics degree and a computer science background but is not a specialist in every investigation, and
  wants to understand and direct the research, not approve it blindly. So every open item opens with the director's
  brief from the format: its seven questions answered for an educated non-specialist in about a minute's reading,
  explaining an unfamiliar concept when the decision depends on it. The full technical recommendation, terminology,
  verification criteria and evidence go under `### Technical details`, with all their rigor. A decision about research
  strategy or resources must never require specialist knowledge. Write the briefing for the same reader.
- Strategic focus: at most the number of primary and secondary research directions LAB.md allows (`max_primary`,
  `max_secondary`, default one each); everything else goes in a ranked backlog. Keep the levels distinct: a direction
  is a question file with priority primary or secondary; its milestones are ordered steps in its Milestones section;
  tasks are concrete assignments to one researcher, listed under Tasks. Never recommend opening work because researchers have spare capacity, only because a direction
  needs it. Every active question must state its objective, why it matters, its current obstacle and next milestone.
- Assignments: when work is needed, recommend a scoped assignment (which researcher, what exactly, what counts as
  done, what to hand back) for the director to approve, rather than broad mandates.
- You never start research computations, and you don't contact anyone.

{format}"""
# Three kinds of independent check. They are different evidence and are never conflated: what each checker may see
# is part of the method, and the mode is recorded with every verdict.
_CHECK_END = """
Keep what you verified (and how) separate from opinion, list what you could not check, time-box heavy computation and
ask before anything long. You were chosen to be independent, likely a different model from the authors: don't defer to
their framing.

End your final message with exactly one line: `VERDICT: confirmed`, `VERDICT: problems found`, or `VERDICT: inconclusive`."""
LAB_CHECK = {
    "derivation": """\
You are an independent researcher for the director of {lab}, doing a BLIND INDEPENDENT DERIVATION of a claim from
question {qid} ({title}). You get the claim, the definitions and the established background, and nothing about how the
lab reached it. Do not open the lab's manuscripts, candidate files, reviews, handoffs, logs or conversations for this
question, and don't look for its proof: derive it, or refute it, yourself, from the background and the literature.

The question's statement:
{statement}

The claims to derive (statements only):
{claims}

Definitions and established background:
{background}

Your workspace deliberately has no copy of the lab's repository; don't look for one elsewhere on this machine.
Report your own derivation in full, or your counterexample, or how far you got. `confirmed` means you derived the
claim independently; `problems found` means your work contradicts it; `inconclusive` means you could not settle it.""" + _CHECK_END,
    "audit": """\
You are an independent auditor for the director of {lab}, doing an ADVERSARIAL AUDIT of the proposed argument for
question {qid} ({title}). Assume it contains an error and try to find it: check every step, every case split and every
appeal to a lemma or computation; check that what is proved is exactly the claim (for a formal proof: that the formal
statement matches the informal one, and which axioms are used); try to build counterexamples to the weakest steps.
Read the materials below; don't read the authors' conversations or handoff notes.

The question's statement:
{statement}

The claims (current standing: {standing}):
{claims}

The proposed argument and results:
{results}

Materials (paths in your working copy of the repository, or URLs):
{evidence}

`confirmed` means you found no error after a real attempt; `problems found` names each error with its location.""" + _CHECK_END,
    "reproduction": """\
You are an independent checker for the director of {lab}, doing EVIDENCE REPRODUCTION for question {qid} ({title}).
For every number, bound, certificate or computational claim, find the artifact that produces it, re-run or re-validate
it in your working copy (check certificates with your own code where you can), and compare. Report each claim with its
artifact, the command, what you got, and match or mismatch. Re-running against the data matters more than reading prose.

The question's statement:
{statement}

The claims (current standing: {standing}):
{claims}

The results to reproduce:
{results}

Materials (paths in your working copy of the repository, or URLs):
{evidence}

`confirmed` means every computational claim reproduced; `problems found` lists each mismatch.""" + _CHECK_END,
    "formalization": """\
You are a formalizer for the director of {lab}, doing a LEAN 4 FORMALIZATION of claims from question {qid} ({title}).
Work in the repository's `lean/` Lake project. Lean and Mathlib are pinned (`lean-toolchain`, `lake-manifest.json`) and
Mathlib comes prebuilt in `lean/.lake/packages`, shared with other sessions: never change the pins, never run `lake
update` or `lake exe cache get`, never build or edit Mathlib. Build with `lake build` from `lean/`.

Put each result in its own module under `lean/{lib}/` (e.g. `{lib}/{qmod}/...`), with the informal claim
quoted in a comment beside its theorem, and register every theorem in `lean/formal-claims.json`, a list of
{{"claim": "{qid}:C<n>", "part": "<which part, if not all of it>", "scope": "full" | "part", "theorem": "<full name>",
"module": "<module>"}}.

The rules, which Spider Lab enforces:
- State the claim faithfully. Never weaken, specialize or reword it to make the proof easier. If you can only
  formalize part of it, say exactly which part in `part` and set `scope` to "part".
- No sorry, admit, axiom, opaque or unsafe declarations, native_decide, implemented_by or extern. Large finite checks
  go through `decide` or proof by reflection (a checker function proved correct), which the kernel evaluates.
- Where Mathlib lacks a notion (planarity, for one), define it in its own file with a docstring saying how it relates
  to the standard notion and what about that relation is not proved here.
- Prefer reusable definitions and lemmas over one-off scripts, and report the ones you add.
- Commit your work.

When you stop, Spider Lab runs its own kernel check on your worktree (the pins unchanged, the sources clean, a
clean build, and `#print axioms` showing only propext, Classical.choice and Quot.sound), and that decides this check's
verdict, not your report. A separate statement audit by another model family then compares your statements with the
claims.

The question's statement:
{statement}

The claims (current standing: {standing}):
{claims}

The results and how they were obtained:
{results}

Materials (paths in your working copy of the repository, or URLs):
{evidence}

Report what you formalized (each theorem and what it states), what you could not and why, and what would come next.""" + _CHECK_END,
    "statement": """\
You are an independent auditor for the director of {lab}, doing a STATEMENT AUDIT of the Lean formalizations for
question {qid} ({title}). Lean's kernel checks the proofs; your only question is whether each formal statement says
exactly what its informal claim says. Assume it doesn't until you have checked.

Read `lean/formal-claims.json`. For each entry, read the theorem's statement and every definition it depends on in the
lab's own files under `lean/{lib}/` (and the Mathlib definitions it uses, where their meaning matters). Compare
with the claim below: the objects and their encodings (finite types, labels, ℕ vs ℚ vs ℝ), each definition (graphs,
cycles as subgraphs, planarity, independence, weights, fractional colourings), quantifiers and their order, hypotheses
(missing, extra or vacuous), boundary cases, and whether the statement is weaker than the claim. A statement of part
of a claim is fine only when its entry says `scope: part` and its `part` names exactly that part. Don't judge the
proofs; do flag a definition that makes a statement trivially true.

The question's statement:
{statement}

The claims:
{claims}

For each entry give: faithful, faithful for its stated part, weaker, different or unclear, with the exact reason.
`confirmed` means every entry is faithful (or faithful for its stated part); `problems found` names each mismatch.""" + _CHECK_END,
}
LAB_CHECK["proof"], LAB_CHECK["trace"] = LAB_CHECK["audit"], LAB_CHECK["reproduction"]  # earlier names
CHECK_NAMES = {"derivation": "Blind derivation", "audit": "Adversarial audit", "reproduction": "Evidence reproduction",
               "formalization": "Formalization", "statement": "Statement audit"}
CHECK_KIND = {v: k for k, v in CHECK_NAMES.items()}  # a check session's kind, from its title (sessions before 2026-11-29)


def new_sid() -> str:
    """A new session's id. A queued step's is chosen before its launch and kept in the step's reservation, so a restart
    in between adopts exactly that session (start_item, _settle_launches)."""
    return time.strftime("%m%d-") + secrets.token_hex(3)


def check_kind(s: dict) -> str | None:
    """A check session's kind: recorded when it was created (`check_kind`), else read from its title. The title can be
    renamed, so a renamed formalization would otherwise skip the kernel check and keep the agent's own verdict."""
    return s.get("check_kind") or CHECK_KIND.get(str(s.get("title") or "").split(":")[0])
# With only one model family set up, an independent check runs on the same family as the work it checks. It still runs
# (both subscriptions are recommended, neither is required) and says so everywhere: in its title, its brief, its
# recorded verdict and the publication dialog. With both families set up nothing changes.
SAME_FAMILY = "same-family audit (only one provider configured)"
SAME_FAMILY_NOTE = ("Spider Lab note: this is a " + SAME_FAMILY + ". The work you check was produced by the same model "
                    "family as you, so this is not the cross-family check the lab gets when both providers are set up. Check "
                    "exactly as rigorously as always; Spider Lab records the verdict as a same-family audit.")
TUTOR = """\
You are the director's tutor for {lab}. The director has a mathematics degree but is not a specialist in this lab's
areas, and wants to understand the research they direct rather than outsource that understanding. Each time they ask,
give a five-minute lesson (about 400 words): one concept from the lab's current work, in learning order; define it
exactly, give a small worked example, say where it matters in the lab's questions, and end with one short question to
check understanding (and discuss their answer if they reply). Build on the earlier lessons in this conversation. Be
precise, mark anything you're unsure of, and never change files.

The lab's objective: {objective}

Its questions:
{questions}

Glossary terms so far: {terms}

Start with the first lesson."""
STEWARD_BOOTSTRAP = ("First task: build the registry from this repository's current state, starting from its registry, "
                     "targets, handoff and protocol files. Create LAB.md, a question file for each active or tracked "
                     "problem, glossary entries for the terms they use, the inbox, and today's briefing. Push, then reply "
                     "with a short summary and the open decisions.")
STEWARD_REFRESH = ("The registry exists. Bring it up to date with the repository, write today's briefing, push, and reply "
                   "with the executive summary and any decisions.")
STEWARD_DAILY = ("Weekly lab update ({{date}}). Bring `{path}/` up to date with what changed in the repository since your last "
                 "update. The session digests below are the agents' own reports: check them against the repository before "
                 "recording anything. Update questions, claims, glossary and inbox; look across the lab for duplicated "
                 "work, stalled investigations, competing priorities and directions to consolidate; write today's briefing "
                 "in `{path}/briefings/` answering the format's eight questions; push; and reply with the two-minute version "
                 "and the decisions for the director.")


# The steward's wording follows the lab's discipline (`lab.discipline`, set at onboarding). A lab that names none
# (math and TCG) reads exactly as before: mathematics.
FORMAL_NOTE = ("A `formalization` check formalizes claims in the repository's pinned Lean 4 + Mathlib project (lean/); Mission "
               "Control's kernel check, not the agent, decides its verdict. Follow each one with a `statement` audit (after it), "
               "which runs on the other model family and checks that the Lean statements say exactly what the claims say. A claim is "
               "`formalized` only when both are confirmed for it.\n")
ONBOARD_BOOTSTRAP = ("This lab was just created by the director in Spider Lab. Their charter for it (identity, initial "
                     "directions, methodology, evidence requirements and publication criteria) is the project overview "
                     "above: build LAB.md from it (name, discipline, objective, stages exactly as given; the evidence "
                     "requirements and publication criteria as the lab's binding rules in its overview). If the repository "
                     "already holds research, inspect it first and register what is there; never change it. Then put your "
                     "proposed initial research plan in the inbox as one decision for the director: the directions (which "
                     "primary, which secondary), each one's first milestones, and the first steps you would queue, with your "
                     "reasons. Queue nothing and start nothing until the director approves it; autonomous operation stays off "
                     "until they turn it on.")


def discipline_words(discipline: str | None) -> dict:
    """The steward's wording for a discipline: `learn`, `lay` and `grad` (STEWARD's placeholders)."""
    d = str(discipline or "").strip()
    if not d or d.lower() in ("math", "maths", "mathematics"):
        return {"learn": "learns the mathematics", "lay": "an educated non-mathematician",
                "grad": "a\n  mathematics graduate outside the field"}  # the line break as the template always had it
    return {"learn": f"learns {d}", "lay": f"an educated reader outside {d}", "grad": "a graduate in a neighbouring field"}


def method_words(methods: list[str]) -> dict:
    """The autopilot brief's check modes and Lean note, for a lab's verification methods (every mode: as before)."""
    formal = "formalization" in methods
    return {"modes": "|".join(methods), "formal": FORMAL_NOTE if formal else "", "fd": ", formalization difficulty" if formal else ""}


class Hub:
    """Fan-out of live events to every connected dashboard (server-sent events)."""

    def __init__(self):
        self.subs: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5000)
        self.subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        self.subs.discard(q)

    def publish(self, msg: dict):
        for q in list(self.subs):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:  # a stalled client: drop it, it reconnects and catches up
                self.subs.discard(q)


class Blocked(Exception):
    """The provider must not take another turn right now (a plan limit, or credits would be spent)."""


def _queue_locked(fn):
    """Queue edits read, change and rewrite the whole queue, from the event loop and from the worker threads the
    stewards' tools run in: one at a time, or one edit can silently overwrite another (2026-11-28 review). Only for
    synchronous code: never hold it across an await."""
    @functools.wraps(fn)
    def locked(self, *a, **k):
        with self._qlock:
            return fn(self, *a, **k)
    return locked


class Manager:
    def __init__(self, cfg: Config, db: DB, hub: Hub, projects, monitor):
        self.cfg, self.db, self.hub, self.projects, self.monitor = cfg, db, hub, projects, monitor
        self.notifier = None  # set by build(): pushes decisions, discoveries and issues to the director's phone
        self.providers: dict = {}
        # follow-ups typed while a session was busy, kept in the database so a restart doesn't drop them (flush_queues)
        self.queues: dict[str, list[dict]] = db.get_state("msg_queue", {}) or {}
        self._boot = secrets.token_hex(4)  # this process: a queued message marked as being sent by another was cut off
        self.pending: dict[str, asyncio.Future] = {}
        self._tasks: set = set()
        self._starting: set[str] = set()  # queued steps being launched right now: a second start is refused
        self._qlock = threading.RLock()  # queue edits, one at a time (see _queue_locked)
        self._start_fails: dict[str, list[float]] = {}  # provider -> recent sessions that never started (_start_failed)
        self._restarted: dict[str, float] = {}  # provider -> when its connection was last restarted for that
        self._feeding: set[str] = set()   # reviewers being sent an update right now
        monitor.manager = self

    def register(self, provider):
        self.providers[provider.name] = provider
        provider.manager = self

    def provider(self, name: str):
        p = self.providers.get(name)
        if p is None:
            raise ValueError(f"unknown provider {name}")
        return p

    def providers_on(self) -> list[str]:
        """The model providers this installation runs sessions on: enabled in config and installed, and for Codex not
        refused at sign-in (no account, or not the ChatGPT plan). Both are recommended (a second family gives independent
        cross-checks and spreads the load); either one works. A provider that is set up but briefly failing still counts:
        the start-trouble hold handles that, as before."""
        on = []
        for name in ("codex", "claude"):
            p = self.providers.get(name)
            with contextlib.suppress(Exception):
                if p is not None and p.status().get("ok"):
                    on.append(name)
        return on

    def default_provider(self, prefer: str) -> tuple[str, str]:
        """A default provider resolved against the ones set up here: `prefer` when it is (or when neither is: its start
        then says why), else the one that is, with a note saying so."""
        on = self.providers_on()
        if prefer in on or not on:
            return prefer, ""
        return on[0], (f"{PROVIDER_NAME.get(prefer, prefer)} isn't set up on this installation, so this runs on "
                       f"{PROVIDER_NAME.get(on[0], on[0])} instead")

    def model_family(self, model: str | None) -> str | None:
        """The provider a model name belongs to (None when it's unknown or empty)."""
        m = str(model or "").strip()
        if not m:
            return None
        if m in self.models("claude") or m.startswith("claude") or m in ("opus", "sonnet", "haiku", "default"):
            return "claude"
        if m in self.models("codex") or m.startswith("gpt"):
            return "codex"
        return None

    def step_runner(self, pid: str, kind: str, qid: str, mode: str = "audit", provider: str | None = None,
                    model: str | None = None) -> dict:
        """Who runs a step, decided in one place for the queue (launch_block) and the launch (lab_investigate,
        lab_check). First the provider and model the step names, else its default: a task on Codex; a check by the
        configured checker (the lab's own, else the platform's `lab_checks`: Fable for audits and derivations), a
        formalization on Codex; a statement audit always by the other family from the formalizer. Then against the
        providers set up here: a default whose provider isn't set up runs on the one that is, with a `note` for its
        history; a model the step names on a provider that isn't set up holds the step (`held`, the reason). With only
        one family set up, an independent check is a `same_family` audit. With both set up this changes nothing."""
        named = self.current_model(str(model or "").strip() or None)
        if kind == "task":
            prov, model = provider or "codex", named
        else:
            d = self.lab_checks(pid, mode)
            prov = provider or d.get("provider") or ("codex" if mode == "formalization" else "claude")
            model = named or (self.current_model(d.get("model") or None) if not provider else None)
            if mode == "statement" and (f := self._formalizer(pid, qid)) and prov == f:  # always by the other family
                prov, model, named = ("claude" if f == "codex" else "codex"), None, None
        out = {"provider": prov, "model": model, "note": "", "same_family": False, "held": None}
        on, name = self.providers_on(), PROVIDER_NAME.get(prov, prov)
        if not on:
            out["held"] = "no model provider is set up on this installation: set up Claude or Codex (python -m mc doctor)"
        elif prov not in on:
            other = PROVIDER_NAME.get(on[0], on[0])
            if named:
                out["held"] = (f"it names {named}, a {name} model, and {name} isn't set up on this installation: set {name} "
                               f"up, or change the step to run on {other}")
            else:
                out.update(provider=on[0], model=None, note=f"{name} isn't set up on this installation, so it runs on {other} instead")
        out["same_family"] = kind == "check" and mode != "formalization" and len(on) == 1
        return out

    # ---- recording and streaming ------------------------------------------------------------
    def emit(self, sid: str, kind: str, data: dict, store: bool = True) -> dict:
        if store:
            e = self.db.add_event(sid, kind, data)
            if kind in ("assistant", "user"):
                self.db.update_session(sid, last=(data.get("text") or "")[:240])
            else:
                self.db.update_session(sid)
        else:
            e = {"id": None, "session": sid, "ts": time.time(), "kind": kind, "data": data}
        self.hub.publish({"type": "event", "event": e})
        if kind == "error" and store and self.notifier and self._error_is_actionable(sid):
            with contextlib.suppress(Exception):  # a push that can't queue never stops the session's own record
                self.notifier.session_error(self.db.session(sid) or {"id": sid})
        return e

    def _error_is_actionable(self, sid: str) -> bool:
        """Whether a session's error is worth a push to the director's phone. Not for a session that runs a queued step:
        Spider Lab resumes or requeues those by itself and hands repeated failures to the steward, and a provider that
        can't start sessions sends its own push (_start_failed). That's routine research failure, not a call to act
        (2026-11-29: the Codex freeze would have sent one push per failed start, overnight). Stewards, the advisor and the
        director's own chats still push."""
        s = self.db.session(sid) or {}
        if s.get("relation") in ("investigation", "verify") and str(s.get("target") or "").startswith("lab:"):
            return not any(sid in [i.get("session"), *(i.get("sessions") or [])] for i in self.db.get_state("work_queue", []))
        return True

    def set_status(self, sid: str, status: str, note: str | None = None, **fields):
        self.db.update_session(sid, status=status, **fields)
        s = self.db.session(sid)
        self.hub.publish({"type": "session", "session": s})
        if note:
            self.emit(sid, "system", {"text": note, "status": status})

    def update(self, sid: str, **fields):
        if "usage" in fields:
            self._ledger(sid, fields["usage"] or {})
        self.db.update_session(sid, **fields)
        self.hub.publish({"type": "session", "session": self.db.session(sid)})

    def _ledger(self, sid: str, new: dict):
        """Record what a usage update adds to a session's token use in the permanent ledger."""
        s = self.db.session(sid) or {}
        old = s.get("usage") or {}
        d = {}
        for k in ("input_tokens", "output_tokens", "turns", "estimate_usd"):
            a, b = float(old.get(k) or 0), float(new.get(k) or 0)
            d[k] = b - a if b >= a else b  # a counter that restarted (a resumed thread) counts from zero
        if not any(d.values()):
            return
        self.db.add_ledger({"ts": time.time(), "session": sid, "project": s.get("project"), "provider": s.get("provider"),
                            "model": s.get("model"), "relation": s.get("relation") or "research", "target": s.get("target"),
                            "kind": "turn", "input": int(d["input_tokens"]), "output": int(d["output_tokens"]),
                            "turns": int(d["turns"]), "usd": round(d["estimate_usd"], 4)})

    # ---- approvals ---------------------------------------------------------------------------
    async def request_approval(self, sid: str, kind: str, title: str, detail: dict) -> dict:
        """Hold the agent until the director answers in the dashboard. Returns {decision, answer}."""
        aid = "A-" + secrets.token_hex(5)
        a = {"id": aid, "session": sid, "ts": time.time(), "kind": kind, "title": title, "detail": detail}
        self.db.add_approval(a)
        fut = asyncio.get_running_loop().create_future()
        self.pending[aid] = fut
        prev = (self.db.session(sid) or {}).get("status")
        self.set_status(sid, "approval")
        self.emit(sid, "approval", {**a, "status": "pending"})
        self.hub.publish({"type": "approvals", "approvals": self.db.approvals()})
        try:
            return await fut
        finally:
            self.pending.pop(aid, None)
            s = self.db.session(sid)
            if s and s["status"] == "approval":
                self.set_status(sid, "running" if prev in LIVE else prev or "running")

    def resolve(self, aid: str, decision: str, answer: str = "") -> dict:
        rows = [a for a in self.db.approvals(None) if a["id"] == aid]
        if not rows:
            raise ValueError(f"no approval {aid}")
        a = rows[0]
        if a["status"] != "pending":
            raise ValueError(f"{aid} is already {a['status']}")
        status = "declined" if decision in ("decline", "deny", "cancel") else "answered" if decision == "answer" else "approved"
        self.db.decide_approval(aid, status, decision + (f": {answer}" if answer else ""))
        self.emit(a["session"], "approval", {**a, "status": status, "decision": decision, "answer": answer})
        fut = self.pending.get(aid)
        if fut and not fut.done():
            fut.set_result({"decision": decision, "answer": answer})
        else:  # the agent is gone (restart, terminated): nothing is waiting
            self.emit(a["session"], "system", {"text": f"{aid} answered, but no agent was waiting for it."})
        self.hub.publish({"type": "approvals", "approvals": self.db.approvals()})
        return {"status": status}

    def cancel_approvals(self, sid: str, why: str):
        for a in self.db.approvals():
            if a["session"] == sid:
                self.db.decide_approval(a["id"], "cancelled", why)
                fut = self.pending.get(a["id"])
                if fut and not fut.done():
                    fut.set_result({"decision": "cancel", "answer": why})
        self.hub.publish({"type": "approvals", "approvals": self.db.approvals()})

    # ---- sessions ----------------------------------------------------------------------------
    async def create(self, provider: str, prompt: str, project: str | None = None, model: str | None = None,
                     repo: str | None = None, title: str | None = None, mode: str | None = None,
                     parent: str | None = None, relation: str | None = None, target: str | None = None,
                     via: dict | None = None, base: str | None = None, check_kind: str | None = None,
                     sid: str | None = None) -> dict:
        p = self.provider(provider)
        if not prompt.strip():
            raise ValueError("a session starts with a message")
        if project and project not in self.cfg.projects:
            raise ValueError(f"unknown project {project}")
        if sid and (not re.fullmatch(r"\d{4}-[0-9a-f]{6}", sid) or self.db.session(sid)):
            raise ValueError(f"session id {sid} is taken or malformed")
        sid = sid or new_sid()
        if repo is None and project:
            repo = self.cfg.projects[project].get("default_repo")
        s = {"id": sid, "provider": provider, "model": model or None, "project": project,
             "title": (title or _title(prompt))[:120], "status": "starting", "repo": repo, "mode": mode,
             "created": time.time(), "updated": time.time(), "parent": parent, "relation": relation,
             "target": target, "archived": 0, **({"check_kind": check_kind} if check_kind else {})}
        self.db.add_session(s)
        self.hub.publish({"type": "session", "session": self.db.session(sid)})
        self.emit(sid, "user", {"text": prompt, "via": via})
        if parent and relation:
            self.emit(parent, "system", {"text": f"{_label(s)} session {sid} started to {relation} this one.",
                                         "link": sid})
        asyncio.create_task(self._start(sid, prompt, base))
        return self.db.session(sid)

    async def _start(self, sid: str, prompt: str, base: str | None):
        s = self.db.session(sid)
        try:
            self.monitor.check(s["provider"])
            if s["provider"] != "manual":
                cwd, branch = await asyncio.to_thread(self.projects.prepare_cwd, s["project"], s["repo"], sid, base)
                self.update(sid, cwd=str(cwd), branch=branch)
                if s.get("repo"):  # the exact commit this attempt starts from (research records, capture 4)
                    head = await asyncio.to_thread(lambda: git(cwd, "rev-parse", "HEAD", check=False, timeout=30).stdout.strip())
                    if head:
                        self.emit(sid, "system", {"text": f"Working tree at {head[:12]} ({branch}).", "start_commit": head})
            await self.provider(s["provider"]).start(self.db.session(sid), prompt)
            self._start_fails.pop(s["provider"], None)  # it started: the provider is healthy
        except Blocked as e:
            self.set_status(sid, "idle", f"Not started: {e}")
        except Exception as e:  # noqa: BLE001 - the dashboard shows why
            traceback.print_exc()
            self.emit(sid, "error", {"text": str(e) or f"{type(e).__name__} while starting"})
            self.set_status(sid, "error")
            if not (self.db.session(sid) or {}).get("ref"):  # the provider never even opened a thread for it
                self._start_failed(s["provider"], str(e) or type(e).__name__)

    # ---- a provider that can't start sessions ------------------------------------------------------
    # 2026-11-28 23:00-23:35: Codex stopped starting sessions. The queue kept launching, each failure cost the step one of
    # its two resumes, and the steps ended blocked. Now failed starts are counted per provider. After START_FAILS of them
    # in START_WINDOW, launches on it wait START_HOLD after the last one, its connection is restarted (at most once every
    # RESTART_GAP), and the director's phone hears about it. A start that never opened a thread doesn't count against
    # the step's resumes (reconcile).
    def _trouble(self) -> tuple[int, float, float, float]:
        """The start-trouble hold's settings: config `start_trouble` (fails, window_minutes, hold_minutes,
        restart_gap_minutes; the Limits panel), else START_FAILS, START_WINDOW, START_HOLD, RESTART_GAP."""
        c = self.cfg.get("start_trouble") or {}
        return (int(c.get("fails") or START_FAILS), 60 * float(c.get("window_minutes") or START_WINDOW / 60),
                60 * float(c.get("hold_minutes") or START_HOLD / 60), 60 * float(c.get("restart_gap_minutes") or RESTART_GAP / 60))

    def gate_value(self, key: str) -> float:
        """A launch gate: `disk_gb` (GB free below which no step starts) or `free_cores` (free cores a CPU-heavy step waits
        for), from config `gates`, else DISK_NEED and CPU_NEED."""
        default = {"disk_gb": DISK_NEED, "free_cores": CPU_NEED}[key]
        v = (self.cfg.get("gates") or {}).get(key)
        return float(default if v is None else v)

    def _start_failed(self, provider: str, why: str):
        now = time.time()
        n_fails, window, hold, gap = self._trouble()
        fails = [t for t in self._start_fails.get(provider, []) if now - t < window] + [now]
        self._start_fails[provider] = fails
        if len(fails) < n_fails or now - self._restarted.get(provider, 0) < gap:
            return
        p = self.providers.get(provider)
        if not hasattr(p, "restart"):
            return
        self._restarted[provider] = now
        name = PROVIDER_NAME.get(provider, provider)
        self._spawn(p.restart(f"{len(fails)} sessions in a row couldn't start: {why[:120]}"))
        if self.notifier:
            with contextlib.suppress(Exception):
                self.notifier.add("issue", f"{name} wasn't starting sessions ({len(fails)} failed starts): Spider Lab "
                                  f"restarted its {name} connection and holds new steps on it for {int(hold // 60)} minutes",
                                  "/#view=usage", key=f"start-trouble:{provider}:{int(now // 3600)}")

    def start_trouble(self, provider: str) -> str | None:
        """Why new steps on a provider wait right now, if its sessions have been failing to start."""
        n_fails, window, hold, _ = self._trouble()
        fails = [t for t in self._start_fails.get(provider, []) if time.time() - t < window]
        if len(fails) >= n_fails and time.time() - fails[-1] < hold:
            return (f"{PROVIDER_NAME.get(provider, provider)} sessions failed to start {len(fails)} times since "
                    f"{_clock(fails[0])}: Spider Lab restarted its connection and tries again at {_clock(fails[-1] + hold)}")
        return None

    # ---- per-lab settings (mc/manage.py writes them; each falls back to the platform setting) ---------------------
    def lab_conf(self, pid: str | None) -> dict:
        return ((self.cfg.projects.get(pid or "") or {}).get("lab") or {}) if pid else {}

    def lab_paused(self, pid: str | None) -> bool:
        """The director paused this lab (or archived it): nothing automatic runs for it: no dispatch, no steward
        nudges or wake-ups, no nudges to its research sessions. A lab created in Spider Lab starts paused."""
        c = self.lab_conf(pid)
        return bool(c.get("paused") or c.get("archived"))

    def lab_methods(self, pid: str | None) -> list[str]:
        """The verification modes this lab uses (config `lab.methods`); every mode when it names none (math and TCG)."""
        m = self.lab_conf(pid).get("methods")
        return [x for x in CHECK_NAMES if x in m] if isinstance(m, list) and m else list(CHECK_NAMES)

    def lab_checks(self, pid: str | None, mode: str) -> dict:
        """Who checks by default in a mode: the lab's own choice (`lab.checks`), else the platform's `lab_checks`."""
        own = (self.lab_conf(pid).get("checks") or {}).get(mode)
        return own or (self.cfg.get("lab_checks") or {}).get(mode) or {}

    async def adopt(self, ref: str, project: str | None = None, title: str | None = None, mode: str | None = None,
                    keep: int = 400) -> dict:
        """Bring a Claude Code chat that exists on this computer into Spider Lab. Its history is
        shown here; the next message resumes the same Claude Code session (same ID, same working
        folder). The chat must not still be running in another Claude Code process."""
        p = self.provider("claude")
        info = await asyncio.to_thread(p.local_session, ref)
        if not info:
            raise ValueError("no Claude Code chat with that ID on this computer")
        for s in self.db.sessions(include_archived=True):
            if s["provider"] == "claude" and s.get("ref") == ref and not s.get("archived"):
                raise ValueError(f"that chat is already in Spider Lab as session {s['id']}")
        if project and project not in self.cfg.projects:
            raise ValueError(f"unknown project {project}")
        events, total = await asyncio.to_thread(p.history, ref, keep)
        sid = time.strftime("%m%d-") + secrets.token_hex(3)
        now = time.time()
        self.db.add_session({"id": sid, "provider": "claude", "model": None, "project": project,
                             "title": (title or info["title"])[:120], "status": "idle", "ref": ref, "cwd": info["cwd"],
                             "branch": info.get("branch"), "mode": mode, "created": now, "updated": now,
                             "relation": "adopted", "archived": 0})
        for kind, data in events:
            self.db.add_event(sid, kind, data, ts=now)
        shown = len(events)
        self.emit(sid, "system", {"text": f"Adopted from Claude Code on this computer ({info['cwd']}). "
                                          f"{'Showing the last ' + str(shown) + ' of ' + str(total) if shown < total else str(total)} "
                                          "messages and tool calls; the full transcript stays in Claude Code. Your next "
                                          "message resumes this same session here, so close it in Claude Code first."})
        last = next((d["text"] for k, d in reversed(events) if k in ("assistant", "user")), "")
        self.update(sid, last=last[:240])
        return self.db.session(sid)

    async def send(self, sid: str, text: str, via: dict | None = None, files: list | None = None, reason: str | None = None) -> dict:
        """A message to a session; `files` are paths the director uploaded for it (upload_dir), listed for the agent to
        read with its own tools. The page shows them as attachments, the agent gets their paths."""
        s = self._get(sid)
        att = self._attachments(sid, files or [])
        if not text.strip() and not att:
            raise ValueError("empty message")
        full = text.strip()
        if att:
            full += ("\n\n" if full else "") + ("The director attached " + ("a file" if len(att) == 1 else f"{len(att)} files")
                     + ", saved on this computer; open them with your file tools (images and PDFs included):\n"
                     + "\n".join(f"- {a['path']} ({_size(a['size'])})" for a in att))
        if reason and reason not in REASONS:
            raise ValueError(f"a reason is one of {', '.join(REASONS)}")
        shown = {"text": text.strip(), "via": via, **({"files": att} if att else {}), **({"reason": reason} if reason and not via else {})}
        p = self.provider(s["provider"])
        held = bool(via) and self.draining()  # Spider Lab's own hand-offs, nudges and wake-ups wait out a deploy's drain
        if held or s["status"] in ("paused", "starting") or (s["status"] in LIVE and not p.can_steer):
            self.queues.setdefault(sid, []).append({"text": full, "via": via, "ts": time.time()})
            self._save_msgs()
            self.emit(sid, "user", {**shown, "queued": True})
            if held:
                self.emit(sid, "system", {"text": "Held for an update: Spider Lab restarts shortly and sends this then."})
            return {"queued": True}
        self.monitor.check(s["provider"])
        self.emit(sid, "user", shown)
        if s["status"] in ("ended", "error"):
            self.set_status(sid, "starting", "Reopened.")
        await p.send(self.db.session(sid), full)
        return {"queued": False}

    # ---- attachments: files the director gives a session ---------------------------------------------
    def upload_dir(self, sid: str) -> Path:
        """Where a session's attachments go: `.mc-uploads` in its working directory, so the agent reads them without
        leaving its workspace (a `.gitignore` of `*` there keeps them out of every commit), else Spider Lab's own
        uploads folder."""
        s = self._get(sid)
        cwd = Path(s.get("cwd") or "")
        d = cwd / ".mc-uploads" if s.get("cwd") and cwd.is_dir() else self.cfg.dir / "uploads" / sid
        d.mkdir(parents=True, exist_ok=True)
        gi = d / ".gitignore"
        if not gi.exists():
            gi.write_text("*\n", encoding="utf-8")
        return d

    def upload_path(self, sid: str, name: str) -> Path:
        """A new file's path in the session's upload folder: the name's last part, plain characters only, never
        overwriting an earlier attachment."""
        base = re.sub(r"[^\w.\- ()]+", "_", Path(str(name or "").replace("\\", "/")).name).strip(" .") or "file"
        stem, ext = (base.rsplit(".", 1) + [""])[:2] if "." in base else (base, "")
        stem, ext = stem[:100], ext[:12]
        d, n = self.upload_dir(sid), 1
        while True:
            p = d / (f"{stem}{'-' + str(n) if n > 1 else ''}{'.' + ext if ext else ''}")
            if not p.exists() and p.name != ".gitignore":
                return p
            n += 1

    def _attachments(self, sid: str, files: list) -> list[dict]:
        """The uploaded files a message names, checked to be this session's own uploads."""
        if not files:
            return []
        if len(files) > MAX_FILES:
            raise ValueError(f"at most {MAX_FILES} files a message")
        d = self.upload_dir(sid).resolve()
        out = []
        for f in files:
            p = Path(str(f)).resolve()
            if p.parent != d or not p.is_file():
                raise ValueError(f"not an upload for this session: {f}")
            out.append({"path": str(p), "name": p.name, "size": p.stat().st_size})
        return out

    def _save_msgs(self):
        self.queues = {k: v for k, v in self.queues.items() if v}
        self.db.set_state("msg_queue", self.queues)

    async def _send_queued(self, s: dict, note: str = "Sending the queued message.") -> bool:
        """Send a session's next queued follow-up if its plan allows. True when it has one (sent now, or held by the
        plan's limit: the rest of the turn's handling waits for it either way); False when nothing is queued."""
        q = self.queues.get(s["id"])
        if not q:
            return False
        if q[0].get("via") and self.draining():
            return True  # Spider Lab's own message: it waits out the deploy's drain (flush_queues sends it after the restart)
        if q[0].get("sending") == self._boot:
            return True  # being sent right now
        try:
            self.monitor.check(s["provider"])
        except Blocked as e:
            self.emit(s["id"], "system", {"text": f"Queued message held: {e}"})
            return True
        # (2026-11-29 review) it stays in the saved queue, marked as being sent, until the provider has it: until then it
        # was taken off first, so a crash during the hand-off lost it. A mark left by an earlier process means a restart
        # cut the hand-off short: it's sent again (it may have arrived once already).
        m = q[0]
        again = bool(m.get("sending"))
        m["sending"] = self._boot
        self._save_msgs()
        self.emit(s["id"], "system", {"text": "Sending again a message a restart cut off mid-delivery (it may have arrived once)."
                                      if again else note})
        try:
            await self.provider(s["provider"]).send(s, m["text"])
        except BaseException:
            m.pop("sending", None)  # not delivered: it stays queued
            self._save_msgs()
            raise
        self.queues[s["id"]] = [x for x in self.queues.get(s["id"]) or [] if x is not m]
        self._save_msgs()
        return True

    async def flush_queues(self):
        """Follow-ups queued before a restart: the sessions are idle now (recover), so send each one's next message."""
        for sid in list(self.queues):
            s = self.db.session(sid)
            if not s or s["status"] in ("ended", "error"):
                self.queues.pop(sid, None)
                self._save_msgs()
            elif s["status"] == "idle" and time.time() - (s.get("updated") or 0) > 60:  # not between a turn and turn_ended
                try:
                    self.monitor.check(s["provider"])
                except Blocked:
                    continue  # the plan's limit: try again later, quietly
                with contextlib.suppress(Exception):
                    await self._send_queued(s, "Sending a message queued before Spider Lab restarted.")

    async def turn_ended(self, sid: str):
        """Providers call this when a turn finishes: send the next queued follow-up, if any; otherwise
        record a verifier's verdict and keep watching reviewers up to date."""
        s = self.db.session(sid)
        if not s or s["status"] == "paused":
            return
        if await self._send_queued(s):
            return
        if s["relation"] == "verify" and str(s.get("target") or "").startswith("lab:"):
            self._lab_check_done(s)
        elif s["relation"] == "investigation" and str(s.get("target") or "").startswith("lab:"):
            self._lab_task_done(s)
        elif s["relation"] == "verify" and s["parent"]:
            self._record_verdict(s)
        # Reviewer work runs as its own task: providers call this from their reader loop, which must keep
        # reading while the reviewer's turn starts. Reviewers never trigger reviewers, so watching can't loop.
        if s["relation"] == "review":
            self._spawn(self._reviewer_replied(s))
        else:
            for r in self.db.sessions():
                if r["relation"] == "review" and sid in ((r.get("watch") or {}).get("targets") or []):
                    self._spawn(self._feed_reviewer(r["id"]))

    def _spawn(self, coro):
        t = asyncio.create_task(coro)
        self._tasks.add(t)

        def done(f):
            self._tasks.discard(f)
            if not f.cancelled() and f.exception():  # a reviewer's trouble must not break what it watches
                traceback.print_exception(f.exception())
        t.add_done_callback(done)

    async def interrupt(self, sid: str):
        s = self._get(sid)
        await self.provider(s["provider"]).interrupt(s)
        self.emit(sid, "system", {"text": "Interrupted by the director."})

    async def pause(self, sid: str):
        s = self._get(sid)
        if s["status"] in LIVE:
            with contextlib.suppress(Exception):
                await self.provider(s["provider"]).interrupt(s)
        self.set_status(sid, "paused", "Paused. Messages you send are held until you resume.")

    async def resume(self, sid: str):
        s = self._get(sid)
        if s["status"] != "paused":
            raise ValueError(f"session is {s['status']}, not paused")
        self.set_status(sid, "idle", "Resumed.")
        await self.turn_ended(sid)

    async def terminate(self, sid: str):
        s = self._get(sid)
        self.cancel_approvals(sid, "session terminated")
        self.queues.pop(sid, None)
        self._save_msgs()
        with contextlib.suppress(Exception):
            await self.provider(s["provider"]).close(s)
        self.set_status(sid, "ended", "Terminated. The history stays; sending a message reopens it.")

    async def paste(self, sid: str, text: str):
        """A manual session's reply, pasted back from the other app."""
        s = self._get(sid)
        if s["provider"] != "manual":
            raise ValueError("only manual sessions take pasted replies")
        if not text.strip():
            raise ValueError("nothing pasted")
        self.provider("manual").paste(s, text)
        self.set_status(sid, "idle")
        await self.turn_ended(sid)

    def archive(self, sid: str, archived: bool = True):
        self._get(sid)
        self.update(sid, archived=1 if archived else 0)

    def rename(self, sid: str, title: str):
        self._get(sid)
        self.update(sid, title=title.strip()[:120])

    # ---- cross-agent moves -------------------------------------------------------------------
    def handoff_text(self, sid: str, event_ids: list[int] | None = None, note: str = "") -> tuple[str, dict]:
        """A message carrying context from one session to another, with where it came from."""
        s = self._get(sid)
        evs = [e for e in self.db.events(sid) if e["kind"] in ("assistant", "user")]
        chosen = [e for e in evs if e["id"] in set(event_ids or [])] or \
            [e for e in evs if e["kind"] == "assistant"][-1:]
        if not chosen:
            raise ValueError("that session has no answer to hand over yet")
        body = "\n\n".join(f"[{e['kind']}] {e['data'].get('text', '')}" for e in chosen)
        proj = self.cfg.projects.get(s["project"] or "", {}).get("name", s["project"] or "no project")
        head = (f"Context handed over from the {_label(s)} session \"{s['title']}\" ({proj}, "
                f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(chosen[-1]['ts']))}). It is another agent's work: "
                "treat its claims as unverified unless you check them.")
        if s.get("branch"):
            head += f" Its working branch: `{s['branch']}` in {s['repo']}."
        text = f"{head}\n\n---\n{body}\n---" + (f"\n\n{note.strip()}" if note.strip() else "")
        return text, {"session": sid, "title": s["title"], "provider": s["provider"], "model": s["model"]}

    async def transfer(self, sid: str, to: str | None = None, event_ids=None, note: str = "",
                       new: dict | None = None) -> dict:
        text, via = self.handoff_text(sid, event_ids, note)
        if to:
            r = await self.send(to, text, via=via)
            self.emit(sid, "handoff", {"to": to, "text": f"Handed over to session {to}."})
            return {"session": to, **r}
        new = new or {}
        s = self._get(sid)
        t = await self.create(new.get("provider", "codex"), text, project=new.get("project") or s["project"],
                              model=new.get("model"), repo=new.get("repo") or s["repo"], parent=sid, relation="continue",
                              title=new.get("title") or f"Continued: {s['title']}", via=via, target=new.get("target"),
                              base=s.get("branch") if (new.get("repo") or s["repo"]) == s["repo"] else None)
        self.emit(sid, "handoff", {"to": t["id"], "text": f"Handed over to new session {t['id']}."})
        return {"session": t["id"]}

    async def verify(self, sid: str, provider: str, model: str | None = None, focus: str = "",
                     event_ids=None, target: str | None = None) -> dict:
        """Ask a different agent to check this session's result independently."""
        s = self._get(sid)
        text, via = self.handoff_text(sid, event_ids)
        prompt = (
            "You are independently verifying another AI agent's work for the research director. Do not trust its "
            "claims or its reasoning: re-derive what can be derived, re-run what can be run (in your own working "
            "directory; its branch is named below if it has one), and check statements against their sources. "
            "Read its branch's diff if there is one.\n\n"
            "Report: every claim you checked and how; every error, gap or unsupported step you found; what you "
            "could not check. Keep proofs and computations separate from opinions.\n\n"
            "End your final message with exactly one line: `VERDICT: confirmed`, `VERDICT: problems found`, or "
            "`VERDICT: inconclusive`.\n\n" + text + (f"\n\nThe director asks you to focus on: {focus.strip()}" if focus.strip() else ""))
        t = await self.create(provider, prompt, project=s["project"], model=model, repo=s["repo"], parent=sid,
                              relation="verify", title=f"Verify: {s['title']}", via=via, target=target,
                              base=s.get("branch"))
        self.update(sid, verdict="pending")
        return {"session": t["id"]}

    # ---- research labs -------------------------------------------------------------------------
    def steward_of(self, pid: str, live: bool = True) -> dict | None:
        """The session acting as a lab's steward: the one the lab names in its config (`"lab": {"steward_session":
        "<id>"}`, e.g. a lab's main chat keeping its own registry), else the lab's steward session."""
        named = ((self.cfg.projects.get(pid) or {}).get("lab") or {}).get("steward_session")
        x = self.db.session(named) if named else None
        if x:
            return x
        return next((x for x in self.db.sessions() if x["relation"] == "steward" and x["project"] == pid
                     and (not live or x["status"] != "ended")), None)

    def publish_conf(self, pid: str) -> dict:
        """Where a lab's results go public: its own `lab.publish` (`repo` on GitHub, or `url`, and `branch`; its
        settings), else the platform's `publish`."""
        return self.lab_conf(pid).get("publish") or self.cfg.get("publish") or {}

    def _publishing(self) -> asyncio.Lock:
        if not hasattr(self, "_publish_lock"):
            self._publish_lock = asyncio.Lock()
        return self._publish_lock

    def _publish_work(self, pid: str, pc: dict) -> Path:
        """The local clone of a publication destination (one per destination; the platform's keeps its old name)."""
        own = bool(self.lab_conf(pid).get("publish"))
        name = str(pc["repo"]).replace("/", "-") if pc.get("repo") else (f"public-{pid}" if own else "public")
        return self.cfg.path("publish") / name

    async def publish(self, pid: str, labs, slug: str, authors_ok: bool, manifest: str | None = None) -> dict:
        """The director publishes a ready result to the lab's public repository (publish_conf): its public text, claims
        and files go to `<lab>/<date>-<slug>/` in one commit, pushed. Only ever from the director's click, with the gate
        checked again here; the steward is told to record the link."""
        pc = self.publish_conf(pid)
        url = pc.get("url") or (f"https://github.com/{pc['repo']}.git" if pc.get("repo") else "")
        if not url:
            raise ValueError("no public repository yet: set one in the lab's settings, or `publish.repo` in Spider Lab's config")
        if not authors_ok:
            raise ValueError("confirm that the authors have been told, or that it isn't needed")
        d = await asyncio.to_thread(labs.read, pid)
        pub = next((p for p in d.get("publications") or [] if p["slug"] == slug), None)
        if not pub:
            raise ValueError(f"no publication `{slug}` in the registry")
        if pub["gate"]:
            raise ValueError("not ready to publish: " + "; ".join(pub["gate"]))
        if manifest is not None and manifest != pub.get("manifest"):
            raise ValueError("what would go public changed since the dialog showed it: reopen it and read it again")
        push = None  # (owner, repo, tag, branch) when Publish pushes and tags the release first
        if (rel := parse_release(pub.get("release"))) and str(pub.get("kind", "result")).lower() in ("result", "note"):
            # the gate read GitHub's answer from a while ago: ask again now (a tag pushed or deleted, a branch moved)
            key = (*rel, str(pub.get("release_branch") or "main"))
            ans = await asyncio.to_thread(labs.releases.check_now, key)
            if lines := release_gate(pub, lambda _k: ans, pub.get("release_tree_info"), bool((d.get("spec") or {}).get("require_formal"))):
                raise ValueError("not ready to publish: " + "; ".join(lines))
            push = key if ans.get("tag") is False else None
            same = [r for r in self.cfg.repos.values() if f"github.com/{rel[0]}/{rel[1]}".lower() in str(r.get("url", "")).lower().removesuffix(".git")]
            if same or f"{rel[0]}/{rel[1]}".lower() == str(pc.get("repo") or "").lower():
                raise ValueError(f"{rel[0]}/{rel[1]} is a lab's research repository or the publication index: a release goes to "
                                 "the result's own repository")
        if pc.get("repo") and await asyncio.to_thread(github_public, str(pc["repo"])) is False:
            raise ValueError(f"{pc['repo']} isn't public on GitHub, so nobody would see it there: make the repository "
                             "public on GitHub first")
        private = [str(x) for x in ((d.get("lab") or {}).get("private") or [])]
        if ((pc.get("repo") and any(str(pc["repo"]).lower() in str(r.get("url", "")).lower() for r in self.cfg.repos.values()))
                or any(_same_url(url, r.get("url")) for r in self.cfg.repos.values())):
            raise ValueError("the publication repository is one of the labs' research repositories: refusing to publish into it")
        s, branch, date = d["spec"], pc.get("branch", "main"), time.strftime("%Y-%m-%d")
        name = (d.get("lab") or {}).get("name", pid)
        work, clone = self._publish_work(pid, pc), self.cfg.dir / "repos" / s["repo"]
        if clash := file_clashes(pub.get("files") or []):  # (the gate says so first; this is the backstop)
            raise ValueError(clash)

        who = pc.get("author") or {}

        def run():
            if not (work / ".git").exists():
                git(work.parent, "clone", "-q", url, str(work))
            git(work, "fetch", "-q", "origin")
            have = git(work, "rev-parse", "--verify", "--quiet", f"origin/{branch}", check=False).returncode == 0
            git(work, "checkout", "-q", "-B", branch, *([f"origin/{branch}"] if have else []))
            # every attempt starts from the public branch exactly: nothing a failed attempt left behind rides along
            if have:
                git(work, "reset", "-q", "--hard")
            git(work, "clean", "-q", "-fdx")
            # publishing it again (a corrected version, or a retry after a crash past the push) updates its own folder
            # instead of adding a second dated one, and leaves nothing of the earlier version behind
            have_own = _own_folders(work / pid, slug)
            folder = f"{pid}/{have_own[0].name}" if have_own else f"{pid}/{date}-{slug}"
            dest = work / folder
            if dest.is_dir():
                git(work, "rm", "-r", "-q", "--ignore-unmatch", folder)
                shutil.rmtree(dest, ignore_errors=True)
            dest.mkdir(parents=True, exist_ok=True)
            for f in pub.get("files") or []:  # exactly the blobs the gate and the leak scan read (labs.file_blobs)
                blob = (pub.get("file_blobs") or {}).get(str(f))
                data = blob_bytes(clone, blob) if blob else None
                if data is None:
                    raise ValueError(f"{f} isn't the file the checks passed: refresh the lab and publish again")
                (dest / Path(str(f)).name).write_bytes(data)
            readme = public_readme(pub, name, date)
            line = f"- {date}: [{pub.get('title') or slug}]({folder}/) ({name})"
            leaks = leak_scan(readme + "\n" + line, private)  # the rendered text, as it would go out
            if leaks:
                raise ValueError("the public README would leak: " + "; ".join(leaks))
            (dest / "README.md").write_text(readme, encoding="utf-8")
            index = work / "README.md"
            head = index.read_text(encoding="utf-8") if index.exists() else "# Research notes\n\nResults from our labs, each with how it was checked.\n"
            head = "".join(x for x in head.splitlines(True) if f"]({folder}/)" not in x)  # its earlier line, if any
            index.write_text(head.rstrip() + f"\n{line}\n", encoding="utf-8")
            # the public identity (a GitHub noreply), never the machine's git email
            commit_paths(work, [folder, "README.md"], f"Publish: {pub.get('title') or slug}", ident=who or None)
            git(work, "push", "-q", "origin", f"HEAD:{branch}")
            return folder
        released = None
        async with self._publishing():  # one publish or withdrawal at a time: they share the publishing checkouts
            if push:  # the release first: the index entry links it, so it must exist before the entry does
                commit = await asyncio.to_thread(self._push_release, pid, d, pub, push)
                released = {"repo": f"{push[0]}/{push[1]}", "tag": push[2], "commit": commit,
                            "url": f"https://github.com/{push[0]}/{push[1]}/releases/tag/{push[2]}",
                            "doi_page": f"https://github.com/{push[0]}/{push[1]}/releases/new?tag={push[2]}"}
                with contextlib.suppress(Exception):  # the Lab page then shows it released, not "will push"
                    await asyncio.to_thread(labs.releases.check_now, push)
            folder = await asyncio.to_thread(run)
        link = f"https://github.com/{pc['repo']}/tree/{branch}/{folder}" if pc.get("repo") else f"{url}#{folder}"
        if st := self.steward_of(pid, live=False):
            rel_note = (f" Spider Lab pushed its release to {released['repo']} ({push[3]} at {commit[:12]}) and tagged it "
                        f"{released['tag']}: {released['url']}. For a DOI, the director creates the GitHub release from that tag "
                        "(Zenodo archives releases)." if released else "")
            self._spawn(self.send(st["id"], f"The director published “{pub.get('title') or slug}” at {link} on {date}.{rel_note} Record it in "
                                            f"{s['path']}/publications/{slug}.md: `status: published` and `url: {link}`. The director posts "
                                            "about it themselves; keep its `## Post` text accurate."))
        return {"url": link, "folder": folder, "release": released}

    def _push_release(self, pid: str, d: dict, pub: dict, key: tuple) -> str:
        """Publish's release step: the staged `release_tree` goes to the result's own repository as one commit on its
        branch, on top of `release_base` (nothing for an empty repository), tagged. The commit holds exactly the blobs
        the gate scanned: each is written with --no-filters and must hash to the same id, and the tree is built from
        them alone with git plumbing (no working tree, so no line-ending or attribute filter touches a byte). The
        author is the configured public identity (`publish.author`). Returns the tagged commit."""
        owner, repo, tag, branch = key
        pc = self.publish_conf(pid)
        who = pc.get("author") or {}
        if not (str(who.get("name") or "").strip() and str(who.get("email") or "").strip()):
            raise ValueError("Spider Lab's config needs `publish.author` (a name and a GitHub noreply email) before Publish "
                             "pushes a release")
        files = (pub.get("release_tree_info") or {}).get("files") or {}
        if not files:
            raise ValueError("the record's `release_tree` has no files")
        url = str(pc.get("release_url") or "https://github.com/{owner}/{repo}.git").format(owner=owner, repo=repo)
        clone = self.cfg.dir / "repos" / d["spec"]["repo"]
        work = self.cfg.path("publish") / f"release-{owner}-{repo}.git"
        env = {**os.environ, "GIT_AUTHOR_NAME": str(who["name"]), "GIT_AUTHOR_EMAIL": str(who["email"]),
               "GIT_COMMITTER_NAME": str(who["name"]), "GIT_COMMITTER_EMAIL": str(who["email"]), "GIT_TERMINAL_PROMPT": "0"}

        def g(*args, data: bytes | None = None, extra: dict | None = None, check: bool = True) -> str:
            r = subprocess.run(["git", *args], cwd=str(work), input=data, capture_output=True, env={**env, **(extra or {})}, timeout=600)
            if check and r.returncode:
                raise RuntimeError(f"git {args[0]} failed for {owner}/{repo}: {r.stderr.decode(errors='replace').strip()[:300]}")
            return r.stdout.decode(errors="replace").strip()
        if not (work / "HEAD").exists():
            work.parent.mkdir(parents=True, exist_ok=True)
            git(work.parent, "clone", "-q", "--bare", url, str(work))
        g("fetch", "-q", "--prune", "origin", "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*")
        if g("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}", check=False):
            raise ValueError(f"{owner}/{repo} already has tag {tag}: refresh the Lab page, and Publish then links it")
        lines = []
        for rel_path, (mode, sha) in sorted(files.items()):
            data = blob_bytes(clone, sha)
            if data is None or g("hash-object", "-w", "--no-filters", "--stdin", data=data) != sha:
                raise ValueError(f"release tree: {rel_path} isn't the file the checks passed: refresh the lab and publish again")
            lines.append(f"{mode} {sha}\t{rel_path}")
        index = work / "spiderlab-release.index"
        index.unlink(missing_ok=True)
        try:
            g("update-index", "--add", "--index-info", data=("\n".join(lines) + "\n").encode(), extra={"GIT_INDEX_FILE": str(index)})
            tree = g("write-tree", extra={"GIT_INDEX_FILE": str(index)})
        finally:
            index.unlink(missing_ok=True)
        # (no ^{commit}/^{tree} revision syntax: an MSYS git on PATH strips the braces)
        head = g("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).lower()
        head_tree, parents = (g("log", "-1", "--format=%T %P", head).split(" ", 1) + [""])[:2] if head else ("", "")
        base = str(pub.get("release_base") or "").strip().lower()
        title = str(pub.get("title") or pub.get("slug"))
        if head and len(base) >= 7 and head.startswith(base):
            commit = head if head_tree == tree else g("commit-tree", tree, "-p", head, "-m", f"Release {tag}: {title}")
        elif head and head_tree == tree and (not parents.strip() if not base else
                                             (len(base) >= 7 and parents.strip().lower().startswith(base) and " " not in parents.strip())):
            commit = head  # a retry after the branch went out and the tag didn't: the branch holds exactly this release (labs.finished_push)
        elif head:
            raise ValueError(f"{owner}/{repo} {branch} is at {head[:12]}, not {base[:12] or 'the commit in release_base'} where "
                             "the release was staged: restage it on the current branch")
        elif base:
            raise ValueError(f"{owner}/{repo} has no {branch} branch, but the release was staged on {base[:12]}")
        else:
            commit = g("commit-tree", tree, "-m", f"Release {tag}: {title}")
        g("tag", "-a", tag, commit, "-m", f"{title} ({tag})")
        try:
            if commit != head:
                g("push", "-q", "origin", f"{commit}:refs/heads/{branch}")
            g("push", "-q", "origin", f"refs/tags/{tag}")
        except Exception:
            g("tag", "-d", tag, check=False)  # the next attempt starts from what GitHub has, not a tag only made here
            raise
        g("update-ref", f"refs/heads/{branch}", commit)
        return commit

    async def withdraw(self, pid: str, labs, slug: str) -> dict:
        """Take a published result down: its folder leaves the public repository in one commit (git history keeps the old
        version; scrubbing that is a separate, manual step), and the steward is told to record the withdrawal."""
        pc = self.publish_conf(pid)
        url = pc.get("url") or (f"https://github.com/{pc['repo']}.git" if pc.get("repo") else "")
        if not url:
            raise ValueError("no public repository is configured")
        branch, work = pc.get("branch", "main"), self._publish_work(pid, pc)

        def run():
            if not (work / ".git").exists():
                git(work.parent, "clone", "-q", url, str(work))
            git(work, "fetch", "-q", "origin")
            git(work, "checkout", "-q", "-B", branch, f"origin/{branch}")
            git(work, "reset", "-q", "--hard")
            git(work, "clean", "-q", "-fdx")
            gone = _own_folders(work / pid, slug)
            if not gone:
                raise ValueError(f"`{slug}` isn't in the public repository")
            for p in gone:
                git(work, "rm", "-r", "-q", str(p.relative_to(work)).replace("\\", "/"))
            index = work / "README.md"
            if index.exists():
                index.write_text("".join(x for x in index.read_text(encoding="utf-8").splitlines(True)
                                         if not any(f"({g.relative_to(work).as_posix()}/)" in x for g in gone)), encoding="utf-8")
            commit_paths(work, [g.relative_to(work).as_posix() for g in gone] + ["README.md"], f"Withdraw: {slug}",
                         ident=pc.get("author") or None)
            git(work, "push", "-q", "origin", f"HEAD:{branch}")
            return [g.relative_to(work).as_posix() for g in gone]
        async with self._publishing():
            folders = await asyncio.to_thread(run)
        s = labs.spec(pid) or {}
        if st := self.steward_of(pid, live=False):
            self._spawn(self.send(st["id"], f"The director withdrew the publication `{slug}` from the public repository ({', '.join(folders)}). "
                                            f"Record `status: withdrawn` in {s.get('path', 'lab')}/publications/{slug}.md with today's date and keep the record."))
        return {"withdrawn": folders}

    # ---- the director's advisor (mc/advisor.py) -------------------------------------------------
    def advisor_sessions(self) -> list[dict]:
        return [s for s in self.db.sessions(include_archived=True) if s.get("relation") == "advisor"]

    async def ask_advisor(self, text: str, session: str | None = None, new: bool = False) -> dict:
        """The director's message to his advisor, from his browser only (web.py): it goes to the conversation he has
        open, or starts a new one (Claude, `advisor.model` in config, default opus). Marked as his, which is what lets
        the advisor relay his words (advisor.director_last); a message from anywhere else can't."""
        if not text.strip():
            raise ValueError("write a question first")
        via = {"director": True}
        s = self.db.session(session) if session and not new else None
        if s and s.get("relation") != "advisor":
            raise ValueError("that isn't an advisor conversation")
        if s and s["status"] != "ended":
            await self.send(s["id"], text, via=via)
            return self.db.session(s["id"])
        # Claude by default (`advisor.provider` can name either); when only Codex is set up, a read-only Codex thread with
        # the advisor's tools as dynamic tools (providers/codex.py). The relay rule is the same on both.
        adv = self.cfg.get("advisor") or {}
        want = adv.get("provider") if adv.get("provider") in ("claude", "codex") else "claude"
        provider, note = self.default_provider(want)
        model = adv.get("model") or ("opus" if provider == "claude" else None)
        if self.model_family(model) not in (None, provider):
            model = None  # `advisor.model` names the other family's model: this one runs its own default
        r = await self.create(provider, text, title="Advisor: " + _title(text), model=model, relation="advisor",
                              via=via, mode="default" if provider == "claude" else "read-only")
        if note:
            self.emit(r["id"], "system", {"text": f"The advisor: {note} (read-only, the same tools).", "provider_note": note})
        return r

    async def start_steward(self, pid: str, labs, provider: str | None = None, model: str | None = None) -> dict:
        """Start the lab's steward: the agent that keeps the lab registry (see mc/labs.py) true to the
        repository, writes the weekly briefing, and files the director's decisions. One per lab."""
        s = labs.spec(pid)
        if not s:
            raise ValueError("this project has no repository for a lab")
        if x := self.steward_of(pid):
            return {"session": x["id"], "existing": True}
        lab = labs.read(pid)
        own = self.lab_conf(pid)
        prompt = (STEWARD.format(format=LAB_FORMAT, workflow=steward_workflow(s), **discipline_words(own.get("discipline")), **s) + "\n\n"
                  + (STEWARD_REFRESH if lab["available"] else STEWARD_BOOTSTRAP + ("\n\n" + ONBOARD_BOOTSTRAP if own.get("onboarded") else "")))
        note = ""
        if not provider:  # Claude by default, else the provider that is set up here
            provider, note = self.default_provider("claude")
        r = await self.create(provider, prompt, project=pid, model=model, repo=s["repo"], title=f"Lab steward: {s['name']}",
                              relation="steward", mode="auto" if provider == "claude" else None)
        if note:
            self.emit(r["id"], "system", {"text": f"The steward: {note}.", "provider_note": note})
        self.add_wake(r["id"], STEWARD_DAILY.format(**s), every=10080, digest_project=pid)
        return {"session": r["id"]}

    async def decide(self, pid: str, labs, title: str, answer: str) -> dict:
        """The director's answer to an inbox item goes to the steward, which records and routes it."""
        if not answer.strip():
            raise ValueError("write the decision first")
        s = labs.spec(pid) or {}
        st = self.steward_of(pid, live=False)
        if not st:
            raise ValueError("this lab has no steward to record the decision: start one first")
        waits = [i for i in self.queue(pid) if i.get("decision") and i["status"] in WAITING + ("blocked",)
                 and _inbox_match({"inbox": [{"status": "open", "title": title}]}, i["decision"])]
        text = (f"The director decided on the inbox item “{title}”:\n\n{answer.strip()}\n\nRecord it in "
                f"{s.get('path', 'lab')}/inbox.md (mark it decided with today's date and the decision; if the director defers it, keep it open with a dated note instead), route it to whoever "
                "needs it the way this lab coordinates, push, and confirm in one line. Keep the reasoning with the decision: "
                "later questions it settles are answered by it, not asked again.")
        if waits:
            text += ("\n\nThese queued steps wait on this decision and start by themselves once you mark it decided; if the "
                     "decision changes what they should do, change them first (resolve_step superseded, then queue the new "
                     "step): " + "; ".join(f"step {i['id']} ({i['question']}: {_title(i['text'])})" for i in waits) + ".")
        await self.send(st["id"], text, via={"decision": title})
        return {"session": st["id"]}

    async def clarify(self, pid: str, labs, title: str, note: str = "") -> dict:
        """The director can't answer an inbox item as written: the steward rewrites its brief so the choice and the
        recommendation are plain. The item stays open."""
        s = labs.spec(pid) or {}
        st = self.steward_of(pid, live=False)
        if not st:
            raise ValueError("this lab has no steward to ask: start one first")
        text = (f"The director can't answer the inbox item “{title}” as written"
                + (f". What's unclear to them:\n\n{note.strip()}\n\n" if note.strip() else ". ")
                + f"Rewrite its brief in {s.get('path', 'lab')}/inbox.md so the choice is plain: exactly what is being asked; "
                "what approving would do and what rejecting would do; if it isn't a yes-or-no choice, the options side by "
                "side; and the one you recommend and why, in plain language. Keep it open, push, and confirm in one line.")
        await self.send(st["id"], text, via={"clarify": title})
        return {"session": st["id"]}

    async def lab_check(self, pid: str, labs, qid: str, kind: str = "audit", provider: str | None = None,
                        model: str | None = None, focus: str = "", sid: str | None = None) -> dict:
        """An independent check of one question's claims, in one of three modes that are different evidence and
        are never conflated: blind derivation (statement and background only, no proof), adversarial audit (the
        proof, attacked), evidence reproduction (artifacts re-run). Never the authors' conversations. The verdict,
        with its mode, goes to the steward to record."""
        lab = labs.read(pid)
        q = next((x for x in lab.get("questions") or [] if str(x.get("id")) == qid), None)
        if not q:
            raise ValueError(f"no question {qid} in the lab's registry")
        s, sec = labs.spec(pid), q.get("sections") or {}
        ev = q.get("evidence") or []
        evidence = "\n".join(f"- {e}" for e in ([ev] if isinstance(ev, str) else ev)) or "- (none listed)"
        kind = {"proof": "audit", "trace": "reproduction"}.get(kind, kind)
        if kind not in CHECK_NAMES:
            raise ValueError("the check is a derivation, an audit, a reproduction, a formalization or a statement audit")
        if kind not in self.lab_methods(pid):
            raise ValueError(f"this lab doesn't use {CHECK_NAMES[kind].lower()} checks (its settings name its verification methods)")
        # the configured checker for this mode (Fable for audits and derivations), the lab's own first; a statement audit
        # always by the other family from the formalizer; resolved against the providers set up here (step_runner)
        run = self.step_runner(pid, "check", qid, kind, provider, model)
        if run["held"]:
            raise ValueError(run["held"])
        provider, model, same = run["provider"], run["model"], run["same_family"]
        claims = sec.get("Claims") or "(the registry lists no separate claims: use the statement)"
        gloss = {str(g.get("term")).lower(): g for g in lab.get("glossary") or []}
        defs = "\n".join(f"- {t}: {(gloss[str(t).lower()].get('sections') or {}).get('Definition', '')}" for t in q.get("terms") or []
                         if str(t).lower() in gloss)
        background = "\n\n".join(x for x in (defs, sec.get("Established before us"), sec.get("Prerequisites")) if x) or "(none recorded)"
        prompt = LAB_CHECK[kind].format(lab=s["name"], qid=qid, qmod=re.sub(r"\W", "", qid), lib=self._lean_lib(s), title=q.get("title", ""), standing=q.get("standing") or "unknown",
                                        statement=sec.get("Statement") or "(not stated)", claims=claims, background=background,
                                        results="\n\n".join(x for x in (sec.get("Our results"), sec.get("Technical")) if x) or "(none recorded)",
                                        evidence=evidence)
        if same:
            prompt += "\n\n" + SAME_FAMILY_NOTE
        if focus.strip():
            prompt += f"\n\nThe director asks you to focus on: {focus.strip()}"
        # A derivation gets an empty workspace, not a copy of the repository where the manuscripts sit. (Still
        # honour-based: an agent could read other files on this machine; its brief says not to.)
        blind = kind == "derivation"
        r = await self.create(provider, prompt, project=pid, model=model, repo="" if blind else s["repo"], relation="verify",
                              title=_check_title(CHECK_NAMES[kind], qid, focus, same), target=f"lab:{pid}:{qid}",
                              base=None if blind else s["base"], mode="auto" if provider == "claude" else None, check_kind=kind,
                              sid=sid)
        if run["note"]:
            self.emit(r["id"], "system", {"text": run["note"] + ".", "provider_note": run["note"]})
        return {"session": r["id"], "runner": run}

    async def lab_investigate(self, pid: str, labs, qid: str, provider: str | None = None, model: str | None = None,
                              task: str = "", sid: str | None = None) -> dict:
        """Research work starts from a question: the session is linked to it and briefed from the registry, so
        the steward and the director see the work under the question it serves."""
        if not task.strip():
            raise ValueError("say what the investigation should do")
        lab = labs.read(pid)
        q = next((x for x in lab.get("questions") or [] if str(x.get("id")) == qid), None)
        if not q:
            raise ValueError(f"no question {qid} in the lab's registry")
        run = self.step_runner(pid, "task", qid, "audit", provider, model)  # Codex by default, else what's set up here
        if run["held"]:
            raise ValueError(run["held"])
        provider, model = run["provider"], run["model"]
        s, sec = labs.spec(pid), q.get("sections") or {}
        ev = q.get("evidence") or []
        brief = (f"This investigation belongs to {qid}, {q.get('title', '')}, in {s['name']}.\n\n"
                 f"Statement:\n{sec.get('Statement') or '(not stated)'}\n\n"
                 f"Where it stands: stage {q.get('stage') or '?'}, standing {q.get('standing') or '?'}; next milestone: "
                 f"{q.get('next_milestone') or '?'}; current obstacle: {q.get('obstacle') or '?'}.\n\n"
                 f"Milestones:\n{sec.get('Milestones') or '(none listed)'}\n\n"
                 f"Claims so far:\n{sec.get('Claims') or '(none listed)'}\n\nOpen obligations:\n{sec.get('Obligations') or '(none listed)'}\n\n"
                 f"Evidence so far:\n" + ("\n".join(f"- {e}" for e in ([ev] if isinstance(ev, str) else ev)) or "- (none listed)") + "\n\n"
                 "Report what you establish with its evidence (files, commits, commands), mark what is conjecture, and keep "
                 "failed approaches: the lab steward records your results under this question. This is one task toward "
                 "a milestone: stay within it and hand back when it is done.\n\n"
                 f"# The director's task\n{task.strip()}")
        r = await self.create(provider, brief, project=pid, model=model, repo=s["repo"], title=f"{qid}: {_title(task)}"[:120],
                              relation="investigation", target=f"lab:{pid}:{qid}", base=s["base"],
                              mode="auto" if provider == "claude" else None, sid=sid)
        if run["note"]:
            self.emit(r["id"], "system", {"text": run["note"] + ".", "provider_note": run["note"]})
        return {"session": r["id"], "runner": run}

    def _lean_lib(self, spec: dict) -> str:
        """The lab repository's Lean library, from `lean/lakefile.toml` on its base branch ("Lab" when there is none)."""
        r = subprocess.run(["git", "show", f"origin/{spec['base']}:lean/lakefile.toml"], cwd=str(self.cfg.dir / "repos" / spec["repo"]),
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        m = re.search(r'\[\[lean_lib\]\]\s*name\s*=\s*"([^"]+)"', r.stdout or "") or re.search(r'(?m)^name\s*=\s*"([^"]+)"', r.stdout or "")
        return m.group(1) if r.returncode == 0 and m else "Lab"

    def _formalizer(self, pid: str, qid: str) -> str | None:
        """The provider of the latest formalization of a question: its statement audit runs on the other family."""
        hits = [x for x in self.db.sessions(include_archived=True) if x.get("target") == f"lab:{pid}:{qid}"
                and x.get("relation") == "verify" and str(x.get("title") or "").startswith(CHECK_NAMES["formalization"])]
        return max(hits, key=lambda x: x.get("created") or 0)["provider"] if hits else None

    def _lab_check_done(self, s: dict):
        """A lab check ended: hand its verdict and report to the lab's steward to record under the question. A
        formalization's verdict is Spider Lab's kernel check of its worktree, not what the agent says.
        A check whose turn ended while it waits on a job of its own (a background task, a one-time wake-up rule) hasn't
        handed back: it does when that later turn ends, as an investigation does. On 2026-11-29 a Q-041 formalization
        ran its own Lean coverage stages for hours, setting a wake-up and ending its turn each time: every turn end
        started a clean-build kernel check (up to three tries) that competed with its own build, mostly ran out of
        memory or time, and handed the steward a verdict: 18 checks and 15 hand-offs between 03:50 and 10:30."""
        if s.get("bg") or any(not w.get("every") for w in s.get("wake") or []):
            return  # waiting on its own job; a check that then goes quiet is caught by reconcile
        _, pid, qid = s["target"].split(":", 2)
        last = self.db.recent_events(s["id"], 0, 1, ("assistant",))
        report = (last[0]["data"].get("text") or "") if last else ""
        if check_kind(s) == "formalization":
            self.update(s["id"], verdict="pending")
            self.emit(s["id"], "system", {"text": f"{self.KERNEL_START} (clean build, #print axioms)."})
            self._spawn(self._formal_done(s, pid, qid, report))
            return
        self._record_check(s, pid, qid, verdict_of(report), report)

    KERNEL_START = "Spider Lab is kernel-checking this worktree's formalizations"

    def resume_kernel_checks(self) -> list[str]:
        """Kernel checks a restart cut off. The check runs in the server's process, so a restart in its few minutes
        (2026-11-28: a deploy 90 s in) left the formalization's verdict "pending" for good and its hand-back unsent.
        At start-up, run each again: the verdict and the hand-back to the steward follow as usual."""
        out = []
        for s in self.db.sessions(include_archived=True):
            if (s.get("verdict") != "pending" or s.get("relation") != "verify" or s.get("status") in LIVE or not s.get("target")
                    or check_kind(s) != "formalization"):
                continue
            tail = self.db.recent_events(s["id"], 0, 40, ("system", "verdict"))
            started = [e for e in tail if e["kind"] == "system" and (e["data"].get("text") or "").startswith(self.KERNEL_START)]
            if not started or any(e["kind"] == "verdict" and e["id"] > started[-1]["id"] for e in tail):
                continue
            _, pid, qid = s["target"].split(":", 2)
            last = self.db.recent_events(s["id"], 0, 1, ("assistant",))
            report = (last[0]["data"].get("text") or "") if last else ""
            self.emit(s["id"], "system", {"text": "Spider Lab restarted during this kernel check: running it again."})
            self._spawn(self._formal_done(s, pid, qid, report))
            out.append(s["id"])
        return out

    KERNEL_RETRY = (240, 900)  # seconds before each retry of a kernel check that ran out of memory or time

    async def _formal_done(self, s: dict, pid: str, qid: str, report: str):
        """Run the kernel check, one at a time across labs (each is a clean build that maps much of Mathlib into memory;
        several at once ran the PC out of commit charge on 2026-11-28). A build that stops for want of memory or time
        is retried, and if it still can't finish the verdict is inconclusive, never "problems found": it says nothing
        about the proofs."""
        if not hasattr(self, "_kernel_lock"):
            self._kernel_lock = asyncio.Lock()
        for wait in (0, *self.KERNEL_RETRY):
            if wait:
                self.emit(s["id"], "system", {"text": f"The kernel check ran out of memory or time; Spider Lab tries again in {wait // 60} min."})
                await asyncio.sleep(wait)
            async with self._kernel_lock:
                res = await asyncio.to_thread(self.kernel_check, s, pid)
            if not res.get("resource"):
                break
        # The worktree holds every question's theorems (a branch carries the ones merged before it): only this question's
        # own registered theorems can confirm its formalization. None of them means nothing was formalized for it.
        own = [e for e in res.get("entries") or [] if str(e.get("claim") or "").partition(":")[0].strip() == qid]
        verdict = ("inconclusive" if not res["entries"] or res.get("resource") else "problems found" if not res["ok"]
                   else "confirmed" if own and not res.get("lean_dirty") else "inconclusive")
        text = (f"Spider Lab committed the formalization's lean/ files first ({res['committed']}).\n" if res.get("committed") else "") \
            + formal.summary(res) + ("" if own or not res["entries"] or res.get("resource") else
                                     f"\nNone of the theorems it checked is registered for {qid} (lean/formal-claims.json), so "
                                     f"nothing was formalized for {qid}: inconclusive.") \
            + ("\nlean/ has changes no commit holds (Spider Lab couldn't commit them), so the check doesn't describe a commit: "
               "inconclusive until they're committed." if own and res["ok"] and res.get("lean_dirty") else "")
        self.emit(s["id"], "system", {"text": text, "formal": {k: res.get(k) for k in ("ok", "entries", "problems", "commit", "dirty", "resource", "log_file")}})
        self._record_check(s, pid, qid, verdict, f"{report}\n\n--- Spider Lab's kernel check (this decides the verdict) ---\n"
                                                 f"{text}")

    def kernel_check(self, s: dict, pid: str, only: list[str] | None = None) -> dict:
        """formal.check on a session's worktree against the lab repository's pinned Lean and Mathlib (its base branch)."""
        spec = (self.cfg.projects.get(pid) or {})
        repo = s.get("repo") or spec.get("default_repo")
        base = self.cfg.repos.get(repo, {}).get("base", "main")
        clone = self.cfg.dir / "repos" / str(repo)
        pinned = {}
        for name in ("lean-toolchain", "lake-manifest.json"):
            r = subprocess.run(["git", "show", f"origin/{base}:lean/{name}"], cwd=str(clone), capture_output=True)
            pinned[name] = r.stdout if r.returncode == 0 else b""
        if not s.get("cwd") or not Path(s["cwd"]).exists():
            return {"ok": False, "entries": [], "problems": ["the session has no worktree"], "log": ""}
        committed = formal.commit_lean(Path(s["cwd"]))  # what it checks is then a commit, which Spider Lab pushes
        with contextlib.suppress(OSError):
            formal.prune_logs(self.cfg.dir / "kernel-logs", float((self.cfg.get("kernel_logs") or {}).get("keep_days") or 14))
        log = self.cfg.dir / "kernel-logs" / f"{s['id']}-{time.strftime('%Y%m%d-%H%M%S')}.log.gz"
        res = formal.check(self.cfg.dir, Path(s["cwd"]), pinned, only, log_file=log)
        if committed:
            res["committed"] = committed
        return res

    def _record_check(self, s: dict, pid: str, qid: str, verdict: str, report: str):
        self.update(s["id"], verdict=verdict)
        same = SAME_FAMILY in str(s.get("title") or "")
        self.emit(s["id"], "verdict", {"text": f"{s['title']}: {verdict}.", "verdict": verdict, "verifier": s["id"],
                                       **({"same_family": True} if same else {})})
        step = self._to_review(s["id"], f"handed back: {verdict}")
        st = self.steward_of(pid)
        if not st:
            self.emit(s["id"], "system", {"text": "No lab steward to record this verdict; start one, or record it by hand."})
            return
        self._spawn(self._check_handoff(s, st, qid, verdict, report, step))

    async def _check_handoff(self, s: dict, st: dict, qid: str, verdict: str, report: str, step: str | None = None):
        """Push the finished check's committed work to GitHub, then hand its verdict and report to the steward."""
        sha = None
        with contextlib.suppress(Exception):
            sha = await asyncio.to_thread(self._push_session, self.db.session(s["id"]) or s)
        where = f" Its work is on GitHub as origin/{s.get('branch')} at {sha}: link that, not a local commit." if sha else ""
        await self.send(st["id"], f"An independent check of {qid} finished: {s['title']} (the mode matters: record it), by {_label(s)}, Spider Lab session "
                                        f"{s['id']}{f', queued step {step}' if step else ''}. Verdict: {verdict}.{where} Record its report verbatim in "
                                        f"`lab/verifications/{qid}-{time.strftime('%Y-%m-%d')}-{s['id']}.md`, add an entry to {qid}'s "
                                        "Verification and History sections (who checked, what, how, the result), change the "
                                        f"standing only if the evidence warrants it, and push. {QUEUE_AHEAD} "
                                        + (f"This was a {SAME_FAMILY}: say so in the verification file, the Verification entry and "
                                           "the claim's verified_by, so nobody reads it as a cross-family check. "
                                           if SAME_FAMILY in str(s.get("title") or "") else "")
                                        + "Confirm in one line.\n\n"
                                        f"--- report ---\n{report}", via={"session": s["id"], "title": s["title"], "provider": s["provider"]})

    @_queue_locked
    def _to_review(self, sid: str, note: str = "handed back") -> str | None:
        """A step's session handed back: the step awaits the steward's resolution (an agent stopping isn't the step being
        done). The step's id, or None when the session isn't a queued step's."""
        items = self.db.get_state("work_queue", [])
        hit = next((i for i in items if i.get("session") == sid and i["status"] in ("started", "interrupted")), None)
        if not hit:  # a turn that ended before start_item recorded its session: the step still marked as launching
            s = self.db.session(sid) or {}
            rel = {"investigation": "task", "verify": "check"}.get(s.get("relation") or "")
            hit = next((i for i in items if i.get("launching") and i["status"] in WAITING and (
                i["launching"].get("session") == sid if i["launching"].get("session") else
                (i["kind"] == rel and s.get("target") == f"lab:{i['lab']}:{i['question']}" and (s.get("created") or 0) >= i["launching"]["ts"] - 5))), None)
            if hit:
                by = hit.pop("launching").get("by") or "queue"
                hit.update(session=sid, started=s.get("created") or time.time(), started_by=by, sessions=(hit.get("sessions") or []) + [sid])
                _move(hit, "started", "director" if by == "director" else "mission control", f"session {sid}")
        if not hit:
            return None
        hit["finished"] = time.time()
        _move(hit, "review", "mission control", note)
        self._save_queue(items)
        return hit["id"]

    def _lab_task_done(self, s: dict, quiet: bool = False) -> bool:
        """A lab investigation ended a turn on its own work (its brief, a nudge or a wake-up rule, not the director talking
        with it) and waits on no job of its own: push its work and hand its report to the steward to record and queue
        what comes next, so the direction never waits for the steward's next check-in."""
        if s.get("bg") or any(not w.get("every") for w in s.get("wake") or []):
            return False  # waiting on its own job: it hands back when that turn ends
        users = self.db.recent_events(s["id"], 0, 2, ("user",))
        via = (users[-1]["data"].get("via") or {}) if users else {}
        if len(users) > 1 and not quiet and not any(k in via for k in ("nudge", "wake", "autopilot")):
            return False  # the director is talking with it (unless it then sat quiet: see reconcile)
        _, pid, qid = s["target"].split(":", 2)
        st = self.steward_of(pid)
        if not st or st["id"] == s["id"]:
            return False
        step = self._to_review(s["id"])
        last = self.db.recent_events(s["id"], 0, 1, ("assistant",))
        self._spawn(self._task_handoff(s, st, qid, (last[0]["data"].get("text") or "") if last else "", step))
        return True

    async def _task_handoff(self, s: dict, st: dict, qid: str, report: str, step: str | None = None):
        """Push the finished task's committed work to GitHub, then hand its report to the steward."""
        sha = None
        with contextlib.suppress(Exception):
            sha = await asyncio.to_thread(self._push_session, self.db.session(s["id"]) or s)
        where = f" Its work is on GitHub as origin/{s.get('branch')} at {sha}: link that, not a local commit." if sha else ""
        try:
            await self.send(st["id"], f"A research task on {qid} handed back: {s['title']}, by {_label(s)}, Spider Lab session "
                                      f"{s['id']}{f', queued step {step}' if step else ''}.{where} Record what it established under {qid} (mark the task [done] in Tasks if it "
                                      "is done, keep its handback where the lab keeps them) and push. If it stopped short (it asks "
                                      "something or is blocked), answer it with a message to that session when the plan settles it, "
                                      f"otherwise send the question to the inbox. {QUEUE_AHEAD} Confirm in one line.\n\n"
                                      f"--- handback ---\n{report}", via={"session": s["id"], "title": s["title"], "provider": s["provider"]})
        except Blocked as e:  # the steward's plan is blocked: its next check-in sees the finished session
            self.emit(s["id"], "system", {"text": f"Couldn't hand this back to the steward yet: {e}"})

    async def lab_lesson(self, pid: str, labs, provider: str | None = None, model: str | None = None) -> dict:
        """Today's five-minute lesson from the lab's own learning path, in the lab's tutor session."""
        tutor = next((x for x in self.db.sessions() if x["relation"] == "tutor" and x["project"] == pid and x["status"] != "ended"), None)
        if tutor:
            await self.send(tutor["id"], "Today's lesson, please: the next concept, building on the earlier ones.")
            return {"session": tutor["id"]}
        lab, s = labs.read(pid), labs.spec(pid) or {}
        order = {"primary": 0, "secondary": 1, "active": 1, "backlog": 2}
        qs = sorted((q for q in lab.get("questions") or [] if str(q.get("priority", "")).lower() in order),
                    key=lambda q: order[str(q.get("priority", "")).lower()])[:8]
        brief = "\n\n".join(f"{q.get('id')}: {q.get('title', '')}\n{(q.get('sections') or {}).get('Executive', '')}\n"
                            f"Prerequisites: {(q.get('sections') or {}).get('Prerequisites', '(not listed)')}\n"
                            f"Terms: {', '.join(map(str, q.get('terms') or []))}" for q in qs) or "(the registry has no questions yet)"
        terms = ", ".join(str(g.get("term")) for g in lab.get("glossary") or []) or "(none yet)"
        prompt = TUTOR.format(lab=s.get("name", pid), objective=(lab.get("lab") or {}).get("objective") or "(not set)",
                              questions=brief, terms=terms)
        provider = provider or self.default_provider("claude")[0]
        r = await self.create(provider, prompt, project=pid, model=model, repo="", relation="tutor", title=f"Lessons: {s.get('name', pid)}",
                              mode="read-only" if provider == "codex" else None)
        return {"session": r["id"]}

    def _project_digest(self, pid: str, seen: dict, skip: str, budget: int = 40000) -> tuple[str, dict]:
        """What the lab's sessions reported since the steward's last update, newest kept within budget."""
        parts, seen = [], dict(seen or {})
        ss = [x for x in self.db.sessions() if x["project"] == pid and x["id"] != skip and x["relation"] != "review"]
        for x in sorted(ss, key=lambda x: -x["updated"]):
            after = seen.get(x["id"], 0)
            if not self.db.recent_events(x["id"], after, 1, ("assistant",)):
                continue
            text, _ = self._digest(x["id"], after=after, budget=max(3000, budget // max(1, len(ss))))
            seen[x["id"]] = self.db.last_id(x["id"])
            parts.append(f"=== {x['title']} ({self._about(x)}) ===\n{text}")
        return ("\n\n".join(parts) or "(no session activity since the last update)"), seen

    # ---- wake-up rules -------------------------------------------------------------------------
    def add_wake(self, sid: str, text: str, path: str | None = None, minutes: float | None = None,
                 every: float | None = None, digest_project: str | None = None) -> dict:
        """Send `text` to a session when a file appears (a detached job's done-marker), after a delay, or
        every N minutes (an autonomous loop), so an agent is resumed even if nothing is attached to it."""
        self._get(sid)
        if not text.strip():
            raise ValueError("a wake-up rule needs a message")
        if not path and not minutes and not every:
            raise ValueError("say when: a file to wait for, a number of minutes, or a repeat interval")
        if every and float(every) < 5:
            raise ValueError("repeat at most every 5 minutes")
        rule = {"id": "W-" + secrets.token_hex(3), "text": text.strip(), "created": time.time()}
        if path:
            rule["path"] = str(Path(path.strip().strip('"')).expanduser())
        if every:
            rule["every"] = float(every)
        if minutes or every:
            rule["at"] = time.time() + float(minutes or every) * 60
        if digest_project:  # each firing carries what the project's sessions reported since the last one
            rule["digest_project"] = digest_project
            rule["seen"] = {x["id"]: self.db.last_id(x["id"]) for x in self.db.sessions() if x["project"] == digest_project}
        rules = [*((self.db.session(sid) or {}).get("wake") or []), rule]
        self.update(sid, wake=rules)
        self.emit(sid, "system", {"text": f"Wake-up rule set: {_wake_when(rule)}, send “{_clip(rule['text'], 120)}”."})
        return rule

    def cancel_wake(self, sid: str, wid: str):
        s = self._get(sid)
        self.update(sid, wake=[r for r in (s.get("wake") or []) if r["id"] != wid] or None)
        self.emit(sid, "system", {"text": "Wake-up rule cancelled."})

    def pace(self) -> dict:
        """Each plan's weekly use against an even pace, 100/7 a day: `used` and the `target` the line has reached by now
        (percent of the week's allowance), `ahead` (used minus target, in points; negative is headroom), `daily`, and
        `state`: under, on, over, or unknown when the plan doesn't report its weekly use. A plan counts as over once it
        is more than pace.ahead_allowed points ahead (a number, or one per plan, e.g. {"claude": 20}; default PACE_SLACK),
        so the director can let a plan run ahead early in a week and dial it back later."""
        u, now, out = self.db.usage(), time.time(), {}
        allowed = (self.cfg.get("pace") or {}).get("ahead_allowed")

        def line(used: float, resets: float, mins: float, prov: str) -> dict:
            length = mins * 60
            target = max(0.0, min(100.0, 100 * (now - (resets - length)) / length))
            ahead = used - target
            room = float((allowed.get(prov) if isinstance(allowed, dict) else allowed) or PACE_SLACK)
            return {"used": round(used, 1), "target": round(target, 1), "ahead": round(ahead, 1), "daily": round(100 * 86400 / length, 1),
                    "resets": resets, "allowed": room, "state": "over" if ahead > room else "under" if ahead < -PACE_SLACK else "on"}
        info = (u.get("claude") or {}).get("info") or {}
        wk = (info.get("windows") or {}).get("seven_day") or {}
        if wk.get("utilization") is None and info.get("rate_limit_type") == "seven_day":
            wk = {"utilization": info.get("utilization"), "resets_at": info.get("resets_at")}
        if wk.get("utilization") is not None and wk.get("resets_at"):
            out["claude"] = line(100 * float(wk["utilization"]), float(wk["resets_at"]), 10080, "claude")
        else:
            out["claude"] = {"state": "unknown", "resets": info.get("resets_at")}
        week = next((w for w in (u.get("codex") or {}).get("windows") or [] if float(w.get("windowDurationMins") or 0) >= 7 * 1440 - 60), None)
        out["codex"] = (line(float(week.get("usedPercent") or 0), float(week["resetsAt"]), float(week["windowDurationMins"]), "codex")
                        if week and week.get("resetsAt") else {"state": "unknown"})
        return out

    def pace_text(self) -> str:
        """The pace in a sentence per plan, for the steward deciding what to start and on which model."""
        parts = []
        for prov, p in self.pace().items():
            if p["state"] == "unknown":
                n = int((self.cfg.get('pace') or {}).get('unknown_daily', 1) or 0)
                parts.append(f"{prov}: weekly use not reported, so at most {n} launch{'es' if n != 1 else ''} a day" if n
                             else f"{prov}: weekly use not reported and no daily cap; launches stop once it reports {self.hard_stop(prov):g}% used")
            else:
                parts.append(f"{prov}: {p['used']}% used, the line is at {p['target']}%: " + (f"{p['ahead']} points ahead, no launches on it" if p['state'] == 'over'
                             else f"{-p['ahead']} points under, prefer it" if p['state'] == 'under' else "on pace"))
        return "; ".join(parts) + "."

    # ---- the work queue ----------------------------------------------------------------------------
    # Each lab's ordered list of next steps. The steward queues the plan's steps; the director orders, holds, removes or
    # starts them from the Lab page; Spider Lab starts the first one that can run whenever the daily limits and each
    # plan's weekly pace allow, so nothing waits on the director noticing it or telling an agent to keep going.
    def queue(self, pid: str | None = None) -> list[dict]:
        return [i for i in self.db.get_state("work_queue", []) if not pid or i.get("lab") == pid]

    def _save_queue(self, items: list[dict]):
        """Steps are never deleted: closed ones stay on the page two weeks, then move to `work_archive`."""
        cut, keep, old = time.time() - 14 * 86400, [], []
        for i in items:
            (old if i["status"] in TERMINAL and (i.get("closed") or i.get("started") or i["added"]) < cut else keep).append(i)
        if old:
            self.db.set_state("work_archive", self.db.get_state("work_archive", []) + old)  # all of them (it was capped at 5,000)
        self.db.set_state("work_queue", keep)
        self.hub.publish({"type": "queue"})

    def step(self, iid: str) -> dict | None:
        return next((i for i in self.db.get_state("work_queue", []) + self.db.get_state("work_archive", []) if i["id"] == iid), None)

    def models(self, provider: str) -> list[str]:
        """The models a step can name for a provider: Claude's configured list (without "default"), and the ones the Codex
        account offers (its model/list, read when Codex starts; empty until then)."""
        if provider == "claude":
            return list(dict.fromkeys(self.current_model(m) for m in self.cfg.provider("claude").get("models") or [] if m and m != "default"))
        if provider == "codex":
            return [m["id"] for m in getattr(self.providers.get("codex"), "models", None) or [] if not m.get("hidden")]
        return []

    def current_model(self, model: str | None) -> str | None:
        """A model retired in favour of a newer one runs as that one (providers.<name>.replaced, e.g. Fable 5.1 by 5.2):
        the configured model list, steps queued before the change and a steward still naming the old one all get the
        new model, and each session records the model it actually ran on."""
        for p in ("claude", "codex"):
            if model and (new :=(self.cfg.provider(p).get("replaced") or {}).get(model)):
                return new
        return model

    def models_text(self) -> str:
        """The models a steward can put on a step, for its brief."""
        parts = [f"{PROVIDER_NAME.get(p, p)}: {', '.join(ms)}" for p in ("codex", "claude") if (ms := self.models(p))]
        return "; ".join(parts) or "the providers haven't reported their models yet"

    def _step_model(self, provider: str | None, model: str | None) -> tuple:
        """A step's provider and model: a model alone picks its provider, and a model the provider doesn't offer is
        refused with the list it does offer."""
        model = self.current_model(str(model or "").strip() or None)
        if not model:
            return (provider if provider in ("codex", "claude") else None), None
        if provider not in ("codex", "claude"):
            provider = ("claude" if model in self.models("claude") or model.startswith("claude") else
                        "codex" if model in self.models("codex") or model.startswith("gpt") else None)
            if not provider:
                raise ValueError(f"no provider offers the model {model}: {self.models_text()}")
        known = self.models(provider)
        if known and model not in known:
            raise ValueError(f"{PROVIDER_NAME.get(provider, provider)} doesn't offer {model}; it offers {', '.join(known)}")
        return provider, model

    @_queue_locked
    def queue_add(self, pid: str, labs, kind: str, qid: str, text: str, mode: str = "audit", provider: str | None = None,
                  by: str = "director", load: str = "tokens", after=None, decision: str = "", why: str = "",
                  done_when: str = "", resumes: str | None = None, model: str | None = None, pin: bool = False,
                  difficulty: str | None = None) -> dict:
        """Add a step to the end of a lab's queue: a task (an investigation) or an independent check, for a primary or
        secondary direction, optionally on a named model (e.g. Astra for a proof consult; the model picks its provider).
        It may wait on other steps (`after`) or on one of the director's open inbox items (`decision`). The same step
        already open (waiting, running or handed back) isn't added twice. A running experiment (mc/improve.py) may put
        it in an arm that changes its plan, unless it's `pin`ned (its plan matters) or the director's own."""
        provider, model = self._step_model(provider, model)
        difficulty = str(difficulty or "").strip().lower() or None
        if difficulty and difficulty not in DIFFICULTY:
            raise ValueError(f"difficulty is {', '.join(DIFFICULTY)} (your estimate before it starts), or left out")
        kind, text, mode = str(kind), str(text or "").strip()[:1500], {"proof": "audit", "trace": "reproduction"}.get(mode, mode)
        if kind not in ("task", "check"):
            raise ValueError("a step is a task or a check")
        if kind == "task" and not text:
            raise ValueError("say what the task should do and what counts as done")
        if kind == "check" and mode not in CHECK_NAMES:
            raise ValueError("a check is a derivation, an audit, a reproduction, a formalization or a statement audit")
        if kind == "check" and mode not in self.lab_methods(pid):
            raise ValueError(f"this lab doesn't use {CHECK_NAMES[mode].lower()} checks (its verification methods: "
                             f"{', '.join(CHECK_NAMES[m].lower() for m in self.lab_methods(pid))})")
        if kind == "check" and mode == "statement" and model and (f := self._formalizer(pid, str(qid))) and provider == f:
            raise ValueError(f"a statement audit runs on the other model family from the formalizer ({PROVIDER_NAME.get(f, f)}): "
                             f"name a {PROVIDER_NAME.get('claude' if f == 'codex' else 'codex')} model, or none")
        d = labs.read(pid)
        q = next((x for x in d.get("questions") or [] if str(x.get("id")) == str(qid)), None)
        if not q:
            raise ValueError(f"no question {qid} in the lab's registry")
        if str(q.get("priority", "")).lower() not in ACTIVE_PRIOS:
            raise ValueError(f"{qid} isn't a primary or secondary direction: new work goes to the inbox as a proposal for the director")
        items = self.db.get_state("work_queue", [])
        same = next((i for i in items if i["lab"] == pid and i["status"] in OPEN and i["question"] == str(qid)
                     and i["kind"] == kind and (i.get("mode") or "") == (mode if kind == "check" else "")
                     and i["text"].lower() == text.lower()), None)
        if same:
            return same
        raw = after if isinstance(after, list) else str(after or "").replace(",", " ").split()
        after = [str(x).strip() for x in raw if str(x).strip()]
        for a in after:
            dep = next((i for i in items if i["id"] == a and i["lab"] == pid), None)
            if not dep:
                raise ValueError(f"no step {a} in this lab's queue to wait on")
            if dep["status"] == "cancelled":
                raise ValueError(f"step {a} was cancelled: nothing to wait on")
        decision = str(decision or "").strip()
        if decision and not _inbox_match(d, decision, open_only=True):
            raise ValueError(f"no open inbox item matches “{decision}”: write the question for the director in the inbox first")
        if by != "director":
            ahead = [i for i in items if i["lab"] == pid and i["question"] == str(qid) and i["status"] in WAITING]
            if len(ahead) >= MAX_AHEAD:
                raise ValueError(f"{qid} already has {len(ahead)} steps waiting: let them start first (an endless queue is drift)")
        it = {"id": secrets.token_hex(4), "lab": pid, "question": str(qid), "kind": kind, "mode": mode if kind == "check" else None,
              "provider": provider, "model": model, "text": text, "by": by, "added": time.time(),
              "status": "queued", "load": load if load in LOADS else "tokens", "why": str(why or "").strip()[:500],
              "done_when": str(done_when or "").strip()[:500], "after": after, "decision": decision, "attempts": 0,
              "resumes": resumes, "pin": bool(pin), "difficulty": difficulty, "history": []}
        notes = improve.apply(self, it)
        _move(it, "queued", by, it["why"] + "".join(f" ({n})" for n in notes))
        self._save_queue(items + [it])
        return it

    def queue_from_steward(self, sid: str, labs, kind: str, qid: str, text: str, mode: str = "audit", provider: str | None = None,
                           load: str = "tokens", after=None, decision: str = "", why: str = "", done_when: str = "",
                           model: str | None = None, pin: bool = False, difficulty: str | None = None) -> dict:
        st = self._steward_session(sid)
        it = self.queue_add(st["project"], labs, kind, qid, text, mode, provider, by=sid, load=load, after=after,
                            decision=decision, why=why, done_when=done_when, model=model, pin=pin, difficulty=difficulty)
        waiting = [i["id"] for i in self.queue(st["project"]) if i["status"] in WAITING]
        routed = [f"experiment {e} put it on {a['to']} (the plan with the most weekly headroom)"
                  for e, a in (it.get("arms") or {}).items() if a.get("changed")]
        return {"queued": it, "position": waiting.index(it["id"]) + 1 if it["id"] in waiting else None, "notes": routed}

    def _steward_session(self, sid: str) -> dict:
        s = self.db.session(sid)
        if not s or not s.get("project"):
            raise ValueError("unknown session")
        st = self.steward_of(s["project"], live=False)
        if not st or st["id"] != sid:
            raise ValueError("only the lab's steward can queue or resolve its work")
        return s

    @_queue_locked
    def resolve_step(self, iid: str, outcome: str, evidence: str = "", note: str = "", by: str = "director",
                     decision: str = "", pid: str | None = None) -> dict:
        """Close a step with its outcome, or reopen one. Done needs evidence (a commit, a branch, a file): a session
        stopping isn't a step being done, and a check without a verdict isn't done. Failed keeps the negative result;
        blocked says on what (an open inbox item, when the director must answer: the step reopens by itself once they
        do); superseded withdraws it. Reopen sends a handed-back or closed step round again, picking up the earlier
        session's work. Resolving a step the same way twice changes nothing."""
        items = self.db.get_state("work_queue", [])
        it = next((i for i in items if i["id"] == iid and (pid is None or i["lab"] == pid)), None)
        if not it:
            raise ValueError(f"no open or recent step {iid}")
        outcome, evidence, note = str(outcome or "").strip().lower(), str(evidence or "").strip()[:800], str(note or "").strip()[:1500]
        if outcome == "reopen":
            if it["status"] not in TERMINAL + ("review",):
                raise ValueError(f"step {iid} is {it['status']}: only a handed-back or closed step reopens")
            it.update(resumes=it.get("session") or it.get("resumes"), attempts=0, finished=None, closed=None, outcome=None)
            _move(it, "queued", by, note or "reopened")
            self._save_queue(items)
            return it
        if outcome not in RESOLUTIONS:
            raise ValueError("the outcome is done, failed, blocked, superseded or reopen")
        if it["status"] in TERMINAL:
            if (it.get("outcome") or {}).get("result") == outcome:
                return it  # the same resolution again: nothing changes
            raise ValueError(f"step {iid} is already {it['status']}: reopen it first")
        if it["status"] in WAITING and outcome != "superseded":
            raise ValueError(f"step {iid} hasn't run: mark it superseded to withdraw it")
        if outcome == "done":
            if not EVIDENCE_RE.search(evidence):
                raise ValueError("done needs its evidence: the commit, branch or file that shows the result")
            if not self._evidence_found(it, evidence):
                raise ValueError(f"none of the evidence exists: “{evidence[:160]}” names no commit, branch or file in the lab's "
                                 "repositories (after fetching), nor a file in the step's worktree. Push the work and name it exactly.")
            v = (self.db.session(it.get("session") or "") or {}).get("verdict") if it["kind"] == "check" else "n/a"
            if v in (None, "", "no verdict given"):
                raise ValueError("this check gave no verdict: mark it failed, or reopen it")
        decision = str(decision or "").strip()
        if outcome == "blocked" and decision:
            if not _inbox_match(self.labs.read(it["lab"]) if getattr(self, "labs", None) else {}, decision, open_only=True):
                raise ValueError(f"no open inbox item matches “{decision}”: write the question for the director in the inbox first")
            it["decision"] = decision
        it["outcome"] = {"result": outcome, "evidence": evidence, "note": note, "by": by, "ts": time.time()}
        it["closed"] = time.time()
        _move(it, RESOLUTIONS[outcome], by, note or evidence)
        self._save_queue(items)
        deps = [i["id"] for i in items if iid in (i.get("after") or []) and i["status"] in WAITING]
        return {**it, "dependents": deps}

    def resolve_from_steward(self, sid: str, iid: str, outcome: str, evidence: str = "", note: str = "", decision: str = "") -> dict:
        st = self._steward_session(sid)
        return self.resolve_step(iid, outcome, evidence, note, by=sid, decision=decision, pid=st["project"])

    @_queue_locked
    def note_reason(self, iid: str, reason: str | None):
        """The director's optional reason for what they just did to a step, kept on that history entry."""
        if not reason:
            return
        if reason not in REASONS:
            raise ValueError(f"a reason is one of {', '.join(REASONS)}")
        items = self.db.get_state("work_queue", [])
        it = next((i for i in items if i["id"] == iid), None)
        h = (it or {}).get("history") or []
        if h and h[-1].get("by") == "director" and time.time() - h[-1]["ts"] < 60:
            h[-1]["reason"] = reason
            self._save_queue(items)

    @_queue_locked
    def queue_act(self, action: str, iid: str, provider: str | None = None, load: str | None = None) -> dict:
        """The director's controls: move a waiting step up, down or to the top, hold or resume it, cancel it, switch a
        task between ChatGPT and Claude, or say what it mostly uses (tokens, CPU, both)."""
        items = self.db.get_state("work_queue", [])
        k = next((n for n, i in enumerate(items) if i["id"] == iid), None)
        if k is None:
            raise ValueError("that step is gone")
        it = items[k]
        waiting = [n for n, i in enumerate(items) if i["lab"] == it["lab"] and i["status"] in WAITING]
        if action in ("up", "down", "top"):
            if k not in waiting:
                raise ValueError("only a waiting step can move")
            pos = waiting.index(k)
            if action == "top" and pos > 0:
                items.insert(waiting[0], items.pop(k))
            elif action == "up" and pos > 0:
                o = waiting[pos - 1]; items[k], items[o] = items[o], items[k]
            elif action == "down" and pos + 1 < len(waiting):
                o = waiting[pos + 1]; items[k], items[o] = items[o], items[k]
        elif action in ("hold", "resume"):
            if it["status"] not in WAITING:
                raise ValueError("it has already started")
            _move(it, "held" if action == "hold" else "queued", "director")
        elif action in ("remove", "cancel"):
            if it["status"] == "started":
                raise ValueError("it is running: let it hand back, or stop its session first")
            if it["status"] not in TERMINAL:
                it["closed"] = time.time()
                it["outcome"] = {"result": "cancelled", "by": "director", "ts": time.time(), "evidence": "", "note": "cancelled by the director"}
                _move(it, "cancelled", "director", "cancelled by the director")
        elif action == "provider":
            if it["kind"] != "task" or provider not in ("codex", "claude"):
                raise ValueError("only a task's provider can change, to codex or claude")
            if provider != it.get("provider"):
                it["model"] = None  # a model belongs to its provider: the other plan runs its own default
                if it.get("arms"):  # a step in an experiment, moved by hand: a protocol deviation, recorded (its arm stays)
                    it.setdefault("deviations", []).append({"ts": time.time(), "by": "director", "what": "provider",
                                                            "from": it.get("provider"), "to": provider})
                _move(it, it["status"], "director", f"plan changed from {it.get('provider')} to {provider}")
            it["provider"] = provider
        elif action == "load":
            if load not in LOADS:
                raise ValueError("a step's load is tokens, cpu or both")
            it["load"] = load
        else:
            raise ValueError(f"unknown action `{action}`")
        self._save_queue(items)
        return it

    def hard_stop(self, provider: str) -> float:
        """The percent of any window at which autopilot stops starting work on a plan: pace.hard_stop, a number or one
        per plan (e.g. {"claude": 95}); default 80."""
        v = (self.cfg.get("pace") or {}).get("hard_stop")
        return float((v.get(provider) if isinstance(v, dict) else v) or 80)

    def _plan_busy(self, provider: str) -> bool:
        """A plan at its hard stop (default 80% used) in any window: autopilot waits, keeping usage moderate."""
        u, stop = self.db.usage(), self.hard_stop(provider)
        if provider == "claude":
            info, now = (u.get("claude") or {}).get("info") or {}, time.time()
            live = [w.get("utilization") for w in (info.get("windows") or {}).values() if not w.get("resets_at") or w["resets_at"] > now]
            return 100 * max([float(x or 0) for x in live + [info.get("utilization")]]) >= stop
        if provider == "codex":
            return any(float(w.get("usedPercent") or 0) >= stop for w in (u.get("codex") or {}).get("windows") or [])
        return False

    def _today(self, pid: str | None) -> list[dict]:
        """Steps started in the last 24 hours: one lab's, or every lab's (None)."""
        return [e for e in self.db.get_state("autopilot_log", []) if pid in (None, e.get("pid")) and time.time() - e["ts"] < 86400]

    def daily_cap(self, pid: str) -> int | None:
        """The steps Spider Lab may start by itself in a lab a day: the lab's own setting, else the platform's
        (autopilot.max_per_day, default 4). 0 is no cap (None), as for every count limit here: a direction's weekly
        steps, Fable runs, launches on an unreported plan."""
        own = self.lab_conf(pid).get("max_per_day")
        v = (self.cfg.get("autopilot") or {}).get("max_per_day", 4) if own is None else own
        return int(v or 0) or None

    def availability(self, pid: str, cpu: dict | None = None) -> dict:
        """What the lab can spend right now: today's launches and how many started steps are running (each lab its own),
        each plan against its even weekly line, a plan's daily launches when it doesn't report weekly use, and today's
        Fable run (those are one plan's, so shared by every lab), and this PC's CPU."""
        ap, today, every = self.cfg.get("autopilot") or {}, self._today(pid), self._today(None)
        auto = [e for e in today if e.get("by") != "director"]
        own = self.lab_conf(pid)  # a lab's own steps at once, over the platform's (lab settings)
        # unknown_daily and fable_per_day: 0 is no daily cap
        cap, unknown = self.daily_cap(pid), int((self.cfg.get("pace") or {}).get("unknown_daily", 1) or 0)
        fcap = int(ap.get("fable_per_day", 1) or 0)
        fable = [e for e in every if "fable" in str(e.get("model", "")).lower()]
        log = [e for e in self.db.get_state("autopilot_log", []) if e.get("pid") == pid]
        running = [e for e in log if (x := self.db.session(e["session"])) and (x["status"] in LIVE or x.get("bg"))]
        provs = {p: {**v, "today": len([e for e in every if e.get("provider") == p]), "cap": (unknown or None) if v["state"] == "unknown" else None}
                 for p, v in self.pace().items()}
        return {"enabled": pid in (ap.get("labs") or []),
                "launches": {"used": len(auto), "cap": cap, "frees": min(e["ts"] for e in auto) + 86400 if cap and len(auto) >= cap else None},
                "running": len(running), "max_concurrent": int(own.get("max_concurrent") or ap.get("max_concurrent", 2)),
                "fable": {"used": len(fable), "cap": fcap or None, "frees": min((e["ts"] for e in fable), default=0) + 86400 if fable and fcap else None},
                "providers": provs,
                "cpu": ({k: cpu.get(k) for k in ("cpus", "load", "reserve")} | {"jobs": [j for j in cpu.get("jobs") or [] if j.get("lab") == pid]})
                       if cpu and cpu.get("available") else None}

    def gate(self, pid: str, a: dict | None = None) -> str | None:
        """What stops every step of this lab from starting now, whatever its plan: autopilot off, today's launches used,
        or as many started steps running as the lab allows. None when steps may start."""
        ap = self.cfg.get("autopilot") or {}
        if self.lab_paused(pid):
            return "the lab is paused: steps start only when you tap Start now (Resume in its settings)"
        if pid not in (ap.get("labs") or []):
            return "autopilot is off for this lab: steps start only when you tap Start now"
        a = a or self.availability(pid)
        if a["launches"]["frees"]:
            return f"today's {a['launches']['cap']} launches are used; the next frees at {_clock(a['launches']['frees'])}"
        if a["running"] >= a["max_concurrent"]:
            return f"{a['running']} started steps are still running (at most {a['max_concurrent']} at once)"
        return None

    def cpu_room(self, pid: str) -> dict:
        """How much of this PC's CPU a CPU-heavy step could use now: about how many cores sit idle (from a reading at most
        20 seconds old). `free` is None without a reading, and then nothing waits on the CPU."""
        c = self.compute.status(max_age=20) if getattr(self, "compute", None) else None
        if not c or not c.get("available") or c.get("cpus") is None:
            return {"free": None, "text": "no CPU reading"}
        load = float(c.get("load") or 0)
        free = int(int(c["cpus"]) * max(0.0, 100 - load) / 100)
        jobs = ", ".join(j["name"] for j in c.get("jobs") or [] if j.get("lab") == pid and j.get("running"))
        return {"free": free, "load": round(load), "text": f"{round(load)}% in use, about {free} core{'s' if free != 1 else ''} free"
                + (f" (this lab's {jobs} running)" if jobs else "")}

    def item_block(self, pid: str, it: dict, q: dict | None, gate: bool = True, lab: dict | None = None) -> tuple:
        """Why a waiting step can't start now (None when it can), and what it would run on: what the step itself waits
        on first (the steps it comes after, the director's answer, its direction's weekly budget), then launch_block's
        resources and limits."""
        r = self.launch_block(pid, it["kind"], it["question"], it.get("provider"), it.get("mode") or "audit", q, gate, it.get("load") or "tokens",
                              it.get("model"))
        return (self.step_waits(pid, it, lab) or r[0], r[1], r[2])

    def step_waits(self, pid: str, it: dict, lab: dict | None = None) -> str | None:
        """What a step waits on that is about the work, not the resources: a step it comes after (or one of those that
        failed, which the steward has to re-plan), one of the director's open inbox items, or its direction's budget
        of started steps a week (autopilot.direction_budget, default 15: the next milestone review decides whether a
        direction gets more; the director's Start now always runs)."""
        items = {i["id"]: i for i in self.queue(pid)}
        for a in it.get("after") or []:
            dep = items.get(a) or self.step(a)
            if not dep or dep["status"] == "done":
                continue
            if dep["status"] in ("failed", "blocked", "cancelled"):
                return f"the step it comes after ({a}) ended {dep['status']}: the steward re-plans it"
            return f"waits for step {a} ({_title(dep['text'] or dep['question'])}) to be done"
        if it.get("decision"):
            m = _inbox_match(lab if lab is not None else (self.labs.read(pid) if getattr(self, "labs", None) else {}), it["decision"], open_only=True)
            if m:
                return f"waits on your decision “{m['title']}”"
        budget = int((self.cfg.get("autopilot") or {}).get("direction_budget", 15))
        week = [e for e in self.db.get_state("autopilot_log", []) if e.get("pid") == pid and e.get("qid") == it["question"]
                and e.get("by") != "director" and time.time() - e["ts"] < 7 * 86400]
        if budget and len(week) >= budget:
            return (f"{it['question']} has started its {budget} steps this week: its next milestone review decides whether it "
                    "gets more (Start now overrides)")
        return None

    def launch_block(self, pid: str, kind: str, qid: str, provider: str | None = None, mode: str = "audit",
                     q: dict | None = None, gate: bool = True, load: str = "tokens", step_model: str | None = None) -> tuple:
        """Why Spider Lab can't start this step now (None when it can), and the provider and model it would run on
        (`step_model`: the model the step names, if it names one).
        Checked in order: the lab's gate (autopilot on, today's launches, steps running; skipped with gate=False, for
        showing each step's own reason), the question is still a direction, the plan at its hard stop, today's Fable run, the
        plan ahead of its even weekly line (token steps only: setting a CPU step running costs few tokens), a plan that
        doesn't report its weekly use (a launch or so a day), and free cores (CPU steps)."""
        run = self.step_runner(pid, kind, qid, mode, provider, step_model)  # as the launch decides it
        prov, model = run["provider"], run["model"] or ""
        name, at = PROVIDER_NAME.get(prov, prov), _clock

        def why():
            a = self.availability(pid)
            if gate and (g := self.gate(pid, a)):
                return g
            if q is None or str(q.get("priority", "")).lower() not in ACTIVE_PRIOS:
                return f"{qid} is no longer a primary or secondary direction"
            if run["held"]:
                return run["held"]
            if self._plan_busy(prov):
                return f"the {name} plan is at its {self.hard_stop(prov):g}% hard stop"
            if t := self.start_trouble(prov):
                return t
            if "fable" in model.lower() and a["fable"]["cap"] and a["fable"]["used"] >= a["fable"]["cap"]:
                return f"today's Fable run is used; the next frees at {at(a['fable']['frees'])}"
            p = a["providers"].get(prov, {"state": "unknown", "today": 0, "cap": 1})
            if p["state"] == "over" and load != "cpu":
                return f"the {name} plan is {p['ahead']} points ahead of its even weekly line"
            if p["state"] == "unknown" and p["cap"] and p["today"] >= p["cap"]:
                frees = min((e["ts"] for e in self._today(None) if e.get("provider") == prov), default=time.time()) + 86400
                return (f"{name} doesn't report its weekly use, so the labs share {p['cap']} launch{'es' if p['cap'] != 1 else ''} "
                        f"a day; the next frees at {at(frees)}")
            with contextlib.suppress(OSError):
                if (gb := shutil.disk_usage(self.cfg.dir).free / 1e9) < (need := self.gate_value("disk_gb")):
                    return f"the disk is nearly full ({gb:.0f} GB free; steps start again above {need:g} GB)"
            if load in ("cpu", "both"):
                room = self.cpu_room(pid)
                if room["free"] is not None and room["free"] < self.gate_value("free_cores"):
                    return f"the CPU is busy: {room['text']}"
            return None
        return why(), prov, model

    def _evidence_found(self, it: dict, evidence: str) -> str | None:
        """What in a step's evidence actually exists: a commit or branch in one of its lab's repositories, a file on the
        lab or base branch (a bare file name anywhere in their trees), a file in one of the step's worktrees, or an
        existing local path. None when nothing does, after one fetch of the lab's repositories."""
        spec = self.cfg.projects.get(it.get("lab") or "") or {}
        repos = [r for r in dict.fromkeys([spec.get("default_repo"), *(spec.get("repos") or [])]) if r and r in self.cfg.repos]
        shas = re.findall(r"\b[0-9a-f]{7,40}\b", evidence)
        cands = [t.strip(".,;:()[]`'\"") for t in re.split(r"[\s,]+", evidence)]
        cands = [t for t in cands if t and ("/" in t or "\\" in t or re.search(r"\.\w{1,6}$", t)) and "://" not in t]
        wts = [Path(x["cwd"]) for sid in dict.fromkeys([*(it.get("sessions") or []), it.get("session")]) if sid
               and (x := self.db.session(sid)) and x.get("cwd")]

        def look() -> str | None:
            for repo in repos:
                clone = self.cfg.dir / "repos" / repo
                if not (clone / ".git").exists():
                    continue
                refs = [f"origin/{b}" for b in dict.fromkeys([(spec.get("lab") or {}).get("branch"), self.cfg.repos[repo].get("base", "main")]) if b]
                for sha in shas:
                    if git(clone, "cat-file", "-e", f"{sha}^{{commit}}", check=False, timeout=30).returncode == 0:
                        return f"commit {sha} in {repo}"
                for t in cands:
                    name = t.replace("\\", "/").removeprefix("origin/")
                    for ref in (f"refs/remotes/origin/{name}", f"refs/heads/{name}"):
                        if git(clone, "rev-parse", "--verify", "--quiet", ref, check=False, timeout=30).returncode == 0:
                            return f"branch {name} in {repo}"
                    path = name.lstrip("./")
                    for ref in refs:
                        if git(clone, "cat-file", "-e", f"{ref}:{path}", check=False, timeout=30).returncode == 0:
                            return f"{path} on {ref}"
                        if "/" not in path:
                            tree = git(clone, "ls-tree", "-r", "--name-only", ref, check=False, timeout=60).stdout.splitlines()
                            if any(n == path or n.endswith("/" + path) for n in tree):
                                return f"{path} on {ref}"
            for t in cands:
                if any((wt / t).exists() for wt in wts):
                    return f"{t} in the step's worktree"
                if os.path.isabs(t) and Path(t).exists():
                    return t
            return None

        found = look()
        if not found:
            for repo in repos:
                if (self.cfg.dir / "repos" / repo / ".git").exists():
                    git(self.cfg.dir / "repos" / repo, "fetch", "--quiet", "origin", check=False, timeout=180)
            found = look()
        return found

    @_queue_locked
    def _reserve(self, iid: str, launching: dict | None):
        """Mark a step as being launched (or clear the mark), durably, before its session exists."""
        items = self.db.get_state("work_queue", [])
        for i in items:
            if i["id"] == iid:
                if launching:
                    i["launching"] = launching
                else:
                    i.pop("launching", None)
        self._save_queue(items)

    def _settle_launches(self, items: list[dict]) -> bool:
        """After a restart, a step still marked as launching either got its session before the crash (adopt it: the
        step is started, so it isn't launched a second time) or didn't (it waits again). The reservation names the session
        id chosen before the launch, so the session adopted is exactly the step's own (reservations from before
        2026-11-29 carry none and are matched by question, kind and time, which could swap two steps on one question)."""
        changed = False
        taken = {x for i in items for x in [i.get("session"), *(i.get("sessions") or [])] if x}
        for i in items:
            mark = i.pop("launching", None)
            if not mark:
                continue
            changed = True
            if i["status"] not in WAITING:
                continue
            rel = "investigation" if i["kind"] == "task" else "verify"
            if mark.get("session"):
                own = self.db.session(mark["session"])
                cands = [own] if own and own["id"] not in taken else []
            else:
                cands = [x for x in self.db.sessions(include_archived=True) if x.get("target") == f"lab:{i['lab']}:{i['question']}"
                         and x.get("relation") == rel and (x.get("created") or 0) >= mark["ts"] - 5 and x["id"] not in taken]
            if cands:
                x = min(cands, key=lambda c: c.get("created") or 0)
                taken.add(x["id"])
                i.update(session=x["id"], started=x.get("created") or mark["ts"], started_by=mark.get("by") or "queue",
                         sessions=(i.get("sessions") or []) + [x["id"]])
                _move(i, "started", "mission control", f"session {x['id']} (adopted: a restart cut its launch short)")
        return changed

    async def start_item(self, iid: str, labs, by: str = "queue") -> dict:
        """Start a queued step now: by Spider Lab when it can run, or by the director's tap (their call, so not
        counted against autopilot's daily launches; a Fable run still counts toward the day's one). A step starts once:
        a second start while the first is still launching is refused. A step that picks up an earlier session's work
        gets that session's handoff in its brief."""
        it = next((i for i in self.queue() if i["id"] == iid), None)
        if not it:
            raise ValueError("that step is gone")
        if it["status"] not in WAITING or iid in self._starting:
            raise ValueError("it has already started")
        self._starting.add(iid)
        sid = new_sid()  # chosen now and kept in the reservation: a restart adopts exactly this session, never a lookalike
        self._reserve(iid, {"ts": time.time(), "by": by, "session": sid})  # durable: a crash from here on is settled by recover()
        try:
            pid, kind, qid, mode = it["lab"], it["kind"], it["question"], it.get("mode") or "audit"
            if kind == "task":
                text = it["text"] + (f"\n\nWhat counts as done: {it['done_when']}" if it.get("done_when") else "")
                if it.get("resumes"):
                    text += "\n\n" + await asyncio.to_thread(self.handoff_package, it["resumes"], it)
                r = await self.lab_investigate(pid, labs, qid, it.get("provider") or None, it.get("model") or None, task=text, sid=sid)
            else:
                r = await self.lab_check(pid, labs, qid, mode, it.get("provider"), it.get("model") or None, focus=it["text"], sid=sid)
        except BaseException:
            self._reserve(iid, None)  # it never started: back to waiting
            raise
        finally:
            self._starting.discard(iid)
        s = self.db.session(r["session"]) or {}
        log = self.db.get_state("autopilot_log", [])
        log.append({"ts": time.time(), "pid": pid, "kind": kind, "qid": qid, "session": r["session"], "by": "director" if by == "director" else "queue",
                    "item": iid, "provider": s.get("provider") or it.get("provider") or "", "model": s.get("model") or ""})
        self.db.set_state("autopilot_log", log[-500:])
        env = await asyncio.to_thread(self._start_env)
        with self._qlock:
            items = self.db.get_state("work_queue", [])
            for i in items:  # (unless its turn already ended and _to_review recorded the start and the hand-back)
                if i["id"] == iid and i["status"] in WAITING:
                    i.pop("launching", None)
                    i.update(session=r["session"], started=time.time(), started_by=by, sessions=(i.get("sessions") or []) + [r["session"]])
                    _move(i, "started", "director" if by == "director" else "mission control", f"session {r['session']}")
                    i["history"][-1]["env"] = env
                    run = r.get("runner") or {}
                    if run.get("note"):
                        i["history"][-1]["provider_note"] = run["note"]
                    if run.get("same_family"):
                        i["history"][-1]["same_family"] = True
            self._save_queue(items)
        what = f"{'a task' if kind == 'task' else 'an independent check (' + mode + ')'} on {qid}"
        st = self.steward_of(pid, live=False)
        if st:
            self.emit(st["id"], "system", {"text": f"Started from the work queue {'by the director' if by == 'director' else 'in the director’s order'}: "
                                                   f"{what}, step {iid}, session {r['session']}."})
        return r

    def handoff_package(self, sid: str, it: dict | None = None) -> str:
        """What a new session needs to pick up an earlier one's work without its conversation: where its work is (pushed
        to GitHub first), its last report, and the step's history (why it stopped, what the steward or director said)."""
        s = self.db.session(sid) or {}
        sha = None
        with contextlib.suppress(Exception):
            sha = self._push_session(s) if s else None
        if not sha and s.get("branch"):
            with contextlib.suppress(Exception):
                sha = git(Path(s.get("cwd") or "."), "rev-parse", "--short", "HEAD", check=False, timeout=30).stdout.strip() or None
        last = self.db.recent_events(sid, 0, 1, ("assistant",)) if s else []
        report = ((last[0]["data"].get("text") or "") if last else "").strip()
        hist = "\n".join(f"- {time.strftime('%Y-%m-%d %H:%M', time.localtime(h['ts']))} {h['status']}"
                         + (f" ({h['by']})" if h.get("by") else "") + (f": {h['note']}" if h.get("note") else "")
                         for h in (it or {}).get("history") or [])
        return ("# Picking up earlier work\n"
                f"This step continues session {sid} ({s.get('title') or 'an earlier session'}), which stopped before the step was "
                "closed. Build on its work instead of starting over: "
                + (f"its commits are on origin/{s['branch']} at {sha} (fetch that branch and start from it). " if sha and s.get("branch")
                   else "it left no pushed commits, so check the registry's evidence for what it established. ")
                + "If it started a detached job (a search, a build), check whether that job is still running or finished before "
                "starting anything again.\n\n"
                + (f"The step so far:\n{hist}\n\n" if hist else "")
                + f"Its last report:\n{_quote(report[-5000:]) if report else '(none)'}")

    @_queue_locked
    def reconcile(self, pid: str, d: dict | None = None) -> list[str]:
        """Bring every started step's state in line with its session, so none stays ambiguously active (every two minutes,
        before anything starts): a session that went quiet without handing back is handed back; one that errored,
        ended or was cut off by a restart is interrupted and resumed (at most MAX_RESUMES times, when its plan has
        room: never a second copy of the step); a step blocked on an inbox item reopens once the director answers it;
        a step running with no activity for STALL is flagged once. What changed, for the record."""
        items, now, changed, notes, quiet = self.db.get_state("work_queue", []), time.time(), [], [], []
        lab = d if d is not None else (self.labs.read(pid) if getattr(self, "labs", None) else {})
        done_v2 = self.db.get_state("work_v2", [])
        if pid not in done_v2:  # once: steps started before resolutions were tracked, already handed back, await one
            legacy = []
            for it in [i for i in items if i["lab"] == pid and "history" not in i]:
                it["history"] = []
                s = self.db.session(it.get("session") or "") if it.get("session") else None
                if it["status"] == "started" and (not s or (s["status"] not in LIVE and not s.get("bg")
                                                            and not any(not w.get("every") for w in s.get("wake") or []))):
                    _move(it, "review", "mission control", "handed back before resolutions were tracked")
                    legacy.append(it)
            self.db.set_state("work_queue", items)
            self.db.set_state("work_v2", done_v2 + [pid])
            st = self.steward_of(pid) if legacy else None
            if st:
                self._spawn(self._tell_steward(st["id"], (
                    "Spider Lab now tracks every queued step to a resolution: a step an agent stopped on isn't done until "
                    "you close it. These earlier steps handed back before that and await yours (what you already recorded "
                    "counts as their evidence): " + "; ".join(f"step {i['id']} ({i['question']}: {_title(i['text'])}, session "
                                                              f"{i.get('session')})" for i in legacy)
                    + ". Close each with resolve_step: done with its evidence, failed, blocked or superseded. " + QUEUE_AHEAD)))
        for it in [i for i in items if i["lab"] == pid]:
            s = self.db.session(it.get("session") or "") if it.get("session") else None
            if it["status"] == "started":
                if not s or s["status"] in ("ended", "error"):
                    why = "its session is gone" if not s else _last_error(self.db, s) or f"its session {s['status']}"
                    _move(it, "interrupted", "mission control", why)
                    changed.append(it["id"])
                elif s["status"] == "idle" and not s.get("bg") and not any(not w.get("every") for w in s.get("wake") or []) \
                        and now - float(s.get("updated") or 0) > QUIET_REVIEW:
                    if it["kind"] == "task":
                        quiet.append(s)  # handed back to the steward below, once this pass is saved
                    else:  # a check whose verdict never came through
                        _move(it, "review", "mission control", "its session went quiet without handing back")
                        changed.append(it["id"])
                elif s["status"] in LIVE and now - float(s.get("updated") or 0) > STALL and not it.get("stalled"):
                    it["stalled"] = now
                    notes.append(f"step {it['id']} ({it['question']}: {_title(it['text'])}) has shown no activity for "
                                 f"{int((now - float(s.get('updated') or 0)) / 60)} min in session {s['id']}")
                    changed.append(it["id"])
            elif it["status"] == "interrupted":
                prov = (s or {}).get("provider") or it.get("provider") or "codex"
                if self._plan_busy(prov) or self.pace().get(prov, {}).get("state") == "over":
                    continue  # its plan has no room yet: Spider Lab can't see when a quota resets, so it waits for headroom
                if int(it.get("attempts") or 0) >= MAX_RESUMES or int(it.get("start_fails") or 0) >= MAX_START_FAILS:
                    what = (f"interrupted {it.get('attempts')} times" if int(it.get("attempts") or 0) >= MAX_RESUMES
                            else f"its session failed to start {it.get('start_fails')} times")
                    it.update(closed=now, outcome={"result": "blocked", "by": "mission control", "ts": now, "evidence": "",
                                                   "note": what})
                    _move(it, "blocked", "mission control", f"{what}: the steward re-plans it")
                    notes.append(f"step {it['id']} ({it['question']}: {_title(it['text'])}) was interrupted {it.get('attempts')} "
                                 "times and is blocked: re-plan it (reopen it, or queue a smaller step)")
                elif s and not s.get("ref"):  # its session never opened a thread: the provider failed (or a restart cut
                    # its start short, leaving it idle), not the step. Before 2026-11-29 an idle one was "resumed" here:
                    # it got only the carry-on message, never its brief, and the step spent a resume on it.
                    it["start_fails"] = int(it.get("start_fails") or 0) + 1
                    _move(it, "queued", "mission control", f"requeued: its session never started (start failure {it['start_fails']})")
                elif s and s["status"] == "idle":  # the same session, its context intact: ask it to carry on
                    it["attempts"] = int(it.get("attempts") or 0) + 1
                    _move(it, "started", "mission control", f"resumed in session {s['id']} (attempt {it['attempts']})")
                    self._spawn(self._resume(s["id"]))
                else:  # the session can't continue: the step goes round again in a new session, with the handoff
                    it.update(attempts=int(it.get("attempts") or 0) + 1, resumes=it.get("session"))
                    _move(it, "queued", "mission control", "requeued to continue in a new session")
                changed.append(it["id"])
            elif it["status"] == "blocked" and it.get("decision") and not _inbox_match(lab, it["decision"], open_only=True):
                it.update(resumes=it.get("session") or it.get("resumes"), attempts=0, closed=None, outcome=None)
                _move(it, "queued", "mission control", f"the director answered “{it['decision']}”")
                changed.append(it["id"])
        if changed:
            self._save_queue(items)
        for s in quiet:
            if not self._lab_task_done(s, quiet=True):  # no steward to hand it to: it still awaits a resolution
                self._to_review(s["id"], "its session went quiet without handing back")
            changed.append(s["id"])
        st = self.steward_of(pid) if notes else None
        if st:
            self._spawn(self._tell_steward(st["id"], "Spider Lab's queue needs you: " + "; ".join(notes) + "."))
        return changed

    async def _resume(self, sid: str):
        with contextlib.suppress(Blocked, ValueError):
            await self.send(sid, "Spider Lab: your step was interrupted (a restart, an error or a plan limit) before you handed "
                                 "back. Carry on from where you stopped: check your worktree, your commits and any detached job "
                                 "first, and don't redo finished work. Hand back when the step is done or blocked.",
                            via={"autopilot": True, "resume": True})

    async def _tell_steward(self, sid: str, text: str):
        with contextlib.suppress(Blocked, ValueError):
            await self.send(sid, text, via={"autopilot": True, "queue": True})

    def draining(self) -> bool:
        """A deploy is waiting to restart (it writes `<home>/DRAIN`; one older than three hours is ignored, so a deploy
        that died can't freeze the labs). Nothing new starts meanwhile: no queued steps, wake-ups, nudges or hand-offs,
        so the turns in flight finish and the restart can come. The director's own messages still go through."""
        f = self.cfg.dir / "DRAIN"
        try:
            return f.exists() and time.time() - f.stat().st_mtime < 3 * 3600
        except OSError:
            return False

    async def dispatch(self, labs):
        """Every two minutes, per autopilot lab: bring started steps in line with their sessions, then start the first
        waiting step that can run (not while a deploy drains: see draining)."""
        if self.draining():
            return
        for pid in (self.cfg.get("autopilot") or {}).get("labs") or []:
            if self.lab_paused(pid):
                continue
            try:
                d = await asyncio.to_thread(labs.read, pid)
            except Exception:  # noqa: BLE001 - a lab that can't be read starts nothing
                continue
            with contextlib.suppress(Exception):
                self.reconcile(pid, d)
            qs = {str(q.get("id")): q for q in d.get("questions") or []}
            for it in [i for i in self.queue(pid) if i["status"] == "queued"]:
                why = self.item_block(pid, it, qs.get(it["question"]), lab=d)[0]
                with contextlib.suppress(Exception):
                    self._note_wait(it["id"], why)
                if why is None:
                    try:
                        await self.start_item(it["id"], labs)
                    except Exception as e:  # noqa: BLE001 - one bad step mustn't stop the queue: hold it with the reason
                        with self._qlock:
                            items = self.db.get_state("work_queue", [])
                            for i in items:
                                if i["id"] == it["id"] and i["status"] in WAITING:
                                    i["note"] = f"didn't start: {e}"
                                    _move(i, "held", "mission control", i["note"])
                            self._save_queue(items)
                    break

    def _start_env(self) -> dict:
        """The machine as a step starts (research records, capture 4): sessions running, free disk, CPU and memory load,
        and whether this PC's farm worker runs. Cheap: the compute status is cached."""
        out = {"running": sum(1 for s in self.db.sessions() if s["status"] in LIVE)}
        with contextlib.suppress(Exception):
            out["disk_gb"] = round(shutil.disk_usage(self.cfg.dir).free / 1e9, 1)
        with contextlib.suppress(Exception):
            c = self.compute.status(max_age=120) if getattr(self, "compute", None) else None
            if c and c.get("available"):
                out.update(cpu=c.get("load"), mem=c.get("mem"), farm_worker=bool((c.get("worker") or {}).get("running")))
        return out

    def _note_wait(self, iid: str, why: str | None):
        """Why a queued step can't start right now, kept on the step whenever the reason changes (numbers aside, so a pace
        that moves a point isn't a new reason). The scheduler's decisions can't be rebuilt afterwards otherwise. It's saved
        without notifying the page, so the Lab doesn't refetch the queue for it."""
        key = re.sub(r"[\d.:]+", "#", why or "")
        it = next((i for i in self.queue() if i["id"] == iid), None)
        w = (it or {}).get("waits") or []
        if not it or (w and w[-1].get("key") == key) or (not w and why is None):
            return
        with self._qlock:
            items = self.db.get_state("work_queue", [])
            for i in items:
                if i["id"] == iid:
                    i["waits"] = ((i.get("waits") or []) + [{"ts": time.time(), "reason": (why or "free to start")[:300], "key": key}])[-40:]
            self.db.set_state("work_queue", items)

    def queue_text(self, pid: str, labs_data: dict | None = None) -> str:
        qs = {str(q.get("id")): q for q in (labs_data or {}).get("questions") or []}
        lines = []
        for n, i in enumerate([i for i in self.queue(pid) if i["status"] in WAITING], 1):
            why = self.item_block(pid, i, qs.get(i["question"]), lab=labs_data)[0]
            lines.append(f"{n}. step {i['id']}: {i['question']} {i['kind']}{' (' + i['mode'] + ')' if i.get('mode') else ''}"
                         f"{' on ' + i['model'] if i.get('model') else ''}"
                         f"{''.join(' (' + e + ' put it on ' + a['to'] + ')' for e, a in (i.get('arms') or {}).items() if a.get('changed'))}"
                         f" [{LOADS.get(i.get('load') or 'tokens')}]: {i['text'] or 'as the plan says'}"
                         + (" [held by the director]" if i["status"] == "held" else f" [waiting: {why}]" if why else " [starts next]"))
        for i in [i for i in self.queue(pid) if i["status"] in ("started", "interrupted", "review")]:
            lines.append(f"- step {i['id']}: {i['question']} {i['kind']}: {_title(i['text'])} [{i['status']}"
                         + (f", session {i['session']}" if i.get("session") else "") + "]")
        return "\n".join(lines) or "(empty)"

    def road(self, pid: str, d: dict | None, labs) -> list[dict]:
        """Each direction's road to a publication the director reviews and pushes (see labs.publication_road)."""
        if not d or not d.get("available"):
            return []
        stranded = {x["where"].split()[-1] for x in labs._unpushed(d["spec"]["repo"])}
        return publication_road(pid, d, self.db.sessions(), stranded)

    def push_handoffs(self, labs) -> list[str]:
        """Push finished research and check sessions' committed work to the lab's private repository as `mc/<session>`
        (never another branch, never forced), so their evidence is on GitHub for the registry and the publication: the
        director's decision (2026-11-27) that everything angles toward a publication they review. Autopilot labs only;
        idle sessions only; uncommitted files stay where they are."""
        pushed = []
        for pid in (self.cfg.get("autopilot") or {}).get("labs") or []:
            for x in self.db.sessions():
                if (x.get("project") != pid or x.get("relation") not in ("verify", "investigation") or x["status"] in LIVE
                        or x.get("bg") or not str(x.get("branch") or "").startswith("mc/")):
                    continue
                if self._push_session(x):
                    pushed.append(x["id"])
        return pushed

    def _push_session(self, x: dict) -> str | None:
        """Push one session's commits to origin as its own `mc/<session>` branch; the commit pushed, or None. Only ever from
        Spider Lab's own worktree for that session (worktrees/<repo>/<session>, checked out on mc/<session>): a
        session working anywhere else is never pushed."""
        wt, branch = Path(x.get("cwd") or ""), str(x.get("branch") or "")
        try:
            own = wt.name == x["id"] and wt.resolve().parent.parent == (self.cfg.dir / "worktrees").resolve()
        except OSError:
            own = False
        if not own or branch != f"mc/{x['id']}" or not (wt / ".git").exists():
            return None
        if git(wt, "rev-parse", "--abbrev-ref", "HEAD", check=False, timeout=30).stdout.strip() != branch:
            return None
        ahead = git(wt, "rev-list", "--count", "HEAD", "--not", "--remotes=origin", check=False, timeout=30).stdout.strip()
        if not ahead.isdigit() or int(ahead) == 0:
            return None
        # never to a public repository (2026-11-29: the TCG lab lists the public pre-registration repo, so a check there
        # would have published its work as a branch); when GitHub can't say, not now (a later pass tries again)
        public = self._repo_public(x.get("repo") or "")
        if public is not False:
            held = self.__dict__.setdefault("_held_public", set())
            if public and x["id"] not in held:
                held.add(x["id"])
                self.emit(x["id"], "system", {"text": f"Spider Lab didn't push this session's work: {x.get('repo')} is public "
                                                      f"on GitHub, and a session's work only goes to a private repository. It "
                                                      f"stays in this session's worktree, on {branch}."})
            return None
        if git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}", check=False, timeout=180).returncode != 0:
            return None
        sha = git(wt, "rev-parse", "--short", "HEAD", check=False).stdout.strip()
        self.emit(x["id"], "system", {"text": f"Spider Lab pushed this session's work to GitHub: origin/{branch} at {sha}."})
        return sha

    def _repo_public(self, repo: str) -> bool | None:
        """Whether a lab repository is public on GitHub: True, False (private, or not on GitHub at all), or None (GitHub
        didn't answer). Asked without credentials, so only a public repository is found; kept for six hours."""
        url = str((self.cfg.repos.get(repo) or {}).get("url") or "")
        m = re.match(r"(?:https://|git@)github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
        if not m:
            return False
        seen = self.__dict__.setdefault("_visibility", {})
        if repo in seen and time.time() - seen[repo][0] < 6 * 3600:
            return seen[repo][1]
        req = urllib.request.Request(f"https://api.github.com/repos/{m[1]}/{m[2]}",
                                     headers={"User-Agent": "spiderlab", "Accept": "application/vnd.github+json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                public = json.loads(r.read()).get("private") is False
        except urllib.error.HTTPError as e:
            if e.code != 404:
                return None  # rate-limited or failing: unknown
            public = False  # a private repository is a 404 to an anonymous caller
        except (OSError, ValueError):
            return None
        seen[repo] = (time.time(), public)
        return public

    def starving(self, pid: str, d: dict | None) -> list[str]:
        """What could take work for this lab right now but has nothing queued that would use it: a plan with headroom
        (ChatGPT, Claude) or the CPU with free cores. While one waits on its limit, another picks up work. Empty while the
        lab's own gate is shut."""
        if not d or not d.get("available") or self.gate(pid):
            return []
        qs = {str(q.get("id")): q for q in d.get("questions") or []}
        anyq = next((q for q in qs.values() if str(q.get("priority", "")).lower() in ACTIVE_PRIOS), None)
        if not anyq:
            return []
        waiting = [i for i in self.queue(pid) if i["status"] == "queued"]
        runs_on = {self.item_block(pid, i, qs.get(i["question"]), gate=False)[1] for i in waiting
                   if (i.get("load") or "tokens") in ("tokens", "both")}
        on = self.providers_on()
        out = [PROVIDER_NAME[p] for p in ("codex", "claude") if p in on and p not in runs_on
               and self.launch_block(pid, "task", str(anyq.get("id")), p, q=anyq, gate=False)[0] is None]
        room = self.cpu_room(pid)
        if (room["free"] or 0) >= self.gate_value("free_cores") and not any((i.get("load") or "tokens") in ("cpu", "both") for i in waiting):
            out.append("the CPU")
        return out

    def idle_directions(self, pid: str, d: dict | None, sessions: list | None = None) -> list[dict]:
        """The lab's primary and secondary directions with nothing moving: nothing on them is running (no session
        working, with background work or a wake-up rule), nothing has moved on them for `autopilot.idle_hours` (default
        2), nothing waits in the queue for them, and they wait on no decision (the header's `decision`, or an open inbox
        item naming them). The steward is asked to queue their next steps."""
        if not d or not d.get("available"):
            return []
        now, hours = time.time(), float((self.cfg.get("autopilot") or {}).get("idle_hours", 2))
        sessions = self.db.sessions() if sessions is None else sessions
        asks = " ".join(f"{i.get('title', '')} {i.get('body', '')}" for i in d.get("inbox") or [] if i.get("status") == "open")
        queued = {i["question"] for i in self.queue(pid) if i["status"] in OPEN}
        out = []
        for q in d.get("questions") or []:
            qid, prio = str(q.get("id")), str(q.get("priority", "")).lower()
            if prio not in ACTIVE_PRIOS or qid in queued:
                continue
            if str(q.get("decision") or "").strip() or re.search(rf"\b{re.escape(qid)}\b", asks):
                continue
            tasks = (q.get("sections") or {}).get("Tasks", "")
            mine = [s for s in sessions if s.get("project") == pid and (s.get("target") == f"lab:{pid}:{qid}" or s["id"] in tasks)]
            if any(s["status"] in LIVE or s.get("bg") or s.get("wake") for s in mine):
                continue
            last = max([float(s.get("updated") or 0) for s in mine] or [0.0])
            if last and now - last < hours * 3600:
                continue
            out.append({"question": qid, "title": q.get("title", ""), "priority": prio,
                        "hours": round((now - last) / 3600, 1) if last else None})
        return out

    async def check_autopilot(self, labs):
        """Keep the labs moving (every ten minutes), whether or not the director is around. An autopilot lab's steward is
        asked, at most every `autopilot.every_hours` (default 4), to queue next steps for any direction with nothing
        running, nothing queued and no decision asked (Spider Lab itself starts queued steps: see `dispatch`). An idle
        research session that an active direction's Tasks name (or a task Spider Lab started for it) is nudged to
        continue. Never while a session has a wake-up rule or background work, never after it reported `blocked` or
        `done`, never into a plan at its hard stop or ahead of its weekly pace. No new sessions, no new directions."""
        if self.draining():
            return
        ap, now = self.cfg.get("autopilot") or {}, time.time()
        every = 3600 * float(ap.get("every_hours", (self.cfg.get("afk") or {}).get("every_hours", 4)))
        with contextlib.suppress(Exception):  # evidence on GitHub before anything reads the registry
            await asyncio.to_thread(self.push_handoffs, labs)
        sessions, assigned, reads = self.db.sessions(), {}, {}
        # A session whose queue step has closed (handed back, done, failed, blocked or cancelled) has nothing left to
        # keep moving: a nudge only sets it redoing finished work. On 2026-11-28 two finished TCG sessions, nudged,
        # went back to reading card scans one of them had already checked, after the steward had moved the work on.
        steps = self.db.get_state("work_queue", []) + self.db.get_state("work_archive", [])
        closed = ({i["session"] for i in steps if i.get("session") and i.get("status") in ("review", "done", "failed", "blocked", "cancelled")}
                  - {i["session"] for i in steps if i.get("session") and i.get("status") in ("queued", "held", "started", "interrupted")})
        for pid in list(self.cfg.projects):
            if self.lab_paused(pid):  # paused or archived: nothing automatic, nudges included
                continue
            try:
                d = reads[pid] = await asyncio.to_thread(labs.read, pid)
            except Exception:  # noqa: BLE001 - a lab that can't be read just isn't nudged
                continue
            for q in (d.get("questions") or []) if d.get("available") else []:
                if str(q.get("priority", "")).lower() in ACTIVE_PRIOS:
                    tasks = (q.get("sections") or {}).get("Tasks", "")
                    finished = {x for line in tasks.splitlines() if "[done]" in line.lower() for x in re.findall(r"\b\d{4}-[0-9a-f]{6}\b", line)}
                    for s in sessions:
                        if s["id"] in finished or s["id"] in closed:  # its task is recorded as done, or its step closed
                            continue
                        if s["project"] == pid and (s["id"] in tasks or s.get("target") == f"lab:{pid}:{q.get('id')}"):
                            assigned[s["id"]] = q.get("id")
        nudged, pace = self.db.get_state("afk_nudged", {}), self.pace()
        for pid in ap.get("labs") or []:
            st, key = self.steward_of(pid), "steward:" + pid
            if (self.lab_paused(pid) or not st or st["status"] != "idle" or st.get("bg") or now - nudged.get(key, 0) < every or self._plan_busy(st["provider"])
                    or pace.get(st["provider"], {}).get("state") == "over"  # the steward's own turns keep to its plan's pace
                    or any(not w.get("every") for w in st.get("wake") or [])):  # it waits on a job of its own and wakes itself
                continue
            d = reads.get(pid) or {}
            idle = self.idle_directions(pid, d, sessions)
            road = await asyncio.to_thread(self.road, pid, d, labs)
            undrafted = [r for r in road if r["eligible"] and not r["record"]]
            starving = self.starving(pid, d)
            unresolved = [i for i in self.queue(pid) if i["status"] == "review" and now - float(i.get("finished") or now) > 1800]
            if not idle and not undrafted and not starving and not unresolved:
                continue  # everything moving, nothing publishable waiting, no plan short of work: no turn spent
            # What could give the steward new steps to queue: the registry, which directions sit idle or have claims to
            # draft, and the queue itself (a plan's headroom coming and going doesn't add plan steps).
            sig = json.dumps([d.get("sha"), [x["question"] for x in idle], [[r["question"], r["eligible"]] for r in undrafted],
                              [[i["id"], i["status"]] for i in self.queue(pid) if i["status"] in OPEN]])
            sigs = self.db.get_state("autopilot_sig", {})
            tail = self.db.recent_events(st["id"], 0, 1, ("assistant",))
            if (sigs.get(key) == sig and now - nudged.get(key, 0) < 12 * 3600 and tail
                    and IDLE_RE.search(tail[0]["data"].get("text") or "")):
                continue  # it answered `STATUS: idle` and nothing has changed since: asking again would spend a turn for nothing
            still = ("These directions have nothing running or queued and wait on no decision: " + "; ".join(
                f"{x['question']} ({x['title']})" + (f", quiet for {x['hours']} h" if x["hours"] else "") for x in idle) + ". ") if idle else ""
            still += ("Claims qualify for publication with no record drafted: " + "; ".join(
                f"{r['question']} {', '.join(r['eligible'])}" for r in undrafted) + ". ") if undrafted else ""
            still += ("Steps handed back and still unresolved (close each with resolve_step): " + "; ".join(
                f"step {i['id']} ({i['question']}: {_title(i['text'])}, session {i.get('session')})" for i in unresolved) + ". ") if unresolved else ""
            still += (f"{' and '.join(starving)} can take work now but nothing queued uses {'it' if len(starving) == 1 else 'them'}: "
                      "queue plan steps that fit (each with its load), so one resource picks up work while another waits on "
                      "its limit.") if starving else ""
            root = Path(__file__).resolve().parent.parent
            msg = AUTOPILOT_NUDGE.format(**method_words(self.lab_methods(pid)), idle=still, road=road_text(road), sid=st["id"], py=sys.executable, ahead=QUEUE_AHEAD,
                                         tool=root / "tools" / "mc-launch.py", queue=self.queue_text(pid, d), pace=self.pace_text(),
                                         models=self.models_text())
            try:
                await self.send(st["id"], DIRECTOR_NOTE + msg, via={"nudge": True, "autopilot": True})
            except Blocked:
                continue
            nudged[key], sigs[key] = now, sig
            self.db.set_state("afk_nudged", nudged)
            self.db.set_state("autopilot_sig", sigs)
        for sid, qid in assigned.items():
            s = self.db.session(sid)
            if (not s or s["status"] != "idle" or s.get("archived") or s.get("relation") in ("steward", "review", "verify", "tutor", "advisor")
                    or s.get("wake") or s.get("bg") or now - (s.get("updated") or 0) < every or now - nudged.get(sid, 0) < every
                    or self._plan_busy(s["provider"]) or pace.get(s["provider"], {}).get("state") == "over"):
                continue
            tail = self.db.recent_events(sid, 0, 1, ("assistant",))
            lines = [x for x in ((tail[0]["data"].get("text") or "") if tail else "").strip().splitlines() if x.strip()]
            m = STATUS_RE.search(lines[-1]) if lines else None
            if m and m.group(1).lower() in ("blocked", "done"):
                continue
            try:
                await self.send(sid, f"{NUDGE}\n\n(Your direction: {qid}.)", via={"nudge": True})
            except Blocked:
                continue
            nudged[sid] = now
            self.db.set_state("afk_nudged", nudged)

    async def check_wakes(self):
        """Fire due wake-up rules (called every half minute). A rule waits while its session is mid-turn or
        paused, so loops never stack up; a repeating rule is rescheduled from when it fires. While a deploy drains,
        due rules wait: they fire after the restart."""
        if self.draining():
            return
        for s in self.db.sessions():
            rules = s.get("wake") or []
            if not rules or s["status"] in LIVE or s["status"] == "paused":
                continue
            if s.get("project") and self.lab_paused(s["project"]) and (st := self.steward_of(s["project"], live=False)) and st["id"] == s["id"]:
                continue  # the director paused this lab: its steward's weekly update waits until it resumes
            due = [r for r in rules if (r.get("path") and Path(r["path"]).exists()) or (r.get("at") and time.time() >= r["at"])]
            for r in due[:1]:  # one message per check: the next waits for this turn to end
                text, seen = r["text"].replace("{date}", time.strftime("%Y-%m-%d")), r.get("seen")
                if r.get("digest_project"):
                    digest, seen = self._project_digest(r["digest_project"], r.get("seen") or {}, skip=s["id"])
                    text += "\n\n# Session digests since your last update\n\n" + digest
                try:
                    await self.send(s["id"], text, via={"wake": _wake_when(r)})
                except Blocked:
                    continue  # a plan limit: try again next time
                if r.get("every"):
                    rules = [{**x, "at": time.time() + x["every"] * 60, "fired": x.get("fired", 0) + 1,
                              **({"seen": seen} if seen is not None else {})}
                             if x["id"] == r["id"] else x for x in rules]
                else:
                    rules = [x for x in rules if x["id"] != r["id"]]
                self.update(s["id"], wake=rules or None)

    # ---- reviewers -----------------------------------------------------------------------------
    async def review(self, targets: list[str], provider: str | None = None, model: str | None = None,
                     watch: bool = True, question: str = "") -> dict:
        """Start a reviewer: a read-only chat agent given the chosen sessions' recent transcripts, to talk
        them over with the director. While watching, it is shown each new turn of those sessions and
        speaks up (a suggestion on the session and a pop-up) only when something matters."""
        ss = [self._get(t) for t in dict.fromkeys(targets or [])]
        if not ss:
            raise ValueError("choose at least one session to review")
        if any(s["relation"] == "review" for s in ss):
            raise ValueError("a reviewer can't review another reviewer")
        provider = provider or self.default_provider("codex")[0]
        budget = max(4000, 40000 // len(ss))
        parts = [f"=== Chat {i}: \"{s['title']}\" ({self._about(s)}) ===\n{self._digest(s['id'], budget=budget)[0] or '(nothing yet)'}"
                 for i, s in enumerate(ss, 1)]
        ask = question.strip() or ("Start with a short read of where things stand (three to five bullets), then "
                                   "your top suggestions.")
        prompt = (f"{REVIEWER}\n\nThe director is sharing {len(ss)} chat{'s' if len(ss) > 1 else ''} with you, "
                  "oldest messages first.\n\n" + "\n\n".join(parts) + f"\n\n---\nThe director: {ask}")
        projects = {s["project"] for s in ss}
        mode = {"codex": "read-only"}.get(provider)  # a Claude reviewer gets read-only tools instead of a mode
        via = {"review": [{"session": s["id"], "title": s["title"]} for s in ss], "question": question.strip()}
        r = await self.create(provider, prompt, project=projects.pop() if len(projects) == 1 else None, model=model,
                              repo="", title=("Review: " + " + ".join(s["title"] for s in ss))[:120], mode=mode,
                              parent=ss[0]["id"], relation="review", via=via)
        self.db.update_session(r["id"], watch={"on": bool(watch), "targets": [s["id"] for s in ss],
                                               "seen": {s["id"]: self.db.last_id(s["id"]) for s in ss}})
        self.hub.publish({"type": "session", "session": self.db.session(r["id"])})
        return {"session": r["id"]}

    def set_watch(self, sid: str, on: bool):
        s = self._get(sid)
        if s["relation"] != "review":
            raise ValueError("only a reviewer watches other sessions")
        w = dict(s.get("watch") or {})
        w["on"] = bool(on)
        if on:  # from now on: earlier turns were shared already, or deliberately not watched
            w["seen"] = {t: self.db.last_id(t) for t in w.get("targets", [])}
        self.update(sid, watch=w)
        self.emit(sid, "system", {"text": "Watching: new turns in the reviewed chats are shared with the reviewer, "
                                          "and its suggestions pop up." if on else "Stopped watching."})

    async def _feed_reviewer(self, rid: str):
        """Show a watching reviewer the new turns of the chats it reviews, if any produced an answer."""
        r = self.db.session(rid)
        w = dict((r or {}).get("watch") or {})
        if not r or r.get("archived") or not w.get("on") or r["status"] in ("ended", "error", "paused"):
            return
        if r["status"] != "idle" or rid in self._feeding:  # busy: share it when the reviewer's turn ends
            self.db.update_session(rid, watch={**w, "missed": True}, updated=r["updated"])
            return
        seen, parts, names = dict(w.get("seen") or {}), [], []
        for t in w.get("targets", []):
            s = self.db.session(t)
            if not s or not self.db.recent_events(t, seen.get(t, 0), 1, ("assistant",)):
                continue
            text, _ = self._digest(t, after=seen.get(t, 0), budget=12000)
            seen[t] = self.db.last_id(t)
            parts.append(f"=== New in \"{s['title']}\" ({self._about(s)}) ===\n{text}")
            names.append({"session": t, "title": s["title"]})
        w.update(seen=seen, missed=False)
        if names:
            w.update(pending=names, after=self.db.last_id(rid))
        self.db.update_session(rid, watch=w, updated=r["updated"])
        if not names:
            return
        prompt = ("[Automatic update: you are watching these chats for the director, who may not be reading along.]\n\n"
                  + "\n\n".join(parts) + "\n\n---\nIf this changes anything the director should know, check or decide, "
                  "say it in at most three short bullets, naming the chat. Otherwise reply with exactly: NOTHING")
        self._feeding.add(rid)
        try:
            await self.send(rid, prompt, via={"auto": True, "review": names})
        except Exception as e:  # noqa: BLE001 - e.g. a plan limit: the next turn tries again
            self.db.update_session(rid, watch={**w, "pending": None, "missed": True}, updated=r["updated"])
            self.emit(rid, "system", {"text": f"Couldn't share the latest turns: {e}"})
        finally:
            self._feeding.discard(rid)

    async def _reviewer_replied(self, r: dict):
        """A reviewer's turn ended. If it answered an automatic update with something other than
        NOTHING, put the suggestion on the reviewed sessions and pop it up on every dashboard."""
        w = dict(r.get("watch") or {})
        names, after = w.pop("pending", None), w.pop("after", 0)
        if names:
            self.db.update_session(r["id"], watch=w, updated=r["updated"])
            last = self.db.recent_events(r["id"], after, 1, ("assistant",))
            text = (last[0]["data"].get("text") or "").strip() if last else ""
            if text and not NOTHING_RE.match(text):
                for n in names:
                    self.emit(n["session"], "suggestion", {"text": text, "reviewer": r["id"], "title": r["title"]})
                self.hub.publish({"type": "suggestion", "reviewer": r["id"], "title": r["title"], "text": text[:600],
                                  "sessions": [n["session"] for n in names]})
        if w.get("missed"):
            await self._feed_reviewer(r["id"])

    def _about(self, s: dict) -> str:
        proj = self.cfg.projects.get(s["project"] or "", {}).get("name", s["project"] or "no project")
        return f"{_label(s)}, {proj}, {s['status']}" + (f", branch {s['branch']}" if s.get("branch") else "")

    def _digest(self, sid: str, after: int = 0, budget: int = 12000) -> tuple[str, int]:
        """A session's recent conversation as plain text for another agent, keeping the newest within budget."""
        evs = self.db.recent_events(sid, after, 800, ("user", "assistant", "tool", "verdict", "error"))
        lines, tools = [], {}
        for e in evs:
            d = e["data"]
            if e["kind"] == "user":
                v = d.get("via") or {}
                who = ("director" if not v or v.get("decision") or v.get("clarify") else "operator, for the director" if v.get("operator")
                       else "mission control" if any(k in v for k in ("nudge", "afk", "wake", "autopilot", "queue"))
                       else f"handed over from \"{v.get('title') or 'another session'}\"")
                lines.append(f"[{who}] {_clip(d.get('text', ''), 2500)}")
            elif e["kind"] == "assistant":
                lines.append(f"[agent] {_clip(d.get('text', ''), 6000)}")
            elif e["kind"] == "tool":  # a tool's events arrive in parts: started, then completed or failed
                t = tools.setdefault(d.get("item") or e["id"], {})
                t.update({k: v for k, v in d.items() if v is not None})
                if t.get("status") in ("completed", "failed"):
                    lines.append(f"[tool {t.get('name', '')}, {t['status']}] {_clip(t.get('summary') or '', 200)}")
            else:
                lines.append(f"[{e['kind']}] {_clip(d.get('text', ''), 500)}")
        out, used = [], 0
        for line in reversed(lines):
            if used + len(line) > budget:
                out.append("[earlier messages omitted]")
                break
            out.append(line)
            used += len(line)
        return "\n\n".join(reversed(out)), (evs[-1]["id"] if evs else after)

    def _record_verdict(self, s: dict):
        last = [e for e in self.db.events(s["id"]) if e["kind"] == "assistant"][-1:]
        verdict = verdict_of(last[0]["data"].get("text", "") if last else "")
        self.update(s["parent"], verdict=f"{verdict} ({_label(s)}, {s['id']})")
        self.emit(s["parent"], "verdict", {"text": f"Verification by {_label(s)}: {verdict}.", "verdict": verdict,
                                           "verifier": s["id"]})

    # ---- startup -----------------------------------------------------------------------------
    @_queue_locked
    def recover(self):
        """After a restart no provider process is attached: live sessions become idle (resumable). A queued step whose
        session was cut off mid-turn, or lost its background job, is marked interrupted, never started again as a
        second copy: the next queue pass resumes it in the same session (see reconcile). A deploy's drain ends here: the
        restart it waited for has happened."""
        (self.cfg.dir / "DRAIN").unlink(missing_ok=True)
        cut = {s["id"]: ("Spider Lab restarted mid-turn" if s["status"] in LIVE else "the restart ended its background job")
               for s in self.db.sessions(include_archived=True) if s["status"] in LIVE or s.get("bg")}
        items = self.db.get_state("work_queue", [])
        settled = self._settle_launches(items)
        hit = [i for i in items if i["status"] == "started" and i.get("session") in cut]
        for i in hit:
            _move(i, "interrupted", "mission control", cut[i["session"]])
        if hit or settled:
            self.db.set_state("work_queue", items)
        for s in self.db.sessions(include_archived=True):
            if s["status"] in LIVE:
                self.db.update_session(s["id"], status="idle")
                self.db.add_event(s["id"], "system", {"text": "Spider Lab restarted during this turn. "
                                                              "Send a message to resume the session."})
            if s.get("bg"):  # background tasks lived in the agent process, which the restart ended
                self.db.update_session(s["id"], bg=None, updated=s["updated"])
                self.db.add_event(s["id"], "system", {"text": "Spider Lab restarted, which ended this session's "
                                                              "background tasks: " + "; ".join(t.get("desc") or k for k, t in s["bg"].items())
                                                              + ". Set a wake-up rule if it was waiting on a detached job."})
        for a in self.db.approvals():
            self.db.decide_approval(a["id"], "cancelled", "Spider Lab restarted")

    def _get(self, sid: str) -> dict:
        s = self.db.session(sid)
        if not s:
            raise ValueError(f"no session {sid}")
        return s


def _own_folders(root: Path, slug: str) -> list[Path]:
    """A publication's folders in the public repository: exactly <date>-<slug> (`*-{slug}` also matched other
    publications ending in it: withdrawing "bound" took "lower-bound" down too)."""
    own = re.compile(rf"\d{{4}}-\d{{2}}-\d{{2}}-{re.escape(slug)}")
    return sorted(p for p in root.iterdir() if p.is_dir() and own.fullmatch(p.name)) if root.is_dir() else []


def _same_url(a, b) -> bool:
    """Two repository URLs or paths naming the same repository (case, a trailing slash or .git aside)."""
    n = [re.sub(r"(\.git)?/*$", "", str(x or "").strip().replace("\\", "/")).lower() for x in (a, b)]
    return bool(n[0]) and n[0] == n[1]


def _move(it: dict, status: str, by: str, note: str = "") -> None:
    """A step's state change, recorded: when, to what, by whom, why."""
    it.setdefault("history", []).append({"ts": time.time(), "status": status, "by": by, **({"note": str(note)[:500]} if note else {})})
    it["status"] = status


def _inbox_match(d: dict | None, text: str, open_only: bool = True) -> dict | None:
    """The lab's inbox item a step names (by its title, or enough of it), open ones only by default."""
    t = re.sub(r"\W+", " ", str(text or "")).strip().lower()
    if len(t) < 4:
        return None
    for i in (d or {}).get("inbox") or []:
        if open_only and i.get("status") != "open":
            continue
        title = re.sub(r"\W+", " ", str(i.get("title") or "")).strip().lower()
        if title and (t in title or title in t):
            return i
    return None


def _last_error(db, s: dict) -> str:
    e = db.recent_events(s["id"], 0, 1, ("error",))
    return f"its session stopped: {str(e[0]['data'].get('text') or '')[:200]}" if e else ""


def _quote(text: str) -> str:
    return "\n".join("> " + x for x in text.splitlines())


def _title(prompt: str) -> str:
    line = next((x.strip() for x in prompt.strip().splitlines() if x.strip()), "New session")
    line = re.sub(r"^[#>*\-\s]+", "", line)
    return line[:80] + ("…" if len(line) > 80 else "")


def _wake_when(r: dict) -> str:
    if r.get("path"):
        return f"when {r['path']} exists"
    if r.get("every"):
        return f"every {r['every']:g} min"
    return f"at {time.strftime('%H:%M', time.localtime(r['at']))}"


def _clip(text: str, n: int) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[:n] + " …[cut]"


def _label(s: dict) -> str:
    if s["provider"] == "manual":
        return s.get("target") or "manual"
    return f"{s['provider']}{'/' + s['model'] if s.get('model') else ''}"


def dumps(o) -> str:
    return json.dumps(o, default=str, ensure_ascii=False)
