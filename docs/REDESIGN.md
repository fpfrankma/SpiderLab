# Spider Lab redesign (2026-11-29)

Branch `pc/redesign` in `C:\Users\user\mission-control-redesign`. Built and tested on the synthetic demo only (port 8773);
the live server was never opened or called.

> The screenshots, scripts and bench results referred to here live outside the repository, in
> `C:\Users\user\Desktop\Claude\spiderlab-review-2026-11-28\redesign\` (`before/`, `after/`, `scripts/`, `out/`);
> the relative links below resolve there.

## 1. Feature inventory (from the code at 2667352, before any change)

Each user-facing function of the old page (`web/app.js`, `web/lab.js`), where it lives in the new design, and its status
after testing (section 9 repeats the table with results).

| # | Function (old place) | New place |
|---|---|---|
| **Chats** | | |
| C1 | Open a session from the list, board, palette, feed, recap, push (`openSession`) | Sessions: list row; also palette, Activity, recap, push |
| C2 | Two panes side by side on a computer ("Open beside", `data-split`) | Sessions: second pane (⋯ → Open beside; Discuss/verify/handoff open beside) |
| C3 | Composer: send; Steer (Codex mid-turn); Queue (Claude mid-turn); hint line | Pane composer, same wording |
| C4 | Interrupt (Stop button while live; menu "Stop this turn") | Composer Stop button; ⋯ menu |
| C5 | Pause / Resume (pane head and menu) | Pane head button; ⋯ menu |
| C6 | Terminate (menu, confirm) | ⋯ menu |
| C7 | Approvals: Approve / Allow for this session / Decline + note; questions with options or free answer | Inline approval card in the log, same controls |
| C8 | Attachments: ＋ button, paste screenshot, drop files; 10 files, 50 MB; upload progress | Composer attach button, paste, drop |
| C9 | Dictation (Web Speech) | Composer mic button |
| C10 | Reading mode (hide tool runs and system lines), remembered | Pane head reading button |
| C11 | Rename (click title; menu) | Click title; ⋯ menu |
| C12 | Archive / Unarchive (menu); bulk archive from the board | ⋯ menu; Select mode in the session list |
| C13 | Transfer / hand off (message action, menu) with preview | Message action; ⋯ menu |
| C14 | Verify with another agent (message action, menu) | Message action; ⋯ menu |
| C15 | Remember in project memory (message action) | Message action |
| C16 | Copy message; copy hand-off prompt; file a pasted reply (manual sessions) | Same, in the log |
| C17 | Wake-up rules: add (file, delay, every N), list, cancel; marker in the head | ⋯ menu → Wake-up rule; marker in pane meta |
| C18 | Reviewers: start a review (dialog), Watch toggle, quick asks, "Send to agent", Discuss | Pane head Review/Watch; quick-ask chips; message actions |
| C19 | Reviewer pop-ups (suggestions) with Discuss / open | Same, top right (one on a phone) |
| C20 | Workspace and diff (menu); files in it; file links in messages open a viewer | ⋯ menu; file links |
| C21 | New session dialog (agent, model, approvals, project, repo, templates, save template) | Sessions "New" button; palette; Labs "New session" |
| C22 | Bring in a Claude Code chat (adopt) | New session dialog link; palette |
| C23 | Message several agents (broadcast) with presets | Session list header; Select mode; palette |
| C24 | Background tasks line, verdict, branch, tokens tooltip in the head | Pane meta |
| **Navigation and awareness** | | |
| N1 | Ctrl/⌘K palette: sessions and actions | Same, plus views and lab questions |
| N2 | Sessions board: greeting, needs-you, work in flight by lab/direction, session cards with select → review / message / archive | Sessions overview (right side on a computer, segment on a phone); selection moved into the list |
| N3 | Unread ("new") and stalled markers; document title count | List rows; title count |
| N4 | "Since you last looked" recap after 2 h away, dismissible | Labs top and Sessions overview |
| N5 | Status strip (link, Claude %, ChatGPT %, working, need you) | Sidebar footer (computer), Compute summary |
| N6 | Project filter and Archived toggle | Session list filters |
| N7 | Desktop notifications opt-in (🔔) | Compute → Notifications; palette |
| **Lab** | | |
| L1 | Lab switcher chips | Labs header switcher (sidebar list on a computer) |
| L2 | "Right now" glance: state, computing, needs you, in the way, steward idle report, room | Overview strip + Blocked & uncertain + Operations notes |
| L3 | Objective | Labs header |
| L4 | Decisions: brief parts, background/technical folds, answer box (draft kept), Send my answer, Approve/Reject (two taps), Unclear? Ask, Defer, Discuss, "what waits on it", sent/asked states | Needs you section, same controls |
| L5 | Direction cards: stage pipeline, badges, explanation, claims with standing + verification axes, open obligations, publication needs, ask-steward-to-draft, obstacle, milestones footer | Directions section (obstacle in Blocked & uncertain) |
| L6 | Work queue: availability chips, running (sessions, CPU jobs, orphan started, interrupted + cancel), handed back (Done…/Failed…/Reopen), up next (move up/down, hold/resume, run on other plan, load badge, start now, cancel, brief fold, 5 + "more"), idle flags, gate, closed with history and Reopen, "why?" picker | Operations section, same actions (row: Hold, Start, ⋯ sheet for the rest) |
| L7 | Publications: cards, gate list, preview fold, Publish dialog (two confirmations, sends `manifest`), Withdraw, X post / DOI / email links, ask-steward-to-draft for candidates | Publications section, same |
| L8 | Briefing: first section, full fold, earlier briefings | Briefing section |
| L9 | Backlog and registry tree; decision history | Folds at the end |
| L10 | Question page: id, pipeline, badges, statement, why, where it stands, evidence, standing table, verification, results, prereg, independent checks (5 kinds, dialog), understanding at 3 levels, concepts, prerequisites, literature, attempts, history, sessions, tasks, New task, Discuss with reviewer, other notes, file; back gesture | Question page (drill-down), same |
| L11 | Glossary: term links in text, term dialog, search box, concepts chips, lesson button | Learning card in the rail |
| L12 | Lab status: registry checks (audit), tokens today, steward link, About (team, resources, overview) | Rail |
| L13 | No-registry state with Start the steward (Claude / Codex) | Same |
| L14 | Lab files (evidence, links inside registry files resolve relative) | Same dialog |
| **Feed** | | |
| F1 | Feed with Highlights / Everything, day groups, commits, folded repeats, project filter | Activity, same modes, lab filter, "Load earlier" |
| **Projects** (tab retired) | | |
| P1 | Project cards | Labs switcher lists every project |
| P2 | Project memory: view, Edit (PUT), history | Labs → Project card (rail) |
| P3 | New session in a project | Labs header "New session" |
| P4 | Project sessions list, repositories (7 days), overview | Labs → Project card; sessions via the Sessions filter |
| **Compute** | | |
| K1 | Jobs board by lab: farm batches (folds), local jobs with Start/Stop and log lines | Compute → Jobs |
| K2 | Machines: this PC (cores, memory, disk), farm worker Start/Stop, reserve slider; farm machines | Compute → Machines |
| K3 | Plan cards: weekly use against the even line, shorter windows, status/extra usage/credits | Compute → Plans (bars instead of gauges) |
| K4 | Held providers (blocked) | Compute top |
| K5 | Scorecard (by lab, week vs week, by model, time spent) | Compute → Scorecard |
| K6 | Ledger by role + CSV downloads (7 d, 30 d, all) | Compute → Scorecard fold |
| K7 | Notifications card (push on/off/test, categories, quiet hours) | Compute → Notifications |
| K8 | Self-improvement card, with the "Log in again" state | Compute → Self-improvement |
| **App** | | |
| A1 | Login; relogin on 403 `relogin:true` (actions ask, reads go without) | Same |
| A2 | Deep links `#s=`, `#lab=`, `#view=`; push clicks via the service worker | Same; old `#view=projects` → Labs, `#view=feed` → Activity, `chats` → Sessions, `usage` → Compute, `lab` → Labs |
| A3 | Swipe between tabs on phones | Same, new tab order |
| A4 | iOS Home Screen standalone layout (safe-area insets) | Top bar and tab bar use the insets |
| A5 | Phone widths 312/360/390/430 without sideways overflow | Same |
| A6 | View time measure (`/api/eval/time`) | Same |
| A7 | Service worker (installable, pushes, notification clicks) | Unchanged `sw.js` |
| **New** | | |
| V1 | Advisor tab: Right-now digest (on entering and on demand only), conversation, Ask composer, past conversations | Advisor |
| V2 | `/classic`: the old page, one tap back for a week | Sidebar footer / palette link |
</content>
</invoke>

## 2. Audit: the main problems of the old page

1. **The look fights the content.** Brass, gauges, lamps, a "carriage" under the tabs, a power-on cascade and view
   shutters: decoration on every screen, and the research text (claims, decisions) set in the same weight as chrome.
2. **No research-first summary.** The Lab opens on a machinery glance ("Working: 1 step running, 11 queued") and an
   objective; what is *established* only appears inside each direction card, mid-page. "What have we discovered?" has
   no answer above the fold.
3. **Kinds of progress are mixed.** Mathematical progress (claims), verification (axes, checks), operations (queue,
   plans, CPU) and human decisions share one visual register and interleave (plan chips inside Work, obstacles on cards,
   failures in a glance line).
4. **Duplication.** The session list is shown twice on a computer (sidebar and board cards); plan percentages appear in
   the status strip, the Lab's availability chips and Compute; Projects repeats Labs (cards that just link to the Lab).
5. **Everything at once.** Queue rows carry five or six buttons each; two weeks of closed steps render into the page
   (folded, but built every redraw); the Compute page is one long wall (jobs, machines, plans, notifications,
   self-improvement, scorecard).
6. **Fluidity (measured in PERF.md).** Every live message rebuilds whole containers with `innerHTML`: taps lost when a
   redraw lands mid-press (0/10 on desktop for Lab folds and the pane head), folds and the "why?" picker reset, hidden
   views keep redrawing, overlapping 413 KB refetches per `queue` message, a 1.1 s compute call every 4 s, unthrottled
   `/api/push` + `/api/improve` per `usage` message, no pending state on most async buttons.
7. **Phone.** Five text tabs at the bottom with a steampunk carriage; a long single column with every section open;
   small ghost buttons (▲ ▼ ✕) packed per queue row.

## 3. Information architecture

Five places, each with one job. Summaries first; evidence, transcripts and logs one tap down.

| Place | Job | Summary layer | Drill-down |
|---|---|---|---|
| **Labs** | The research home: what we know, what we're doing, what's in the way, what needs the director | Header (objective, steward, freshness) → Overview (Findings · In progress · In the way · Needs you), each box opening its section (Directions · Operations · Blocked & uncertain · Needs you) in a panel under the row (§12) | Question page (statement, evidence, verification record, checks, explanations, literature, history, sessions); closed steps; briefing; backlog; decision history; lab files; glossary |
| **Sessions** | Agent-level work | List (needs you, working, by lab; unread and stalled marked) + Overview (recap, approvals, handed back, work in flight by lab and direction) | Conversation panes (transcript, tool runs folded, approvals inline), workspace and diff, menus |
| **Advisor** | On-demand cross-lab analyst | The chat first (§12), then the Right-now digest (computed, no model call; on entering or on demand) | The conversation; past conversations |
| **Activity** | Chronological history | Highlights (replies, verdicts, handoffs, approvals waiting, errors, commits) by day | Everything; tap opens the session |
| **Compute** | Resources and spend | Summary (plans' weekly pace, this PC, farm) | Jobs, machines and controls, plan detail, scorecard, token ledger, notifications, self-improvement |

The five kinds of progress the director asked to tell apart get one consistent marker each, used only where they meet:
**Research** (claims, directions; serif text), **Verification** (standing and the three axes: proof checked, re-run,
Lean), **Operations** (queue, capacity, machines), **Agents** (sessions, in Sessions), **You** (decisions,
publications, held steps). Projects is retired: every project appears in the Labs switcher, and a project's shared memory,
repositories and "New session here" live on its Labs page.

Desktop is a Linear-style frame: a left sidebar (navigation with counts, the current place's list, status footer) and a
content area with a sticky top bar (breadcrumb, actions). Phone: a top bar (title, search) and a bottom tab bar with
five line icons; Sessions opens a conversation full-screen with a back button.

## 4. Visual system

Dark only, graphite, one muted violet accent. Tokens are CSS custom properties in `web/ui.css`:

- **Surfaces:** `--bg #0c0d10` (page), `--bg-side #111318` (sidebar, bars; the app icon's graphite), `--surface #15171c`
  (panels), `--surface-2 #1b1d23` (raised, hover), `--surface-3 #22252c` (pressed, inputs).
- **Lines:** `--line #22252c` (dividers), `--line-2 #2e323a` (control borders), `--line-3 #3b3f49` (stronger).
- **Text:** `--text #e6e7eb`, `--text-2 #a5a8b2` (secondary), `--text-3 #6f737e` (meta, labels).
- **Accent:** `--accent #a498f6` (muted violet, the app icon's), `--accent-2 #bdb4f8` (text on dark), `--accent-bg` at 12%.
  The brand mark is the icon's spider as an inline SVG.
- **Status (sparingly, mostly as small dots and words):** `--ok #5bb98c`, `--warn #d4a24c`, `--bad #e06c63`,
  `--info #6fa6d6`; each with a 12% tint for the rare filled label. The five kinds of progress have one quiet marker
  each (a small square and a caps word): Research violet, Verification green, Operations slate, Agents grey, You amber.
- **Type:** Inter for UI (14 px desktop, 15 px phone base; 11 px caps labels with 0.06em tracking; 12, 13, 15, 17,
  20, 26 px steps); Newsreader for the journal voice (objective, direction and question titles, claims, decision titles,
  briefing, agent replies in reading mode); IBM Plex Mono 12 px for ids, step ids, paths, code and tool output.
- **Spacing:** 4 px base (4, 8, 12, 16, 20, 24, 32, 48). Section rhythm 32 px desktop, 24 px phone.
- **Shape:** 6 px controls, 10 px panels, 14 px sheets; 1 px borders; no shadows except dialogs and the palette.
- **Controls:** 32 px tall on desktop, 44 px tap targets on phones; one primary (accent fill) per area; secondary are
  bordered; tertiary are text buttons.
- **Motion:** 120-160 ms ease-out for hover, press and fold; a 2 px accent bar marks the current nav item; no view
  transitions or cascades. `prefers-reduced-motion: reduce` turns all of it off.
- **Pending state:** every async control shows `.pending` (dimmed label, a small spinner) from the tap until the
  response, with `aria-busy`.

## 5. What changed on the server, and why

All backward compatible: the classic page (and any script) sees the same API.

| Change | Where | Why |
|---|---|---|
| `/classic`, `/classic/`, `/classic/static/*` serve `web-classic/` (the page at 2667352, asset paths rewritten to `/classic/static/`, and its two `history.replaceState(…, "/")` calls changed to keep `/classic`). Fonts, icons, manifest and `/sw.js` stay the shared ones. CSP applies to `/classic` too. | `mc/web.py` (`CLASSIC`, `classic`, routes; the CSP condition) | The director's one-tap way back for a week. |
| `ETag` on `GET /api/labs/{pid}` and `GET /api/labs/{pid}/work`; `If-None-Match` with the same tag answers **304** with no body. | `mc/web.py` (`j_tagged`) | The page refetches a lab's work queue on every `queue` message (413 KB on the live math lab). With the tag, unchanged content costs a 304, no parse and no redraw. |
| `GET /api/compute` answers from a reading under 3 s old as is, from one under 15 s old at once while a single background reading replaces it, and otherwise takes one new reading shared by everyone asking meanwhile. POST (the controls) unchanged. | `mc/compute.py` (`status_cached`), `mc/web.py` | A full reading takes about 1.1 s (every process's command line) and the Compute page polls every 4 s; the poll no longer waits on it and two tabs no longer double the work. |
| Test `test_page_classic_fallback_and_cheap_rereads`: `/`, `/classic` and every asset either page names are served under the CSP; the ETag/304 round trip; two simultaneous Compute polls share one reading, a fresh one is reused, a stale one is answered at once and refreshed behind. | `tests/test_mc.py` | |

Not changed: the payload of `/api/labs/{pid}` itself (the new page needs the registry it carries). The two weeks of closed
steps are still sent, but the page now builds their rows only when the Closed fold is opened.

## 6. Key UX improvements

**Research first, in the order the director asks.** Labs opens on the objective in the journal serif, then four
answers before any detail: *Findings* (claims in the active directions, split verified / reviewed / not yet), *In
progress* (steps running, queued, handed back), *In the way* (failed, blocked, obstacles, pace) and *Needs you*
(decisions, releases to publish). Each answer opens its section right under the row (§12). Below: Publications →
Briefing → Backlog and history.

**The five kinds of progress are told apart.** One quiet marker each (Research, Verification, Operations, Agents, You)
on section headings and on the lines of *Blocked and uncertain*. Claims are set in the serif (the research), with
their standing as a coloured word and the three verification axes in small mono beside them (proof checked, re-run,
Lean); the queue, capacity and machines are plain interface type (operations); sessions live in Sessions (agents);
decisions carry an amber edge (you).

**Real progress indicators only.** A direction shows its stage in the lab's own stage list (segment *k of n*) and its
milestones as the registry tags them (*2 of 4 done · next: …*), both counted, never a percentage. There is no proof
dependency graph: the registry has no such data (the queue's step dependencies are shown as "waits for step …").

**Progressive disclosure everywhere.** A decision shows what is asked and the recommendation, with the case for it
(why, risks, background, technical) one tap away; queue rows show purpose and status with Hold / Start in reach and
the rest (move, other plan, load, cancel) in a sheet; the first three obligations per direction, the first five
queued steps; two weeks of closed steps, the backlog and the decision history are folds whose contents are built
only when opened; evidence, standing tables, verification records, literature and history live on the question page.

**Less duplication.** The session list appears once (no board of cards repeating it); plan percentages appear in the
sidebar footer and on Compute, and the Lab shows only the capacity facts that hold its steps back; Projects is gone
(project memory, repositories and "New session here" are on the lab's page; every project is in the Labs switcher);
obstacles moved out of direction cards into *Blocked and uncertain*.

**Sessions as a workbench.** A list with needs-you first, unread and stalled marked; the overview (since you last
looked, approvals, handed-back steps, work in flight by lab and direction) fills the right side when no conversation
is open; selecting is a mode of the list (Review / Message / Archive). Conversations keep their draft per session
across closing and reloads; streaming text is appended, never rewritten; reading mode sets replies in the serif.

**A quiet advisor.** The Right-now digest is computed from the records (no model call) and fetched only on entering
Advisor or on Refresh; the model runs only when the director sends a question, from his browser, so the advisor can
quote him when he asks it to relay. Past conversations sit beside it and reopen in place.

**Calm activity.** Highlights or Everything, by day, filterable by lab; new events never push the list down under the
reader: a "N new · show" line offers them.

**Phone, designed for it.** A bottom tab bar with five line icons and counts; 40-48 px tap targets; a conversation
opens full screen with its own back button and no bars; dialogs become bottom sheets; the overview strip is a 2×2 grid;
no sideways overflow from 312 to 430 px; the iOS Home Screen app pads the top bar, pane head, tab bar and composer by the
safe-area insets.

## 7. Before and after

Synthetic demo with the stress states (`scripts/stress_synth.py`): a 30-step queue with chains, held, interrupted,
failed, blocked and handed-back steps, Claude ahead of pace. Desktop 1440×900, phone 390×844. The "tall" pair is the
same page at 2200 / 2600 px of height, to show the whole hierarchy.

| View | Before | After |
|---|---|---|
| Lab, desktop | [before/lab-desktop.png](before/lab-desktop.png) | [after/lab-desktop.png](after/lab-desktop.png) |
| Lab, desktop, whole page | [before/lab-tall-desktop.png](before/lab-tall-desktop.png) | [after/lab-tall-desktop.png](after/lab-tall-desktop.png) |
| Lab, phone | [before/lab-phone.png](before/lab-phone.png) | [after/lab-phone.png](after/lab-phone.png) |
| Lab, phone, whole page | [before/lab-tall-phone.png](before/lab-tall-phone.png) | [after/lab-tall-phone.png](after/lab-tall-phone.png) |
| A session, desktop | [before/session-desktop.png](before/session-desktop.png) | [after/session-desktop.png](after/session-desktop.png) |
| A session, phone | [before/session-phone.png](before/session-phone.png) | [after/session-phone.png](after/session-phone.png) |
| Feed → Activity, desktop | [before/feed-desktop.png](before/feed-desktop.png) | [after/activity-desktop.png](after/activity-desktop.png) |
| Feed → Activity, phone | [before/feed-phone.png](before/feed-phone.png) | [after/activity-phone.png](after/activity-phone.png) |
| Projects → the lab's project card, desktop | [before/projects-desktop.png](before/projects-desktop.png) | [after/project-desktop.png](after/project-desktop.png) |
| Projects → the lab's project card, phone | [before/projects-phone.png](before/projects-phone.png) | [after/project-phone.png](after/project-phone.png) |
| Compute, desktop | [before/compute-desktop.png](before/compute-desktop.png) | [after/compute-desktop.png](after/compute-desktop.png) |
| Compute, phone | [before/compute-phone.png](before/compute-phone.png) | [after/compute-phone.png](after/compute-phone.png) |

New views (after only): Advisor [desktop](after/advisor-desktop.png) · [phone](after/advisor-phone.png); Sessions list
and overview [desktop](after/sessions-desktop.png) · [phone list](after/sessions-phone.png) ·
[phone overview](after/sessions-overview-phone.png); a question page [desktop](after/question-desktop.png) ·
[phone](after/question-phone.png); the iOS Home Screen layout with a 47 px status bar
[Labs](after/standalone-labs-phone.png) · [a conversation](after/standalone-session-phone.png).

## 8. Fluidity: before and after

Same harness, same synthetic data and load for both: `scripts/bench2.py` (Playwright, Chromium) against
`scripts/loaddemo.py` emitting at the busiest measured live minute (`rates.json`: 544 deltas, 6 tool, 7 session, 7 usage,
2 queue messages a minute). 20 s per view and load state, 12 trials per tap test. Before = the page at 2667352 (the same
code `/classic` serves now); after = the new page (`out/after2.json`, after the last fixes). Phone: 390×844, touch, DPR 2,
CPU throttled 4×. Main-thread time is the CDP `ScriptDuration + LayoutDuration + RecalcStyleDuration` delta per minute
(it doesn't depend on either page's function names). A "replacement" is a DOM mutation that removes elements.

| Device | Measure | Before | After |
|---|---|---|---|
| desktop | taps lost when a live update lands mid-press | 37 of 48 | 0 of 48 |
| desktop | taps lost at 10x the live rate | 1 of 12 | 0 of 12 |
| desktop | lab: containers replaced / min (live load) | 12 (84 elements) | 0 (0 elements) |
| desktop | lab: main-thread ms / min (script + layout + style) | 38 | 11 |
| desktop | sessions: containers replaced / min (live load) | 21 (155.9 elements) | 0 (0 elements) |
| desktop | sessions: main-thread ms / min (script + layout + style) | 71 | 16 |
| desktop | chat: containers replaced / min (live load) | 27 (188.8 elements) | 6 (18 elements) |
| desktop | chat: main-thread ms / min (script + layout + style) | 304 | 127 |
| desktop | compute: containers replaced / min (live load) | 39 (156 elements) | 0 (0 elements) |
| desktop | compute: main-thread ms / min (script + layout + style) | 59 | 20 |
| desktop | compute: fetches / min, max concurrent | 15, 1 | 15, 1 |
| desktop | compute +load: fetches / min, max concurrent | 21, 2 | 15, 1 |
| desktop | an opened Brief fold survives a redraw | no | yes |
| desktop | the "why?" picker keeps its choice across a redraw | no | yes |
| desktop | tap to visible acknowledgment, lab hold (median ms) | 9 | 10 |
| desktop | tap to visible acknowledgment, pane watch toggle (median ms) | 32 | 13 |
| desktop | Lab taps: interaction latency median / p90 (ms) | 16 / 24 | 24 / 24 |
| desktop | Sessions taps: interaction latency median / p90 (ms) | 16 / 16 | 20 / 16 |
| desktop | typing while a session streams: median / p90 (ms) | 16 / 16 | 16 / 16 |
| phone (CPU 4x) | taps lost when a live update lands mid-press | 0 of 48 | 0 of 48 |
| phone (CPU 4x) | taps lost at 10x the live rate | 0 of 12 | 0 of 12 |
| phone (CPU 4x) | lab: containers replaced / min (live load) | 24 (167.9 elements) | 0 (0 elements) |
| phone (CPU 4x) | lab: main-thread ms / min (script + layout + style) | 160 | 137 |
| phone (CPU 4x) | sessions: containers replaced / min (live load) | 33 (239.8 elements) | 0 (0 elements) |
| phone (CPU 4x) | sessions: main-thread ms / min (script + layout + style) | 185 | 64 |
| phone (CPU 4x) | chat: containers replaced / min (live load) | 24 (179.9 elements) | 6 (18 elements) |
| phone (CPU 4x) | chat: main-thread ms / min (script + layout + style) | 870 | 425 |
| phone (CPU 4x) | compute: containers replaced / min (live load) | 56.9 (275.7 elements) | 0 (0 elements) |
| phone (CPU 4x) | compute: main-thread ms / min (script + layout + style) | 381 | 118 |
| phone (CPU 4x) | compute: fetches / min, max concurrent | 15, 1 | 12, 1 |
| phone (CPU 4x) | compute +load: fetches / min, max concurrent | 27, 2 | 15, 1 |
| phone (CPU 4x) | an opened Brief fold survives a redraw | no | yes |
| phone (CPU 4x) | the "why?" picker keeps its choice across a redraw | no | yes |
| phone (CPU 4x) | tap to visible acknowledgment, lab hold (median ms) | 15 | 16 |
| phone (CPU 4x) | tap to visible acknowledgment, pane watch toggle (median ms) | 34 | 17 |
| phone (CPU 4x) | Lab taps: interaction latency median / p90 (ms) | 88 / 112 | 16 / 24 |
| phone (CPU 4x) | Sessions taps: interaction latency median / p90 (ms) | 128 / 136 | 40 / 40 |
| phone (CPU 4x) | typing while a session streams: median / p90 (ms) | 16 / 16 | 16 / 16 |

How to read it:
- **Lost taps.** On desktop a redraw landing mid-press replaced the button or fold under the pointer: 37 of 48 presses
  did nothing. Now the redraw is held while the pointer is down and morphs in place, so 0 of 48. Chromium's touch
  emulation re-targets a tap at lift-off, so the phone lost no taps before either; there the old failure was the next
  redraw closing what the tap had just opened (the Brief fold, the "why?" picker), which is now fixed (rows "survives a
  redraw"). The old page hides the pane head's reading button on phones, so its phone chat trials used the menu button.
- **Redraws.** Lab, Sessions and Compute replace nothing under live load (identical markup is skipped, changed markup is
  morphed). The chat's 6 a minute are the streaming bubble being swapped for the finished reply, by design.
- **Cost.** Under load, main-thread time is down on every view: desktop Lab 38 → 11 ms a minute, Sessions 71 → 16,
  chat 304 → 127, Compute 59 → 20; phone Sessions 185 → 64, chat 870 → 425, Compute 381 → 118, Lab 160 → 137. (The
  first after-run, `out/after.json`, showed the Lab at twice the old cost: every streaming delta queried the whole page
  for panes and every session message rebuilt the whole Lab. Both were fixed and the bench re-run.)
- **Responsiveness.** On the 4×-throttled phone, a tap on the Lab is handled in 16 ms (median; was 88) and on Sessions in
  40 ms (was 128). Async buttons show their pending state in the next frame (~16 ms; the old Watch toggle showed nothing
  until the server's answer, 32-34 ms on this local demo and longer on a real network).
- **Fetches.** Compute's poll no longer overlaps (max 1 in flight, was 2) and no longer triggers `/api/push` and
  `/api/improve` on every `usage` message; the server answers it from a recent reading. Queue messages cost a 304 when
  nothing changed (the old page refetched and redrew the whole Lab each time).
- Desktop interaction latency was already under one frame or two; the after numbers there (16-24 ms) are within noise
  on samples of 2-12 interactions.

## 9. Feature inventory, checked

`scripts/inventory.py` drives every item on desktop (1440×900) and phone (390×844, touch): 111 of 111 checks pass on
desktop, 113 of 113 on the phone (`out/inventory-desktop.json`, `out/inventory-phone.json`), no page errors.
`scripts/extra.py` covers the rest (unread and stalled markers, held providers, the no-registry state, the view-time
beacon, the service worker, `/classic`): 10 of 10. `scripts/widths.py` checks 10 views at 312, 360, 390 and 430 px with
every fold opened, and the Home Screen insets. Two inventory checks accept the server's refusal as the result, because
the synthetic data can't do better: decide / clarify go to a steward that is a stand-in Codex session with no thread
(502, shown as a toast), and Done… on a handed-back check with no verdict is refused by design ("this check gave no
verdict"). Publish was checked with the request intercepted: it sends `slug`, `authors_ok: true` and the `manifest`, and
nothing was published.

| # | Function | Desktop | Phone | How it was checked |
|---|---|---|---|---|
| C1 | Open a session from the list, board, palette, feed, recap, push (`openSession`) | pass | pass | open a session from the list |
| C2 | Two panes side by side on a computer ("Open beside", `data-split`) | pass | pass | two panes side by side |
| C3 | Composer: send; Steer (Codex mid-turn); Queue (Claude mid-turn); hint line | pass | pass | Steer while Codex works; composer draft kept per session; send a message |
| C4 | Interrupt (Stop button while live; menu "Stop this turn") | pass | pass | Stop shown while working |
| C5 | Pause / Resume (pane head and menu) | pass | pass | Pause shown while working |
| C6 | Terminate (menu, confirm) | pass | pass | session menu |
| C7 | Approvals: Approve / Allow for this session / Decline + note; questions with options or free answer | pass | pass | approval card in the log; approve it |
| C8 | Attachments: ＋ button, paste screenshot, drop files; 10 files, 50 MB; upload progress | pass | pass | attach a file |
| C9 | Dictation (Web Speech) | pass | pass | dictation button where the browser has it |
| C10 | Reading mode (hide tool runs and system lines), remembered | pass | pass | reading mode |
| C11 | Rename (click title; menu) | pass | pass | rename in place |
| C12 | Archive / Unarchive (menu); bulk archive from the board | pass | pass | archive; select mode and bulk bar; session menu (+1) |
| C13 | Transfer / hand off (message action, menu) with preview | pass | pass | hand off with preview |
| C14 | Verify with another agent (message action, menu) | pass | pass | verify with another agent |
| C15 | Remember in project memory (message action) | pass | pass | remember in project memory |
| C16 | Copy message; copy hand-off prompt; file a pasted reply (manual sessions) | pass | pass | copy a message |
| C17 | Wake-up rules: add (file, delay, every N), list, cancel; marker in the head | pass | pass | cancel it; session menu; set a wake-up rule |
| C18 | Reviewers: start a review (dialog), Watch toggle, quick asks, "Send to agent", Discuss | pass | pass | review dialog; reviewer Watch toggle; reviewer quick asks |
| C19 | Reviewer pop-ups (suggestions) with Discuss / open | pass | pass | Discuss opens the reviewer; reviewer pop-up |
| C20 | Workspace and diff (menu); files in it; file links in messages open a viewer | pass | pass | session menu; workspace and diff |
| C21 | New session dialog (agent, model, approvals, project, repo, templates, save template) | pass | pass | new session dialog starts a session |
| C22 | Bring in a Claude Code chat (adopt) | pass | pass | bring in a Claude Code chat |
| C23 | Message several agents (broadcast) with presets | pass | pass | message several agents dialog |
| C24 | Background tasks line, verdict, branch, tokens tooltip in the head | pass | pass | pane meta: state, model, lab |
| N1 | Ctrl/⌘K palette: sessions and actions | pass | pass | palette jumps to a lab question |
| N2 | Sessions board: greeting, needs-you, work in flight by lab/direction, session cards with select → review / message / archive | pass | pass | overview: work in flight and handed back; select mode and bulk bar; sessions list grouped |
| N3 | Unread ("new") and stalled markers; document title count | pass | same code | stalled marker; unread marker on the row and in the title |
| N4 | "Since you last looked" recap after 2 h away, dismissible | pass | pass | dismiss the recap; since you last looked (after 2 h away) |
| N5 | Status strip (link, Claude %, ChatGPT %, working, need you) | pass | pass | status (sidebar footer or Compute summary) |
| N6 | Project filter and Archived toggle | pass | pass | lab filter |
| N7 | Desktop notifications opt-in (🔔) | pass | same code | turn on notifications (palette, and Compute's card) |
| L1 | Lab switcher chips | pass | pass | switch lab |
| L2 | "Right now" glance: state, computing, needs you, in the way, steward idle report, room | pass | pass | blocked and uncertain (research, verification, operations); overview cell opens its section; overview strip: four answers |
| L3 | Objective | pass | pass | objective in the header |
| L4 | Decisions: brief parts, background/technical folds, answer box (draft kept), Send my answer, Approve/Reject (two taps), Unclear? Ask, Defer, Discuss, "what waits on it", sent/asked states | pass | pass | Approve takes two taps, then sends; Unclear? Ask is sent (the synthetic steward can't take it: the server's answer is shown); decision draft survives a reload |
| L5 | Direction cards: stage pipeline, badges, explanation, claims with standing + verification axes, open obligations, publication needs, ask-steward-to-draft, obstacle, milestones footer | pass | pass | direction cards with findings and verification axes; stage and milestone tracks from the registry |
| L6 | Work queue: availability chips, running (sessions, CPU jobs, orphan started, interrupted + cancel), handed back (Done…/Failed…/Reopen), up next (move up/down, hold/resume, run on other plan, load badge, start now, cancel, brief fold, 5 + "more"), idle flags, gate, closed with history and Reopen, "why?" picker | pass | pass | 'more queued' fold; Cancel a step (confirmed); Change what a step mostly uses (+11) |
| L7 | Publications: cards, gate list, preview fold, Publish dialog (two confirmations, sends `manifest`), Withdraw, X post / DOI / email links, ask-steward-to-draft for candidates | pass | pass | Publish sends the manifest (request intercepted, nothing published); publication card with its gate; publish dialog opens with the preview |
| L8 | Briefing: first section, full fold, earlier briefings | pass | pass | briefing: first section, the rest folded |
| L9 | Backlog and registry tree; decision history | pass | pass | backlog and registry fold (built when opened); decision history |
| L10 | Question page: id, pipeline, badges, statement, why, where it stands, evidence, standing table, verification, results, prereg, independent checks (5 kinds, dialog), understanding at 3 levels, concepts, prerequisites, literature, attempts, history, sessions, tasks, New task, Discuss with reviewer, other notes, file; back gesture | pass | pass | back returns to the overview; claim standing table; discuss with a reviewer (+4) |
| L11 | Glossary: term links in text, term dialog, search box, concepts chips, lesson button | pass | pass | Today's lesson starts a tutor session; glossary search; term dialog (+1) |
| L12 | Lab status: registry checks (audit), tokens today, steward link, About (team, resources, overview) | pass | pass | lab status: registry checks (header), tokens, steward |
| L13 | No-registry state with Start the steward (Claude / Codex) | pass | same code | no-registry state with Start the steward |
| L14 | Lab files (evidence, links inside registry files resolve relative) | pass | pass | lab file dialog (evidence) |
| F1 | Feed with Highlights / Everything, day groups, commits, folded repeats, project filter | pass | pass | Activity highlights by day; Everything; new activity waits behind a 'show' line (no jump) |
| P1 | Project cards | pass | pass | switch lab |
| P2 | Project memory: view, Edit (PUT), history | pass | pass | edit and save project memory (PUT); project memory on the lab page |
| P3 | New session in a project | pass | pass | new session in this lab (project preselected) |
| P4 | Project sessions list, repositories (7 days), overview | pass | pass | repositories, last 7 days |
| K1 | Jobs board by lab: farm batches (folds), local jobs with Start/Stop and log lines | pass | pass | compute controls answer; long jobs |
| K2 | Machines: this PC (cores, memory, disk), farm worker Start/Stop, reserve slider; farm machines | pass | pass | compute controls answer; machines: this PC, worker, reserve |
| K3 | Plan cards: weekly use against the even line, shorter windows, status/extra usage/credits | pass | pass | plan cards with the even line |
| K4 | Held providers (blocked) | pass | same code | held provider on Compute and a mark on its nav item |
| K5 | Scorecard (by lab, week vs week, by model, time spent) | pass | pass | scorecard |
| K6 | Ledger by role + CSV downloads (7 d, 30 d, all) | pass | pass | ledger by role and CSV downloads |
| K7 | Notifications card (push on/off/test, categories, quiet hours) | pass | pass | notifications card |
| K8 | Self-improvement card, with the "Log in again" state | pass | pass | 'Log in again' state on an older login; self-improvement card |
| A1 | Login; relogin on 403 `relogin:true` (actions ask, reads go without) | pass | pass | 403 relogin on a director action shows the login; app boots after login; login form |
| A2 | Deep links `#s=`, `#lab=`, `#view=`; push clicks via the service worker | pass | pass | deep link #lab=; deep link #s=; old #view=feed opens Activity (+1) |
| A3 | Swipe between tabs on phones | n/a | pass | bottom tab bar; swipe to the next tab |
| A4 | iOS Home Screen standalone layout (safe-area insets) | n/a | pass | widths.py: 47/34 px insets injected; title at y=60, pane back button at y=55, composer pads 44px |
| A5 | Phone widths 312/360/390/430 without sideways overflow | n/a | pass | widths.py: 10 views × 4 widths, every fold opened |
| A6 | View time measure (`/api/eval/time`) | pass | same code | view time sent (POST /api/eval/time) |
| A7 | Service worker (installable, pushes, notification clicks) | pass | same code | service worker registered at /sw.js |
| V1 | Advisor tab: Right-now digest (on entering and on demand only), conversation, Ask composer, past conversations | pass | pass | advisor digest (on entering, no model call); ask the advisor (a conversation starts); follow-up in the same conversation (+1) |
| V2 | `/classic`: the old page, one tap back for a week | pass | same code | 'Classic view' link; /classic loads the old page with its own scripts |

## 10. Remaining issues

- **Not tried on a real iPhone.** All phone results are Chromium's mobile emulation (touch, 4× CPU throttle); the
  Home Screen insets were injected. iOS Safari's tap and focus behaviour (it doesn't focus a tapped button, for one),
  the keyboard over the composer and the standalone status bar want a pass on the director's phone.
- **Login code.** The operator's fix (the token gives ordinary access; only the login code gives the director's session)
  isn't on this branch yet. The page asks for the login code and posts it both as `token` (the field today's server reads)
  and as `code`; after merging pc/ui-reviewer, check that the server reads one of them. A login with the token still works
  for reading: the page says the director's actions will ask for the code, and a 403 `relogin` opens the login.
- **The live math lab is far bigger** than the synthetic one (843 KB lab, 413 KB queue). The page builds the closed
  steps, backlog and decision history only when their folds open, and refetches cost a 304 when nothing changed, but the
  first load of a lab still downloads it all, and a changed queue still re-sends the whole queue.
- **Work in flight** on the Sessions overview needs each lab's full payload; it loads them at most every five minutes and
  only while the overview is on screen (with ETags), but on live that is still the 843 KB call.
- Decisions, Done… and the steward's replies couldn't be exercised end to end on the synthetic data (see section 9);
  the advisor ran only against the stand-in Claude.
- **Shared browser storage.** `/classic` and the new page share `mc-*` keys (seen marks, open panes, drafts, open folds,
  sent and asked decisions); the new page keeps its place in `sl-view` so the two don't send each other to a view the
  other lacks.
- Message actions (Remember, Hand off, Verify, Copy) appear on hover on a computer; on touch they're always shown, dimmed.
- Between 861 and 1000 px wide, two panes side by side are narrow (the list column shrinks to 270 px).
- The brand mark is the operator's spider (tools/make_icon.py on pc/ui-reviewer) redrawn as an inline SVG in the accent;
  the icons and manifest are untouched, as asked.

## 11. Later

- Server-paged closed steps (a "show closed" fetch) and a slim `?summary=1` lab read for the Sessions overview.
- A step-level `queue` message (which step changed) so the page can patch one row without refetching the queue.
- Virtualize very long transcripts (the log is appended to, never rebuilt, but a 2,000-event log is a big DOM).
- An iOS Safari pass on the director's phone, in the Home Screen app.
- Remove `web-classic/` and the `/classic` routes after the week.
- A proof-dependency view if, and only if, the registry starts recording dependencies.

## 12. Phone pass: less scrolling (2026-11-29)

The director reads the page mostly on an iPhone (~390 px), where the Lab was one long column. Three changes:

- **The four boxes are disclosures.** Findings, In progress, In the way and Needs you no longer scroll to sections
  further down: a tap opens that box's section (Directions, the work queue, Blocked and uncertain, the decisions) in a
  panel right under the row. One at a time, a second tap closes it, the open box is marked (accent, a turned chevron,
  `aria-expanded`, `aria-controls="lab-panel"`; the panel is a region labelled by its box). The choice is kept per lab in
  `localStorage` (`sl-labbox-<lab>`, `none` when closed); until one is picked, Needs you opens when something waits on the
  director, otherwise Findings. A switch redraws the row and the panel only and never scrolls. `data-goto` links to
  those sections (held steps, failed steps) open their box instead, bringing the row back into view if it was scrolled
  away; a goto to the closed steps also opens that fold, and one to publications opens the Publications fold.
- **A direction's findings fold** behind "Findings (n)" with how many are verified, reviewed and not yet; closed by
  default, remembered per direction (`mc-open-dir-find-<question>`).
- **The Advisor puts the chat first** (the ask box or the open conversation), the Right-now digest under it. On a phone
  the conversation pane keeps a bounded height (50-72% of the screen) so its composer stays in reach.

Measured on the synthetic demo, phone 390×844 with the CPU throttled 4× (old = d49710d's `labs.js` and `ui.css`, served
to the same server; two runs each): the Lab is 2,373 px tall with Needs you open (was 5,320; 1,799 with every box
closed) and has 291 elements (was 765); a redraw with unchanged data costs 0.3-1.4 ms (was 2.9-12.7) and a full first
render 1.8-7.5 ms (was 6.4-19.3), since only the open section is built; switching boxes takes 3.4-6.3 ms. Live updates
patch the row, and the work queue only while In progress is open (before, the row and the queue always). The full
`bench2.py` run in §8 was not repeated.

`tools/demo_video.py` records a one-minute walkthrough of the synthetic demo with Playwright and converts it with ffmpeg:
`docs/demo/spiderlab-demo.mp4` (phone, 430×932) and its looping GIF for the README, and `spiderlab-demo-desktop.mp4`
(1280×800).
