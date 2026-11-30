"use strict";
// Compute: resources and spend. A summary first (each plan's weekly pace, this PC, the farm), then long jobs and the
// machines with the director's controls (live every few seconds), each plan in detail, the scorecard and token ledger,
// notifications and self-improvement. The live parts and the slow parts are separate containers, so a gauge tick never
// rebuilds a form.

let COMPUTE = null;
const LEDGER = { t: 0, rows: [] }, SCORE = { t: 0, d: null };
let IMPROVE = null, IMPROVE_ERR = "", IMPROVE_T = 0;
V.compute = {
  bar() { return { title: "Compute", actions: "" }; },
  enter() {
    if (!$("#v-compute .cmp")) $("#v-compute").innerHTML = `<div class="page wide cmp"><header class="page-h"><p class="lede">Plans, machines, long jobs and what the work cost.</p></header>
      <div id="c-summary"></div><div id="c-blocked"></div><div id="c-panel"></div><div id="c-plans"></div><div id="c-limits"></div><div id="c-score"></div>
      <div class="cmp-two"><div id="c-notif"></div><div id="c-improve"></div></div></div>`;
    loadCompute(); loadLedger(); loadScore(); loadPush(); loadImprove(); loadLimits();
  },
  render() { renderCompute(); },
};
function renderCompute() {
  if (!$("#v-compute .cmp")) return V.compute.enter();
  renderLive();
  const blocked = Object.entries((S.usage || {}).blocked || {});
  patch($("#c-blocked"), blocked.map(([p, why]) => `<div class="note bad"><span class="badge bad">held</span> <strong>${esc(p)}</strong>: ${esc(why)}</div>`).join(""));
  patch($("#c-plans"), `<section class="sec"><h2 class="sec-h">Plans<span class="t3 sec-date">each week spread evenly, about 14% a day</span></h2>
    <div class="grid2">${planCard("claude")}${planCard("codex")}</div>
    <p class="t3 small">Plans have fixed prices. Spider Lab holds new turns when a provider reports its plan's limit, rather than spending extra usage or credits.</p></section>`);
  patch($("#c-limits"), limitsHtml());
  patch($("#c-score"), `<section class="sec"><h2 class="sec-h">Scorecard<span class="t3 sec-date">each lab's last 7 days against the 7 before</span></h2>${scoreHtml()}${ledgerCard()}</section>`);
  patch($("#c-notif"), `<section class="sec"><h2 class="sec-h">Notifications<span class="t3 sec-date">on your phone</span></h2><div class="panel" id="notif-panel">${pushHtml()}</div></section>`);
  patch($("#c-improve"), `<section class="sec"><h2 class="sec-h">Self-improvement<span class="t3 sec-date">pre-registered experiments</span></h2><div id="improve-panel">${improveHtml()}</div></section>`);
}
function renderLive() {
  patch($("#c-summary"), summaryHtml());
  patch($("#c-panel"), jobsHtml() + machinesHtml());
}
SL.onUsage = () => { if (view === "compute") schedule("compute", renderCompute); };
SL.onPush = () => { if (view === "compute") patch($("#c-notif"), `<section class="sec"><h2 class="sec-h">Notifications<span class="t3 sec-date">on your phone</span></h2><div class="panel" id="notif-panel">${pushHtml()}</div></section>`); };
// The machines: one request at a time; the server answers from a recent reading (mc/compute.py status_cached).
function loadCompute() {
  return single("compute", async () => {
    try { COMPUTE = await api("/api/compute"); } catch { COMPUTE = COMPUTE || null; }
    if (view === "compute") schedule("compute-live", renderLive);
  });
}
setInterval(() => { if (view === "compute" && document.visibilityState === "visible") loadCompute(); }, 4000);
function loadLedger() {
  if (Date.now() - LEDGER.t < 60000) return;
  LEDGER.t = Date.now();
  single("ledger", async () => { try { LEDGER.rows = (await api("/api/usage/ledger?days=7")).rows || []; } catch { /* shown as empty */ } refresh("compute"); });
}
function loadScore() {
  if (Date.now() - SCORE.t < 60000) return;
  SCORE.t = Date.now();
  single("score", async () => { try { SCORE.d = await api("/api/scorecard?days=7"); } catch { /* shown as counting */ } refresh("compute"); });
}
function loadImprove() {
  if (Date.now() - IMPROVE_T < 60000) return;
  IMPROVE_T = Date.now();
  single("improve", async () => { try { IMPROVE = await api("/api/improve"); IMPROVE_ERR = ""; } catch (e) { IMPROVE_ERR = e.relogin ? "relogin" : e.message || ""; } refresh("compute"); });
}
// Weekly pace: each plan's use against an even line, 100/7 a day (what autopilot steers by).
function paceOf(u) {
  const now = Date.now() / 1000, out = {};
  const line = (used, resets, mins) => { const len = mins * 60, target = Math.max(0, Math.min(100, 100 * (now - (resets - len)) / len)), ahead = used - target;
    return { used, target, ahead, daily: 100 * 86400 / len, resets, state: ahead > 2 ? "over" : ahead < -2 ? "under" : "on" }; };
  const info = ((u || {}).claude || {}).info || {};
  out.claude = info.utilization != null && info.resets_at && info.rate_limit_type === "seven_day" ? line(100 * info.utilization, info.resets_at, 10080) : { state: "unknown", resets: info.resets_at };
  const week = (((u || {}).codex || {}).windows || []).find((w) => (w.windowDurationMins || 0) >= 7 * 1440 - 60);
  out.codex = week && week.resetsAt ? line(week.usedPercent || 0, week.resetsAt, week.windowDurationMins) : { state: "unknown" };
  return out;
}
const PACE_WORD = { over: "ahead of pace", under: "room to spare", on: "on pace", unknown: "not reported" };
function summaryHtml() {
  const p = paceOf(S.usage), c = COMPUTE || {}, h = S.host || {}, farm = (S.usage || {}).farm || {};
  const workers = (farm.workers || []).filter((w) => w.seen == null || w.seen <= 300).length, batches = (farm.batches || []).filter((b) => (b.queued || 0) + (b.running || 0) > 0).length;
  const plan = (k, name) => { const x = p[k]; if (S.providers[k] && !S.providers[k].ok) return `<div class="stat static"><span class="stat-k">${name}</span><span class="stat-n">–</span><span class="stat-s t3">not set up here</span></div>`;
    return `<div class="stat static"><span class="stat-k">${name}, this week</span><span class="stat-n">${x.used != null ? Math.round(x.used) + "%" : "–"}</span><span class="stat-s ${x.state === "over" ? "warn-t" : x.state === "under" ? "ok-t" : ""}">${PACE_WORD[x.state]}${x.target != null ? ` · even line ${Math.round(x.target)}%` : ""}</span></div>`; };
  return `<section class="stats" aria-label="Compute summary">${plan("claude", "Claude")}${plan("codex", "ChatGPT")}
    <div class="stat static"><span class="stat-k">This PC</span><span class="stat-n">${c.load != null ? Math.round(c.load) + "%" : "–"}</span><span class="stat-s">CPU${c.mem != null ? ` · memory ${c.mem}%` : ""}${h.disk_free_gb != null ? ` · <span class="${h.disk_free_gb < 20 ? "bad-t" : ""}">${h.disk_free_gb} GB free</span>` : ""}</span></div>
    ${farm.configured || (farm.workers || []).length ? `<div class="stat static"><span class="stat-k">Farm</span><span class="stat-n">${farm.ok === false ? "–" : workers}</span><span class="stat-s">${farm.ok === false ? "coordinator not answering" : `worker${workers === 1 ? "" : "s"} online · ${batches} open batch${batches === 1 ? "" : "es"}`}</span></div>` : ""}</section>`;
}
// The jobs board: long-running work grouped by lab, each with how far along it is. Farm batches are grouped by campaign
// (the first words of their names); a math search shows the share of its CPU budget used, since it ends early on an answer.
function jobsHtml() {
  const farm = (S.usage || {}).farm || {}, c = COMPUTE || {};
  const groups = new Map();
  for (const b of farm.batches || []) {
    if (!b.total) continue;
    const key = String(b.name || "batch").split("-").slice(0, 2).join("-");
    const g = groups.get(key) || { key, done: 0, total: 0, running: 0, failed: 0, open: 0, batches: [] };
    g.done += b.done || 0; g.total += b.total; g.running += b.running || 0; g.failed += b.failed || 0;
    if ((b.queued || 0) + (b.running || 0) > 0) g.open++;
    g.batches.push(b); groups.set(key, g);
  }
  const NAMES = { "mut-full": "Mutation testing (H1)", "fuzz": "Fuzz campaign", "selfplay": "Self-play" };
  const bar = (pct, cls = "") => `<div class="bar"><span class="${cls}" style="width:${Math.max(0, Math.min(100, pct))}%"></span></div>`;
  const farmRows = [...groups.values()].filter((g) => g.open || g.done < g.total).map((g) => { const pct = 100 * g.done / g.total;
    return `<details class="job" data-key="job-${esc(g.key)}" data-k="job-${esc(g.key)}" ${openPref("job-" + g.key, false)}><summary><span class="job-name">${esc(NAMES[g.key] || NAMES[g.key.split("-")[0]] || g.key)}</span><span class="job-pct num">${pct.toFixed(0)}%</span>
      ${bar(pct)}<span class="t3 small">${g.done.toLocaleString()} of ${g.total.toLocaleString()} shards · ${g.batches.length} batch${g.batches.length > 1 ? "es" : ""}${g.running ? ` · ${g.running} running` : ""}${g.failed ? ` · <span class="warn-t">${g.failed} failed</span>` : ""}</span></summary>
      ${g.batches.map((b) => `<div class="job-sub"><span class="small">batch ${esc(b.id)} ${esc(b.name)}</span>${bar(100 * (b.done || 0) / b.total)}<span class="t3 small num">${b.done || 0}/${b.total}</span></div>`).join("")}</details>`; });
  const jobRows = (c.jobs || []).map((j) => { const pct = j.cpu_h != null && j.cap_cpu_hours ? 100 * j.cpu_h / j.cap_cpu_hours : null;
    const btn = j.running ? `<button class="btn sm" data-act="compute" data-compute="job_stop" data-job="${esc(j.name)}" data-resumable="${j.resumable ? 1 : 0}">Stop</button>`
      : j.can_start ? `<button class="btn sm" data-act="compute" data-compute="job_start" data-job="${esc(j.name)}">Start</button>` : "";
    return `<div class="job" data-key="lj-${esc(j.name)}"><div class="job-row"><span class="job-name">${esc(j.name)}</span><span class="job-pct num">${pct == null ? "—" : pct.toFixed(0) + "%"}</span>${btn}</div>
      ${pct == null ? "" : bar(pct, "c" + Math.max(0, labIdx(j.lab)) % 4)}<span class="t3 small">${j.running ? (j.stopping ? "stopping" : "running on this PC") : "stopped"}${j.cpu_h != null ? ` · ${j.cpu_h.toFixed(1)} of ${j.cap_cpu_hours || "?"} CPU-hours per solver, ${j.workers} solver${j.workers > 1 ? "s" : ""}` : ""} · ends early with a result</span>
      ${(j.last || []).length ? `<details class="fold-in" data-k="joblog-${esc(j.name)}" ${openPref("joblog-" + j.name, false)}><summary>${chev}Latest log lines</summary><div class="loglines">${j.last.map((x) => `<code>${esc(x)}</code>`).join("")}</div></details>` : ""}</div>`; });
  const farmLab = (c.worker || {}).lab || (S.projects[0] || {}).id;
  const rows = new Map(S.projects.map((p) => [p.id, []]));
  if (farmLab) rows.set(farmLab, [...(rows.get(farmLab) || []), ...farmRows]);
  (c.jobs || []).forEach((j, k) => { const l = j.lab || farmLab; rows.set(l, [...(rows.get(l) || []), jobRows[k]]); });
  return `<section class="sec"><h2 class="sec-h"><span class="kind ops">Operations</span>Long jobs<span class="t3 sec-date">by lab</span></h2>
    <div class="grid2">${[...rows].map(([id, list]) => `<div class="panel job-col" data-key="jc-${esc(id)}"><div class="job-head">${labTag(id)} ${esc(projName(id))}</div>${list.join("") || '<div class="empty">No long jobs running.</div>'}</div>`).join("")}</div></section>`;
}
// Every machine and what it runs, this PC's cores live, and the director's controls for this PC: its farm worker, the
// math jobs (above), and the cores reserved for math.
function machinesHtml() {
  const c = COMPUTE, farm = (S.usage || {}).farm || {};
  const remote = (farm.workers || []).filter((w) => w.name !== "pc");
  const farmLab = (c && c.worker && c.worker.lab) || (S.projects[0] || {}).id, jobLab = ((c && c.jobs) || []).map((j) => j.lab).find(Boolean);
  const resName = jobLab ? projName(jobLab) : "local jobs";
  const dur = (t) => t < 90 ? t + " s" : t < 5400 ? Math.round(t / 60) + " min" : Math.round(t / 360) / 10 + " h";
  let pc = `<div class="panel machine"><div class="m-head"><b>This PC</b><span class="t3 small">loading…</span></div></div>`;
  if (c && !c.available) pc = `<div class="panel machine"><div class="m-head"><b>This PC</b></div><p class="small t2">This PC's controls need psutil in Spider Lab's environment.</p></div>`;
  else if (c) {
    const reserved = (i) => c.reserve > 0 && i >= c.cpus - c.reserve;
    const h = S.host || {}, low = h.disk_free_gb != null && h.disk_free_gb < 20;  // below 20 GB free, queued steps wait
    pc = `<div class="panel machine"><div class="m-head"><b>This PC</b><span class="t3 small">${c.cpus} cores · CPU ${Math.round(c.load)}% · memory ${c.mem}%${h.disk_free_gb != null ? ` · <span class="${low ? "bad-t" : ""}" title="${low ? "below 20 GB free, queued steps wait" : ""}">disk ${h.disk_free_gb} GB free</span>` : ""}</span></div>
      <div class="cores" aria-label="Load per core">${(c.cores || []).map((v, i) => `<i class="${reserved(i) ? "res" : ""}" style="--v:${Math.round(v)}%" title="core ${i}: ${Math.round(v)}%${reserved(i) ? " · reserved for " + esc(resName) : ""}"></i>`).join("")}</div>
      ${c.worker.configured || c.worker.running ? `<div class="m-row">${farmLab ? labTag(farmLab) : ""}<span class="grow">Farm worker <b>${c.worker.running ? "running" : "stopped"}</b>${c.worker.running ? ` <span class="t3 small">${c.worker.procs} processes${c.reserve ? `, cores 0–${c.cpus - c.reserve - 1}` : ""}</span>` : ""}</span>
        <button class="btn sm" data-act="compute" data-compute="${c.worker.running ? "worker_stop" : "worker_start"}">${c.worker.running ? "Stop" : "Start"}</button></div>` : ""}
      ${c.worker.configured || c.worker.running ? `<div class="m-row m-reserve">${jobLab ? labTag(jobLab) : ""}<span class="grow">Cores reserved for ${esc(resName)} <b data-reserve-v>${c.reserve}</b><span class="t3 small"> ${c.reserve ? "the farm worker stays off them" : "none: every core is shared"}</span></span>
        <input type="range" min="0" max="${c.cpus - 2}" step="1" value="${c.reserve}" data-reserve aria-label="Cores reserved for ${esc(resName)}"></div>` : ""}</div>`;
  }
  const others = remote.length ? `<div class="panel machine"><div class="m-head"><b>Farm machines</b><span class="t3 small">read-only here</span></div>
    ${remote.map((w) => { const gone = w.seen > 300;
      return `<div class="m-row" data-key="fm-${esc(w.name)}"><span class="grow"><b>${esc(w.name)}</b> <span class="t3 small">${w.cpus ? w.cpus + " cores" : ""}</span></span>
        ${gone ? `<span class="badge warn" title="last seen ${dur(w.seen)} ago">offline ${dur(w.seen)}</span>` : w.job ? `<span class="small">job <b>${esc(w.job)}</b></span>` : `<span class="small t3">${esc(w.note || "idle")}</span>`}
        ${gone && w.job ? `<span class="t3 small">Its job ${esc(w.job)} goes back to the queue when its lease runs out.</span>` : ""}</div>`; }).join("")}</div>` : "";
  return `<section class="sec"><h2 class="sec-h"><span class="kind ops">Operations</span>Machines</h2><div class="grid2">${pc}${others}</div>
    ${farm.ok === false ? `<p class="small bad-t">The farm's coordinator didn't answer: ${esc(farm.error || "")}</p>` : ""}</section>`;
}
ACT.compute = async (t) => {
  const a = t.dataset.compute;
  const warn = { worker_stop: "Stop this PC's farm worker? Its current job goes back to the queue for the other machines.",
    job_stop: t.dataset.resumable === "1" ? `Stop “${t.dataset.job}”?` : `Stop “${t.dataset.job}”? It can't resume: its progress so far is lost and a restart begins again.` }[a];
  if (warn && !confirm(warn)) return;
  try { COMPUTE = await api("/api/compute", { action: a, name: t.dataset.job || null }); toast("Done"); } catch (e) { toast(e.message, true); }
  renderLive();
};
document.addEventListener("input", (ev) => { if (ev.target.matches("[data-reserve]")) { const v = $("[data-reserve-v]"); if (v) v.textContent = ev.target.value; } });
document.addEventListener("change", async (ev) => {
  if (!ev.target.matches("[data-reserve]")) return;
  const jl = ((COMPUTE && COMPUTE.jobs) || []).map((j) => j.lab).find(Boolean);
  try { COMPUTE = await api("/api/compute", { action: "reserve", n: +ev.target.value }); toast(`${COMPUTE.reserve} cores reserved for ${jl ? projName(jl) : "local jobs"}`); } catch (e) { toast(e.message, true); }
  ev.target.blur(); renderLive();
});
const WINDOW_NAME = { seven_day: "7 d", five_hour: "5 h", seven_day_opus: "7 d, Opus", seven_day_sonnet: "7 d, Sonnet" };
const winName = (k) => WINDOW_NAME[k] || String(k || "plan").replace(/_/g, " ");
// One card per plan: its weekly use against the even line (the tick), any shorter window, and its report.
function planCard(k) {
  const u = S.usage || {}, p = paceOf(u)[k], cl = (u.claude || {}).info, cx = u.codex;
  const info = k === "claude" ? cl : cx, name = k === "claude" ? "Claude" : "ChatGPT";
  if (!info) return `<div class="panel plan"><div class="plan-h"><b>${name}</b></div><p class="empty">${k === "claude" ? "Claude Code reports its plan's state during sessions; it appears here after the first one." : "Read from Codex when it connects (first Codex session)."}</p></div>`;
  const badge = `<span class="badge ${p.state === "over" ? "warn" : p.state === "under" ? "ok" : p.state === "on" ? "acc" : ""}">${PACE_WORD[p.state]}</span>`;
  const word = p.state === "over" ? `${p.ahead.toFixed(0)} points over the line: autopilot holds back on it` : p.state === "under" ? `${(-p.ahead).toFixed(0)} points under the line: autopilot prefers it` : "on pace";
  const week = p.state === "unknown"
    ? `<p class="small t2">${k === "claude" ? "Claude reports its weekly use only near the limit." : "No weekly window reported yet."}${p.resets ? ` The week resets ${clock(p.resets)}.` : ""}</p>`
    : `<div class="pace" title="${esc(word)}"><div class="pace-n"><b class="num">${p.used.toFixed(0)}%</b> <span class="t3 small">used this week · the even line is at ${p.target.toFixed(0)}%</span></div>
        <div class="bar pace-bar"><span class="${p.used >= 100 ? "bad" : p.used >= 80 ? "warn" : ""}" style="width:${Math.min(100, p.used)}%"></span><i class="tick" style="left:${p.target}%"></i></div>
        <div class="t3 small">${esc(word)} · resets ${clock(p.resets)}</div></div>`;
  const short = (label, pct, resets) => `<div class="plan-w"><span class="small">${esc(label)}</span><span class="t3 small">${Math.round(pct)}% used${resets ? ` · resets ${clock(resets)}` : ""}</span></div><div class="bar"><span class="${pct >= 100 ? "bad" : pct >= 80 ? "warn" : ""}" style="width:${Math.min(100, pct)}%"></span></div>`;
  const shorter = k === "claude" ? (cl.utilization != null && cl.rate_limit_type !== "seven_day" ? short(`${winName(cl.rate_limit_type)} window`, 100 * cl.utilization, cl.resets_at) : "")
    : (cx.windows || []).filter((w) => (w.windowDurationMins || 0) < 7 * 1440 - 60).map((w) => short(`${w.label} window`, w.usedPercent || 0, w.resetsAt)).join("");
  const EXTRA = { org_level_disabled: "turned off for the account", out_of_credits: "out of credits" };
  const extra = cl ? (cl.overage_status === "allowed" ? "on" : cl.overage_status ? "off" : "not reported") + (cl.overage_disabled_reason ? `, ${EXTRA[cl.overage_disabled_reason] || cl.overage_disabled_reason.replace(/_/g, " ")}` : "") : "";
  const kv = k === "claude"
    ? `<dt>Status</dt><dd>${esc((cl.status || "").replace(/_/g, " "))}</dd><dt>Extra usage</dt><dd title="${esc(cl.overage_status || "")} ${esc(cl.overage_disabled_reason || "")}">${esc(extra)}</dd><dt>Reported</dt><dd>${ago((u.claude || {}).ts)} ago</dd>`
    : `<dt>Credits</dt><dd>${cx.credits ? (cx.credits.hasCredits ? `yes${cx.credits.balance ? " (" + esc(cx.credits.balance) + ")" : ""}, never spent` : "none") : "not reported"}</dd><dt>Reported</dt><dd>${ago(cx.ts)} ago</dd>`;
  return `<div class="panel plan"><div class="plan-h"><b>${name}</b>${k === "codex" && cx.plan ? `<span class="t3 small">${esc(cx.plan)} plan</span>` : ""}<span class="grow"></span>${badge}</div>
    ${week}${shorter}<dl class="kv small">${kv}</dl></div>`;
}
// The scorecard: Spider Lab judged as a system, each lab's last 7 days against the 7 before, counted from what it already
// records (mc/scorecard.py). The token fold below it splits its Tokens row by role.
const hrs = (h) => h == null ? "–" : h < 1 ? Math.max(1, Math.round(h * 60)) + " min" : h < 48 ? String(+h.toFixed(1)) + " h" : Math.round(h / 24) + " d";
const spent = (s) => s < 3600 ? Math.round(s / 60) + " min" : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
function scoreHtml() {
  const d = SCORE.d;
  if (!d) return `<div class="panel"><p class="empty">Counting…</p></div>`;
  const labs = d.labs || [], was = d.known && d.known[0];
  const v = (l, k, w = 1) => (l.rows[k] || [0, 0])[w];
  const vh = (l, k, w = 1) => (l.rows[k] || [null, null])[w];
  const some = (l, k, text) => v(l, k) ? `${v(l, k)} ${text}` : "";
  const ROWS = [["Results"],
    ["Claims raised", (l, w) => v(l, "claims_up", w), (l) => [some(l, "claims_reviewed", "to reviewed or better"), some(l, "claims_down", "lowered"), some(l, "claims_ended", "refuted or superseded")]],
    ["Independent checks", (l, w) => v(l, "checks", w), (l) => [some(l, "confirmed", "confirmed"), some(l, "problems", "found problems"), some(l, "inconclusive", "inconclusive")]],
    ["Steps finished", (l, w) => v(l, "steps_done", w), (l) => [some(l, "steps_failed", "failed")]],
    ["Lean formalizations", (l, w) => `${v(l, "formal_passed", w)} of ${v(l, "formal_checks", w)}`, (l) => ["passed the kernel check", v(l, "statement_audits") ? `${v(l, "statement_ok")} of ${v(l, "statement_audits")} statement audits confirmed` : ""]],
    ["Released", (l, w) => v(l, "released", w)],
    ["Cost"],
    ["Tokens", (l, w) => bigN(v(l, "tokens", w))],
    ["A finished step", (l, w) => v(l, "tokens_per_step", w) == null ? "–" : bigN(v(l, "tokens_per_step", w)), () => ["median, its own sessions"]],
    ["You"],
    ["Decisions answered", (l, w) => v(l, "decisions", w), (l) => [vh(l, "decision_wait") != null ? `waited ${hrs(vh(l, "decision_wait"))} (median)` : ""]],
    ["Decisions open", (l) => l.open_now, (l) => [l.open_now && l.oldest_open_h != null ? `oldest ${hrs(l.oldest_open_h)}` : ""], true],
    ["Your messages", (l, w) => v(l, "your_messages", w)],
    ["Your queue actions", (l, w) => v(l, "started_by_you", w) + v(l, "your_queue_actions", w), (l) => [some(l, "started_by_you", "started by you")]],
    ["On its own"],
    ["Agents at work", (l, w) => v(l, "busy_share", w) == null ? "–" : v(l, "busy_share", w) + "%", () => ["of the hours, a step running"]],
    ["Started by the queue", (l, w) => v(l, "started_by_queue", w)],
    ["Queued, then ran", (l, w) => `${hrs(vh(l, "queue_wait", w))} · ${hrs(vh(l, "run_time", w))}`, () => ["median wait · until handed back"]],
    ["Nudges needed", (l, w) => v(l, "nudges", w)],
    ["Interrupted or failed", (l, w) => v(l, "interrupted", w) + v(l, "failed_turns", w), (l) => [some(l, "recovered", "recovered without you")]]];
  const body = ROWS.map(([label, val, notes, nowOnly]) => !val ? `<tr class="sc-g"><th colspan="${labs.length + 1}">${label}</th></tr>`
    : `<tr><td>${label}</td>${labs.map((l) => { const n = (notes ? notes(l) : []).filter(Boolean);
        return `<td><b class="num">${val(l, 1)}</b>${was && !nowOnly ? `<span class="sc-was">was ${val(l, 0)}</span>` : ""}${n.length ? `<div class="t3 small">${n.join(" · ")}</div>` : ""}</td>`; }).join("")}</tr>`).join("");
  const since = d.first_record ? new Date(d.first_record * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "";
  const time = d.view_seconds || [0, 0];
  const mrows = labs.flatMap((l) => Object.entries(l.models || {}).map(([m, x]) => `<tr><td>${labTag(l.id)} ${esc(modelName(m))}</td><td class="num">${x.steps}</td>
    <td class="num">${x.checks}${x.checks ? ` <span class="t3 small">${x.confirmed}✓${x.problems ? ` ${x.problems}✗` : ""}</span>` : ""}</td><td class="num">${bigN(x.tokens)}</td></tr>`));
  const byModel = mrows.length ? `<details class="fold-in" data-k="score-models" ${openPref("score-models", false)}><summary>${chev}By model</summary>
    <div class="scroll-x"><table class="tbl"><tr><th>Model</th><th class="num">Steps</th><th class="num">Checks</th><th class="num">Tokens</th></tr>${mrows.join("")}</table></div></details>` : "";
  return `<div class="panel scorecard"><div class="scroll-x"><table class="tbl score"><tr><th></th>${labs.map((l) => `<th>${labTag(l.id)}</th>`).join("")}</tr>${body}</table></div>${byModel}
    <p class="small">You spent <b>${spent(time[1])}</b> in Spider Lab${was ? `, against ${spent(time[0])} the 7 days before` : ""}${(() => {
      const raised = labs.reduce((n, l) => n + v(l, "claims_up"), 0); return raised ? `, about ${Math.round(time[1] / 60 / raised)} min per claim raised` : ""; })()}.</p>
    <p class="t3 small">Counted from what Spider Lab already records: the event log, the token ledger, the work queue's step history and each registry's git history. Agents never see it.
      ${was ? "" : `Records begin ${esc(since)}, so “was” appears once there's a full week before to compare with.`} Tokens include Claude's cache reads.</p></div>`;
}
function ledgerCard() {
  const by = new Map();
  for (const r of LEDGER.rows) {
    const k = `${r.lab || "none"}|${r.role}`, a = by.get(k) || { lab: r.lab || "none", role: r.role, sessions: 0, turns: 0, i: 0, o: 0 };
    a.sessions += r.sessions; a.turns += r.turns; a.i += r.input_tokens; a.o += r.output_tokens; by.set(k, a);
  }
  const rows = [...by.values()].sort((a, b) => b.i - a.i);
  return `<details class="panel fold" data-k="compute-ledger" ${openPref("compute-ledger", false)}><summary>${chev}Where the tokens went, by role <span class="t3 small">last 7 days</span></summary>
    ${rows.length ? `<div class="scroll-x"><table class="tbl"><tr><th>Lab</th><th>Role</th><th class="num">Turns</th><th class="num">In</th><th class="num">Out</th></tr>
      ${rows.map((a) => `<tr><td>${labTag(a.lab)}</td><td>${esc(a.role)}</td><td class="num">${a.turns.toLocaleString()}</td><td class="num" title="${a.i.toLocaleString()}">${bigN(a.i)}</td><td class="num" title="${a.o.toLocaleString()}">${bigN(a.o)}</td></tr>`).join("")}</table></div>`
      : '<p class="empty">No token use recorded in the last 7 days.</p>'}
    <p class="t3 small">Every increment of every session's token use is kept, by day, lab, role, model and question; sessions from before the ledger appear once, as a backfill line. Claude's input counts cache reads. The plans' percentages are logged every 15 minutes.
      Download: <a href="/api/usage/ledger?days=7&format=csv">7 days</a> · <a href="/api/usage/ledger?days=30&format=csv">30 days</a> · <a href="/api/usage/ledger?days=3650&format=csv">all</a></p></details>`;
}
function pushHtml() {
  const st = PUSH.st || {}, s = st.settings || {}, n = (st.devices || []).length;
  if (!pushable()) return `<p class="small t2">${iosDevice() && !standalone() ? "On iPhone: Share → Add to Home Screen, open Spider Lab from there, then turn notifications on here." : "This browser can't receive push notifications; open Spider Lab on your phone."}</p>`;
  const box = (k, label, sub) => `<label class="check"><input type="checkbox" data-pushset="${k}" ${s[k] !== false ? "checked" : ""} ${PUSH.on ? "" : "disabled"}><span><strong>${label}</strong> <span class="t3 small">${sub}</span></span></label>`;
  return `<div class="row"><span>${pill(PUSH.on ? "running" : "idle", PUSH.on ? "on" : "off")} for this device</span><span class="grow"></span>
      ${PUSH.on ? '<button class="btn ghost sm" data-act="push" data-push="test">Send a test</button><button class="btn ghost sm" data-act="push" data-push="off">Turn off</button>' : '<button class="btn sm primary" data-act="push" data-push="on">Turn on</button>'}</div>
    <div class="stack-s">${box("decision", "Decisions", "a new inbox item, a release ready to publish")}
    ${box("discovery", "Discoveries", "a claim reaching reviewed or higher")}
    ${box("issue", "Issues", "a session crash, a plan's limit, low disk, the farm down")}</div>
    <label class="field small">Quiet hours (only issues come through) <input data-pushquiet value="${esc(s.quiet ?? "23:00-07:00")}" size="11" ${PUSH.on ? "" : "disabled"}></label>
    <p class="t3 small">Short and generic: a push names the lab and what happened, never research content; tapping it opens the page. ${n} device${n === 1 ? "" : "s"} subscribed.</p>
    ${pushResults(st.results || [])}`;
}
// What the push services answered for the last pushes: whether a missing notification left Spider Lab at all.
function pushResults(rs) {
  if (!rs.length) return "";
  const said = (c) => c >= 200 && c < 300 ? "accepted" : c === 404 || c === 410 ? "subscription gone (removed)" : c === 403 ? "signature refused" : c ? `refused (${c})` : "no connection";
  return `<details class="small"><summary class="t2">Recent pushes</summary><ul class="t3">${rs.slice().reverse().map((r) =>
    `<li>${esc(new Date(r.ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }))} · ${esc(r.what || "")} · ${esc(r.host.replace(/^web\.push\./, ""))} …${esc(r.device || "")}: <b>${esc(said(r.code))}</b>${r.error ? ` <span class="t3">(${esc(r.error)})</span>` : ""}</li>`).join("")}</ul>
    <p class="t3">"Accepted" means it reached the push service; if one doesn't show on the phone, check the app's notifications in iOS Settings and any Focus mode.</p></details>`;
}
ACT.push = async (t) => {
  const a = t.dataset.push;
  try {
    if (a === "on") await act(enablePush, "Notifications on");
    else if (a === "off") await act(disablePush, "Notifications off on this device");
    else if (a === "test") await act(async () => {
      const r = await api("/api/push/test", {}), bad = Object.entries(r.sent || {}).filter(([, c]) => !(c >= 200 && c < 300));
      if (bad.length) throw new Error(`the push service answered ${bad.map(([h, c]) => `${h}: ${c || "no connection"}`).join(", ")}`);
    }, "Test sent: it should arrive in a few seconds");
  } catch { /* act showed it */ }
  SL.onPush();
};
document.addEventListener("change", async (ev) => {
  const t = ev.target.closest("[data-pushset],[data-pushquiet]"); if (!t) return;
  const body = t.dataset.pushset !== undefined ? { [t.dataset.pushset]: t.checked } : { quiet: t.value.trim() };
  try { await act(async () => { PUSH.st = await api("/api/push/settings", body); }, "Saved"); } catch { /* act showed it */ }
  SL.onPush();
});
// Self-improvement (mc/improve.py): the private step records and each experiment's arms against its frozen spec. It reads;
// nothing is adopted from here.
function improveHtml() {
  if (!IMPROVE && (IMPROVE_ERR === "relogin" || /log in again/i.test(IMPROVE_ERR)))  // an older login on this device: the dataset needs the director's session
    return '<div class="panel"><p class="small t2">The research records need your login code on this device.</p><button class="btn sm" data-act="relogin">Log in again</button></div>';
  if (!IMPROVE) return `<div class="panel"><p class="t3 small">${IMPROVE_ERR ? esc(IMPROVE_ERR) : "Loading the research records…"}</p></div>`;
  const d = IMPROVE.dataset || {}, pct = (x) => x == null ? "–" : `${Math.round(x * 100)}%`, sp = (x) => x == null ? "–" : `${x >= 0 ? "+" : ""}${Math.round(x * 100)}%`;
  const labs = Object.entries(d.by_lab || {}).map(([l, v]) => `${esc(projName(l))} ${v.steps} (${v.live} captured live)`).join(" · ");
  const exp = (e) => {
    const a = e.analysis || {}, names = (e.arms || []).map((x) => x.name), pop = a.population || {}, pw = a.power || {};
    const ops = (n) => { const s = pop[n] || {}, r = s.ran_on || {};
      return `<tr><td><b>${esc(n)}</b><div class="t3 small">${esc(((e.arms || []).find((x) => x.name === n) || {}).description || "")}</div></td><td class="num">${s.assigned || 0}</td><td class="num">${s.closed || 0}</td><td class="num">${s.withdrawn || 0}${s.withdrawn ? ` <span class="t3 small">(${pct(s.withdrawal_rate)})</span>` : ""}</td><td class="small">${r.claude || 0} Claude · ${r.codex || 0} Codex${s.rerouted ? ` · ${s.rerouted} rerouted` : ""}</td></tr>`; };
    const f = a.final, est = (x, label) => x ? `<tr><td>${label}</td><td>${pct(x.rates[0])} of ${x.n[0]}</td><td>${pct(x.rates[1])} of ${x.n[1]}</td><td><b>${sp(x.difference)}</b> <span class="t3 small">${sp(x.interval[0])} to ${sp(x.interval[1])}</span></td><td>${esc(x.classification)}</td></tr>` : "";
    const finalHtml = f ? `<div class="scroll-x"><table class="tbl"><tr><th>Analysis</th><th>${esc(names[0] || "")}</th><th>${esc(names[1] || "")}</th><th>Difference (95%)</th><th>Reading</th></tr>${est(f.itt, "Intention to treat")}${est(f.completion, "Completed steps")}</table></div>
        <p class="t3 small">Withdrawals counted as failures (best case for ${esc(names[1] || "")} ${sp((f.bounds || {}).best_case)}, worst case ${sp((f.bounds || {}).worst_case)}). Intervals: the wider of Newcombe (steps independent) and a cluster bootstrap over research questions, stratified by lab.</p>` : "";
    const warn = (a.warnings || []).map((w) => `<p class="small bad-t">${esc(w)}</p>`).join("");
    return `<details class="panel fold" data-k="exp-${esc(e.id)}" ${openPref("exp-" + e.id, false)}><summary>${chev}<span class="grow">${esc(e.id)} · ${esc(e.title)}</span><span class="badge">${esc(`${e.stage || "pilot"} · ${e.status}`)}</span></summary>
      <p class="t2 small">${esc(e.hypothesis)}</p>
      <div class="scroll-x"><table class="tbl"><tr><th>Arm</th><th class="num">Assigned</th><th class="num">Closed</th><th class="num">Withdrawn</th><th>Ran on</th></tr>${names.map(ops).join("")}</table></div>
      ${finalHtml}${warn}<p class="small"><b>${esc(a.reading || "")}</b></p>
      <p class="t3 small">${pw.n_per_arm ? `Power: about ${pct(pw.power_simulated)} at ${pw.n_per_arm} per arm (assumed ${pct(pw.assumed_rate)} done first pass, margin ${sp(pw.margin)}); 80% power needs about ${pw.n_for_80} per arm, ${pw.n_for_80_icc05_m10} if steps on a question are correlated. ` : ""}Outcomes stay hidden until the planned analysis (the first ${e.min_per_arm} assigned per arm, all closed, or ${e.max_days || 21} days); a harm monitor runs meanwhile.</p>
      <p class="t3 small">Version ${e.version || 1}${(e.amendments || []).length ? ` (${e.amendments.length} amendment${e.amendments.length > 1 ? "s" : ""})` : ""} · spec SHA-256 ${esc(String(e.sha256 || "").slice(0, 12))}${a.intact ? " (unchanged)" : " (CHANGED: readings invalid)"} · ${esc(e.adoption || "nothing is adopted automatically")}</p></details>`;
  };
  const q = Object.entries(IMPROVE.quality || {}).map(([l, v]) => { const tv = v.tasks_by_linked_verification || {};
    return `<tr><td>${esc(projName(l))}</td><td>${tv.confirmed || 0} / ${tv["problems found"] || 0} / ${tv["no linked check"] || 0}</td><td class="num">${v.reopened_after_done || 0}</td><td class="num">${v.director_messages || 0}</td><td>${v.claims_reached_review || 0} of ${v.claims_tracked || 0}; ${v.claims_refuted_or_superseded || 0} retracted</td><td class="num">${v.median_hours_to_review ?? "–"}</td><td class="num">${v.tokens_per_claim_reaching_review ? Math.round(v.tokens_per_claim_reaching_review / 1e6 * 10) / 10 + "M" : "–"}</td></tr>`; }).join("");
  return `<div class="panel"><p class="small"><b>${d.steps || 0}</b> step records${labs ? `: ${labs}` : ""}; ${d.claim_snapshots || 0} registry snapshots; ${d.contexts || 0} policy contexts; ${d.assignments || 0} randomized assignments.</p>
      <p class="t3 small">Private research data (research.db): never shown to agents or sent anywhere. Export: <code>python -m mc dataset</code> (to its private exports folder).</p></div>
    ${q ? `<details class="panel fold" data-k="improve-quality" ${openPref("improve-quality", false)}><summary>${chev}Quality by lab</summary><div class="scroll-x"><table class="tbl"><tr><th>Lab</th><th>Tasks: confirmed / problems / unchecked</th><th>Reopened after done</th><th>Your messages</th><th>Claims reaching review</th><th>Median hours to review</th><th>Tokens per claim reviewed</th></tr>${q}</table></div>
      <p class="t3 small">Separate measurements, deliberately not combined into one score. Tokens cover queued steps only.</p></details>` : ""}
    ${(IMPROVE.experiments || []).map(exp).join("") || '<p class="t3 small">No experiments yet.</p>'}`;
}

// ---- the limits: hard stops, tolerance for running ahead, steps at once, and the rarer ones folded (mc/manage.py) ----
const LIM = { d: null, edit: {}, errors: {} };
function loadLimits() {
  return single("limits", async () => { try { LIM.d = await api("/api/limits"); } catch { /* shown as loading */ } if (view === "compute") patch($("#c-limits"), limitsHtml()); });
}
const LIM_UNIT = { pct: "%", pts: "points", gb: "GB", hours: "hours", minutes: "min" };
function limInput(r) {
  const pick = ["provider", "model"].includes(r.kind);  // a choice not set shows as its "default (…)" option
  const v = r.key in LIM.edit ? LIM.edit[r.key] : pick && !r.set ? "" : r.value ?? "", err = LIM.errors[r.key];
  const ctl = r.kind === "provider" ? `<select data-lim="${r.key}" class="sel-sm"><option value="">default (${esc(r.default || "auto")})</option>${["claude", "codex"].map((x) => `<option value="${x}" ${v === x ? "selected" : ""}>${PROV_NAME[x]}</option>`).join("")}</select>`
    : r.kind === "model" ? limModel(r, v)
    : `<input data-lim="${r.key}" type="number" value="${esc(v)}" min="${r.lo}" max="${r.hi}" step="${["hours", "gb"].includes(r.kind) ? "0.5" : "1"}" class="lim-num" aria-label="${esc(r.label)}">`;
  return `<span class="lim-ctl ${err ? "bad" : ""}">${ctl}${LIM_UNIT[r.kind] ? `<span class="t3 small">${LIM_UNIT[r.kind]}</span>` : ""}${r.set ? "" : '<span class="t3 small lim-def">default</span>'}</span>${err ? `<span class="ob-err">${esc(err)}</span>` : ""}`;
}
// A model setting picks from its provider's models (the provider setting beside it, as edited): a typed name could be
// one the provider doesn't offer. A value already set but not on the list stays selectable.
function modelOptions(models, v, def) {
  const list = !v || (models || []).includes(v) ? models || [] : [v, ...(models || [])];
  return `<option value="">${esc(def)}</option>${list.map((x) => `<option value="${esc(x)}" ${v === x ? "selected" : ""}>${esc(x)}</option>`).join("")}`;
}
function limModel(r, v) {
  const pk = r.key.replace(/\.model$/, ".provider"), pr = (LIM.d.limits || []).find((x) => x.key === pk);
  const prov = (pk in LIM.edit ? LIM.edit[pk] : pr && pr.set && pr.value) || (pr && pr.default) || "claude";
  return `<select data-lim="${r.key}" class="sel-sm" aria-label="${esc(r.label)}">${modelOptions((LIM.d.models || {})[prov], v, `default (${r.default || "the provider's"})`)}</select>`;
}
function limitsHtml() {
  const d = LIM.d;
  if (!d) return `<section class="sec" id="sec-limits"><h2 class="sec-h">Limits</h2><p class="loading">Loading…</p></section>`;
  const R = Object.fromEntries(d.limits.map((r) => [r.key, r]));
  const plan = (p) => { const u = d.use[p] || {};
    return `<div class="lim-plan"><div class="lim-ph"><b>${PROV_NAME[p]}</b><span class="t3 small">${u.used != null ? `${Math.round(u.used)}% of the week used, the even line at ${Math.round(u.target)}%${u.state === "over" ? ' · <span class="warn-t">ahead: its steps wait</span>' : ""}` : "weekly use not reported"}${u.peak != null ? ` · fullest window ${Math.round(u.peak)}%` : ""}</span></div>
      <div class="lim-row"><span class="lim-l">Hard stop <span class="t3 small">no step starts at or above</span></span>${limInput(R["pace.hard_stop." + p])}</div>
      <div class="lim-row"><span class="lim-l">Tolerance for running ahead <span class="t3 small">of the even weekly line</span></span>${limInput(R["pace.ahead_allowed." + p])}</div></div>`; };
  const adv = d.limits.filter((r) => r.group === "advanced");
  const own = Object.entries(d.labs || {}).filter(([, v]) => v.max_concurrent || v.max_per_day != null);
  const n = Object.keys(LIM.edit).length;
  return `<section class="sec" id="sec-limits"><h2 class="sec-h">Limits<span class="t3 sec-date">platform-wide, applied at once; a lab may set its own steps at once and launches a day</span></h2>
    <div class="panel lim">${d.providers ? `<p class="small ${d.providers.on.length === 2 ? "t2" : "note warn"}">${esc(d.providers.text)}</p>` : ""}<div class="grid2">${plan("claude")}${plan("codex")}</div>
      <div class="lim-row"><span class="lim-l">Steps running at once, per lab <span class="t3 small">${esc(R["autopilot.max_concurrent"].help)}</span></span>${limInput(R["autopilot.max_concurrent"])}</div>
      ${own.length ? `<p class="t3 small">Labs with their own caps: ${own.map(([pid, v]) => `${esc(projName(pid))} (${[v.max_concurrent ? v.max_concurrent + " at once" : "", v.max_per_day != null ? (v.max_per_day ? v.max_per_day + " a day" : "no daily cap") : ""].filter(Boolean).join(", ")})`).join(" · ")}.</p>` : ""}
      <details class="fold-in" data-k="limits-adv"><summary>${icon("chev", 14)}More limits <span class="t3">${adv.length}</span></summary>
        ${adv.map((r) => `<div class="lim-row"><span class="lim-l">${esc(r.label)}${r.help ? ` <span class="t3 small">${esc(r.help)}</span>` : ""}</span>${limInput(r)}</div>`).join("")}</details>
      ${LIM.errors._ ? `<p class="ob-err">${esc(LIM.errors._)}</p>` : ""}
      <div class="row"><span class="t3 small">Each change keeps a dated backup of the config and shows in the research records.</span><span class="grow"></span>
        ${n ? '<button class="btn ghost sm" data-act="lim-reset">Undo changes</button>' : ""}<button class="btn primary sm" data-act="lim-save" ${n ? "" : "disabled"}>Save${n ? ` ${n}` : ""}</button></div></div></section>`;
}
document.addEventListener("input", (e) => {
  const f = e.target.closest && e.target.closest("[data-lim]"); if (!f) return;
  LIM.edit[f.dataset.lim] = f.value; delete LIM.errors[f.dataset.lim];
  const b = $('[data-act="lim-save"]'); if (b) { b.disabled = false; b.textContent = `Save ${Object.keys(LIM.edit).length}`; }
});
document.addEventListener("change", (e) => { const f = e.target.closest && e.target.closest("select[data-lim]"); if (f) { LIM.edit[f.dataset.lim] = f.value; patch($("#c-limits"), limitsHtml(), true); } });
ACT["lim-reset"] = () => { LIM.edit = {}; LIM.errors = {}; patch($("#c-limits"), "", true); patch($("#c-limits"), limitsHtml(), true); };
ACT["lim-save"] = async () => {
  const kinds = Object.fromEntries((LIM.d.limits || []).map((r) => [r.key, r.kind]));
  const ch = Object.fromEntries(Object.entries(LIM.edit).map(([k, v]) => [k, v === "" ? null : ["provider", "model"].includes(kinds[k]) ? v : +v]));
  try { LIM.d = await api("/api/limits", { changes: ch }); LIM.edit = {}; LIM.errors = {}; toast("Limits saved: in force now"); }
  catch (e) { LIM.errors = e.fields || { _: e.message }; if (e.message === "login required") return; }
  patch($("#c-limits"), limitsHtml(), true);
};
