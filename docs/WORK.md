# The work queue: how a lab runs between the director's visits

The director sets directions, answers decisions and reviews what goes public. Everything between is the work queue:
each lab's ordered list of steps, kept in Spider Lab's database (state `work_queue`, closed steps archived to
`work_archive` after two weeks, never deleted). Code: `mc/core.py`, section "the work queue".

## Scope: what a step may be

Lab → direction (a registry question whose priority is primary or secondary) → milestone or obligation → step. A
step is a **task** (an investigation, `lab_investigate`) or an independent **check** (derivation, audit, reproduction, formalization in Lean or statement audit (docs/FORMAL.md),
`lab_check`). Only the steward queues (and the director, who can also start any step now). Refused at queueing:

- a question that isn't a primary or secondary direction (new work goes to the inbox as a proposal);
- more than `MAX_AHEAD` (4) waiting steps on one direction (an endless queue is drift);
- a `decision` that names no open inbox item; an `after` that names no step.

A direction gets `autopilot.direction_budget` (default 15) started steps a rolling week; past that its steps wait for
the next milestone review (the director's Start now overrides). If nothing worthwhile and authorized is left, the
steward says `STATUS: idle`, the page shows it, and it isn't asked again until something changes (12 h at most).

## Lifecycle (stored) vs. what a step waits on (computed)

```
queued ──start──▶ started ──hands back──▶ review ──steward/director──▶ done | failed | blocked | cancelled
  ▲  held (director's pause)   │ error / restart / lost plan                         │ reopen
  │                            ▼                                                     │
  └──── new session, with ◀── interrupted ──same session, "carry on"──▶ started      │
        the handoff                 (at most MAX_RESUMES = 2, then blocked)          │
  ◀──────────────────────────────────────────────────────────────────────────────────┘
```

Every change is appended to the step's `history` (when, to what, by whom, why). A step is **done only when the steward
(or the director) resolves it with evidence**: a commit, branch or file; a check also needs a verdict. Failed keeps
the negative result. Blocked can name an inbox item: the step reopens by itself once the director answers it.

What a waiting step waits on is computed each time (`item_block` → `step_waits`, then `launch_block`), never stored:
the steps it comes after (`after`), the director's open inbox item (`decision`), its direction's weekly budget, then
resources: autopilot on, the lab's daily launches and concurrency, the plan at its hard stop (`pace.hard_stop`,
default 80% of any window), the day's Fable run, a plan more than `pace.ahead_allowed` points (default 2) ahead of
its even weekly line (token steps only), a plan that doesn't report weekly use (`pace.unknown_daily`
launches a day, shared by every lab), free CPU cores (cpu and both steps), free disk (20 GB).

## Loads

`tokens` (reading, proving, writing, checking by hand), `cpu` (a search or computation this PC runs once an agent sets
it up), `both`. A CPU step starts while a plan is ahead of its pace; a token step waits. The steward is nudged when
ChatGPT, Claude or the CPU could take work but nothing queued uses it.

## The loop (every two minutes, `dispatch`)

1. `reconcile` each autopilot lab: a started step whose session errored or ended → interrupted; whose session sat
   idle `QUIET_REVIEW` (20 min) without handing back → handed back; running with no activity `STALL` (90 min) →
   flagged to the steward once; interrupted → resumed in the same session if it's idle and its plan has room, else
   requeued to continue in a new session; blocked on a decision that's been answered → queued.
2. Start the first waiting step nothing holds back (one per lab per pass; a step can't start twice).

Hand-backs are immediate: a check's verdict (`_lab_check_done`) or a task's turn ending on its own work
(`_lab_task_done`) moves the step to review, pushes the session's commits as `mc/<session>`, and messages the
steward with the report and the step id. Every ten minutes `check_autopilot` nudges a steward with idle directions,
claims ready for a publication record, idle capacity, or hand-backs unresolved for 30 minutes.

## Restarts

Persisted state is authoritative. On start, `recover` marks steps whose session was mid-turn (or lost its background
job) interrupted; the next pass resumes them in the same session with "check your worktree, commits and detached jobs
before redoing anything". Nothing is started a second time, and detached jobs (searches, builds) are never relaunched
by Spider Lab.

A deploy drains before it restarts: while `<home>/DRAIN` exists (written by the deploy, removed at the restart,
ignored after three hours), nothing new starts. No queued steps, wake-ups, nudges or hand-offs: Spider Lab's own
messages are queued and sent after the restart. The director's messages still go through. The turns in flight finish,
and the restart comes once none is left.

## Handoff package

A step that continues an earlier session (`resumes`) is briefed with `handoff_package`: where that session's work is
(pushed first), its last report, and the step's history. A new session needs no earlier conversation.

## Decisions

The inbox stays the lab's (`lab/inbox.md`, the director's brief format). Spider Lab adds what the format can't
know: which queued steps each open item holds (shown on the decision card), so only that branch waits. When the
director decides, the steward is told which steps waited on it; they start once the item is marked decided.

## Not covered (limits)

- GPU, the TCG farm's workers and their leases: read-only here (the farm has its own coordinator).
- Quota resets: Spider Lab can't see when a plan's quota resets; interrupted steps wait for reported headroom.
- Agents other than the steward can't queue sub-steps; they ask the steward in their hand-back.
- A failed check doesn't reopen finished steps by itself: the steward decides which steps it invalidates (reopen).
