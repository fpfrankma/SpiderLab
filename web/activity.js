"use strict";
// Activity: what happened, newest first, by day. Highlights (replies that report something, verdicts, hand-offs,
// approvals waiting, errors, commits) or Everything. New events never push the list down under the reader: a quiet
// "new activity" line offers to show them.

const ACTV = { mode: ls.get("mc-feed") || "highlights", lab: ls.get("sl-act-lab") || "", items: null, oldest: null, more: true, fresh: 0, err: "" };
const KIND = { assistant: "Reply", verdict: "Verdict", handoff: "Hand-off", approval: "Approval", error: "Error", user: "You", system: "Notice", turn: "Turn", commit: "Commit" };
V.activity = {
  bar() { return { title: "Activity", actions: `<button class="icon-btn" data-act="act-reload" title="Refresh" aria-label="Refresh">${icon("refresh", 17)}</button>` }; },
  enter() { loadActivity(); },
  render() { renderActivity(); },
};
function loadActivity() {
  return single("feed", async () => {
    try {
      const r = await api(`/api/feed?limit=200${ACTV.lab ? "&project=" + encodeURIComponent(ACTV.lab) : ""}`);
      ACTV.items = [...r.events.map((e) => ({ ...e, t: e.ts * 1000 })), ...r.commits.map((c) => ({ ...c, t: Date.parse(c.date), id: "c" + c.sha }))].sort((a, b) => b.t - a.t);
      ACTV.oldest = r.events.length ? Math.min(...r.events.map((e) => e.ts)) : null; ACTV.more = r.events.length >= 200; ACTV.fresh = 0; ACTV.err = "";
    } catch (e) { ACTV.err = e.message; }
    refresh("activity");
  });
}
async function loadEarlier() {
  if (!ACTV.oldest) return;
  const r = await api(`/api/feed?limit=200&before=${ACTV.oldest}${ACTV.lab ? "&project=" + encodeURIComponent(ACTV.lab) : ""}`);
  const seenIds = new Set(ACTV.items.map((x) => x.id));
  ACTV.items.push(...r.events.filter((e) => !seenIds.has(e.id)).map((e) => ({ ...e, t: e.ts * 1000 })));
  ACTV.items.sort((a, b) => b.t - a.t);
  ACTV.oldest = r.events.length ? Math.min(...r.events.map((e) => e.ts)) : ACTV.oldest; ACTV.more = r.events.length >= 200;
  renderActivity();
}
const routine = (e) => ["system", "turn", "user"].includes(e.kind) || (e.kind === "approval" && (e.data || {}).status !== "pending")
  || (e.kind === "assistant" && plain(String((e.data || {}).text || "")).length < 140);  // "Now the sources." is narration, not news
SL.onEvent = (e) => {
  if (view !== "activity" || !ACTV.items || routine({ ...e, data: e.data }) || (ACTV.lab && (S.sessions.get(e.session) || {}).project !== ACTV.lab)) return;
  ACTV.fresh++; schedule("act", renderActivity);
};
function renderActivity() {
  const host = $("#v-activity");
  if (!$(".act", host)) host.innerHTML = `<div class="page act"><header class="page-h"><p class="lede">What happened across the labs, newest first.</p></header><div id="act-ctl"></div><div id="act-list"></div></div>`;
  patch($("#act-ctl"), `<div class="act-ctl"><div class="seg">${[["highlights", "Highlights"], ["all", "Everything"]].map(([k, l]) => `<button class="${ACTV.mode === k ? "on" : ""}" data-act="act-mode" data-mode="${k}">${l}</button>`).join("")}</div>
    <select id="act-lab" class="sel-sm" aria-label="Lab"><option value="">All labs</option>${S.projects.map((p) => `<option value="${esc(p.id)}" ${p.id === ACTV.lab ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
    <span class="t3 small hide-phone">${ACTV.mode === "all" ? "Every event and commit; repeated notices from one session are folded." : "Research replies, verdicts, hand-offs, approvals waiting on you, errors and commits."}</span></div>
    ${ACTV.fresh ? `<button class="act-new" data-act="act-reload">${ACTV.fresh} new · show</button>` : ""}`);
  if (!ACTV.items) return patch($("#act-list"), `<p class="loading">${ACTV.err ? esc(ACTV.err) : "Loading…"}</p>`);
  const rows = [];
  for (const e of ACTV.mode === "all" ? ACTV.items : ACTV.items.filter((e) => e.kind === "commit" || !routine(e))) {
    if (e.kind === "turn" && (e.data || {}).status === "completed") continue;
    const last = rows[rows.length - 1];
    if (e.kind === "system" && last && last.kind === "system" && last.session === e.session) { last.more = (last.more || 0) + 1; continue; }
    // highlights: a session's run of messages shows once, as its latest (the report, not the narration before it)
    if (ACTV.mode !== "all" && e.kind === "assistant" && last && last.kind === "assistant" && last.session === e.session) { last.earlier = (last.earlier || 0) + 1; continue; }
    rows.push({ ...e });
  }
  const line = (e) => {
    if (e.kind === "commit") return `<div class="act-item k-commit" data-key="${esc(e.id)}"><time>${hhmm(e.t / 1000)}</time><span class="act-k">Commit</span><div class="act-b"><div class="act-ctx">${esc(e.repo)} · ${esc(String(e.author || "").split("@")[0])}</div><div class="act-text"><code>${esc(String(e.sha).slice(0, 8))}</code> ${esc(e.subject)}</div></div></div>`;
    const d = e.data || {};
    const txt = { user: d.text || "", assistant: d.text, approval: `${d.status === "pending" ? "Approval requested" : "Approval " + d.status}: ${d.title}`,
      turn: `Turn ${d.status}${d.error ? ": " + d.error : ""}`, system: d.text, error: d.text, verdict: d.text, handoff: d.text }[e.kind] || "";
    return `<div class="act-item k-${esc(e.kind)}" data-key="e${esc(e.id)}" data-act="open" data-open="${esc(e.session)}"><time title="${clock(e.ts)}">${hhmm(e.ts)}</time><span class="act-k">${KIND[e.kind] || esc(e.kind)}</span>
      <div class="act-b"><div class="act-ctx">${e.project ? labTag(e.project) + " " : ""}${esc(provShort(e))} · ${esc(e.title)}</div><div class="act-text ${e.kind === "assistant" || e.kind === "verdict" ? "serif" : ""}">${esc(plain(String(txt)).slice(0, 360))}${e.more ? ` <span class="t3">and ${e.more} more like it</span>` : ""}${e.earlier ? ` <span class="t3">(its latest of ${e.earlier + 1} updates)</span>` : ""}</div></div></div>`;
  };
  const today = new Date().toDateString(), yday = new Date(Date.now() - 86400000).toDateString();
  patch($("#act-list"), rows.map((e, k) => { const day = new Date(e.t).toDateString(), prev = k ? new Date(rows[k - 1].t).toDateString() : null;
    const label = day === today ? "Today" : day === yday ? "Yesterday" : new Date(e.t).toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
    return (day !== prev ? `<div class="act-day" data-key="d-${esc(day)}">${label}</div>` : "") + line(e); }).join("") + (rows.length ? "" : '<p class="empty">Nothing yet.</p>')
    + (ACTV.more ? `<div class="row center"><button class="btn sm" data-act="act-earlier">Load earlier</button></div>` : ""));
}
ACT["act-mode"] = (t) => { ACTV.mode = t.dataset.mode; ls.set("mc-feed", ACTV.mode); renderActivity(); };
ACT["act-reload"] = () => loadActivity();
ACT["act-earlier"] = () => loadEarlier().catch((e) => toast(e.message, true));
document.addEventListener("change", (e) => { if (e.target.id === "act-lab") { ACTV.lab = e.target.value; ls.set("sl-act-lab", ACTV.lab); ACTV.items = null; renderActivity(); loadActivity(); } });
