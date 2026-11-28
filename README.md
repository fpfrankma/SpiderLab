# Spider Lab

Spider Lab is an orchestration system for running research labs with AI agents. It treats Claude and Codex agents
(ChatGPT models) as persistent research sessions. A human director sets the agenda and makes the consequential
calls; research questions, claims and evidence live in a git-backed registry, not in chat transcripts. Each claim is
checked by independent agents from a different model family, with proofs formalized in Lean 4 where possible. The
lab's own operation is measured, so changes to it can be judged against a baseline.

It runs on one machine, on the director's own Claude and ChatGPT subscriptions, and is used daily to run two labs: a
mathematics lab and a computational game-theory lab. One published output so far is a
[new lower bound in extremal graph theory](https://github.com/fpfrankma/fractional-coloring-planar-graphs).

## The idea in one picture

```
director â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ sets directions, answers decisions, publishes
   â”‚  Lab page: "Right now", decisions inbox, work queue, findings and how each was verified
Spider Lab â”€â”€â”€â”€â”€â”€â”€â”€â”€ persistent state (SQLite + git), scheduling, approvals, resources, publication gate
   â”‚
   â”œâ”€ lab steward (one agent per lab) â”€â”€ keeps the registry, queues the plan's next steps, records verdicts
   â”œâ”€ research agents (Claude, Codex) â”€â”€ tasks under a research question, each in its own git worktree
   â”œâ”€ independent checkers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ blind derivation Â· adversarial audit Â· evidence reproduction Â·
   â”‚                                     Lean formalization Â· statement audit (always another model family)
   â””â”€ compute â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ this PC's cores for searches; a separate farm, monitored read-only
```

## What it does

- **Research state lives in git, not in chats.** Each lab keeps a registry on its own branch: every question at
  three levels of explanation, each claim with its own evidence standing (from speculation to formalized), the
  director's decisions, and failed attempts kept rather than erased. Code checks the registry's rules on every
  read (`mc/labs.py`), not a model.
- **A work queue with a real lifecycle.** Steps are queued, started, handed back, then done, failed or blocked
  (`docs/WORK.md`). An agent finishing its turn is not the step being done: the steward closes a step with evidence
  that has to exist (a commit, branch or file). Each step can depend on other steps or on one of the director's
  decisions, so only that branch waits. A per-direction budget keeps the queue from drifting.
- **Evidence on separate axes.** A blind derivation (statement and background only, never the proof), an
  adversarial audit (the proof, attacked) and an evidence reproduction (artifacts re-run) are different evidence and
  are never conflated. Correctness, novelty and significance are judged separately.
- **Formal verification checked by code** (`docs/FORMAL.md`). Lean 4 and Mathlib are pinned, and the prebuilt
  Mathlib is shared by every session's worktree. A formalization's verdict is Spider Lab's own kernel check, not
  the agent's report:
  - the pins are unchanged;
  - no `sorry`, extra axioms, `native_decide` or other escape hatches;
  - a clean build;
  - `#print axioms` lists only the three standard axioms.

  A separate statement audit, on the other model family, checks that each Lean statement says exactly what its
  claim says. A lab can require Lean as the last step before anything is published.
- **Resource-aware autopilot.** Steps say whether they use tokens, CPU or both. Dispatch paces each subscription
  against an even weekly line, respects concurrency and daily limits, and checks free cores and disk. Idle plan
  capacity becomes the steward's cue to propose new directions to the director, not to invent work.
- **Agents that wait without burning tokens.** An agent can start a long computation, end its turn, and be woken
  when a file appears or a time passes (`tools/mc-wake.py`).
- **Human gates where they matter.**
  - Decisions reach the director as one-minute briefs with a recommendation, an answer box and "Unclear? Ask".
  - Publication goes through a code-checked gate: claim standings, dated novelty checks, a leak scan for private
    material, and an exact-bytes rule (what goes public is the git blob that passed the scan).
  - Only a click in the director's browser can publish.
- **It measures itself** (`mc/scorecard.py`). For each lab, the last 7 days against the 7 before:
  - claims raised or lowered;
  - independent checks and their verdicts;
  - Lean pass rate;
  - tokens per finished step;
  - how long decisions waited;
  - the director's messages and time;
  - agents' busy share of the hours;
  - throughput by model.

  Each day is logged, so orchestration changes can be compared against a baseline.
- **Built to survive restarts.**
  - A step's launch is reserved durably before its session exists, so a crash never launches it twice.
  - Interrupted steps resume in their own session, with a hand-off package.
  - Queued messages persist.
  - Long jobs are never relaunched behind the director's back.

## How it connects, on subscriptions only

| | how | on which login |
|---|---|---|
| Claude | the official **Claude Agent SDK** (`claude-agent-sdk`), which runs Claude Code | the director's Claude login on this machine (`claude`, then `/login`) |
| Codex and its models | the official **`codex app-server`** (JSON-RPC over stdio), the interface Codex's own rich clients use | the director's ChatGPT sign-in on this machine (`codex login`) |
| Anything else | manual handoff: copy a prompt, paste the reply | whatever app you paste into |

What Spider Lab enforces:
- **No API keys.** It removes API-key variables from the agents' environment, refuses a Claude session that reports
  any `apiKeySource` other than `none`, and refuses Codex unless it is signed in with ChatGPT.
- **Plan limits stop new turns.** When a plan reports its limit, new turns wait for the reset instead of spilling
  into extra usage or purchased credits.
- **No credential handling.** It never reads, stores or refreshes a credential; logins happen in the official CLIs.
- **Approvals are never switched off.** There is no `bypassPermissions` and no "never ask" policy. What needs the
  director shows in the session and in "Needs you".

## Running it

    git clone https://github.com/fpfrankma/spiderlab.git
    cd spiderlab
    python -m venv .venv
    .venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip ...
    .venv/bin/python -m unittest discover -s tests   # end to end, with a fake app-server and a fake SDK client
    claude                                           # then /login, with your subscription
    npm install -g @openai/codex && codex login      # choose the ChatGPT sign-in
    .venv/bin/python -m mc doctor
    .venv/bin/python -m mc serve                     # http://127.0.0.1:8770

The first run copies `seed/` (an example configuration) into `~/.mission-control/`. Set `MC_HOME` to keep it
elsewhere. Spider Lab keeps its own clones of each lab's repositories there, and one git worktree per session. It
listens on 127.0.0.1 only. For a phone, `tailscale serve --bg 8770` publishes it over HTTPS to your tailnet; never
port-forward it.

## Layout

```
mc/core.py              sessions, events, approvals, the work queue, dispatch, checks, hand-offs, publication
mc/labs.py              the lab registry format, its rules, the publication gate and leak scan
mc/formal.py            Lean 4 + Mathlib: shared pinned packages and the kernel check
mc/scorecard.py         the scorecard and its daily baseline
mc/providers/claude.py  Claude Agent SDK (approvals, the blind-derivation guard, cost accounting)
mc/providers/codex.py   codex app-server client
mc/projects.py          project memory, worktrees, repository activity
mc/compute.py, monitor.py  this machine's cores and jobs, plan usage, the farm (read-only)
mc/web.py               HTTP API and live event stream (aiohttp)
web/                    the page: no framework, no external requests, built for a phone first
tests/                  end-to-end tests with stand-ins for both providers
docs/                   design notes: WORK (the queue), FORMAL (Lean), VISION
```

The Python package is still called `mc` (Spider Lab began as "Mission Control").

## Status

This is personal research infrastructure, shared so its design can be read. It is single-user by design: there's
one director and one machine, and it is not a hosted service. All rights reserved; no license is granted to reuse
the code.
