# Spider Lab

Spider Lab is an orchestration system for running research labs with AI agents. It treats Claude and Codex agents
(ChatGPT models) as persistent research sessions. A human director sets the agenda and makes the consequential
calls; research questions, claims and evidence live in a git-backed registry, not in chat transcripts. Each claim is
checked by independent agents from a different model family, with proofs formalized in Lean 4 where possible. The
lab's own operation is measured, so changes to it can be judged against a baseline.

It runs on one machine, on the director's own Claude and ChatGPT subscriptions, and is used daily to run two labs: a
mathematics lab and a computational game-theory lab. The mathematics lab has published
[Lean 4 proofs of lower bounds on the fractional chromatic number of planar graphs without four-cycles](https://github.com/fpfrankma/fractional-coloring-planar-graphs)
(a preliminary release), with the Lean project shipped in the release and re-checked by CI on every push.

<a href="docs/demo/spiderlab-demo.mp4"><img src="docs/demo/spiderlab-demo.gif" width="300" alt="A one-minute walkthrough on a phone, from the synthetic demo: a lab's four boxes opening in turn, a question, Sessions, the Advisor answering, Compute"></a>

<sub>A minute on a phone, from the synthetic demo: a lab's four boxes opening in turn, a question, a session, the Advisor
and Compute ([video](docs/demo/spiderlab-demo.mp4) · [desktop version](docs/demo/spiderlab-demo-desktop.mp4)).</sub>

![A lab in Spider Lab: four boxes (findings, in progress, in the way, needs you), with the decision waiting on the director open under them](docs/screenshots/lab.png)

<table>
<tr>
<td width="50%"><img src="docs/screenshots/question.png" alt="A research question: each claim's standing and how it was checked (proof checked, re-run, Lean)"><br><sub>A question's claims, each with its evidence standing and three separate verification marks.</sub></td>
<td width="50%"><img src="docs/screenshots/session.png" alt="An agent session's transcript, with its tool runs folded"><br><sub>An agent's session: its report, its tool runs folded away.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/scorecard.png" alt="The scorecard: each lab's last 7 days against the 7 before"><br><sub>The scorecard: results, cost, the director's load and autonomy, week against week.</sub></td>
<td width="50%"><img src="docs/screenshots/compute.png" alt="Plan usage dials against the even weekly line"><br><sub>Each plan against its even weekly line; autopilot steers by it.</sub></td>
</tr>
</table>

<table>
<tr>
<td width="33%"><img src="docs/screenshots/phone-lab.png" alt="A lab on a phone: the four boxes, Needs you open under them"><br><sub>On a phone: a tap on a box opens its section right under the row.</sub></td>
<td width="33%"><img src="docs/screenshots/phone-findings.png" alt="Findings open: a direction with its findings unfolded"><br><sub>Findings: each direction's findings fold away behind a count.</sub></td>
<td width="33%"><img src="docs/screenshots/phone-advisor.png" alt="The Advisor: the ask box on top, the Right-now digest under it"><br><sub>The Advisor: the chat on top, the computed digest under it.</sub></td>
</tr>
</table>

<sub>All screenshots come from a synthetic demo lab (`tools/synthetic_lab.py`): invented questions and sessions, no real
research. Run it yourself with `python tools/demo.py --synthetic`.</sub>

## The idea in one picture

```
director ─────────── sets directions, answers decisions, publishes
   │  Lab page: findings · in progress · in the way · needs you, each box opening in place; the Advisor
Spider Lab ───────── persistent state (SQLite + git), scheduling, approvals, resources, publication gate
   │
   ├─ lab steward (one agent per lab) ── keeps the registry, queues the plan's next steps, records verdicts
   ├─ research agents (Claude, Codex) ── tasks under a research question, each in its own git worktree
   ├─ independent checkers ─────────── blind derivation · adversarial audit · evidence reproduction ·
   │                                     Lean formalization · statement audit (always another model family)
   └─ compute ───────────────────────── this PC's cores for searches; a separate farm, monitored read-only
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
  claim says. A lab can require Lean as the last step before anything is published, and then every release carries
  its Lean project: the gate confirms on GitHub that the release's tag holds it.
- **Resource-aware autopilot.** Steps say whether they use tokens, CPU or both. Dispatch paces each subscription
  against an even weekly line, respects concurrency and daily limits, and checks free cores and disk. Idle plan
  capacity becomes the steward's cue to propose new directions to the director, not to invent work.
- **Agents that wait without burning tokens.** An agent can start a long computation, end its turn, and be woken
  when a file appears or a time passes (`tools/mc-wake.py`).
- **Human gates where they matter.**
  - Decisions reach the director as one-minute briefs with a recommendation, an answer box and "Unclear? Ask".
  - Publication goes through a code-checked gate: claim standings, dated novelty checks, a leak scan for private
    material, and an exact-bytes rule (what goes public is the git blob that passed the scan).
  - Each result gets its own public repository. Publishing pushes the staged release there as one commit, tags it,
    and adds an entry to the lab's index that links it; it never overwrites work it didn't start from.
  - Only a click in the director's browser can publish. A DOI (Zenodo, from the GitHub release) stays the
    director's click too.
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
- **A page built for a phone first.** A lab opens on four boxes: Findings, In progress, In the way and Needs you.
  A tap opens that box's section right under them (the directions with each finding's standing, the work queue,
  what's blocked, the decisions with their briefs), one at a time, remembered per lab. The Advisor, a read-only
  analyst across every lab, puts its chat first and a computed "Right now" digest (no model call) under it.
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

    git clone https://github.com/fpfrankma/SpiderLab.git
    cd SpiderLab
    python -m venv .venv
    .venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip ...
    .venv/bin/python -m unittest discover -s tests   # end to end, with a fake app-server and a fake SDK client
    claude                                           # then /login, with your subscription
    npm install -g @openai/codex && codex login      # choose the ChatGPT sign-in
    .venv/bin/python -m mc doctor
    .venv/bin/python -m mc serve                     # http://127.0.0.1:8770

Python 3.10 or later and git, on Windows, macOS or Linux. Lean (elan) is needed only by a lab that formalizes in Lean.

**A Claude and a ChatGPT (Codex) subscription are both recommended, and either one is enough.** Two model families
give the independent checks their independence and spread the load over two plans. With one, skip the other's login
line (or set `providers.<claude|codex>.enabled` to `false` in the config): every step runs on the one that is set up,
with a note in its history, and every independent check is marked *same-family audit (only one provider configured)*
in its title, its brief, its recorded verdict and the publication dialog. A step that names a model of the missing
provider waits, saying why. `python -m mc doctor` says which are set up.

To look around without any agents or logins, `python tools/demo.py --synthetic` serves the synthetic demo lab on
http://127.0.0.1:8772/ (token: `synthetic-demo-token`), with stand-in agents. To try a fresh installation the same way,
`MC_HOME=<a new folder> python tools/simlab.py serve --providers both|claude|codex` serves it with the tests'
simulated providers (port 8774): add a lab from the page and take it through its whole life without a login.

The first run creates `~/.mission-control/` with no labs; labs are
added from the page (New lab: create a repository or import research already on the machine). Set `MC_HOME` to keep it
elsewhere. Spider Lab keeps its own clones of each lab's repositories there, and one git worktree per session. It
listens on 127.0.0.1 only. For a phone, `tailscale serve --bg 8770` publishes it over HTTPS to your tailnet; never
port-forward it.

## Layout

```
mc/core.py              sessions, events, approvals, the work queue, dispatch, checks, hand-offs, publication
mc/manage.py            lab onboarding, a lab's settings, pause/resume/archive, the limits (live config edits)
mc/labs.py              the lab registry format, its rules, the publication gate and leak scan
mc/formal.py            Lean 4 + Mathlib: shared pinned packages and the kernel check
mc/scorecard.py         the scorecard and its daily baseline
mc/providers/claude.py  Claude Agent SDK (approvals, the blind-derivation guard, cost accounting)
mc/providers/codex.py   codex app-server client
mc/projects.py          project memory, worktrees, repository activity
mc/compute.py, monitor.py  this machine's cores and jobs, plan usage, the farm (read-only)
mc/web.py               HTTP API and live event stream (aiohttp)
web/                    the page: no framework, no external requests, built for a phone first (docs/REDESIGN.md)
web-classic/            the page before the 2026-11-29 redesign, served at /classic for a while
tests/                  end-to-end tests with stand-ins for both providers (fake_claude.py, fake_codex.py)
tools/simlab.py         a fresh installation served with those stand-ins, in each provider set-up
tools/synthetic_lab.py  the synthetic demo lab; tools/screenshots.py and demo_video.py make the README's screenshots and video from it
docs/                   design notes: WORK (the queue), FORMAL (Lean), VISION
```

The Python package is still called `mc` (Spider Lab began as "Mission Control").

## Status

v1 is complete and in maintenance mode (2026-11-29): see `docs/V1.md` for what is implemented, tested and still unproven,
the measurements, and the known limitations.

This is personal research infrastructure, shared so its design can be read. It is single-user by design: there's
one director and one machine, and it is not a hosted service. All rights reserved; no license is granted to reuse
the code.
