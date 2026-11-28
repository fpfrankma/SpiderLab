# Spider Lab: vision and architectural principles

*Written 2026-11-26 from the director's product brief. Revise it when practice teaches us otherwise.*

> **Scope:** Spider Lab serves the director's own labs (mathematics, and computational game theory); it is
> research infrastructure, not a product. Operational maturity first, then maintenance mode. The principles below
> guide every change.

## The three verification modes

Kept distinct because they are different evidence: **blind independent derivation** (the checker gets the claims,
definitions and established background, never the manuscript or proposed solution), **adversarial audit** (the
checker gets the proposed proof and tries to break it), **evidence reproduction** (the checker re-runs computations,
re-validates certificates, reproduces experiments from the artifacts). The mode is recorded with every verdict.

## The steward as chief of staff

The steward keeps the registry and writes the daily briefing, and also watches the lab as a whole: duplicated work,
stalled investigations, competing priorities, consolidation, whether directions still look promising, and what the
director should learn next. It recommends; it never silently changes a scientific conclusion or the lab's priorities.
Its repository access is limited to `lab/` on the lab's authorized branch; shared-branch protections and sandbox
safeguards stay in place.

## Why it exists

AI researchers can now produce mathematical arguments, experiments and literature reviews faster than the person
directing them can absorb. The bottleneck has moved from generating research to **understanding, checking and
directing** it. Spider Lab exists to widen that bottleneck: to make increasingly capable scientific
intelligence more understandable, manageable, accountable and useful to the humans directing it.

The human remains the principal investigator. Spider Lab optimizes for meaningful, understandable,
defensible scientific progress, not for agent autonomy, task completion or volume of output.

## What it is, and what it isn't

- **It is** the oversight and research-management layer through which a person directs an AI-assisted lab: the
  research program, the state of every question, the evidence behind every claim, the decisions only the human
  can make, and the knowledge the human needs to make them.
- **It isn't** an autonomous AI scientist, and it doesn't compete to build one. It should become *more* useful
  as models improve, because more capable researchers make the oversight problem bigger.
- **Agent orchestration is not our distinction.** Running Claude Code and Codex in worktrees, approval gates,
  review queues and event logs are commonplace. We keep them because the
  labs need them, not because they are new.

## Principles

1. **Comprehension first.** Every significant question and finding is explained at three levels (executive,
   non-specialist, technical) that describe the same research. Simpler levels never hide uncertainty or
   inflate conclusions. Terms link to a glossary; prerequisites are listed in learning order. Using Spider
   Lab should make the director a better researcher over time, not outsource their understanding.
2. **Integrity is structural.** A claim's evidence standing (speculation through externally reviewed, or
   refuted), its novelty, significance and reproducibility are separate axes. Every status links to evidence.
   The author of a result never verifies it. Failed claims, negative results and errors are kept, never
   overwritten. No completion percentages: milestones, obligations and stated uncertainty instead.
3. **The repository is the authority.** Research records and evidence live as Markdown in each lab's Git
   repository: versioned, diffable, portable and readable without Spider Lab. Spider Lab reads
   them and never becomes a second, conflicting source of truth.
4. **Research first, sessions second.** People navigate lab → field → direction → question → evidence. Agent
   sessions are investigations attached to questions, one tap away, not the organizing unit.
5. **Decisions, not notifications.** The inbox holds only what needs human judgement: new directions,
   verification of candidates, significant compute, methodological assumptions, abandonment, outside
   expertise, readiness for review or publication. Routine activity stays out of the way.
6. **Provider- and discipline-neutral.** Claude, Codex, other agents, humans and compute workers are all
   researchers with roles. Labs name their own pipeline stages, status classes and terms; mathematics is
   one configuration, not the architecture.
7. **Local-first, small, calm.** One process, SQLite for operational state, Git for knowledge, no framework
   on the page, secure remote access over Tailscale. Build what a real lab needs now; resist enterprise
   project-management sprawl.
8. **Respect every boundary.** Subscription logins only, no credential handling, provider terms honoured,
   approvals never switched off. Not for clinical, wet-lab, human-subject or regulated research without the
   capabilities those require.

## The four layers, kept apart

| Layer | What it holds | Where it lives |
|---|---|---|
| Research registry | the program, questions, explanations, standing, decisions, briefings, glossary | `lab/` in the lab's repository on its coordination branch, kept by the lab steward (commits only there, fast-forward) |
| Research evidence | manuscripts, proofs, code, data, logs, reviews, formalizations | the lab's repository (research branches), linked from the registry |
| Operational state | sessions, approvals, wake-up rules, usage, queues | `~/.mission-control/mc.db` |
| Raw agent activity | every message and tool call | Spider Lab's event log and the providers' own transcripts |

Summaries are never substitutes for evidence: the registry points into the evidence, and the director can always
drill down to the proof, the run or the conversation.

## Research objects

Implemented now in the registry format ([mc/labs.py](../mc/labs.py) `FORMAT`): **lab** (objective, stages,
team, resources), **field / direction** (as attributes of questions), **research question** (statement, three
explanations, stage, standing, novelty with date, significance, reproducibility, owners, milestone, obstacle,
obligations, verification history, failed approaches, literature, prerequisites, append-only history),
**evidence** (typed supports / challenges links), **glossary term**, **decision** (inbox entries, open or
decided), **briefing**.

Deliberately not yet separate objects, until real use shows the need: hypotheses, claims and findings (they
live inside a question's results and verification sections), investigations (sessions linked by question id),
experiments and methods (preregistration section), publications, contributors beyond names and roles.

## Architecture: what already serves the vision, and what limits it

Serves it: persistent Claude and Codex sessions in worktrees; read-only reviewers that act as research referees;
independent verification by another agent; hand-offs; project memory; wake-up rules and repeating loops; tracked
background work; plan-limit guards; the evidence-first lab registry and steward.

Since added: research work and checks start from a question and carry an explicit link to it; verification runs
in five recorded modes (blind derivation, adversarial audit, evidence reproduction, Lean formalization decided by
a kernel check, statement audit on another model family); a work queue with lifecycles, dependencies and restart
recovery; a scorecard with a daily baseline.

Limits still to address:
- **Two memories.** Project `MEMORY.md` (Spider Lab's store) and the lab registry (the repository) can
  drift. The registry should become the shared memory sessions start with; `MEMORY.md` shrinks to operational
  notes.
- **Blind derivations are guarded, not sandboxed.** Claude checkers are held to their empty workspace by a hook;
  Codex checkers are on their honour. Important results deserve a restricted, read-only environment.
- **Single director, single machine.** Authentication, roles and deployment assume one person on one PC.
  Collaborators (human or AI, with CRediT-style roles) come later, deliberately.
- **Lab configuration lives in Spider Lab's config.** Fine for now; a lab should eventually be fully
  described by its own repository.
