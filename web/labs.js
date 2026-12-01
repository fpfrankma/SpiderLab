"use strict";
// Labs: the research home. Each lab's registry (`lab/` in its repository, kept by its steward), read the way a principal
// investigator needs it: what is established, what is being worked on, what is in the way, what needs the director;
// evidence, transcripts and logs one tap down. Everything shown comes from the repository and Spider Lab's records:
// nothing is invented, scored or turned into a percentage here.

const LAB = { list: [], cur: null, data: {}, at: {}, q: null, level: ls.get("mc-level") || "Executive", openDec: {}, glq: "", stale: false, scroll: null,
  sent: ls.json("mc-sent", {}),     // answers awaiting the steward
  asked: ls.json("mc-asked", {}),   // decisions sent back to be made plain
  drafts: ls.json("mc-drafts", {}), // answers being written
  proj: {} };                       // project memory, repositories (the old Projects tab), by lab
SL.LAB = LAB;
const LEVELS = [["Executive", "Executive"], ["Non-specialist", "Non-specialist"], ["Technical", "Technical"]];
const STANDING = { speculation: 0, hypothesis: 1, preliminary: 2, computational: 3, candidate: 4, written: 5, reviewed: 6,
  reproduced: 7, formalized: 8, external: 9, refuted: -1, superseded: -2 };
const standingCls = (s) => { const r = STANDING[String(s || "").toLowerCase()]; return r == null ? "dim" : r < 0 ? "bad" : r >= 7 ? "ok" : r >= 6 ? "rev" : r >= 2 ? "warn" : "dim"; };
const STAGES_DEFAULT = ["discovery", "screening", "investigation", "construction", "verification", "novelty", "publication"];
const ACTIVE = ["primary", "secondary", "active"];
const prio = (q) => String(q.priority || "").toLowerCase();
const openPref = (k, dflt) => { const v = ls.get("mc-open-" + k); return (v == null ? dflt : v === "1") ? "open" : ""; };
const chev = `<span class="chev" aria-hidden="true">${icon("chev", 14)}</span>`;
// A claim's standing in plain words: independently verified, reviewed (one independent reader), not yet verified, withdrawn.
const TIER = (st) => ["refuted", "superseded"].includes(st) ? ["bad", "withdrawn"] : ["reproduced", "formalized", "external"].includes(st) ? ["ok", "independently verified"]
  : st === "reviewed" ? ["rev", "reviewed"] : st ? ["warn", "not yet verified"] : ["dim", "standing not recorded"];
const stand = (st, title) => `<span class="stand t-${TIER(st)[0]}" title="${esc(title || TIER(st)[1])}"><i></i>${esc(st || "not recorded")}</span>`;
function labDecisionCount(pid) {
  const one = (d) => ((d && d.inbox) || []).filter((i) => i.status === "open").length;
  return pid ? one(LAB.data[pid]) : Object.values(LAB.data).reduce((n, d) => n + one(d), 0);
}

// ---- data -----------------------------------------------------------------------------------
async function loadLabList() { if (!LAB.list.length) LAB.list = (await api("/api/labs")).labs || []; return LAB.list; }
// A lab's whole registry with its work queue (big on a real lab): ETag'd, so a refetch of the same content is a 304.
function loadLab(pid, fresh) {
  return single("lab:" + pid, async () => {
    const r = fresh ? { data: await api(`/api/labs/${pid}/refresh`, {}), same: false } : await getTagged(`/api/labs/${pid}`);
    LAB.at[pid] = Date.now();
    if (!r.same || !LAB.data[pid]) { LAB.data[pid] = r.data; SL.shell(); SL.sideLabs(); }
    return !r.same;
  });
}
// The queue alone, after a `queue` message: one request in flight, one more after it at most, and a 304 changes nothing.
function refreshWork(pid = LAB.cur) {
  const d = LAB.data[pid]; if (!d || !d.available) return Promise.resolve();
  return single("work:" + pid, async () => {
    let r; try { r = await getTagged(`/api/labs/${pid}/work`); } catch { return; }
    if (r.same) return;
    LAB.data[pid].work = r.data;
    refresh("labs"); if (view === "sessions") refresh("sessions"); SL.shell(); SL.sideLabs();
  });
}
SL.refreshWork = refreshWork;
SL.onQueue = () => {
  if (view === "labs" && LAB.cur) refreshWork(LAB.cur);
  else if (view === "sessions") for (const pid of Object.keys(LAB.data)) refreshWork(pid);
  else LAB.stale = true;
};
// A session's state changed: only what shows sessions (the boxes' counts and, when it's open, the work queue) is redrawn.
function renderLabLive() {
  const d = LAB.data[LAB.cur]; if (!d || !d.available || LAB.q || !$("#lab-over")) return;
  const M = model(d), box = curBox(M);
  patch($("#lab-over"), overviewHtml(d, M, box));
  if (box === "ops") patch($("#lab-panel"), opsHtml(d, M));
}
SL.labSessions = () => { if (view === "labs" && !LAB.q) schedule("lab-live", renderLabLive); };
SL.onProject = (pid) => { delete LAB.proj[pid]; if (view === "labs" && LAB.cur === pid) loadProject(pid); };
setInterval(() => { if (view === "labs" && !LAB.q && document.visibilityState === "visible") refreshWork(); }, 60000);
// For the Sessions overview (work in flight, handed back): each lab's data at most every five minutes, only while shown.
function ensureFlight() {
  if (Date.now() - (ensureFlight.t || 0) < 60000) return;
  ensureFlight.t = Date.now();
  loadLabList().then((list) => {
    for (const l of list.filter((x) => x.available)) {
      if (!LAB.data[l.id] || Date.now() - (LAB.at[l.id] || 0) > 300000) loadLab(l.id).then((changed) => { if (changed) refresh("sessions"); }).catch(() => {});
    }
  }).catch(() => {});
}
function handedBack() {
  return Object.entries(LAB.data).flatMap(([pid, d]) => ((d && d.work && d.work.queue) || []).filter((i) => i.status === "review").map((i) => ({ pid, i })));
}
async function loadProject(pid) {
  if (LAB.proj[pid] && Date.now() - LAB.proj[pid].t < 600000) return;  // a project message or an edit refreshes it sooner
  return single("proj:" + pid, async () => {
    try { LAB.proj[pid] = { t: Date.now(), d: await api(`/api/projects/${pid}`) }; } catch (e) { LAB.proj[pid] = { t: Date.now(), err: e.message }; }
    if (view === "labs" && LAB.cur === pid) schedule("lab", renderLab);
  });
}

// ---- the view -------------------------------------------------------------------------------
V.labs = {
  bar() {
    const d = LAB.data[LAB.cur], name = d && d.lab && d.lab.name || projName(LAB.cur);
    if (LAB.q) return { crumb: `<a href="#" data-act="qback">${esc(name)}</a>`, title: esc(LAB.q), actions: "" };
    const st = d && d.steward, gear = d && d.spec ? `<button class="icon-btn" data-act="lab-settings" title="Lab settings: pause, resume, archive, its own limits" aria-label="Lab settings">${icon("gear", 17)}</button>` : "";
    return { title: `<button class="bar-switch" data-act="lab-switch" title="Switch lab, or add one">${esc(name || "Labs")}${icon("down", 15)}</button>`, actions: (d && d.available ? `${st ? `<button class="btn ghost sm" data-act="open" data-open="${esc(st.id)}" title="The session that keeps this lab's registry: ${esc(disp(st)[1])}"><span class="sdot st-${esc(disp(st)[0])}"></span>Steward</button>` : ""}
      <button class="btn ghost sm hide-phone" data-act="lesson" title="A five-minute lesson from this lab's learning path">Lesson</button>
      <button class="btn ghost sm hide-phone" data-act="new-in" title="A new session in this lab">${icon("plus", 15)}New session</button>
      <button class="icon-btn" data-act="labrefresh" title="Fetch the repository now" aria-label="Refresh">${icon("refresh", 17)}</button>` : "") + gear };
  },
  async enter(opts = {}) {
    if (opts.lab && opts.lab !== LAB.cur) { LAB.cur = opts.lab; LAB.q = null; }
    try {
      const list = await loadLabList();
      LAB.cur = LAB.cur || ls.get("mc-lab") || (list.find((l) => l.available) || list[0] || S.projects[0] || {}).id;
      if (!LAB.cur) return;
      ls.set("mc-lab", LAB.cur);
      const had = !!LAB.data[LAB.cur];
      if (!had || LAB.stale) { LAB.stale = false; await loadLab(LAB.cur); } else refreshWork(LAB.cur);
      if (view === "labs") { schedule("lab", renderLab); SL.topbar(); SL.sideLabs(); }
    } catch (e) {
      patch($("#v-labs"), `<div class="page"><div class="panel err"><strong>The lab didn't load.</strong> <span class="t2">${esc(e.message)}</span>
        <div class="row"><button class="btn sm" data-act="labrefresh">Try again</button></div></div></div>`);
    }
  },
  render() { renderLab(); },
};
SL.renderLabNow = () => renderLab();
SL.openQuestion = (qid, pid) => { if (pid && pid !== LAB.cur) { LAB.cur = pid; ls.set("mc-lab", pid); } LAB.q = qid; history.pushState({ mcq: qid }, ""); go("labs"); };
SL.scrollToProject = () => setTimeout(() => $("#lab-proj")?.scrollIntoView({ block: "start" }), 300);
function renderLab() {
  const host = $("#v-labs"), d = LAB.data[LAB.cur];
  SL.sideLabs(); SL.topbar();
  if (!d) { if (!host.firstChild) host.innerHTML = '<div class="page"><p class="loading"><span class="sdot st-running"></span>Opening the lab…</p></div>'; return; }
  if (LAB.q) return renderQuestion(d, (d.questions || []).find((q) => q.id === LAB.q));
  if (!$(".lab-overview", host) || host.firstElementChild.dataset.lab !== LAB.cur) {
    host.innerHTML = `<div class="lab-overview page wide" data-lab="${esc(LAB.cur)}"><div id="lab-head"></div><div class="lab-cols"><div class="lab-main">
      <div id="lab-recap"></div><div id="lab-over"></div><div id="lab-panel" class="lab-panel"></div><div id="lab-pubs"></div><div id="lab-brief"></div><div id="lab-more"></div>
      </div><aside class="lab-rail" id="lab-rail"></aside></div></div>`;
    if (LAB.scroll != null) requestAnimationFrame(() => { host.scrollTop = LAB.scroll; LAB.scroll = null; });
  }
  if (!d.spec || !d.available) return renderNoRegistry(d);
  const M = model(d), box = curBox(M);
  patch($("#lab-head"), headHtml(d));
  patch($("#lab-recap"), typeof recapHtml === "function" ? recapHtml() : "");
  patch($("#lab-over"), overviewHtml(d, M, box));
  renderPanel(d, M, box);
  patch($("#lab-pubs"), publications(d));
  patch($("#lab-brief"), d.briefing ? briefingHtml(d) : "");
  patch($("#lab-more"), moreHtml(d, M));
  patch($("#lab-rail"), railHtml(d, M));
  loadProject(LAB.cur);
}
// A project with no lab registry (yet): what the lab steward would do, or, for a plain project, its memory and sessions.
function renderNoRegistry(d) {
  const isLab = !!d.spec;
  patch($("#lab-head"), `<header class="lab-head"><div class="eyebrow">${isLab ? "Lab · no registry yet" : "Project"}${d.state === "paused" ? " · paused" : ""}</div><h1 class="serif">${esc(projName(LAB.cur))}</h1>
    <div class="lab-meta"><button class="btn sm" data-act="new-in">${icon("plus", 15)}New session here</button>${isLab ? `<button class="btn sm ghost" data-act="lab-settings">${icon("gear", 15)}Settings</button>` : ""}</div></header>`);
  for (const id of ["lab-recap", "lab-over", "lab-pubs", "lab-brief", "lab-more"]) patch($("#" + id), "");
  const panel = $("#lab-panel"); panel.dataset.box = ""; panel.removeAttribute("role"); panel.removeAttribute("aria-labelledby");
  patch(panel, isLab ? `<section class="sec"><div class="panel"><h2 class="h2">No registry yet</h2><p class="t2">${esc(d.reason || "")}</p>
      <p>The <strong>lab steward</strong> is an agent that reads this lab's repository and keeps a registry in <code>lab/</code> on its own
      <code>${esc(d.spec?.branch || "lab")}</code> branch: each research question explained at three levels, where it stands, the evidence,
      the open decisions, a glossary, and a weekly briefing. It never touches the researchers' files.</p>
      ${d.steward ? `<p>The steward is working on it: <a href="#" data-act="open" data-open="${esc(d.steward.id)}">open its session</a>. This page fills in once it pushes.</p>`
      : `<div class="row wrap">${["claude", "codex"].filter((p) => S.providers[p]?.ok).map((p, i) => `<button class="btn ${i ? "" : "primary"}" data-act="steward" data-steward="${p}">${i ? `Start it with ${p === "codex" ? "Codex" : "Claude"}` : `Start the steward (${p === "codex" ? "Codex" : "Claude"})`}</button>`).join("") || '<span class="small warn-t">No model provider is set up yet: see python -m mc doctor.</span>'}</div>`}</div></section>`
    : `<section class="sec"><p class="t2">This project has no research registry; its shared memory and sessions are here.</p>
      <div class="list">${[...S.sessions.values()].filter((s) => s.project === LAB.cur && worksOn(s)).sort((a, b) => b.updated - a.updated).slice(0, 30).map(srow).join("") || '<p class="empty">No sessions yet.</p>'}</div></section>`);
  patch($("#lab-rail"), projectCard());
  loadProject(LAB.cur);
}

// ---- the model: everything the sections need, derived once per render ------------------------------
function claimsOf(q) {
  const sec = q.sections || {}, table = {};
  for (const line of String(sec["Claim standing"] || "").split("\n")) {
    const m = line.match(/^\s*(?:[-*]\s*)?[*`]*(C\d+)[*`]*\s*[:|–-]\s*[*`]*([A-Za-z-]+)[*`]*(.*)$/);
    if (m) table[m[1]] = { st: m[2].toLowerCase(), rest: m[3] };
  }
  const out = [];
  for (const line of String(sec.Claims || "").split("\n")) {
    const m = line.match(/^\s*(?:[-*]\s*)?[*`]*(C\d+)[*`]*[.:)]?\s*(.*)$/); if (!m) continue;
    const by = ((table[m[1]] || {}).rest || "").match(/verified_by\s*:\s*([^|]+)/i);
    out.push({ id: m[1], text: m[2], st: (table[m[1]] || {}).st || "", by: by ? by[1].trim() : "" });
  }
  return out;
}
const what = (i) => i.kind === "check" ? ({ derivation: "Blind derivation", audit: "Adversarial audit", reproduction: "Reproduction", formalization: "Formalization", statement: "Statement audit" }[i.mode] || "Check") : "Task";
const runsOn = (i) => i.run_model ? modelName(i.run_model) : PROV_NAME[i.run_provider] || i.run_provider || "";
function model(d) {
  const qs = d.questions || [], w = d.work || {}, q = w.queue || [], a = w.availability || {};
  const active = qs.filter((x) => ACTIVE.includes(prio(x))).sort((x, y) => ACTIVE.indexOf(prio(x)) - ACTIVE.indexOf(prio(y)));
  const claims = active.flatMap((x) => claimsOf(x).map((c) => ({ ...c, q: x })));
  const live = claims.filter((c) => TIER(c.st)[0] !== "bad");
  const busyS = (s) => LIVE.has(s.status) || Object.keys(s.bg || {}).length > 0 || ((s.wake || []).length > 0 && s.target);
  // running: this lab's working sessions (not the steward, tutor or reviewers) and its long jobs
  const run = [...S.sessions.values()].filter((s) => s.project === LAB.cur && !s.archived && busyS(s) && !["steward", "tutor", "review", "advisor"].includes(s.relation) && s.id !== (d.steward || {}).id);
  const orphans = q.filter((i) => i.status === "started" && !run.some((s) => s.id === i.session));
  const interrupted = q.filter((i) => i.status === "interrupted");
  const jobs = ((a.cpu || {}).jobs || []).filter((j) => j.running);
  const waiting = q.filter((i) => i.status === "queued" || i.status === "held");
  const review = q.filter((i) => i.status === "review");
  const MARK = { done: 1, failed: 1, blocked: 1, cancelled: 1 };
  const closed = q.filter((i) => MARK[i.status]).sort((x, y) => (y.closed || 0) - (x.closed || 0));
  const day = Date.now() / 1000 - 86400;
  const failed = closed.filter((i) => i.status === "failed" && (i.closed || 0) > day), blocked = q.filter((i) => i.status === "blocked");
  const open = (d.inbox || []).filter((i) => i.status === "open"), done = (d.inbox || []).filter((i) => i.status !== "open");
  const pubsReady = (d.publications || []).filter((p) => String(p.status || "").toLowerCase() === "ready");
  const held = waiting.filter((i) => i.status === "held");
  const over = Object.entries(a.providers || {}).filter(([, v]) => v.state === "over").map(([p]) => PROV_NAME[p] || p);
  const obstacles = active.filter((x) => x.obstacle);
  const unverified = live.filter((c) => ["warn", "dim"].includes(TIER(c.st)[0]));
  return { qs, w, q, a, active, rest: qs.filter((x) => !ACTIVE.includes(prio(x))), claims, live, run, orphans, interrupted, jobs, waiting, review, closed,
    failed, blocked, open, done, pubsReady, held, over, obstacles, unverified, nRun: run.length + orphans.length + jobs.length };
}

// ---- header and the overview strip --------------------------------------------------------------
function headHtml(d) {
  const L = d.lab || {}, st = d.steward, issues = (d.audit || []).length, state = d.state;
  return `<header class="lab-head"><div class="eyebrow">${esc(L.discipline || "Research")}${(L.team || []).length ? ` · ${(L.team || []).length} on the team` : ""}</div>
    <h1 class="lab-obj serif">${md(L.objective || "—").replace(/^<p>|<\/p>$/g, "")}</h1>
    <div class="lab-meta"><span title="Registry commit ${esc(d.sha || "")}">Registry updated ${ago(d.updated)} ago</span>
      ${st ? `<span>·</span><a href="#" data-act="open" data-open="${esc(st.id)}">Steward ${esc(disp(st)[1])}</a>` : ""}
      <span>·</span>${issues ? `<a href="#" data-act="goto" data-goto="lab-status" class="warn-t">${plural(issues, "registry issue")}</a>` : '<span class="ok-t">Registry checks pass</span>'}
      ${state === "paused" ? '<span>·</span><a href="#" class="warn-t" data-act="lab-settings" title="Nothing automatic runs: open its settings to resume">Paused</a>' : state === "archived" ? '<span>·</span><a href="#" data-act="lab-settings">Archived</a>' : ""}</div></header>`;
}
// Four answers before any detail: what's established, what's moving, what's in the way, what needs you. Each box opens
// its section in the panel right under the row (one at a time; the open one closes it), so the page stays short.
function overviewHtml(d, M, box) {
  const ver = M.live.filter((c) => TIER(c.st)[0] === "ok").length, rev = M.live.filter((c) => TIER(c.st)[0] === "rev").length;
  const blk = blockedLines(d, M), needs = M.open.length + M.pubsReady.length;
  const cell = (b, k, n, sub, cls = "") => `<button type="button" class="stat ${cls}${box === b ? " on" : ""}" id="box-${b}" data-act="labbox" data-box="${b}" aria-expanded="${box === b}" aria-controls="lab-panel">
    <span class="stat-k">${k}<span class="stat-c" aria-hidden="true">${icon("down", 13)}</span></span><span class="stat-n">${n}</span><span class="stat-s">${sub}</span></button>`;
  return `<section class="stats" aria-label="Research overview">
    ${cell("dirs", "Findings", M.live.length, M.live.length ? `<i class="d ok"></i>${ver} verified <i class="d rev"></i>${rev} reviewed <i class="d warn"></i>${M.live.length - ver - rev} not yet` : "no claims recorded")}
    ${cell("ops", "In progress", M.nRun, `${M.waiting.filter((i) => i.status === "queued").length} queued${M.review.length ? ` · ${M.review.length} handed back` : ""}`)}
    ${cell("blocked", "In the way", blk.length, blk.length ? [M.failed.length ? `${M.failed.length} failed` : "", M.blocked.length ? `${M.blocked.length} blocked` : "", M.obstacles.length ? plural(M.obstacles.length, "obstacle") : "", M.over.length ? "pace" : ""].filter(Boolean).join(" · ") : "nothing", blk.length ? "warn" : "")}
    ${cell("needs", "Needs you", needs, needs ? [M.open.length ? plural(M.open.length, "decision") : "", M.pubsReady.length ? `${M.pubsReady.length} to publish` : ""].filter(Boolean).join(" · ") : (M.held.length ? `${M.held.length} held by you` : "nothing"), needs ? "you" : "")}
  </section>`;
}
// Which box is open, per lab: the director's last choice (localStorage, "none" when he closed it); until he picks one,
// Needs you when something waits on him, otherwise Findings, kept for the rest of the visit so the panel doesn't move.
const PANEL = { dirs: (d, M) => directionsHtml(d, M), ops: (d, M) => opsHtml(d, M), blocked: (d, M) => blockedHtml(d, M), needs: (d, M) => needsHtml(d, M) };
const BOX_OF = { "lab-dirs": "dirs", "sec-dirs": "dirs", "lab-ops": "ops", "sec-ops": "ops", "work-closed": "ops", "lab-blocked": "blocked", "sec-blocked": "blocked", "lab-needs": "needs", "sec-needs": "needs" };
LAB.box = new Map();
function curBox(M) {
  if (LAB.box.has(LAB.cur)) return LAB.box.get(LAB.cur);
  const v = ls.get("sl-labbox-" + LAB.cur), box = v === "none" ? "" : Object.hasOwn(PANEL, v || "") ? v : M.open.length + M.pubsReady.length ? "needs" : "dirs";
  LAB.box.set(LAB.cur, box);
  return box;
}
function renderPanel(d, M, box) {
  const el = $("#lab-panel"); if (!el) return;
  el.dataset.box = box;
  if (box) { el.setAttribute("role", "region"); el.setAttribute("aria-labelledby", "box-" + box); }
  else { el.removeAttribute("role"); el.removeAttribute("aria-labelledby"); }
  patch(el, box ? PANEL[box](d, M) : "");
}
// Switching boxes redraws the row and the panel only; nothing scrolls.
function setBox(box) {
  ls.set("sl-labbox-" + LAB.cur, box || "none"); LAB.box.set(LAB.cur, box);
  const d = LAB.data[LAB.cur]; if (!d || !d.available || LAB.q || !$("#lab-over")) return;
  const M = model(d);
  patch($("#lab-over"), overviewHtml(d, M, box)); renderPanel(d, M, box);
}
ACT.labbox = (t) => setBox($("#lab-panel")?.dataset.box === t.dataset.box ? "" : t.dataset.box);

// ---- needs you: decisions -------------------------------------------------------------------------
function needsHtml(d, M) {
  const sent = LAB.sent[LAB.cur] || {}, asked = LAB.asked[LAB.cur] || {};
  for (const t of Object.keys(sent)) if (!M.open.some((i) => i.title === t)) delete sent[t];  // recorded by the steward: gone
  for (const t of Object.keys(asked)) if (!M.open.some((i) => i.title === t)) delete asked[t];
  const holds = (M.w.decision_holds || {});
  const extra = [M.pubsReady.length ? `<a href="#" class="li" data-key="n-pubs" data-act="goto" data-goto="lab-pubs"><span class="kind you">Publish</span><span class="grow">${plural(M.pubsReady.length, "publication")} ready for you to review and publish</span>${icon("chev", 16)}</a>` : "",
    M.held.length ? `<a href="#" class="li" data-key="n-held" data-act="goto" data-goto="lab-ops"><span class="kind you">Held</span><span class="grow">${plural(M.held.length, "step")} held by you in the queue</span>${icon("chev", 16)}</a>` : ""].filter(Boolean).join("");
  return `<section class="sec" id="sec-needs"><h2 class="sec-h"><span class="kind you">You</span>Needs you${M.open.length ? `<span class="count">${M.open.length}</span>` : ""}</h2>
    ${M.open.length ? M.open.map((i, k) => decisionCard(i, k, sent[i.title], M.open.length, holds[i.title])).join("") : '<p class="empty">No decisions waiting on you.</p>'}
    ${extra ? `<div class="list">${extra}</div>` : ""}</section>`;
}
// An inbox item's brief, split by its bold questions; the technical section folded apart.
function briefParts(body) {
  body = String(body || "");
  const m = body.match(/^#{3,4}[ \t]*technical details?\b.*$/im);
  const brief = m ? body.slice(0, m.index) : body, tech = m ? body.slice(m.index + m[0].length).trim() : "";
  const KEYS = [["ask", /approve|asking/i], ["rec", /recommend/i], ["risks", /risk|alternative|cost/i], ["why", /interesting|matter/i],
    ["sofar", /so far/i], ["goal", /accomplish/i], ["success", /success/i]];
  const parts = {}; let cur = null;
  for (const line of brief.split("\n")) {
    const h = line.match(/^\s*\*\*(.+?)\*\*\s*(.*)$/);
    const key = h && (KEYS.find(([, re]) => re.test(h[1])) || [])[0];
    if (key && !(key in parts)) { cur = key; parts[key] = h[2]; continue; }
    if (cur) parts[cur] += "\n" + line;
  }
  return { parts, tech, structured: "ask" in parts || "rec" in parts, brief };
}
// One decision: what is asked and the steward's recommendation up front, why it matters and the risks under them,
// background and the technical case folded. Approve and Reject take a second tap, so nothing is sent by accident.
function decisionCard(i, k, sent, n, holds) {
  const b = briefParts(i.body);
  const P = (key, label, cls = "") => b.parts[key] && b.parts[key].trim() ? `<div class="dec-p ${cls}"><span class="dec-k">${label}</span><div class="md">${md(b.parts[key].trim())}</div></div>` : "";
  const peek = plain(b.parts.ask || b.parts.rec || b.brief).slice(0, 200);
  const rec = !!(b.parts.rec && b.parts.rec.trim()) || /\brecommend/i.test(b.brief);
  const asked = (LAB.asked[LAB.cur] || {})[i.title], draft = LAB.drafts[LAB.cur + "\n" + i.title] || "";
  // what is asked and the recommendation stay in view; the case for it (why, risks, background, technical) is one tap away
  const more = b.structured ? `${P("why", "Why it matters")}${P("risks", "Costs, risks and alternatives")}${P("goal", "What we're trying to accomplish")}${P("sofar", "Where we are")}${P("success", "What success looks like")}` : `<div class="dec-p"><div class="md">${md(b.brief)}</div></div>`;
  const body = (b.structured ? `${P("ask", "The decision", "lead")}${P("rec", "Recommendation", "rec")}` : `<div class="dec-p lead"><div class="md">${md(b.brief.trim().split(/\n\s*\n/)[0])}</div></div>`)
    + `<details class="fold-in dec-more" data-key="decm-${esc(i.title)}"><summary>${chev}${b.structured ? "Why it matters, risks and background" : "Read it all"}</summary>${more}${b.tech ? `<details class="fold-in"><summary>${chev}Technical details</summary><div class="md small">${md(b.tech)}</div></details>` : ""}</details>`;
  return `<details class="decision" data-key="dec-${esc(i.title)}" data-title="${esc(i.title)}" data-rec="${rec ? 1 : 0}" ${(LAB.openDec[i.title] ?? (k === 0 || n <= 2)) ? "open" : ""}>
    <summary><span class="dec-t serif">${esc(i.title)}</span><span class="dec-peek">${esc(peek)}</span><span class="dec-date t3">${esc(i.date || "")}</span></summary>
    <div class="dec-body">${body}
      ${rec ? "" : `<div class="dec-p norec"><span class="dec-k">No recommendation stated</span><div>Tap <b>Unclear? Ask</b> and the steward rewrites it with the options and the one it recommends, or answer in your own words below.</div></div>`}
      ${holds && holds.length ? `<div class="dec-hold">${holds.length} queued step${holds.length > 1 ? "s" : ""} (${esc(holds.join(", "))}) start once you decide; everything else keeps running.</div>` : ""}
      ${sent ? `<div class="dec-sent">Sent to the steward: ${esc(sent)}. It disappears from here once recorded.</div>` : `
      <textarea class="dec-reply" rows="2" placeholder="Your answer in your own words, or a note to send with Approve or Reject">${esc(draft)}</textarea>
      <div class="dec-actions">
        <button class="btn sm ${draft.trim() ? "" : "primary"}" data-act="dec" data-dec="approve" data-k="${k}">Approve</button>
        <button class="btn sm" data-act="dec" data-dec="reject" data-k="${k}">Reject</button>
        <button class="btn sm ${draft.trim() ? "primary" : ""}" data-act="dec" data-dec="answer" data-k="${k}">Send my answer</button>
        <span class="grow"></span>
        <button class="btn ghost sm" data-act="dec" data-dec="clarify" data-k="${k}" title="The steward rewrites it: what's asked, what approving or rejecting would do, the options, and the one it recommends">Unclear? Ask</button>
        <button class="btn ghost sm" data-act="dec" data-dec="defer" data-k="${k}" title="Keep it open for the next weekly briefing">Defer</button>
        <button class="btn ghost sm" data-act="dec" data-dec="discuss" data-k="${k}" title="Talk it over with the steward">Discuss</button>
      </div>
      ${asked ? `<div class="t3 small">Asked the steward to make it plain ${sinceT(asked)}; the brief updates here when it pushes.</div>` : ""}`}
    </div></details>`;
}
function saveDrafts() { ls.set("mc-drafts", JSON.stringify(LAB.drafts)); }
document.addEventListener("input", (e) => {
  const ta = e.target.closest && e.target.closest("#v-labs .dec-reply"); if (!ta) return;
  const card = ta.closest(".decision"); LAB.drafts[LAB.cur + "\n" + card.dataset.title] = ta.value; saveDrafts();
  const v = !!ta.value.trim();
  $('[data-dec="answer"]', card)?.classList.toggle("primary", v); $('[data-dec="approve"]', card)?.classList.toggle("primary", !v);
});
// (not async: the first tap of Approve or Reject only arms the button, so it mustn't show as pending)
ACT.dec = (t) => {
  const d = LAB.data[LAB.cur], k = +t.dataset.k, i = (d.inbox || []).filter((x) => x.status === "open")[k];
  const card = t.closest(".decision"), ta = $(".dec-reply", card), a = t.dataset.dec;
  const note = ta ? ta.value.trim() : "", key = LAB.cur + "\n" + i.title;
  const send = async (answer) => {
    await act(() => api(`/api/labs/${LAB.cur}/decide`, { title: i.title, answer }), "Sent to the steward");
    (LAB.sent[LAB.cur] ||= {})[i.title] = answer.split("\n")[0].slice(0, 90);
    ls.set("mc-sent", JSON.stringify(LAB.sent)); delete LAB.drafts[key]; saveDrafts(); renderLab();
  };
  if (a === "approve" || a === "reject") {
    if (!t.classList.contains("confirm")) {  // a consequential answer takes a second tap within five seconds
      $$(".dec-actions .confirm", card).forEach((x) => { x.classList.remove("confirm"); x.textContent = x.dataset.label; x._own = false; });
      t.dataset.label = t.textContent; t.classList.add("confirm"); t._own = true;
      t.textContent = a === "approve" ? (note ? "Confirm approval with your note" : "Confirm approval") : (note ? "Confirm rejection with your note" : "Confirm rejection");
      clearTimeout(t._t); t._t = setTimeout(() => { t.classList.remove("confirm"); t.textContent = t.dataset.label; t._own = false; }, 5000);
      return;
    }
    clearTimeout(t._t); t._own = false;
    const rec = card.dataset.rec === "1";
    return send((a === "approve" ? (rec ? "Approved, as recommended." : "Approved.") : "Rejected.") + (note ? "\n\n" + note : ""));
  }
  if (a === "answer") { if (!note) { toast("Write your answer in the box first", true); ta && ta.focus(); return; } return send(note); }
  if (a === "clarify") {
    return act(() => api(`/api/labs/${LAB.cur}/clarify`, { title: i.title, note }), "Asked the steward to make it plain").then(() => {
      (LAB.asked[LAB.cur] ||= {})[i.title] = Date.now() / 1000; ls.set("mc-asked", JSON.stringify(LAB.asked));
      delete LAB.drafts[key]; saveDrafts(); renderLab();
    });
  }
  if (a === "defer") return send("Deferred: keep this open and raise it again in the next weekly briefing." + (note ? "\n\n" + note : ""));
  if (a === "discuss") {
    if (!d.steward) return toast("This lab has no steward to discuss it with", true);
    return openSession(d.steward.id).then(() => {
      const box = $(`.pane[data-sid="${CSS.escape(d.steward.id)}"] .composer textarea`);
      if (box) { box.value = `About the inbox item “${i.title}”: ${note}`; box.focus(); box.dispatchEvent(new Event("input", { bubbles: true })); }
    });
  }
};
document.addEventListener("toggle", (ev) => {  // which folds the director keeps open
  const el = ev.target;
  if (el.tagName !== "DETAILS") return;
  if (el.classList.contains("decision")) LAB.openDec[el.dataset.title] = el.open;
  else if (el.dataset.k) ls.set("mc-open-" + el.dataset.k, el.open ? "1" : "0");
}, true);

// ---- directions: the mathematics -------------------------------------------------------------------
// How a claim has been checked, on three axes that never stand in for each other: a proof checked by an independent
// reader, its computations re-run, and Lean (kernel-checked and statement-audited, whole or part; "kernel only" before
// the statement audit is confirmed; "listed" until a check is recorded).
const LEAN_AXIS = {
  full: ["on", "✓ Lean", "kernel-checked in Lean 4 + Mathlib and statement-audited (formal-claims.json)"],
  part: ["part", "◐ Lean, parts", "some named parts are kernel-checked in Lean and statement-audited; the claim as a whole is not"],
  kernel: ["part", "◐ Lean, kernel only", "kernel-checked in Lean, but no statement audit is recorded as confirmed: the Lean statement may not say what the claim says"],
  registered: ["", "Lean, listed", "a theorem is listed in formal-claims.json; no passing kernel check is recorded"],
};
function axesHtml(a) {
  if (!a) return "";
  const m = (on, label, title) => `<span class="ax ${on ? "on" : ""}" title="${esc(title)}">${on ? "✓ " : ""}${label}</span>`;
  const [cls, label, title] = LEAN_AXIS[a.formal] || ["", "Lean", "not formalized in Lean"];
  return `<span class="axes">${m(a.informal, "proof checked", "an independent derivation or adversarial audit completed")}${m(a.computational, "re-run", "its computations reproduced independently")}`
    + `<span class="ax ${cls}" title="${esc(title)}">${label}</span></span>`;
}
// The publication gate's messages, with the per-claim Lean line said once for all the claims it names.
function gateLines(list) {
  const LEAN = /^(.+?) isn't formalized in Lean yet: this lab formalizes before publishing.*$/, out = [], lean = [];
  for (const g of list || []) {
    for (const part of String(g).split(/;\s+(?=[\w-]+:C\d+ isn't formalized)/)) {
      const m = part.match(LEAN);
      if (m) lean.push(m[1].replace(/^.*?:\s*(?=[\w-]+:C\d+$)/, "")); else out.push(part);
    }
  }
  if (lean.length) out.push(`not formalized in Lean yet: ${[...new Set(lean)].join(", ")} (this lab formalizes before publishing, unless the record says why it can't be)`);
  return out.map((g) => g.replace(/^publication record: marked draft: the steward marks it ready$/, "publication record is still a draft (the steward marks it ready)"));
}
// Where it is in the lab's stages (counted, not a percentage), and its milestones as the registry tags them.
function stageTrack(stage, stages) {
  const i = stages.findIndex((s) => String(s).toLowerCase() === String(stage || "").toLowerCase());
  return `<div class="track" title="Stage: ${esc(stage || "not recorded")}"><span class="track-k">Stage</span><span class="segs">${stages.map((s, k) => `<i class="${k < i ? "done" : k === i ? "now" : ""}" title="${esc(s)}"></i>`).join("")}</span>
    <span class="track-v">${esc(stage || "not recorded")}${i >= 0 ? ` <span class="t3">${i + 1} of ${stages.length}</span>` : ""}</span></div>`;
}
function milestones(q) {
  const m = String((q.sections || {}).Milestones || "");
  const tags = [...m.matchAll(/\[(done|next|later)\]/gi)].map((x) => x[1].toLowerCase());
  return { tags, done: tags.filter((t) => t === "done").length };
}
function milestoneTrack(q) {
  const ms = milestones(q);
  if (!ms.tags.length) return q.next_milestone ? `<div class="track"><span class="track-k">Next</span><span class="track-v">${esc(q.next_milestone)}</span></div>` : "";
  return `<div class="track"><span class="track-k">Milestones</span><span class="segs ms">${ms.tags.map((t) => `<i class="${t === "done" ? "done" : t === "next" ? "next" : ""}" title="${t}"></i>`).join("")}</span>
    <span class="track-v">${ms.done} of ${ms.tags.length} done${q.next_milestone ? `<span class="t3"> · next: ${esc(q.next_milestone)}</span>` : ""}</span></div>`;
}
function explain(q) {
  const s = q.sections || {};
  return s[LAB.level] || s.Executive || s["Plain English"] || s["Non-specialist"] || s.Technical || s.Statement || "";
}
function directionsHtml(d, M) {
  const stages = (d.lab || {}).stages || STAGES_DEFAULT, used = new Set();
  return `<section class="sec" id="sec-dirs"><h2 class="sec-h"><span class="kind res">Research</span>Directions<span class="count">${M.active.length}</span></h2>
    ${M.active.map((q) => dirCard(q, stages, d, M, used)).join("") || '<p class="empty">No active directions.</p>'}
    ${M.active.length ? `<p class="legend t3"><span class="stand t-ok"><i></i>verified</span> reproduced, formalized or confirmed outside · <span class="stand t-rev"><i></i>reviewed</span> one independent reader · <span class="stand t-warn"><i></i>not yet verified</span> preliminary to written.</p>` : ""}</section>`;
}
// A folded findings list's summary line: how many are verified, reviewed, not yet, withdrawn (only the ones there are).
function findTally(claims) {
  const n = {}; for (const c of claims) { const k = TIER(c.st)[0]; n[k] = (n[k] || 0) + 1; }
  return [["ok", "verified"], ["rev", "reviewed"], ["warn", "not yet"], ["dim", "not recorded"], ["bad", "withdrawn"]].filter(([k]) => n[k])
    .map(([k, w]) => `<span class="stand t-${k}"><i></i>${n[k]} ${w}</span>`).join("");
}
// One research direction, the mathematics only: what it is after, how far along, what is established (each claim's
// standing and how it was checked), and what comes next (the obligations its running and queued steps advance, and what
// publication still needs). The steps themselves, with their controls, are under Operations.
function dirCard(q, stages, d, M, used) {
  const p = prio(q), road = (M.w.road || []).find((r) => r.question === q.id);
  const named = new Set((d.publications || []).flatMap((x) => [].concat(x.claims || []).map(String)));
  const ORDER = { started: 0, interrupted: 0, review: 1, queued: 2, held: 3 }, MARK = ["●", "↩", "○", "‖"], WORD = ["running", "handed back", "queued", "held"];
  const obl = new Map();
  for (const i of M.q.filter((i) => i.question === q.id && i.status in ORDER)) {
    const k = String(i.why || "").trim() || firstSentence(i.text, 120), s = ORDER[i.status];
    const o = obl.get(k) || { k, s, n: 0, wait: "" };
    o.n++; o.s = Math.min(o.s, s); if (i.status === "queued" && i.block && /your decision/.test(i.block)) o.wait = "waits on your decision";
    obl.set(k, o);
  }
  const oblRows = [...obl.values()].sort((a, b) => a.s - b.s);
  let pubLeft = road && !road.published ? gateLines(road.steps.filter((s) => !s.ok && !s.optional).map((s) => s.text)) : [];
  if (pubLeft.some((t) => /^(not )?formalized in Lean( yet)? ?[(:]/.test(t) && !/^not formalized in Lean yet: /.test(t))) pubLeft = pubLeft.filter((t) => !/^not formalized in Lean yet: /.test(t));
  const claims = claimsOf(q);
  const unrecorded = claims.filter((c) => ["reviewed", "reproduced", "formalized", "external"].includes(c.st) && !named.has(`${q.id}:${c.id}`)).map((c) => c.id);
  const stale = q.updated && (Date.now() - Date.parse(q.updated)) > 36 * 3600 * 1000;
  const SHOW = 3, nextRows = [...oblRows.map((o) => `<li class="ob s${o.s}"><span class="ob-m" title="${WORD[o.s]}">${MARK[o.s]}</span><span>${esc(o.k)}${o.n > 1 ? ` <span class="t3">· ${o.n} steps</span>` : ""}${o.wait ? ` <span class="warn-t">· ${o.wait}</span>` : ""}</span></li>`),
    ...pubLeft.map((t) => `<li class="ob pub"><span class="ob-m" title="before publication">◇</span><span>${esc(t.replace(/^./, (c) => c.toUpperCase()))}</span></li>`)];
  return `<article class="dir ${p === "primary" ? "primary" : ""}" data-key="dir-${esc(q.id)}">
    <div class="dir-top"><span class="qid">${esc(q.id)}</span>${["primary", "secondary"].includes(p) ? `<span class="prio">${p}</span>` : ""}<span class="t3 ell">${esc([q.field, q.direction].filter(Boolean).join(" › "))}</span></div>
    <h3 class="dir-t serif"><a href="#" data-act="q" data-q="${esc(q.id)}">${esc(q.title || q.id)}</a></h3>
    <div class="dir-tracks">${stageTrack(q.stage, stages)}${milestoneTrack(q)}</div>
    <div class="dir-sum md">${termify(md(String(explain(q)).split("\n\n")[0]), d.glossary, used)}</div>
    ${claims.length ? `<details class="fold-in dir-find" data-k="dir-find-${esc(q.id)}" ${openPref("dir-find-" + q.id, false)}><summary>${chev}<span class="dir-k">Findings (${claims.length})</span><span class="dir-fs">${findTally(claims)}</span></summary>
      <ul class="claims">${claims.map((c) => `<li class="claim ${TIER(c.st)[0] === "bad" ? "gone" : ""}">${stand(c.st, TIER(c.st)[1] + (c.by ? " · verified by " + c.by : ""))}<span class="cl-b"><span class="qid">${esc(c.id)}</span> <span class="cl-t serif" title="${esc(plain(c.text))}">${esc(firstSentence(c.text, 170))}</span>${axesHtml((q.axes || {})[c.id])}</span></li>`).join("")}</ul></details>` : ""}
    <div class="dir-k">Next</div>
    <ul class="obl">${nextRows.slice(0, SHOW).join("") || `<li class="ob"><span class="ob-m">·</span><span class="t3">No steps running or queued on it.</span></li>`}</ul>
    ${nextRows.length > SHOW ? `<details class="fold-in" data-k="dir-more-${esc(q.id)}" ${openPref("dir-more-" + q.id, false)}><summary>${chev}${nextRows.length - SHOW} more</summary><ul class="obl">${nextRows.slice(SHOW).join("")}</ul></details>` : ""}
    ${unrecorded.length ? `<div class="dir-ask"><span>${esc(unrecorded.join(", "))} ${unrecorded.length > 1 ? "are" : "is"} reviewed or better with no publication record.</span> <button class="btn ghost sm" data-act="pubask" data-pubask="${esc(unrecorded.map((c) => q.id + ":" + c).join(", "))}">Ask the steward to draft ${unrecorded.length > 1 ? "them" : "it"}</button></div>` : ""}
    <div class="dir-foot"><a href="#" data-act="q" data-q="${esc(q.id)}">Evidence, verification and history ${icon("chev", 14)}</a>${stale ? `<span class="t3">registry entry from ${esc(q.updated)}</span>` : ""}</div>
  </article>`;
}

// ---- blocked and uncertain ---------------------------------------------------------------------------
function blockedLines(d, M) {
  const a = M.a, issues = (d.audit || []).length, why = (b) => String(b || "").replace(/\s*\(.*$/, "").replace(/^./, (c) => c.toLowerCase());
  const queued = M.waiting.filter((i) => i.status === "queued");
  const L = [];
  for (const q of M.obstacles) L.push(["res", "Research", `<a href="#" data-act="q" data-q="${esc(q.id)}" class="qid">${esc(q.id)}</a> ${esc(q.obstacle)}`]);
  if (M.unverified.length) L.push(["ver", "Verification", `Not yet independently checked: ${M.unverified.map((c) => `<a href="#" data-act="q" data-q="${esc(c.q.id)}" class="qid">${esc(c.q.id)} ${esc(c.id)}</a>`).join(", ")}`]);
  if (M.failed.length) L.push(["ops", "Operations", `<a href="#" data-act="goto" data-goto="work-closed">${plural(M.failed.length, "step")} failed in the last day</a>${M.failed[0].outcome && M.failed[0].outcome.note ? `: ${esc(M.failed[0].outcome.note)}` : ""}`]);
  for (const i of M.blocked) L.push(["ops", "Operations", `Step ${esc(i.id)} blocked${(i.outcome || {}).note ? `: ${esc(i.outcome.note)}` : ""}`]);
  if (M.interrupted.length) L.push(["ops", "Operations", `${plural(M.interrupted.length, "step")} interrupted; Spider Lab resumes ${M.interrupted.length > 1 ? "them" : "it"} when the plan has room`]);
  if (a.gate && !queued.length) L.push(["ops", "Operations", `New starts held: ${esc(why(a.gate))}`]);
  if (M.over.length) L.push(["ops", "Operations", `${M.over.join(" and ")} ahead of ${M.over.length > 1 ? "their" : "its"} even weekly pace, so ${M.over.length > 1 ? "their" : "its"} steps wait`]);
  if (issues) L.push(["ops", "Registry", `<a href="#" data-act="goto" data-goto="lab-status">${plural(issues, "registry issue")}</a> caught by code`]);
  return L;
}
function blockedHtml(d, M) {
  const L = blockedLines(d, M);
  return `<section class="sec" id="sec-blocked"><h2 class="sec-h">Blocked and uncertain${L.length ? `<span class="count">${L.length}</span>` : ""}</h2>
    ${L.length ? `<ul class="blk">${L.map(([k, label, html]) => `<li><span class="kind ${k}">${label}</span><span>${html}</span></li>`).join("")}</ul>` : '<p class="empty">Nothing blocked.</p>'}</section>`;
}

// ---- operations: the work queue -------------------------------------------------------------------------
// What's running, what's handed back, what's next in order, and what each waiting step waits on, against what the lab
// can spend now. The steward queues the plan's next steps; the director moves, holds, removes or starts them; Spider
// Lab starts the first one that can run.
const LOAD_NAME = { tokens: "tokens", cpu: "CPU", both: "tokens + CPU" }, LOAD_NEXT = { tokens: "cpu", cpu: "both", both: "tokens" };
const loadBadge = (load) => `<span class="ld ld-${esc(load || "tokens")}">${LOAD_NAME[load || "tokens"]}</span>`;
function capacity(a) {
  const out = [];
  if (a.enabled) out.push(!a.launches.cap ? [a.running >= a.max_concurrent ? "warn" : "", `${a.running} of ${a.max_concurrent} running at once`]
    : [a.launches.frees ? "warn" : "", `${Math.max(0, a.launches.cap - a.launches.used)} of ${a.launches.cap} starts left today${a.launches.frees ? `, next frees ${hhmm(a.launches.frees)}` : ""} · ${a.running} of ${a.max_concurrent} at once`]);
  for (const [p, v] of Object.entries(a.providers || {})) out.push(v.state === "unknown"
    ? ["", `${PROV_NAME[p] || p}: ${v.cap ? `${Math.max(0, v.cap - v.today)} of ${v.cap} starts left today` : `${v.today} started today`}, weekly use not reported`]
    : [v.state === "over" ? "warn" : v.state === "under" ? "ok" : "", `${PROV_NAME[p] || p} ${Math.round(v.used)}% of the week${v.state === "over" ? `, ahead of the even ${Math.round(v.target)}%: its steps wait` : v.state === "under" ? `, under the even ${Math.round(v.target)}%` : ""}`]);
  if (a.fable && a.fable.cap) out.push([a.fable.used >= a.fable.cap ? "warn" : "", a.fable.used >= a.fable.cap ? `Fable used today, frees ${hhmm(a.fable.frees)}` : `Fable ${a.fable.cap - a.fable.used} of ${a.fable.cap} left today`]);
  const room = a.cpu_room || {};
  if (a.cpu) out.push([room.free != null && room.free < 2 ? "warn" : "", `CPU ${Math.round(a.cpu.load)}%${room.free != null ? `, about ${room.free} of ${a.cpu.cpus} cores free` : ""}`]);
  return out;
}
function opsHtml(d, M) {
  const w = M.w, a = M.a, qs = d.questions || [];
  const stId = (d.steward || {}).id;
  const who = (by) => by === "director" ? "you" : by === "mission control" ? "Spider Lab" : by && by === stId ? "steward" : by ? "an agent" : "";
  const short = (t) => { t = String(t || "").trim(); const m = t.match(/^([\s\S]{20,180}?[.;:])(\s|$)/); return m ? m[1] : t.length > 180 ? t.slice(0, 177) + "…" : t; };
  const stepT = (i) => `<span title="${esc(i.text || "")}">${esc(String(i.why || "").trim() || short(i.text) || "as the plan says")}</span>`;
  const qlink = (id) => `<a href="#" class="qid" data-act="q" data-q="${esc(id)}">${esc(id)}</a>`;
  const brief = (i) => i.text || i.done_when ? `<details class="wk-brief" data-key="brief-${esc(i.id)}"><summary>Brief${i.done_when ? " · done when" : ""}</summary>${i.text ? `<div>${esc(i.text)}</div>` : ""}${i.done_when ? `<div><b>Done when</b> ${esc(i.done_when)}</div>` : ""}</details>` : "";
  const qid = (s) => String(s.target || "").split(":")[2] || "";
  // running
  const runRows = M.run.map((s) => { const [dc, dt] = disp(s), item = M.q.find((i) => i.session === s.id && i.status === "started");
    return `<a href="#" class="wk wk-run" data-key="run-${esc(s.id)}" data-act="open" data-open="${esc(s.id)}"><span class="sdot st-${esc(dc)}"></span><span class="wk-b"><span class="wk-t">${item ? `<span class="kind-s">${esc(what(item))}</span>` : ""}${esc(item && item.why ? item.why : s.title)}</span>
      <span class="wk-meta"><b>${esc(item && item.doing ? item.doing : dt)}</b> · ${esc(provShort(s))} · started ${sinceT(s.created)}${qid(s) ? ` · ${esc(qid(s))}` : ""}${item ? " · step " + esc(item.id) : ""}</span></span>${icon("chev", 16)}</a>`; });
  for (const j of M.jobs) {
    const pct = j.cpu_h != null && j.cap_cpu_hours ? Math.round(100 * j.cpu_h / j.cap_cpu_hours) : null;
    runRows.push(`<div class="wk wk-run" data-key="job-${esc(j.name)}"><span class="sdot st-running"></span><span class="wk-b"><span class="wk-t">${loadBadge("cpu")} ${esc(j.name)}</span>
      <span class="wk-meta">this PC${pct != null ? ` · ${pct}% of its ${j.cap_cpu_hours} CPU-hour budget` : ""}${j.workers ? ` · ${j.workers} solvers` : ""} · <a href="#" data-act="nav" data-nav="compute">controls</a></span></span></div>`);
  }
  for (const i of M.orphans) runRows.push(`<a href="#" class="wk wk-run" data-key="orph-${esc(i.id)}" data-act="open" data-open="${esc(i.session || "")}"><span class="sdot st-${/stopped|gone/.test(i.doing || "") ? "error" : "idle"}"></span><span class="wk-b"><span class="wk-t">${loadBadge(i.load)} ${stepT(i)}</span>
      <span class="wk-meta">${esc(i.question)} · step ${esc(i.id)} · ${esc(i.doing || "started")}</span></span></a>`);
  for (const i of M.interrupted) { const h = (i.history || []).slice(-1)[0] || {};
    runRows.push(`<div class="wk wk-run" data-key="int-${esc(i.id)}"><span class="sdot st-error"></span><span class="wk-b"><span class="wk-t">${loadBadge(i.load)} ${stepT(i)}</span>
      <span class="wk-meta">${esc(i.question)} · step ${esc(i.id)} · interrupted${h.note ? ": " + esc(h.note) : ""} · resumes when its plan has room (attempt ${(i.attempts || 0) + 1} of 2)</span></span>
      <span class="wk-btns"><button class="btn ghost sm" data-act="work" data-work="cancel" data-id="${esc(i.id)}">Cancel</button></span></div>`); }
  // handed back
  const revRows = M.review.map((i) => `<div class="wk review" data-key="rev-${esc(i.id)}"><span class="wk-n">↩</span><span class="wk-b"><span class="wk-t"><span class="kind-s">${esc(what(i))}</span>${stepT(i)}</span>
      <span class="wk-meta">${qlink(i.question)} · step ${esc(i.id)} · handed back ${i.finished ? sinceT(i.finished) : ""}${i.session ? ` · <a href="#" data-act="open" data-open="${esc(i.session)}">its report</a>` : ""}</span>${brief(i)}</span>
      <span class="wk-btns"><button class="btn ghost sm" data-act="work" data-work="done" data-id="${esc(i.id)}">Done…</button><button class="btn ghost sm" data-act="work" data-work="failed" data-id="${esc(i.id)}">Failed…</button><button class="btn ghost sm" data-act="work" data-work="reopen" data-id="${esc(i.id)}">Reopen</button></span></div>`);
  // waiting, in order
  const firstGo = M.waiting.find((i) => i.status === "queued" && !i.block);
  const STEP = /your decision|comes after|waits for step|steps this week/;
  const byId = Object.fromEntries(M.q.map((i) => [i.id, i]));
  const shortBlock = (b) => String(b || "").replace(/waits for step ([0-9a-f]{8}) \(.*\) to be done/i, (m, id) => `waits for step ${id}${(byId[id] || {}).why ? ` (${byId[id].why})` : ""}`);
  const wRows = M.waiting.map((i, k) => {
    const why = i.status === "held" ? `<div class="wk-why">Held${i.note ? `: ${esc(i.note)}` : " by you"}</div>`
      : !i.block ? `<div class="wk-why go">${i !== firstGo ? "Ready; waits its turn" : a.gate ? "Next in line" : "Starts within two minutes"}</div>`
      : `<div class="wk-why warn">${STEP.test(i.block) ? esc(shortBlock(i.block).replace(/^./, (c) => c.toUpperCase())) : "Waiting: " + esc(i.block)}</div>`;
    return `<div class="wk ${i.status === "held" ? "held" : ""}" data-key="wk-${esc(i.id)}"><span class="wk-n">${k + 1}</span><span class="wk-b">
      <span class="wk-t"><span class="kind-s">${esc(what(i))}</span>${i.load && i.load !== "tokens" ? loadBadge(i.load) + " " : ""}${stepT(i)}</span>
      <span class="wk-meta">${qlink(i.question)} · step ${esc(i.id)} · on ${esc(runsOn(i))}${who(i.by) ? " · queued by " + who(i.by) : ""} ${sinceT(i.added)}</span>
      ${why}${brief(i)}</span>
      <span class="wk-btns"><button class="icon-btn hide-phone" data-act="work" data-work="up" data-id="${esc(i.id)}" aria-label="Move up" title="Move up" ${k ? "" : "disabled"}>${icon("up", 16)}</button><button class="icon-btn hide-phone" data-act="work" data-work="down" data-id="${esc(i.id)}" aria-label="Move down" title="Move down" ${k < M.waiting.length - 1 ? "" : "disabled"}>${icon("dn", 16)}</button>
        <button class="btn sm" data-act="work" data-work="${i.status === "held" ? "resume" : "hold"}" data-id="${esc(i.id)}">${i.status === "held" ? "Resume" : "Hold"}</button>
        <button class="btn sm" data-act="work" data-work="start" data-id="${esc(i.id)}" data-fable="${/fable/i.test(i.run_model || "") ? 1 : 0}">Start</button>
        <button class="icon-btn" data-act="step-more" data-id="${esc(i.id)}" data-k="${k}" aria-label="More for this step" title="More">${icon("more", 17)}</button></span></div>`; });
  const idle = (w.idle || []).map((x) => `<div class="note" data-key="idle-${esc(x.question)}"><b>${esc(x.question)}</b> has nothing running or queued${x.hours ? ` (quiet ${x.hours} h)` : ""} and waits on no decision. The steward is asked to queue its next steps.</div>`);
  // closed: every step's outcome, evidence and history (kept two weeks, then archived, never deleted); built when opened
  const MK = { done: "✓", failed: "✗", blocked: "‖", cancelled: "–" }, CL = { done: "ok", failed: "bad", blocked: "warn", cancelled: "dim" };
  const closedRows = M.closed.map((i) => { const o = i.outcome || {};
    return `<details class="wk-closed" data-key="cl-${esc(i.id)}" data-lazy><summary><span class="wk-n ${CL[i.status]}-t">${MK[i.status]}</span><span class="wk-b"><span class="wk-t"><span class="kind-s ${CL[i.status]}-t">${esc(i.status)}</span>${stepT(i)}</span>
      <span class="wk-meta">${esc(i.question)} · step ${esc(i.id)}${i.closed ? " · " + clock(i.closed) : ""}${o.by ? " · by " + esc(who(o.by)) : ""}${o.note ? " · " + esc(o.note) : ""}</span></span></summary>
      <div class="wk-hist"><div><b>The step</b> ${esc(i.text || "")}</div>${o.evidence ? `<div><b>Evidence</b> ${esc(o.evidence)}</div>` : ""}${i.why ? `<div><b>Why it existed</b> ${esc(i.why)}</div>` : ""}
        ${(i.history || []).map((h) => `<div><span class="t3">${clock(h.ts)}</span> ${esc(h.status)}${h.by ? " · " + esc(who(h.by)) : ""}${h.note ? ": " + esc(h.note) : ""}</div>`).join("")}
        <div class="row wrap">${(i.sessions || [i.session]).filter(Boolean).map((x) => `<a href="#" data-act="open" data-open="${esc(x)}">session ${esc(x)}</a>`).join(" · ")}
        ${i.status !== "cancelled" ? `<button class="btn ghost sm" data-act="work" data-work="reopen" data-id="${esc(i.id)}">Reopen</button>` : ""}</div></div></details>`; });
  const SHOW = 5, more = wRows.length - SHOW;
  const cap = capacity(a);
  return `<section class="sec" id="sec-ops"><div class="sec-h"><h2 class="h-in"><span class="kind ops">Operations</span>Work queue</h2><span class="grow"></span>${reasonPick('id="work-reason" class="sel-sm" aria-label="Why, for your next change (optional)"')}</div>
    ${cap.length ? `<div class="cap">${cap.map(([c, t]) => `<span class="cap-i ${c}">${esc(t)}</span>`).join("")}</div>` : ""}
    ${a.gate && (M.waiting.length || !a.enabled) ? `<div class="note warn">Nothing new starts yet: ${esc(a.gate)}.</div>` : ""}
    ${w.idle_report ? `<div class="note"><b>Steward</b> ${esc(w.idle_report.text || "nothing worthwhile left to queue")}</div>` : ""}
    ${!M.waiting.length && (w.starving || []).length ? `<div class="note">${esc(w.starving.join(" and "))} ${w.starving.length > 1 ? "have" : "has"} room for more work; the steward is asked to queue some.</div>` : ""}
    <h3 class="wk-h">Running <span class="count">${runRows.length}</span></h3><div class="wk-list">${runRows.join("") || '<div class="empty">Nothing running.</div>'}</div>
    ${revRows.length ? `<h3 class="wk-h">Handed back <span class="count">${revRows.length}</span><span class="t3 wk-hs">the steward closes each with its evidence</span></h3><div class="wk-list">${revRows.join("")}</div>` : ""}
    <h3 class="wk-h">Up next <span class="count">${M.waiting.length}</span></h3>${idle.join("")}
    <div class="wk-list">${wRows.slice(0, SHOW).join("") || `<div class="empty">Nothing queued.${w.idle_report ? "" : " The steward adds the plan’s next steps here; Spider Lab starts them in this order whenever the limits allow."}</div>`}</div>
    ${more > 0 ? `<details class="fold wk-more" data-k="work-more" ${openPref("work-more", false)}><summary>${chev}${more} more queued</summary><div class="wk-list">${wRows.slice(SHOW).join("")}</div></details>` : ""}
    ${closedRows.length ? `<details class="fold" id="work-closed" data-k="work-done" ${openPref("work-done", false)}><summary>${chev}Closed <span class="count">${closedRows.length}</span>${M.failed.length ? ` <span class="badge bad">${M.failed.length} failed in the last day</span>` : ""}</summary><div class="wk-list">${closedRows.join("")}</div></details>` : ""}
  </section>`;
}
async function workAct(action, id, t, extra = {}) {
  if (action === "start" && !confirm(`Start this step now?${t && t.dataset.fable === "1" ? " It runs on Fable and uses the day's Fable run." : ""} Your tap doesn't count against autopilot's daily launches.`)) return;
  if ((action === "remove" || action === "cancel") && !confirm("Cancel this step? It stays in the record as cancelled.")) return;
  let evidence = null, note = null;
  if (action === "done") { evidence = prompt("Done: the commit, branch or file that shows the result"); if (!evidence) return; note = prompt("What it showed (optional)") || ""; }
  if (action === "failed") { note = prompt("Failed: what it found or why it failed (kept as a negative result)"); if (note === null) return; }
  if (action === "reopen") { note = prompt("Reopen: why it goes round again (e.g. a check found a gap)"); if (note === null) return; }
  const why = $("#work-reason");
  try {
    LAB.data[LAB.cur].work = await api(`/api/labs/${LAB.cur}/work`, { action, id, provider: extra.provider || null, load: extra.load || null, evidence, note, reason: (why && why.value) || null });
    if (why) why.value = "";  // the reason was for this change
    if (action === "start") toast("Started");
  } catch (err) { toast(err.message, true); }
  renderLab();
}
ACT.work = (t) => workAct(t.dataset.work, t.dataset.id, t);
// The rest of a queued step's controls, in a sheet with room for a thumb: move, run on the other plan, its load, cancel.
ACT["step-more"] = (t) => {
  const d = LAB.data[LAB.cur], i = ((d.work || {}).queue || []).find((x) => x.id === t.dataset.id); if (!i) return;
  const k = +t.dataset.k, n = ((d.work || {}).queue || []).filter((x) => x.status === "queued" || x.status === "held").length;
  const root = dialog(`Step ${i.id}`, `<p class="small t2">${esc(i.why || firstSentence(i.text, 160))}</p><div class="menu">
    <button data-w="up" ${k ? "" : "disabled"}>${icon("up", 16)}Move up</button><button data-w="down" ${k < n - 1 ? "" : "disabled"}>${icon("dn", 16)}Move down</button>
    ${i.kind === "task" ? `<button data-w="provider" data-provider="${i.run_provider === "claude" ? "codex" : "claude"}">Run it on ${i.run_provider === "claude" ? "ChatGPT" : "Claude"} instead</button>` : ""}
    <button data-w="load" data-load="${LOAD_NEXT[i.load || "tokens"]}">What it mostly uses: ${LOAD_NAME[i.load || "tokens"]} → ${LOAD_NAME[LOAD_NEXT[i.load || "tokens"]]}</button>
    <button data-w="cancel" class="danger-t">Cancel this step</button></div><p class="t3 small">The reason picked above the queue, if any, is kept with the change.</p>`, { sheet: narrow() });
  $$("[data-w]", root).forEach((b) => b.addEventListener("click", async () => {
    await busy(b, workAct(b.dataset.w, i.id, b, { provider: b.dataset.provider, load: b.dataset.load }));
    closeDialog();
  }));
};

// ---- publications ---------------------------------------------------------------------------------
// Results the steward prepared for the director to publish. A result or note goes to the public GitHub repository from
// here, once Spider Lab's checks pass and the director confirms; the post on X and any note to a paper's authors open
// pre-filled for the director to send themselves. Agents never publish, post or write to anyone.
function publications(d) {
  const ps = d.publications || [], named = new Set(ps.flatMap((p) => [].concat(p.claims || []).map(String)));
  const activeIds = new Set((d.questions || []).filter((q) => ACTIVE.includes(prio(q))).map((q) => q.id));
  const cands = (d.questions || []).filter((q) => !activeIds.has(q.id)).flatMap((q) => claimsOf(q).filter((c) => ["reviewed", "reproduced", "formalized", "external"].includes(c.st) && !named.has(`${q.id}:${c.id}`)).map((c) => ({ ...c, q })));
  if (!ps.length && !cands.length) return "";
  const card = (p) => {
    const kind = String(p.kind || "result").toLowerCase(), isPublic = ["result", "note"].includes(kind), st = String(p.status || "draft").toLowerCase();
    const sec = p.sections || {}, post = String(sec.Post || "").trim(), note = String(sec["Author note"] || "").trim();
    const link = (href, label) => `<a class="btn sm" href="${esc(href)}" target="_blank" rel="noopener noreferrer">${label}${icon("ext", 13)}</a>`;
    let rel = null;
    const actions = isPublic
      ? (st === "published" && p.url ? link(p.url, "View on GitHub") + (post ? link(`https://x.com/intent/post?text=${encodeURIComponent(post)}&url=${encodeURIComponent(p.url)}`, "Draft the post on X") : "")
          // the DOI belongs to the result's own release (its repository and tag), never to the index (2026-11-30: the
          // old link made a new "<slug>-v1" tag in research-notes, which would have minted a DOI for the index entry)
          + ((rel = releaseOf(p)) ? link(`https://github.com/${rel.repo}/releases/tag/${encodeURIComponent(rel.tag)}`, "The release")
             + link(releaseForm(p, rel, p.url), "Make a citable release (DOI)") : "")
          + `<button class="btn ghost sm" data-act="withdraw" data-withdraw="${esc(p.slug)}">Withdraw…</button>`
        : `<button class="btn primary sm" data-act="publish" data-publish="${esc(p.slug)}" ${(p.gate || []).length || !d.publish_to ? "disabled" : ""}>Publish${/^[\w.-]+\/[\w.-]+$/.test(d.publish_to || "") ? " to GitHub" : ""}…</button>`)
      : (note ? `<a class="btn sm" href="mailto:${esc(p.author_email || "")}?subject=${encodeURIComponent(p.title || "")}&body=${encodeURIComponent(note)}">Draft the email</a>` : "");
    const checks = !isPublic || st === "published" ? "" : (p.gate || []).length
      ? `<ul class="gate">${gateLines(p.gate).map((g) => `<li>${esc(g)}</li>`).join("")}</ul>`
      : `<div class="small ok-t">Clears the checks: every claim reviewed or better and verified; novelty checked ${esc(String(p.novelty_checked || ""))}.</div>`;
    return `<div class="pub ${st}" data-key="pub-${esc(p.slug)}"><div class="row"><span class="badge ${st === "published" ? "ok" : st === "ready" ? "acc" : ""}">${esc(st)}</span>
        <span class="t3 small">${esc(isPublic ? kind : kind + " · private, to the authors")}</span></div>
      <div class="pub-t serif">${esc(p.title || p.slug)}</div>${checks}
      ${isPublic && !d.publish_to ? '<div class="t3 small">No public repository is set up yet.</div>' : ""}
      <details class="fold-in"><summary>${chev}${isPublic ? "What readers will see" : "The note"}</summary>
        <div class="md">${md((isPublic ? sec["Public text"] : note) || "*Not written yet.*")}</div>
        ${post && isPublic ? `<span class="dec-k">Post · ${post.length} characters, plus the link</span><div class="small">${esc(post)}</div>` : ""}</details>
      ${actions ? `<div class="row wrap">${actions}</div>` : ""}</div>`;
  };
  const ready = ps.some((p) => String(p.status || "").toLowerCase() === "ready") || cands.length > 0;
  const candHtml = cands.length ? `<div class="pubcands"><span class="dec-k">Verified, not yet prepared for publication</span>
    ${cands.map((c) => `<div class="li"><span class="grow">${stand(c.st)} <span class="qid">${esc(c.q.id)} ${esc(c.id)}</span> ${esc(plain(c.text)).slice(0, 200)}</span>
      <button class="btn sm" data-act="pubask" data-pubask="${esc(c.q.id)}:${esc(c.id)}">Ask the steward to draft it</button></div>`).join("")}</div>` : "";
  return `<section class="sec" id="sec-pubs"><details class="fold" data-k="lab-pubs" ${openPref("lab-pubs", ready)}><summary>${chev}<span class="kind res">Research</span>Publications <span class="count">${ps.length}</span></summary>
    ${candHtml}${ps.map(card).join("")}</details></section>`;
}
function publishDialog(slug) {
  const d = LAB.data[LAB.cur], p = (d.publications || []).find((x) => x.slug === slug); if (!p) return;
  const root = dialog(`Publish “${p.title || slug}”`, `<form class="stack" id="pubf">
    <p class="small">This goes public ${/^[\w.-]+\/[\w.-]+$/.test(d.publish_to || "") ? "on GitHub" : "in the lab's publication repository"} (<strong>${esc(d.publish_to)}</strong>), exactly as below, with ${(p.files || []).length} file${(p.files || []).length === 1 ? "" : "s"}. Withdrawing later removes it from the repository, but copies and git history may persist.</p>
    ${(p.same_family || []).length ? `<div class="small note warn"><b>Checked by the same model family</b>: ${p.same_family.length === 1 ? "this check was a" : "these checks were each a"} same-family audit (only one provider configured): ${p.same_family.map((t) => esc(t.replace(" · same-family audit (only one provider configured)", ""))).join("; ")}.</div>` : ""}
    <div class="md pubpreview">${md(p.preview || "")}</div>
    ${(p.files || []).length ? `<div class="t3 small">Files: ${p.files.map(esc).join(", ")}</div>` : ""}
    ${p.release_plan ? `<div class="small note">${p.release_plan.push
      ? `Publish first pushes the release to <strong>${esc(p.release_plan.repo)}</strong>: the staged folder's ${p.release_plan.files} files as one commit on ${esc(p.release_plan.branch)}${p.release_plan.base ? ` (on top of ${esc(p.release_plan.base)})` : ""}, tagged <strong>${esc(p.release_plan.tag)}</strong>. Then it adds the entry below, which links the release.`
      : `The entry below links the release already public at <strong>${esc(p.release_plan.repo)}</strong>, tag ${esc(p.release_plan.tag)}.`}</div>` : ""}
    ${String(p.formal_exception || "").trim() ? `<div class="small note warn"><b>Lean left out or partial</b> (the record's formal_exception): ${esc(String(p.formal_exception).trim())}</div>` : ""}
    ${(p.sections || {}).Post ? `<div class="t3 small">The post you can send afterwards: “${esc(String(p.sections.Post).trim())}”</div>` : ""}
    <label class="check small"><input type="checkbox" name="read"> I've read what goes public above, files included</label>
    <label class="check small"><input type="checkbox" name="authors"> The authors whose work this concerns have been told, or it isn't needed</label>
    <div class="row"><button class="btn primary" type="submit">Publish</button><button type="button" class="btn ghost" data-pubcancel>Cancel</button></div></form>`, { wide: true });
  $("[data-pubcancel]", root).onclick = closeDialog;
  $("#pubf", root).onsubmit = async (e) => {
    e.preventDefault();
    if (!e.target.read.checked || !e.target.authors.checked) return toast("Tick both boxes first", true);
    const goBtn = e.target.querySelector("button[type=submit]");
    if (goBtn.disabled) return;  // one click publishes once
    goBtn.disabled = true; goBtn.classList.add("pending"); goBtn.textContent = "Publishing…";
    try {
      // the approval names exactly what the dialog showed (labs.manifest_sha)
      const r = await act(() => api(`/api/labs/${LAB.cur}/publish`, { slug, authors_ok: true, manifest: p.manifest }), "Published");
      if (r && r.release) return releasedDialog(p, r);
      closeDialog();
      if (r && r.url) window.open(r.url, "_blank", "noopener");
    } catch { goBtn.disabled = false; goBtn.classList.remove("pending"); goBtn.textContent = "Publish"; }
  };
}
// After Publish pushed and tagged a release: GitHub's new-release form for that tag, filled in, one tap away. Publishing
// the GitHub release is what Zenodo archives and gives a DOI, and a DOI is permanent, so that click stays the director's
// (2026-11-30: no API keys). Links, not window.open: a phone blocks windows opened after the request comes back.
// A record's `release: owner/repo@tag` (labs.parse_release), or null.
function releaseOf(p) {
  const m = String(p.release || "").match(/^\s*(?:https?:\/\/github\.com\/)?([A-Za-z0-9][\w.-]*)\/([\w.-]+?)(?:\.git)?\s*@\s*(\w[\w./+-]*)\s*$/);
  return m ? { repo: `${m[1]}/${m[2]}`, tag: m[3] } : null;
}
// GitHub's new-release form for the result's own tag, filled in: title, the record's public text, the index entry.
function releaseForm(p, rel, entryUrl) {
  const title = `${p.title || p.slug} (${rel.tag})`;
  const notes = `${String((p.sections || {})["Public text"] || "").trim().slice(0, 1500)}${entryUrl ? `\n\nIndex entry: ${entryUrl}` : ""}`;
  return `https://github.com/${rel.repo}/releases/new?tag=${encodeURIComponent(rel.tag)}&title=${encodeURIComponent(title)}&body=${encodeURIComponent(notes)}`;
}
function releasedDialog(p, r) {
  const rel = r.release, form = releaseForm(p, rel, r.url);
  const root = dialog(`Published “${p.title || p.slug}”`, `<div class="stack">
    <p class="small">Spider Lab pushed the release to <strong>${esc(rel.repo)}</strong> (${esc(String(rel.commit || "").slice(0, 12))}), tagged it <strong>${esc(rel.tag)}</strong>, and added the entry to the research notes.</p>
    <p class="small">For a DOI, publish the GitHub release for the tag: the form opens filled in, and Zenodo archives the release once you publish it there. A DOI is permanent.</p>
    <div class="row wrap"><a class="btn primary" href="${esc(form)}" target="_blank" rel="noopener">Create the GitHub release</a>
      <a class="btn" href="${esc(r.url)}" target="_blank" rel="noopener">Open the entry</a>
      <a class="btn ghost" href="${esc(rel.url)}" target="_blank" rel="noopener">The tag</a>
      <button type="button" class="btn ghost" data-relclose>Close</button></div></div>`);
  $("[data-relclose]", root).onclick = closeDialog;
}
ACT.publish = (t) => publishDialog(t.dataset.publish);
ACT.withdraw = async (t) => {
  if (!confirm("Withdraw this publication from the public repository? It's removed in a new commit; git history and copies may keep the old version.")) return;
  const r = await act(() => api(`/api/labs/${LAB.cur}/withdraw`, { slug: t.dataset.withdraw }), "Withdrawn");
  if (r) toast(`Removed ${r.withdrawn.join(", ")}`);
};
ACT.pubask = (t) => {
  const st = LAB.data[LAB.cur].steward; if (!st) return toast("This lab has no steward", true);
  return act(() => api(`/api/sessions/${st.id}/send`, { text: `The director asks you to draft a publication record for ${t.dataset.pubask}: it is reviewed or better. Prepare lab/publications/<slug>.md as the format describes (public text, post, files, checklist, dated novelty check), leave it at status draft or ready as the contribution standard allows, and say what is still missing if anything.` }), "Asked the steward");
};

// ---- briefing, backlog, decision history ----------------------------------------------------------
function briefingHtml(d) {
  const body = String(d.briefing.body || ""), cut = body.search(/\n##\s/);
  const head = cut > 0 ? body.slice(0, cut) : body, rest = cut > 0 ? body.slice(cut) : "", used = new Set();
  return `<section class="sec" id="sec-brief"><h2 class="sec-h">Briefing<span class="t3 sec-date">${esc(d.briefing.date)}</span></h2><div class="brief journal" data-base="${esc(d.spec.path)}/briefings">
    <div class="md">${termify(md(head), d.glossary, used)}</div>
    ${rest ? `<details class="fold-in" data-k="brief-rest" ${openPref("brief-rest", false)}><summary>${chev}Read the full briefing</summary><div class="md">${md(rest)}</div></details>` : ""}
    ${d.briefings.length > 1 ? `<div class="t3 small">Earlier: ${d.briefings.slice(1, 15).map((b) => `<a href="#" data-act="labfile" data-labfile="${esc(d.spec.path)}/briefings/${esc(b)}.md">${esc(b)}</a>`).join(" · ")}</div>` : ""}</div></section>`;
}
function registryTree(qs) {
  const tree = {};
  for (const q of qs) ((tree[q.field || "unfiled"] ||= {})[q.direction || "—"] ||= []).push(q);
  return `<div class="tree">${Object.entries(tree).map(([f, dirs]) => `<div class="tree-f"><div class="label">${esc(f)} <span class="t3">${Object.values(dirs).flat().length}</span></div>
    ${Object.entries(dirs).map(([dir, list]) => `<div class="tdir"><div class="t3 small">${esc(dir)}</div>${list.map((q) => `<a href="#" class="li" data-act="q" data-q="${esc(q.id)}">
      <span class="qid">${esc(q.id)}</span><span class="grow ell">${esc(q.title || "")}</span><span class="t3 small hide-phone">${esc(q.priority || "")} · ${esc(q.stage || "")}</span>${stand(String(q.standing || "").toLowerCase())}</a>`).join("")}</div>`).join("")}</div>`).join("")}</div>`;
}
function moreHtml(d, M) {
  return `<section class="sec"><details class="fold" data-k="lab-registry" ${openPref("lab-registry", false)} data-lazy><summary>${chev}Backlog and registry <span class="count">${M.rest.length}</span></summary>${registryTree(M.rest)}</details>
    ${M.done.length ? `<details class="fold" data-k="lab-history" ${openPref("lab-history", false)} data-lazy><summary>${chev}Decision history <span class="count">${M.done.length}</span></summary>
      ${M.done.map((i) => `<details class="fold-in" data-key="h-${esc(i.title)}"><summary>${chev}<span class="t3">${esc(i.date || "")}</span> ${esc(i.title)}</summary><div class="md small">${md(i.body)}</div></details>`).join("")}</details>` : ""}</section>`;
}

// ---- the rail: learning, lab status, the project (memory, repositories), about ------------------------
function railHtml(d, M) {
  const L = d.lab || {}, qs = d.questions || [];
  const terms = [...new Set(M.active.flatMap((q) => [].concat(q.terms || [])).map(String))].slice(0, 18);
  const n = (f) => qs.filter(f).length, t = (d.usage || {}).today || {};
  const toks = Object.entries(t).filter(([, v]) => v.in || v.out).map(([p, v]) => `${PROV_NAME[p] || p} ${kfmt(v.in)} in, ${kfmt(v.out)} out`);
  const gl = LAB.glq ? (d.glossary || []).filter((g) => `${g.term} ${[].concat(g.aliases || []).join(" ")}`.toLowerCase().includes(LAB.glq.toLowerCase())).slice(0, 30) : [];
  const a = d.audit || [];
  return `<div class="rail-card"><h3 class="label">Learning</h3>
      ${terms.length ? `<p class="t3 small">Concepts behind the current directions</p><div class="chips">${terms.map((x) => `<a href="#" class="chip" data-act="term" data-term="${esc(x)}">${esc(x)}</a>`).join("")}</div>` : ""}
      <input placeholder="Look up a term" data-gl-q aria-label="Look up a term" value="${esc(LAB.glq)}">
      ${LAB.glq ? `<div class="chips">${gl.map((g) => `<a href="#" class="chip" data-act="term" data-term="${esc(g.slug)}">${esc(g.term)}</a>`).join("") || '<span class="t3 small">none</span>'}</div>` : ""}
      <button class="btn sm" data-act="lesson">Today's lesson</button></div>
    <div class="rail-card" id="lab-status"><h3 class="label">Lab status</h3>
      <dl class="kv small"><dt>Questions</dt><dd>${n((q) => ACTIVE.includes(prio(q)))} active · ${n((q) => prio(q) === "backlog")} in the backlog</dd>
        <dt>Commit</dt><dd class="mono">${esc(d.sha || "")}</dd>
        <dt>Tokens today</dt><dd>${toks.join(" · ") || "none yet"}</dd></dl>
      ${a.length ? `<details class="fold-in" open><summary>${chev}<span class="warn-t">Registry checks: ${a.length} to look at</span></summary>
        ${a.map((x) => `<div class="small"><span class="qid">${esc(x.where)}</span> ${esc(x.text)}</div>`).join("")}
        <div class="t3 small">Caught by code, not by a model. The steward fixes these on its next update; ask it to if they matter now.</div></details>` : ""}</div>
    ${projectCard()}
    ${(L.team || []).length || d.overview ? `<details class="rail-card" data-k="lab-about" ${openPref("lab-about", false)}><summary><h3 class="label">About the lab</h3>${chev}</summary>
      ${(L.team || []).map((x) => `<div class="small">${esc(x)}</div>`).join("")}${(L.resources || []).map((x) => `<div class="small t3">${esc(x)}</div>`).join("")}
      ${d.overview ? `<div class="md small">${md(d.overview)}</div>` : ""}</details>` : ""}`;
}
// The project behind the lab (what the Projects tab showed): its shared memory, edits and history, its repositories'
// last week, and a new session in it.
function projectCard() {
  const pid = LAB.cur, pr = LAB.proj[pid];
  if (!pr) return `<div class="rail-card proj-card" id="lab-proj"><h3 class="label">Project memory</h3><p class="t3 small">Loading…</p></div>`;
  if (pr.err) return `<div class="rail-card proj-card" id="lab-proj"><h3 class="label">Project memory</h3><p class="t3 small">${esc(pr.err)}</p></div>`;
  const r = pr.d, p = r.project || {};
  return `<div class="rail-card proj-card" id="lab-proj"><div class="row"><h3 class="label grow">Project memory</h3><button class="btn ghost sm" data-act="edit-memory">Edit</button></div>
    <p class="t3 small">Every new session in ${esc(p.name || pid)} starts with this.</p>
    <div class="md small mem clamp-8">${md(p.memory || "*Empty.*")}</div>
    <details class="fold-in" data-k="proj-mem-all"><summary>${chev}Show all</summary><div class="md small">${md(p.memory || "")}</div></details>
    ${r.history && r.history.length ? `<details class="fold-in" data-k="proj-hist"><summary>${chev}History <span class="t3">${r.history.length}</span></summary>${r.history.map((h) => `<div class="small"><code>${esc(h.sha)}</code> ${esc(h.subject)} <span class="t3">${ago(h.date)}</span></div>`).join("")}</details>` : ""}
    ${Object.keys(r.repos || {}).length ? `<details class="fold-in" data-k="proj-repos"><summary>${chev}Repositories, last 7 days</summary>${Object.entries(r.repos).map(([n, x]) => `<div class="small"><strong>${x.url ? `<a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">${esc(n)}</a>` : esc(n)}</strong>${x.error ? ` <span class="t3">${esc(x.error)}</span>` : ""}</div>` + (x.commits || []).slice(0, 6).map((c) => `<div class="small"><code>${esc(c.sha.slice(0, 7))}</code> ${esc(c.subject)} <span class="t3">${ago(c.date)}</span></div>`).join("")).join("")}</details>` : ""}
    ${p.overview ? `<details class="fold-in" data-k="proj-overview"><summary>${chev}Overview</summary><div class="md small">${md(p.overview)}</div></details>` : ""}
    <div class="row wrap"><button class="btn sm" data-act="new-in">${icon("plus", 15)}New session here</button><a href="#" class="small" data-act="lab-sessions">Its sessions ${icon("chev", 13)}</a></div></div>`;
}
ACT["edit-memory"] = async () => {
  const pid = LAB.cur, r0 = await api(`/api/projects/${pid}`), p = r0.project;
  const root = dialog(`${p.name}: shared memory`, `<form class="stack" id="em"><textarea rows="18" class="mono">${esc(p.memory)}</textarea><div class="row"><button class="btn primary" type="submit">Save</button></div></form>`, { wide: true });
  submitting($("#em", root), async () => { await api(`/api/projects/${pid}/memory`, { text: $("textarea", root).value }, "PUT"); toast("Saved"); closeDialog(); delete LAB.proj[pid]; loadProject(pid); });
};
ACT["new-in"] = () => newSessionDialog({ project: LAB.cur });
ACT["lab-sessions"] = () => { ls.set("mc-project", LAB.cur); const fp = $("#f-project"); if (fp) fp.value = LAB.cur; go("sessions"); };
$("#v-labs").addEventListener("input", (e) => { if (e.target.matches("[data-gl-q]")) { LAB.glq = e.target.value; const d = LAB.data[LAB.cur]; if (d && d.available) patch($("#lab-rail"), railHtml(d, model(d)), true); } });

// ---- glossary: terms in lab text link to their entries ------------------------------------------------
function termIndex(glossary) {
  const idx = [];
  for (const g of glossary || []) for (const t of [g.term, ...[].concat(g.aliases || [])]) if (t && String(t).length > 2) idx.push([String(t), g]);
  return idx.sort((a, b) => b[0].length - a[0].length);
}
// The first mention of each term in rendered text becomes a link, in the markup itself (so a redraw of the same text
// is the same markup); never inside links, code, buttons or headings.
function termify(html, glossary, used) {
  const idx = termIndex(glossary); if (!idx.length) return html;
  const re = new RegExp(`\\b(${idx.map(([t]) => esc(t).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})\\b`, "i");
  let skip = 0;
  return html.split(/(<[^>]+>)/).map((tok) => {
    if (tok.startsWith("<")) { if (/^<(a|code|pre|button|summary|h\d)\b/i.test(tok)) skip++; else if (/^<\/(a|code|pre|button|summary|h\d)>/i.test(tok)) skip = Math.max(0, skip - 1); return tok; }
    if (skip || !tok) return tok;
    return tok.replace(new RegExp(re.source, "gi"), (m) => {
      const g = (idx.find(([t]) => esc(t).toLowerCase() === m.toLowerCase()) || [])[1];
      if (!g || used.has(g.slug)) return m;
      used.add(g.slug); return `<a href="#" class="term" data-act="term" data-term="${esc(g.slug)}">${m}</a>`;
    });
  }).join("");
}
function termDialog(key) {
  const d = LAB.data[LAB.cur];
  const g = (d.glossary || []).find((x) => x.slug === key || String(x.term).toLowerCase() === String(key).toLowerCase()
    || [].concat(x.aliases || []).some((a) => String(a).toLowerCase() === String(key).toLowerCase()));
  if (!g) return toast(`“${key}” isn't in the glossary yet`, true);
  const s = g.sections || {}, used = new Set([g.slug]);
  const root = labDialog(g.term, `${g.field ? `<div class="eyebrow">${esc(g.field)}</div>` : ""}${Object.entries(s).map(([k, v]) => `<section class="qsec">${k ? `<h3 class="h3">${esc(k)}</h3>` : ""}<div class="md">${termify(md(v), d.glossary, used)}</div></section>`).join("")}
    <div class="t3 small">Used in: ${(d.questions || []).filter((q) => [].concat(q.terms || []).some((t) => String(t).toLowerCase() === String(g.term).toLowerCase())).map((q) => `<a href="#" data-act="q" data-q="${esc(q.id)}">${esc(q.id)}</a>`).join(" · ") || "—"}</div>`);
  root.dataset.base = dirOf(g.file);
}
function labDialog(title, html) { const root = dialog(title, html, { wide: true }); root.dataset.labdlg = "1"; return root; }
// Links inside a registry file are relative to that file; evidence entries in a header are relative to the repository root.
const dirOf = (p) => String(p || "").split("/").slice(0, -1).join("/");
function resolvePath(p, base) {
  p = String(p).replace(/\\/g, "/");
  if (/^\/|^[A-Za-z]:\//.test(p)) return p.replace(/^\/+/, "");
  const out = [];
  for (const x of [...(base ? base.split("/") : []), ...p.split("/")]) {
    if (!x || x === ".") continue;
    if (x === "..") out.pop(); else out.push(x);
  }
  return out.join("/");
}
async function labFileDialog(path, base) {
  const get = (p) => api(`/api/labs/${LAB.cur}/file?path=${encodeURIComponent(p)}`);
  const first = base ? resolvePath(path, base) : resolvePath(path, "");
  const f = await act(() => get(first).catch((e) => (first !== resolvePath(path, "") ? get(resolvePath(path, "")) : Promise.reject(e))));
  const root = labDialog(f.path.split("/").pop(), `<div class="t3 mono small">${esc(f.path)} · ${esc(f.branch)}</div>` + (f.markdown ? `<div class="md">${termify(md(f.text), LAB.data[LAB.cur]?.glossary, new Set())}</div>` : `<pre class="small">${esc(f.text)}</pre>`));
  root.dataset.base = dirOf(f.path);
}
SL.labPath = (t) => labFileDialog(t.dataset.path, t.closest("[data-base]")?.dataset.base || "");
ACT.term = (t) => termDialog(t.dataset.term);
ACT.labfile = (t) => labFileDialog(t.dataset.labfile);
// A link to one of the four boxes' sections opens that box (and brings the row back into view if it's scrolled away);
// anything else (the closed steps, publications, the lab status card) is scrolled to, its fold opened.
ACT.goto = (t) => {
  const id = t.dataset.goto, box = BOX_OF[id], how = { behavior: calm() ? "auto" : "smooth", block: "start" };
  if (box && $("#lab-over")) {
    if ($("#lab-panel")?.dataset.box !== box) setBox(box);
    if (id !== "work-closed") {
      const row = $("#lab-over"), host = $("#v-labs");
      if (row.getBoundingClientRect().top < host.getBoundingClientRect().top) row.scrollIntoView(how);
      return;
    }
  }
  const el = document.getElementById(id) || document.getElementById("sec-" + id.replace(/^lab-/, ""));
  if (!el) return;
  const fold = el.tagName === "DETAILS" ? el : el.querySelector(":scope > .sec > details.fold");
  if (fold) fold.open = true;
  el.scrollIntoView(how);
};
ACT.labrefresh = async () => { await loadLab(LAB.cur, true); toast("Fetched"); renderLab(); };
ACT.steward = async (t) => {
  const r = await act(() => api(`/api/labs/${LAB.cur}/steward`, { provider: t.dataset.steward }), "Steward started");
  await loadLab(LAB.cur, true); if (r.session) SL.openSession(r.session);
};
ACT.lesson = async () => { const r = await act(() => api(`/api/labs/${LAB.cur}/lesson`, {})); SL.openSession(r.session); };
ACT.q = (t) => {
  closeDialog();
  if (!LAB.q) LAB.scroll = $("#v-labs").scrollTop;  // come back to the same place in the overview
  LAB.q = t.dataset.q; history.pushState({ mcq: LAB.q }, "");  // the phone's back gesture returns to the overview
  if (view !== "labs") go("labs"); else renderLab();
};
ACT.qback = () => { if ((history.state || {}).mcq) history.back(); else closeQuestion(); };
ACT.level = (t) => { LAB.level = t.dataset.level; ls.set("mc-level", LAB.level); renderLab(); };
function closeQuestion() { LAB.q = null; renderLab(); }
addEventListener("popstate", () => {  // the browser's back and forward move between the overview and question pages
  const want = (history.state || {}).mcq || null;
  if (want === LAB.q) return;
  LAB.q = want; if (view === "labs") renderLab();
});

// ---- a research question, in reading order -------------------------------------------------------------
// The question, why it matters, where it stands (best-supported finding, every claim's standing, what is unresolved, the
// next milestone), the evidence and its verification, the explanations at three levels, the literature, attempts and
// history, and the people and sessions on it. Long sections fold; the director's choice of what stays open is remembered.
function claimRow(c, q, axes) {
  return `<div class="finding">${stand(c.st, TIER(c.st)[1] + (c.by ? " · verified by " + c.by : ""))}
    <span class="grow"><span class="qid">${q ? esc(q.id) + " " : ""}${esc(c.id)}</span> <span class="serif">${esc(plain(c.text))}</span>${c.by ? `<span class="t3 small"> · verified by ${esc(c.by)}</span>` : ""}
    ${axesHtml((axes || {})[c.id])}</span></div>`;
}
function renderQuestion(d, q) {
  if (!q) { LAB.q = null; return renderLab(); }
  const s = q.sections || {}, stages = (d.lab || {}).stages || STAGES_DEFAULT, used = new Set();
  const num = String(q.id).replace(/\D+/g, "").replace(/^0+/, "");
  const related = [...S.sessions.values()].filter((x) => x.project === LAB.cur && x.relation !== "steward" && worksOn(x)
    && (x.target === `lab:${LAB.cur}:${q.id}` || `${x.title} ${x.last || ""}`.includes(q.id) || (num && new RegExp(`#${num}\\b`).test(x.title))));
  const claims = claimsOf(q), live = claims.filter((c) => c.st && !["refuted", "superseded"].includes(c.st));
  const best = live.slice().sort((a, b) => (STANDING[b.st] ?? -1) - (STANDING[a.st] ?? -1))[0];
  const known = new Set(["", "Statement", "Executive", "Non-specialist", "Technical", "Plain English", "Graduate", "Why it matters", "Claims",
    "Claim standing", "Obligations", "Milestones", "Verification", "Our results", "Preregistration", "Prerequisites", "Established before us",
    "Literature", "Failed approaches", "History", "Tasks"]);
  const other = Object.keys(s).filter((k) => !known.has(k));
  const sec = (k) => s[k] ? `<div class="md">${termify(md(s[k]), d.glossary, used)}</div>` : "";
  const fold = (key, title, html, dflt = false) => html ? `<details class="fold-in qfold" data-k="q-${key}" ${openPref("q-" + key, dflt)}><summary>${chev}${title}</summary><div class="qfold-b">${html}</div></details>` : "";
  const fable = (k) => /fable/i.test((d.checks || {})[k]?.model || "") ? " · Fable" : "";
  const host = $("#v-labs");
  if (!$(".qpage", host) || $(".qpage", host).dataset.q !== q.id) { host.innerHTML = `<div class="page qpage" data-q="${esc(q.id)}" id="qpage"></div>`; host.scrollTop = 0; }
  patch($("#qpage"), `<div data-base="${esc(dirOf(q.file))}">
    <a href="#" class="qback" data-act="qback">${icon("back", 16)}${esc((d.lab || {}).name || "Lab")}</a>
    <div class="dir-top"><span class="qid big">${esc(q.id)}</span>${q.priority ? `<span class="prio">${esc(q.priority)}</span>` : ""}<span class="t3">${esc([q.field, q.direction].filter(Boolean).join(" › "))}</span></div>
    <h1 class="qh serif">${esc(q.title || q.id)}</h1>
    <div class="dir-tracks">${stageTrack(q.stage, stages)}${milestoneTrack(q)}</div>
    <div class="row wrap qbadges">${stand(String(q.standing || "").toLowerCase(), "evidence standing of the main claim" + (q.verified_by ? ": " + q.verified_by : ""))}
      ${q.novelty ? `<span class="badge" title="novelty class ${esc(q.novelty)}">novelty: ${esc(String(q.novelty).toLowerCase().replace(/[-_]+/g, " "))}</span>` : ""}
      ${q.reproducibility && String(q.reproducibility).toLowerCase() !== "n/a" ? `<span class="badge">${String(q.reproducibility).toLowerCase() === "reproduced" ? "re-run ✓" : String(q.reproducibility).toLowerCase() === "not-attempted" ? "not re-run yet" : "re-run: " + esc(String(q.reproducibility).toLowerCase().replace(/[-_]+/g, " "))}</span>` : ""}</div>
    ${q.format_error ? `<div class="note bad">This file's header doesn't parse: ${esc(q.format_error)}</div>` : ""}
    ${s.Statement ? `<section class="qsec stmt"><h2 class="h2">The question</h2><div class="md journal">${md(s.Statement)}</div></section>` : ""}
    ${s["Why it matters"] || q.significance ? `<section class="qsec"><h2 class="h2">Why it matters</h2>${q.significance ? `<p class="t2">${esc(q.significance)}</p>` : ""}${sec("Why it matters")}</section>` : ""}
    <section class="qsec"><h2 class="h2"><span class="kind res">Research</span>Where it stands</h2>
      ${best ? `<div class="best"><span class="dec-k">Best-supported finding</span>${claimRow(best, null, q.axes)}</div>` : ""}
      ${claims.length ? `<div class="findings">${claims.filter((c) => c !== best).map((c) => claimRow(c, null, q.axes)).join("")}</div>` : s.Claims ? sec("Claims") : '<p class="empty">No claims recorded yet.</p>'}
      <dl class="kv">${q.obstacle ? `<dt>Unresolved</dt><dd>${esc(q.obstacle)}</dd>` : ""}${q.next_milestone ? `<dt>Next milestone</dt><dd>${esc(q.next_milestone)}</dd>` : ""}
        ${q.decision ? `<dt>Waits on you</dt><dd>${esc(q.decision)}</dd>` : ""}${(q.owners || []).length ? `<dt>Researchers</dt><dd>${esc([].concat(q.owners).join(", "))}</dd>` : ""}</dl>
      ${fold("obligations", "Open obligations", sec("Obligations"))}${fold("milestones", "The plan: every milestone", sec("Milestones"))}</section>
    <section class="qsec"><h2 class="h2"><span class="kind ver">Verification</span>Evidence and verification</h2>
      ${(q.evidence || []).length ? `<div class="evid">${[].concat(q.evidence).map(evidence).join("")}</div>` : ""}
      ${fold("standing", "Claim standing, as recorded", standingTable(s["Claim standing"]))}${fold("verification", "Verification record", sec("Verification"))}
      ${fold("results", "Our results in detail", sec("Our results"))}${fold("prereg", "Preregistration", sec("Preregistration"))}
      <div class="qchecks"><span class="t3 small">Ask for an independent check, by a different model family from the authors:</span>
        <div class="row wrap"><button class="btn sm" data-act="qcheck" data-qcheck="derivation" title="Gets only the claims, definitions and background: no manuscript, no proposed proof">Blind derivation${fable("derivation")}</button>
        <button class="btn sm" data-act="qcheck" data-qcheck="audit" title="Gets the proposed proof and tries to break it">Adversarial audit${fable("audit")}</button>
        <button class="btn sm" data-act="qcheck" data-qcheck="reproduction" title="Re-runs computations, re-validates certificates, reproduces results from the artifacts">Reproduce evidence</button>
        <button class="btn sm" data-act="qcheck" data-qcheck="formalization" title="States and proves the claims in Lean 4 + Mathlib; Spider Lab's kernel check decides the verdict">Formalize in Lean</button>
        <button class="btn sm" data-act="qcheck" data-qcheck="statement" title="Checks that each Lean statement says exactly what its claim says; runs on the other model family from the formalizer">Statement audit</button></div></div></section>
    <section class="qsec"><h2 class="h2">Understanding it</h2><div class="seg">${LEVELS.map(([k, label]) => `<button class="${LAB.level === k ? "on" : ""}" data-act="level" data-level="${k}">${label}</button>`).join("")}</div>
      <div class="md journal">${s[LAB.level] ? termify(md(s[LAB.level]), d.glossary, used) : `<p><em>No ${LAB.level.toLowerCase()} explanation yet; the steward adds it on its next update.</em></p>`}</div>
      ${!s[LAB.level] && explain(q) ? `<div class="md t2 small">${md(explain(q))}</div>` : ""}
      ${(q.terms || []).length ? `<div class="chips"><span class="t3 small">Concepts:</span>${[].concat(q.terms).map((t) => `<a href="#" class="chip" data-act="term" data-term="${esc(t)}">${esc(t)}</a>`).join("")}</div>` : ""}
      ${fold("prereq", "What to know first", sec("Prerequisites"))}</section>
    ${s["Established before us"] || s.Literature ? `<section class="qsec"><h2 class="h2">Literature</h2>${fold("lit-prior", "Established before us", sec("Established before us"))}${fold("lit", "Literature", sec("Literature"))}</section>` : ""}
    ${s["Failed approaches"] || s.History ? `<section class="qsec"><h2 class="h2">Attempts and history</h2>${fold("failed", "Approaches that failed", sec("Failed approaches"))}${fold("history", "History (append-only)", sec("History"))}</section>` : ""}
    <section class="qsec"><h2 class="h2"><span class="kind agents">Agents</span>Researchers and sessions</h2>
      <div class="list">${related.sort((a, b) => b.updated - a.updated).map((x) => `<a href="#" class="li" data-act="open" data-open="${esc(x.id)}" title="${esc(plain(x.last || "").slice(0, 300))}"><span class="sdot st-${esc(disp(x)[0])}"></span>
        <span class="grow"><span class="li-t">${esc(String(x.title).replace(/^(Adversarial audit|Blind derivation|Evidence reproduction|Formalization|Statement audit): Q-[\w-]+ ?·? ?/, "$1 ").replace(new RegExp("^" + q.id + ":\\s*"), ""))}</span>
        <span class="li-m">${esc(provShort(x))} · ${esc(disp(x)[1])}${((d.autopilot || {}).sessions || []).includes(x.id) ? " · by steward" : ""}${x.verdict ? ` · ${esc(String(x.verdict).split(" (")[0])}` : ""} · ${ago(x.updated)}</span></span>${icon("chev", 16)}</a>`).join("") || '<p class="empty">No sessions linked to this question.</p>'}</div>
      ${fold("tasks", "Assignments, as the registry records them", sec("Tasks"), !related.length)}
      <div class="row wrap"><button class="btn primary sm" data-act="qinvest" title="Assign one researcher a concrete task toward the next milestone, briefed from the registry and linked to this question">New task</button>
        <button class="btn sm" data-act="qdiscuss" data-qdiscuss="${esc(q.id)}">Discuss with a reviewer</button></div></section>
    ${other.length ? `<section class="qsec"><h2 class="h2">Other notes</h2>${other.map((k) => fold("x-" + k.toLowerCase().replace(/\W+/g, "-"), esc(k), sec(k))).join("")}</section>` : ""}
    <div class="t3 mono small qfile">${esc(q.file)}${q.updated ? ` · updated ${esc(q.updated)}` : ""}</div></div>`);
}
function evidence(item) {
  let s = String(item), kind = "";
  const k = s.match(/^\s*(supports|challenges)\s*:\s*/i); if (k) { kind = k[1].toLowerCase(); s = s.slice(k[0].length); }
  const tag = kind ? `<span class="badge ${kind === "supports" ? "ok" : "bad"}">${kind}</span> ` : "";
  const [label, target] = s.includes("|") ? s.split("|").map((x) => x.trim()) : [s, s];
  if (/^https?:\/\//.test(target)) return `<div class="ev">${tag}<a href="${esc(target)}" target="_blank" rel="noopener noreferrer">${esc(label)} ${icon("ext", 13)}</a></div>`;
  return `<div class="ev">${tag}<a href="#" data-act="labfile" data-labfile="${esc(target)}">${icon("file", 14)} ${esc(label)}<span class="t3 mono small"> ${esc(target)}</span></a></div>`;
}
// A question's Claim standing section as a table: claim, standing, who verified it, and the evidence (a link).
function standingTable(text) {
  const rows = String(text || "").split("\n").map((line) => line.match(/^\s*(?:[-*]\s*)?[*`]*(C\d+)[*`]*\s*[:|–-]\s*[*`]*([A-Za-z-]+)[*`]*(.*)$/)).filter(Boolean);
  if (!rows.length) return text ? `<div class="md">${md(text)}</div>` : "";
  const field = (rest, key) => ((rest.split("|").map((x) => x.trim()).find((x) => x.toLowerCase().startsWith(key + ":")) || "").slice(key.length + 1).trim());
  const link = (ev) => !ev ? "—" : /^https?:\/\//.test(ev) ? `<a href="${esc(ev)}" target="_blank" rel="noopener noreferrer">${esc(ev.replace(/^https?:\/\/(www\.)?/, "").slice(0, 48))}…</a>`
    : `<a href="#" data-act="labfile" data-labfile="${esc(ev)}" class="mono">${esc(ev.split("/").pop())}</a>`;
  return `<div class="scroll-x"><table class="tbl"><tr><th>Claim</th><th>Standing</th><th>Verified by</th><th>Evidence</th></tr>
    ${rows.map(([, c, st, rest]) => `<tr><td class="qid">${esc(c)}</td><td>${stand(st.toLowerCase())}</td>
      <td>${esc(field(rest, "verified_by").replace(/, Spider Lab session \S+/, "") || "—")}</td><td>${link(field(rest, "evidence"))}</td></tr>`).join("")}</table></div>`;
}
ACT.qcheck = (t) => {
  const kind = t.dataset.qcheck, qid = LAB.q;
  const about = { derivation: ["Blind derivation", "The checker gets only the claims, the definitions and the established background, never the manuscript or proposed solution, and derives (or refutes) the claims itself."],
    audit: ["Adversarial audit", "The checker gets the proposed proof or manuscript and tries to break it: every step, the statement actually proved, counterexamples to the weakest steps."],
    reproduction: ["Evidence reproduction", "The checker finds the artifact behind every number, bound or certificate, re-runs or re-validates it, and reports match or mismatch."],
    formalization: ["Formalization", "The agent states and proves the claims in the lab's pinned Lean 4 + Mathlib project. Its verdict is Spider Lab's own kernel check: pins unchanged, no sorry or extra axioms, a clean build, #print axioms."],
    statement: ["Statement audit", "The checker compares each Lean statement and its definitions with the informal claim: quantifiers, hypotheses, encodings, boundary cases, anything weakened. It runs on the other model family from the formalizer."] }[kind];
  const conf = (LAB.data[LAB.cur].checks || {})[kind] || {}, on = ["claude", "codex"].filter((p) => S.providers[p]?.ok);
  const prov = on.includes(conf.provider) ? conf.provider : on[0] || "claude";
  const root = dialog(`${about[0]} of ${qid}`, `<form class="stack" id="qc">
    <p class="small t2">${about[1]} It ends with a verdict, which goes to the lab steward to record with its mode. Pick a different model family from the authors.</p>
    ${on.length === 1 && kind !== "formalization" ? `<p class="small note warn">Only ${PROV_NAME[on[0]]} is set up here, so this is a <b>same-family audit (only one provider configured)</b>: its title, brief and verdict say so.</p>` : ""}
    ${agentFields("c_", { provider: prov, model: prov === conf.provider ? conf.model || undefined : undefined })}
    <textarea name="focus" rows="2" placeholder="Anything to focus on (optional)"></textarea>
    <div class="row"><button class="btn primary" type="submit">Start the check</button></div></form>`);
  wireAgentFields(root, "c_");
  $$('[name="c_claude_mode"], [name="c_codex_mode"]', root).forEach((x) => { x.closest("label").hidden = true; });
  submitting($("#qc"), async () => {
    const a = readAgent(root, "c_");
    const r = await api(`/api/labs/${LAB.cur}/check`, { question: qid, kind, provider: a.provider, model: a.model, focus: $('[name="focus"]', root).value });
    closeDialog(); SL.openSession(r.session);
  });
};
ACT.qinvest = () => {
  const q = LAB.data[LAB.cur].questions.find((x) => x.id === LAB.q);
  const root = dialog(`New task: ${q.id}`, `<form class="stack" id="qi">
    <p class="small t2">A task is a concrete assignment to one researcher toward a milestone. The researcher is briefed from the registry (statement, standing, milestones, claims, obligations, evidence) and the session is linked to ${esc(q.id)}, so its results land under the direction. Say what counts as done.</p>
    ${agentFields("i_", { provider: S.providers.codex?.ok ? "codex" : "claude" })}
    <textarea name="task" rows="4" required>${esc(q.next_milestone ? `Work toward the next milestone: ${q.next_milestone}\nDone when: ` : "")}</textarea>
    <div class="row"><button class="btn primary" type="submit">Start</button></div></form>`);
  wireAgentFields(root, "i_");
  submitting($("#qi"), async () => {
    const a = readAgent(root, "i_");
    const r = await api(`/api/labs/${LAB.cur}/investigate`, { question: q.id, provider: a.provider, model: a.model, task: $('[name="task"]', root).value });
    closeDialog(); SL.openSession(r.session);
  });
};
ACT.qdiscuss = (t) => {
  const q = LAB.data[LAB.cur].questions.find((x) => x.id === t.dataset.qdiscuss);
  const num = String(q.id).replace(/\D+/g, "").replace(/^0+/, "");
  const ids = [...S.sessions.values()].filter((x) => x.project === LAB.cur && x.relation !== "review" && worksOn(x)
    && (`${x.title} ${x.last || ""}`.includes(q.id) || (num && new RegExp(`#${num}\\b`).test(x.title)))).map((x) => x.id);
  reviewDialog(ids, `Let's talk about ${q.id}, ${q.title}. Where does it really stand, what is established versus claimed, and what should happen next? Explain anything I may not know.`);
};

// ---- work in flight (the Sessions overview) -----------------------------------------------------------
// Per lab and per research direction: every session on it in the last day, with its role, model and state, which ones the
// steward launched, and the flags an overseer needs: two of a kind at once on one question, more running than the lab's
// limit, stalled sessions, and idle leftovers tied to no direction.
function flightHtml() {
  const labs = Object.entries(LAB.data).filter(([, d]) => d && d.available);
  if (!labs.length) return "";
  const day = Date.now() / 1000 - 86400, busyS = (s) => LIVE.has(s.status) || Object.keys(s.bg || {}).length > 0;
  const RL = { verify: "check", investigation: "task", steward: "steward", review: "reviewer", tutor: "tutor", continue: "continuation" };
  const role = (s) => RL[s.relation] || "chat";
  return `<section class="sec"><h2 class="sec-h"><span class="kind agents">Agents</span>Work in flight<span class="t3 sec-date">by lab and direction, the last 24 hours</span></h2>
    ${labs.map(([pid, d]) => {
      const qs = d.questions || [], ap = d.autopilot || {}, byAp = new Set(ap.sessions || []);
      const ss = [...S.sessions.values()].filter((s) => s.project === pid && !s.archived && worksOn(s));
      const qid = (s) => String(s.target || "").split(":")[2] || (qs.find((q) => String((q.sections || {}).Tasks || "").includes(s.id)) || {}).id || "";
      const recent = ss.filter((s) => s.updated >= day || busyS(s));
      const byQ = new Map();
      for (const s of recent) { const k = qid(s) || ""; if (!byQ.has(k)) byQ.set(k, []); byQ.get(k).push(s); }
      const running = ss.filter(busyS), flags = [];
      for (const [k, list] of byQ) {
        if (!k) continue;
        const n = {}; for (const s of list.filter(busyS)) n[role(s)] = (n[role(s)] || 0) + 1;
        for (const [r, c] of Object.entries(n)) if (c > 1) flags.push(`${c} ${r}s running at once on ${k}: check they aren't duplicating each other`);
      }
      if (running.length > (ap.max_concurrent || 2) + 1) flags.push(`${running.length} sessions running at once`);
      if (ap.enabled && ap.max_per_day && ap.today >= ap.max_per_day) flags.push(`the steward has used all ${ap.max_per_day} of today's launches`);
      for (const x of ap.idle || []) flags.push(`${x.question} is standing still: nothing running${x.hours ? ` for ${x.hours} h` : ""}, no next task recorded, no decision asked. The steward is asked to start or record its next step.`);
      for (const s of ss.filter(stalled)) flags.push(`${s.title} looks stalled`);
      const leftovers = ss.filter((s) => !qid(s) && s.status === "idle" && !busyS(s) && !["steward", "tutor"].includes(s.relation) && s.updated < day);
      if (leftovers.length) flags.push(`${leftovers.length} idle session${leftovers.length > 1 ? "s" : ""} tied to no direction: archive ${leftovers.length > 1 ? "them" : "it"} if done`);
      const chip = (s) => { const [dc, dt] = disp(s);
        return `<a href="#" class="fl-s" data-key="fl-${esc(s.id)}" data-act="open" data-open="${esc(s.id)}" title="${esc(plain(s.last || "").slice(0, 300))}"><span class="sdot st-${esc(dc)}"></span>
          <b>${esc(role(s))}</b> <span class="t3">${esc(provShort(s))}</span> · ${esc(dt)}${byAp.has(s.id) ? ' · <span class="acc-t">by steward</span>' : ""} · ${ago(s.updated)}${s.verdict ? ` · ${esc(s.verdict.split(" (")[0])}` : ""}</a>`; };
      const activeS = (s) => s.status !== "idle" || busyS(s) || (s.wake || []).length > 0;
      const tally = (list) => { const r = {}, v = {}; for (const s of list) { r[role(s)] = (r[role(s)] || 0) + 1; const x = (s.verdict || "").split(" (")[0]; if (x && x !== "pending") v[x] = (v[x] || 0) + 1; }
        const roles = Object.entries(r).map(([k, c]) => `${c} ${k}${c > 1 ? "s" : ""}`).join(", "), vs = Object.entries(v).map(([k, c]) => `${c} ${k}`).join(", ");
        return roles + (vs ? ` (${vs})` : ""); };
      const qrow = (k, list) => { const q = qs.find((x) => x.id === k) || {};
        const now = list.filter(activeS).sort((a, b) => b.updated - a.updated), done = list.filter((s) => !activeS(s)).sort((a, b) => b.updated - a.updated);
        return `<div class="fl-q" data-key="flq-${esc(pid)}-${esc(k || "none")}"><div class="fl-qh">${k ? `<span class="qid">${esc(k)}</span> ${esc(q.title || "")}` : '<span class="t3">Not tied to a direction</span>'}</div>
          ${now.length ? `<div class="fl-chips">${now.map(chip).join("")}</div>` : ""}
          ${done.length ? `<details class="fold-in" data-key="fld-${esc(pid)}-${esc(k || "none")}"><summary>${chev}${done.length} finished: ${esc(tally(done))}</summary><div class="fl-chips">${done.map(chip).join("")}</div></details>` : ""}</div>`; };
      const rows = [...byQ.entries()].sort(([a], [b]) => (a ? 0 : 1) - (b ? 0 : 1)).map(([k, list]) => qrow(k, list)).join("");
      return `<div class="fl-lab panel" data-key="fl-lab-${esc(pid)}"><div class="fl-head">${labTag(pid)}<b>${esc(projName(pid))}</b><span class="t3 small">${running.length} running${ap.enabled ? ` · the steward launched ${ap.today}${ap.max_per_day ? ` of ${ap.max_per_day}` : ""} today` : ""}</span></div>
        ${flags.length ? `<ul class="fl-flags">${flags.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : '<div class="small ok-t">Nothing doubled up or stuck.</div>'}
        ${rows || '<div class="empty">Nothing in the last 24 hours.</div>'}</div>`;
    }).join("")}</section>`;
}
