"use strict";
// Sessions: the agent-level work. A list (needs you, working, then each lab), an overview (since you last looked,
// approvals, handed-back steps, work in flight by lab and direction) and conversation panes (two side by side on a
// computer). Agents' text is escaped (esc / md).

const SES = { panes: ls.json("mc-panes", []), picked: new Set(), select: false, seg: "list", fresh: new Set() };
SL.panes = () => SES.panes;
const ROLE = { verify: "checker", continue: "continuation", review: "reviewer", tutor: "tutor", steward: "steward", investigation: "task", advisor: "advisor" };
const NOTHING = /^\W*nothing\W*$/i;
// Quick asks under a reviewer's composer.
const ASKS = [["next steps", "What should happen next? Give me the top three next steps, most valuable first, and say which agent should do each."],
  ["evidence check", "Go through the main claims: which are established (and how), which are only claimed or conjectured, and what would falsify each?"],
  ["next experiment", "What is the single most informative next experiment or check, and what result would change our mind?"],
  ["literature", "What prior work or known results should we check this against before trusting it?"],
  ["risks", "What's risky, wrong, or unsupported in this work right now? Be specific."],
  ["summary", "Summarize where things stand in five lines or fewer."],
  ["draft my reply", "Draft my next message to the agent: only the exact text I should send, nothing around it."]];

// ---- the view -------------------------------------------------------------------------------------
V.sessions = {
  bar() {
    return { title: "Sessions", actions: `<button class="btn ghost sm hide-phone" data-act="broadcast" title="Send one message to several agents">Message agents</button><button class="btn primary sm" data-act="new" title="New session">${icon("plus", 15)}<span class="lbl">New session</span></button>` };
  },
  enter() { if (!$("#v-sessions .sess")) buildSessions(); },
  render() { renderSessionList(); renderOverview(); for (const sid of SES.panes) renderPaneHead(sid); },
};
function buildSessions() {
  $("#v-sessions").innerHTML = `<div class="sess ${SES.panes.length ? "has-pane" : ""}">
    <div class="s-col">
      <div class="s-head"><div class="seg phone-only" role="tablist"><button data-act="seg" data-seg="list" class="on">Sessions</button><button data-act="seg" data-seg="over">Overview</button></div>
        <span class="s-count hide-phone" id="s-count"></span><span class="grow"></span><button class="btn ghost sm" data-act="select-mode" id="s-selbtn">Select</button></div>
      <div class="s-filters"><select id="f-project" aria-label="Lab"><option value="">All labs</option></select>
        <label class="check"><input type="checkbox" id="f-archived"> Archived</label></div>
      <div class="s-bulk" id="s-bulk" hidden></div>
      <div class="s-list" id="s-list"></div>
    </div>
    <div class="s-main"><div id="panes" class="panes"></div><div id="s-over" class="s-over"></div></div></div>`;
  const fp = $("#f-project");
  fp.insertAdjacentHTML("beforeend", S.projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join(""));
  fp.value = ls.get("mc-project") || "";
  fp.addEventListener("change", () => { ls.set("mc-project", fp.value); renderSessionList(); });
  const ar = $("#f-archived"); ar.checked = ls.get("sl-archived") === "1";
  ar.addEventListener("change", () => { ls.set("sl-archived", ar.checked ? "1" : "0"); boot(); });
  renderPanes();
}
function visibleSessions() {
  const p = ls.get("mc-project") || "", arch = ls.get("sl-archived") === "1";
  const gone = new Set(S.projects.filter((x) => (x.lab || {}).archived).map((x) => x.id));  // an archived lab's sessions: with Archived
  return [...S.sessions.values()].filter((s) => worksOn(s) && (!p || s.project === p) && (arch || (!s.archived && !gone.has(s.project))));
}
// One row per session: state dot, title, role, model, verdict, and the last line it wrote.
function srow(s) {
  const [dc, dt] = disp(s), w = s.watch || {}, open = SES.panes.includes(s.id);
  const meta = [ROLE[s.relation], dt, `<span class="prov ${esc(s.provider)}">${esc(provShort(s))}</span>`,
    s.relation === "review" && w.on ? `${(w.targets || []).length} chat${(w.targets || []).length > 1 ? "s" : ""}` : "",
    s.verdict ? esc(String(s.verdict).split(" (")[0]) : "", stalled(s) ? '<b class="warn-t">stalled?</b>' : ""].filter(Boolean).join(" · ");
  return `<div class="srow st-${esc(dc)} ${open ? "open" : ""} ${unread(s) ? "unread" : ""}" data-key="s-${esc(s.id)}" data-act="open" data-open="${esc(s.id)}" tabindex="0">
    ${SES.select && s.relation !== "review" ? `<span class="pick" data-act="pick"><input type="checkbox" data-pick="${esc(s.id)}" ${SES.picked.has(s.id) ? "checked" : ""} aria-label="Select"></span>` : ""}
    <span class="sdot" title="${esc(dt)}"></span>
    <span class="sr-b"><span class="sr-t">${esc(s.title)}</span><span class="sr-m">${meta}</span>${s.last ? `<span class="sr-last">${esc(plain(s.last).slice(0, 160))}</span>` : ""}</span>
    <span class="sr-when">${ago(s.updated)}</span></div>`;
}
function renderSessionList() {
  const el = $("#s-list"); if (!el) return;
  const ss = visibleSessions().sort((a, b) => b.updated - a.updated);
  const rank = (s) => s.status === "running" || s.status === "starting" ? 0 : disp(s)[0] === "bg" ? 1 : s.status === "idle" ? (unread(s) ? 2 : 3) : 4;
  const rest = ss.filter((s) => s.status !== "approval"), labs = [...new Set(rest.map((s) => s.project || ""))];
  labs.sort((a, b) => Math.min(...rest.filter((s) => (s.project || "") === a).map(rank)) - Math.min(...rest.filter((s) => (s.project || "") === b).map(rank)) || projName(a).localeCompare(projName(b)));
  const groups = [["you", "Needs you", ss.filter((s) => s.status === "approval")],
    ...labs.map((p) => [p || "none", projName(p) || "No lab", rest.filter((s) => (s.project || "") === p).sort((a, b) => rank(a) - rank(b) || b.updated - a.updated)])];
  patch(el, groups.filter(([, , l]) => l.length).map(([k, g, l]) => `<div class="s-group" data-key="g-${esc(k)}">${esc(g)} <span>${l.length}</span></div>` + l.map(srow).join("")).join("")
    || `<p class="empty">No sessions yet. <a href="#" data-act="new">Start one</a>.</p>`);
  const bulk = $("#s-bulk");
  bulk.hidden = !SES.select;
  patch(bulk, `<span class="t2">${SES.picked.size} selected</span><span class="grow"></span><button class="btn sm" data-act="review-picked" ${SES.picked.size ? "" : "disabled"}>Review</button><button class="btn sm" data-act="broadcast" ${SES.picked.size ? "" : "disabled"}>Message</button><button class="btn sm" data-act="bulk-archive" ${SES.picked.size ? "" : "disabled"}>Archive</button><button class="btn ghost sm" data-act="select-mode">Done</button>`);
  const sb = $("#s-selbtn"); if (sb) sb.hidden = SES.select;
  const nw = ss.filter((s) => s.status === "running" || s.status === "starting").length, nu = ss.filter(unread).length;
  patch($("#s-count"), `${ss.length} sessions · ${nw} working${nu ? ` · ${nu} new` : ""}`);
}
SL.onSession = (s) => {
  if (view === "sessions") { schedule("s-list", renderSessionList); schedule("s-over", renderOverview); }
  if (SES.panes.includes(s.id) && view === "sessions") schedule("ph:" + s.id, () => renderPaneHead(s.id));
  if (s.relation === "advisor") refresh("advisor");
  if (view === "labs") SL.labSessions?.();
};
SL.onApprovals = () => { if (view === "sessions") schedule("s-over", renderOverview); };

// ---- the overview: what happened, what waits on you, what's in flight --------------------------------
function summaryLine() {
  const ss = [...S.sessions.values()].filter((s) => !s.archived && s.relation !== "review" && worksOn(s));
  const w = ss.filter((s) => s.status === "running" || s.status === "starting").length, bg = ss.filter((s) => disp(s)[0] === "bg").length, a = S.approvals.length;
  const parts = [w ? `${w} ${w === 1 ? "session is" : "sessions are"} working` : "Nothing is running", bg ? `${bg} in the background` : "", a ? `${a} ${a === 1 ? "needs" : "need"} you` : "nothing needs you"].filter(Boolean);
  return parts.join(", ").replace(/, ([^,]*)$/, " and $1") + ".";
}
function renderOverview() {
  const el = $("#s-over"); if (!el || (SES.panes.length && !narrow())) return;
  if (narrow() && SES.seg !== "over") return;
  if (typeof ensureFlight === "function") ensureFlight();
  const back = typeof handedBack === "function" ? handedBack() : [];
  patch(el, `<div class="over">${recapHtml()}
    <header class="page-h"><div class="eyebrow">${esc(new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" }))}</div>
      <h1>${(() => { const h = new Date().getHours(); return h < 5 ? "Good night" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening"; })()}</h1><p class="lede">${esc(summaryLine())}</p></header>
    ${S.approvals.length ? `<section class="sec"><h2 class="sec-h"><span class="kind you">You</span>Approvals waiting<span class="count">${S.approvals.length}</span></h2>
      <div class="list">${S.approvals.map((a) => `<a href="#" class="li" data-key="ap-${esc(a.id)}" data-act="open" data-open="${esc(a.session)}"><span class="sdot st-approval"></span><span class="grow"><span class="li-t">${esc((S.sessions.get(a.session) || {}).title || a.session)}</span><span class="li-m mono">${esc(cleanCmd(a.title))}</span></span>${icon("chev", 16)}</a>`).join("")}</div></section>` : ""}
    ${back.length ? `<section class="sec"><h2 class="sec-h"><span class="kind ops">Operations</span>Handed back<span class="count">${back.length}</span></h2>
      <p class="sec-sub">Agents stopped and reported; the lab steward closes each step with its evidence.</p>
      <div class="list">${back.map(({ pid, i }) => `<a href="#" class="li" data-key="hb-${esc(i.id)}" ${i.session ? `data-act="open" data-open="${esc(i.session)}"` : `data-act="lab" data-lab="${esc(pid)}"`}><span class="ob-m">↩</span><span class="grow"><span class="li-t">${esc(i.why || firstSentence(i.text, 120))}</span><span class="li-m">${labTag(pid)} ${esc(i.question)} · step ${esc(i.id)}${i.finished ? " · " + sinceT(i.finished) : ""}</span></span>${icon("chev", 16)}</a>`).join("")}</div></section>` : ""}
    ${typeof flightHtml === "function" ? flightHtml() : ""}</div>`);
}

// ---- panes ----------------------------------------------------------------------------------------
async function openSession(sid, split) {
  if (!S.sessions.has(sid) && !cache.get(sid)) { /* fetched below */ }
  if (!cache.get(sid)?.loaded) {
    const r = await api(`/api/sessions/${sid}`);
    S.sessions.set(sid, r.session);
    cache.set(sid, { events: r.events, loaded: true });
  }
  if ((S.sessions.get(sid) || {}).relation === "advisor") return SL.openAdvisor(sid);
  if (SES.panes.includes(sid)) { /* already open */ }
  else if (split && !narrow() && SES.panes.length) SES.panes = [SES.panes[SES.panes.length - 1], sid];
  else SES.panes = [sid];
  ls.set("mc-panes", JSON.stringify(SES.panes)); markSeen(sid);
  if (view !== "sessions") go("sessions"); else if (!$("#v-sessions .sess")) buildSessions();
  $("#app").classList.add("in-session");
  renderPanes(); schedule("s-list", renderSessionList);
}
SL.openSession = (sid, split) => openSession(sid, split).catch((e) => toast(e.message, true));
function closePane(sid) {
  SES.panes = SES.panes.filter((x) => x !== sid); ls.set("mc-panes", JSON.stringify(SES.panes));
  if (!SES.panes.length) $("#app").classList.remove("in-session");
  renderPanes(); renderSessionList(); renderOverview();
}
SL.closeAllPanes = () => { for (const sid of [...SES.panes]) closePane(sid); $("#app").classList.remove("in-session"); };
// The panes open when the page was last closed come back on a computer (their transcripts fetched first).
SL.restorePanes = async () => {
  SES.panes = narrow() ? [] : SES.panes.filter((x) => S.sessions.has(x) && worksOn(S.sessions.get(x)));
  ls.set("mc-panes", JSON.stringify(SES.panes));
  for (const sid of [...SES.panes]) {
    if (cache.get(sid)?.loaded) continue;
    try { const r = await api(`/api/sessions/${sid}`); S.sessions.set(sid, r.session); cache.set(sid, { events: r.events, loaded: true }); }
    catch { SES.panes = SES.panes.filter((x) => x !== sid); }
  }
  if ($("#v-sessions .sess")) renderPanes();
};
SL.backToList = () => { $("#app").classList.remove("in-session"); };
function renderPanes() {
  const host = $("#panes"); if (!host) return;
  $(".sess")?.classList.toggle("has-pane", SES.panes.length > 0);
  $(".sess")?.classList.toggle("two", SES.panes.length > 1);
  for (const el of $$(".pane", host)) if (!SES.panes.includes(el.dataset.sid)) el.remove();
  for (const sid of SES.panes) {
    if (!cache.get(sid)?.loaded) continue;  // its transcript is still loading (restorePanes adds it)
    if (!$(`.pane[data-sid="${CSS.escape(sid)}"]`, host)) host.appendChild(makePane(sid));
    renderPaneHead(sid);
  }
  const want = SES.panes.map((sid) => $(`.pane[data-sid="${CSS.escape(sid)}"]`, host)).filter(Boolean);
  if (want.some((el, i) => host.children[i] !== el)) for (const el of want) host.appendChild(el);
  if (!SES.panes.length) renderOverview();
}
// A pane: head (patched), log (appended to, never rebuilt), composer (never redrawn; its draft is kept per session).
function makePane(sid, opts = {}) {
  const el = document.createElement("div");
  el.className = "pane" + (ls.get("mc-reading") === "1" || opts.advisor ? " reading" : "") + ((S.sessions.get(sid) || {}).relation === "tutor" ? " book" : "") + (opts.advisor ? " adv-pane" : "");
  el.dataset.sid = sid;
  el.innerHTML = `${opts.advisor ? "" : '<div class="pane-head"></div>'}<div class="log" role="log" aria-live="off"></div>
    <form class="composer"><div class="chips"></div><div class="atts"></div>
      <div class="cbox"><textarea rows="1" placeholder="${opts.advisor ? "Ask the advisor…" : "Message…"}" aria-label="Message"></textarea>
        <div class="c-row"><input type="file" multiple hidden>
          ${opts.advisor ? "" : `<button type="button" class="icon-btn attach" title="Attach files (or paste or drop them here)" aria-label="Attach files">${icon("clip", 17)}</button>`}
          <button type="button" class="icon-btn mic" title="Dictate" aria-label="Dictate" hidden>${icon("mic", 17)}</button>
          <span class="grow"></span>${opts.advisor ? "" : reasonPick('class="why sel-sm" aria-label="Why (optional)"')}
          <button type="button" class="btn danger sm stop" hidden>${icon("stop", 14)}Stop</button>
          <button class="btn primary sm send" type="submit">Send</button></div></div>
      <div class="hint"></div></form>`;
  wireComposer(el, sid, opts);
  const log = $(".log", el);
  for (const e of (cache.get(sid) || { events: [] }).events) drawEvent(sid, e, false, el);
  keepPlace(log);
  return el;
}
SL.makePane = makePane;
// A log remembers where the reader is (at the latest messages, or a place further up) and returns there whenever it
// comes back into view. A log at the latest messages stays there when it gets shorter (the keyboard) or taller.
function keepPlace(log) {
  const keep = log._keep = { bottom: true, top: 0 };
  let shown = false;
  log.addEventListener("scroll", () => {
    if (!shown || log._pin) return;
    keep.bottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80; keep.top = log.scrollTop;
  }, { passive: true });
  new ResizeObserver(() => {
    if (!log.clientHeight) { shown = false; return; }
    log.scrollTop = keep.bottom ? log.scrollHeight : keep.top;
    shown = true;
  }).observe(log);
}
// Keep a log at its latest message: once per frame however many events arrive in it.
function pinBottom(log, smooth) {
  log._pin = true; clearTimeout(log._pinT);
  if (!log._pinRaf) log._pinRaf = requestAnimationFrame(() => { log._pinRaf = 0; log.scrollTo({ top: log.scrollHeight, behavior: smooth && !calm() ? "smooth" : "auto" }); });
  log._pinT = setTimeout(() => { log._pin = false; if (log._keep && log.clientHeight) { log._keep.bottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80; log._keep.top = log.scrollTop; } }, 700);
}
function renderPaneHead(sid) {
  const el = $(`#panes .pane[data-sid="${CSS.escape(sid)}"]`); const s = S.sessions.get(sid);
  if (!el || !s) return;
  const head = $(".pane-head", el);
  const live = LIVE.has(s.status), rv = s.relation === "review", w = s.watch || {}, us = s.usage || {}, two = SES.panes.length > 1;
  const tech = [s.id, s.branch ? "branch " + s.branch : "", us.turns ? `${kfmt(us.input_tokens)} tokens in, ${kfmt(us.output_tokens)} out, ${us.turns} turns` : ""].filter(Boolean).join(" · ");
  const targets = rv ? (w.targets || []).map((t) => S.sessions.get(t)).filter(Boolean) : [];
  const wake = s.wake || [];
  if (head) patch(head, `<button class="icon-btn back" data-act="back" title="Back" aria-label="Back">${icon("back", 20)}</button>
    <div class="ph-b"><div class="ph-t" data-act="rename" title="Click to rename">${esc(s.title)}</div>
      <div class="ph-m" title="${esc(tech)}">${pill(...disp(s))}<span class="prov ${esc(s.provider)}">${esc(provShort(s))}</span><span>${esc(projName(s.project))}</span>${ROLE[s.relation] ? `<span>${ROLE[s.relation]}</span>` : ""}${wake.length ? `<span title="${esc(wake.map((r) => r.path ? "when " + r.path + " exists" : r.every ? "every " + r.every + " min" : "at " + clock(r.at)).join("; "))}">${wake.some((r) => r.every) ? "loop" : "wake-up"} ×${wake.length}</span>` : ""}${s.verdict ? `<span>verdict: ${esc(s.verdict)}</span>` : ""}</div>
      ${Object.keys(s.bg || {}).length ? `<div class="ph-m">${Object.values(s.bg).map((b) => `${esc(b.desc || "task")} <span class="t3">${ago(b.started)}</span>`).join(" · ")}</div>` : ""}
      ${rv ? `<div class="ph-m">reviewing ${targets.map((t) => `<a href="#" data-act="open" data-open="${esc(t.id)}" data-split>${esc(t.title)}</a>`).join(", ") || "—"}</div>` : ""}</div>
    <div class="ph-a">
      ${rv ? `<button class="btn sm ${w.on ? "on" : ""}" data-act="watch" data-watch="${w.on ? 0 : 1}" title="${w.on ? "New turns are shared with the reviewer; tap to stop" : "Share new turns with the reviewer and pop up its suggestions"}">${icon("eye", 15)}<span class="lbl">${w.on ? "Watching" : "Watch"}</span></button>`
      : `<button class="btn sm" data-act="review" data-review="${esc(sid)}" title="Talk this chat over with an independent reviewer">${icon("review", 15)}<span class="lbl">Review</span></button>`}
      ${s.status === "paused" ? `<button class="btn sm" data-act="sact" data-a="resume" title="Resume">${icon("play", 15)}<span class="lbl">Resume</span></button>` : live ? `<button class="btn sm" data-act="sact" data-a="pause" title="Pause">${icon("pause", 15)}<span class="lbl">Pause</span></button>` : ""}
      <button class="icon-btn ${el.classList.contains("reading") ? "on" : ""}" data-act="reading" data-reading title="Reading mode: hide tool runs and system lines" aria-label="Reading mode" aria-pressed="${el.classList.contains("reading")}">${icon("reading", 18)}</button>
      <button class="icon-btn" data-act="menu" data-menu title="More" aria-label="More">${icon("more", 18)}</button>
      ${two ? `<button class="icon-btn" data-act="close" title="Close pane" aria-label="Close pane">${icon("x", 17)}</button>` : ""}
    </div>`);
  const chips = $(".chips", el);
  patch(chips, rv ? ASKS.map(([label, text]) => `<button type="button" class="chip" data-act="ask" data-ask="${esc(text)}">${esc(label)}</button>`).join("") : "");
  composerState(el, s);
}
SL.renderPaneHead = renderPaneHead;
function composerState(el, s) {
  const send = $(".send", el), stop = $(".stop", el), hint = $(".hint", el), ta = $(".composer textarea", el);
  const live = LIVE.has(s.status), p = s.provider, rv = s.relation === "review";
  stop.hidden = !live;
  const h = s.status === "paused" ? "Paused: messages are held until you resume."
    : live && p === "codex" ? "Codex is working: your message joins the running turn."
    : live && p === "claude" ? "Claude is working: your message is queued for the end of this turn."
    : s.status === "ended" ? "Ended: sending a message reopens the session."
    : s.status === "idle" && Object.keys(s.bg || {}).length ? "Waiting on its background work; it carries on by itself when that finishes. You can still message it."
    : s.status === "idle" && (s.wake || []).length ? "Waiting for its wake-up rule; you can still message it."
    : ((S.usage || {}).blocked || {})[p] || "";
  if (hint.textContent !== h) hint.textContent = h;
  if (s.relation !== "advisor") ta.placeholder = p === "manual" ? `Message for ${s.target || "the app"}…` : rv ? "Ask the reviewer…" : "Message…";
  const at = $(".attach", el); if (at) at.hidden = p === "manual";  // a pasted prompt can't carry files
  if (!send.disabled) send.textContent = live && p === "codex" ? "Steer" : live && p !== "manual" ? "Queue" : "Send";
}
SL.composerState = composerState;
// one attachment, streamed to the session's upload folder on this PC; the message then names its path for the agent
async function uploadFile(sid, f) {
  const r = await fetch(`/api/sessions/${sid}/upload?name=${encodeURIComponent(f.name || "file")}`, { method: "POST", credentials: "same-origin",
    headers: { "X-MC": "1", "Content-Type": "application/octet-stream" }, body: f });
  return answer(r, "POST");
}
function wireComposer(el, sid, opts = {}) {
  const form = $(".composer", el), ta = $("textarea", form), dkey = "sl-draft:" + sid;
  const grow = () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, innerHeight * 0.4) + "px"; };
  ta.value = ls.get(dkey) || "";
  let dt = 0;
  ta.addEventListener("input", () => { grow(); clearTimeout(dt); dt = setTimeout(() => { if (ta.value) ls.set(dkey, ta.value); else ls.del(dkey); }, 300); });
  if (ta.value) requestAnimationFrame(grow);
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !narrow()) { e.preventDefault(); form.requestSubmit(); } });
  // attachments: the clip button, a pasted screenshot, or files dropped on the pane; at most 10 a message, 50 MB each
  const pick = $('input[type="file"]', form), atts = $(".atts", form), files = [];
  const drawAtts = () => { atts.innerHTML = files.map((f, k) => `<span class="att"><span class="nm">${esc(f.name)}</span><span class="t3">${fsize(f.size)}</span><button type="button" class="icon-btn xs" data-att-x="${k}" aria-label="Remove ${esc(f.name)}">${icon("x", 13)}</button></span>`).join(""); };
  const addFiles = (list) => {
    if (opts.advisor) return toast("The advisor reads Spider Lab's records; it takes no attachments", true);
    for (const f of list) {
      if (files.length >= 10) { toast("At most 10 files a message", true); break; }
      if (f.size > 50 * 1048576) { toast(`${f.name} is over 50 MB`, true); continue; }
      files.push(f);
    }
    drawAtts();
  };
  $(".attach", form)?.addEventListener("click", () => pick.click());
  pick.addEventListener("change", () => { addFiles([...pick.files]); pick.value = ""; });
  atts.addEventListener("click", (e) => { const x = e.target.closest("[data-att-x]"); if (x) { files.splice(+x.dataset.attX, 1); drawAtts(); } });
  ta.addEventListener("paste", (e) => {
    const fs = [...(e.clipboardData?.files || [])]; if (!fs.length) return;
    if (!e.clipboardData.types.includes("text/plain")) e.preventDefault();
    const stamp = new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
    addFiles(fs.map((f, k) => !f.name || /^image\.\w+$/.test(f.name) ? new File([f], `pasted-${stamp}${k ? "-" + k : ""}.${(f.type.split("/")[1] || "png").replace("jpeg", "jpg")}`, { type: f.type }) : f));
  });
  el.addEventListener("dragover", (e) => { if ([...(e.dataTransfer?.types || [])].includes("Files")) { e.preventDefault(); el.classList.add("dropping"); } });
  el.addEventListener("dragleave", (e) => { if (!el.contains(e.relatedTarget)) el.classList.remove("dropping"); });
  el.addEventListener("drop", (e) => { el.classList.remove("dropping"); if (e.dataTransfer?.files?.length) { e.preventDefault(); addFiles([...e.dataTransfer.files]); ta.focus(); } });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = ta.value.trim(); if (!text && !files.length) return;
    const send = $(".send", form); if (send.disabled) return;
    send.disabled = true; send.classList.add("pending");
    try {
      for (const [k, f] of files.entries()) {  // an upload that worked isn't repeated if the send fails and is retried
        if (files.length > 1 || f.size > 2e6) send.textContent = `${k + 1}/${files.length}…`;
        f._path = f._path || (await uploadFile(sid, f)).path;
      }
      ta.value = ""; grow(); ls.del(dkey);
      if (opts.advisor) await opts.send(text);
      else {
        const why = $(".why", form);
        await api(`/api/sessions/${sid}/send`, { text, files: files.map((f) => f._path), reason: (why && why.value) || undefined });
        if (why) why.value = "";
      }
      files.length = 0; drawAtts();
    } catch (err) { ta.value = text; grow(); ls.set(dkey, text); if (err.message !== "login required") toast(err.message, true); }
    finally { send.disabled = false; send.classList.remove("pending"); const s = S.sessions.get(sid); if (s) composerState(el, s); }
  });
  $(".stop", form).addEventListener("click", (e) => busy(e.currentTarget, act(() => api(`/api/sessions/${sid}/interrupt`, {}), "Stopping")).catch(() => {}));
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition, mic = $(".mic", form);
  if (SR) {
    mic.hidden = false;
    mic.addEventListener("click", () => {
      if (mic._r) return mic._r.stop();
      const r = new SR(); const base = ta.value ? ta.value.trimEnd() + " " : "";
      r.interimResults = true; r.continuous = true; r.lang = navigator.language || "en-US";
      r.onresult = (e) => { ta.value = base + [...e.results].map((x) => x[0].transcript).join(""); grow(); };
      r.onend = () => { mic._r = null; mic.classList.remove("on"); };
      r.onerror = (e) => toast(`Dictation: ${e.error}`, true);
      r.start(); mic._r = r; mic.classList.add("on");
    });
  }
}

// ---- one event into every pane showing its session -----------------------------------------------
const toolName = (n) => String(n || "").replace(/^mcp__.+?__/, "");  // an MCP tool shows its own name
function drawEvent(sid, e, live, only) {
  // most events belong to no open pane: a cheap check first (streaming text arrives several times a second)
  if (!only && !SES.panes.includes(sid) && (typeof ADV === "undefined" || ADV.conv !== sid)) return;
  for (const pane of only ? [only] : $$(`.pane[data-sid="${CSS.escape(sid)}"]`)) drawInto(pane, sid, e, live);
}
function drawInto(pane, sid, e, live) {
  const log = $(".log", pane);
  // at the latest messages, or on the way there: new output keeps it there
  const atBottom = log._pin || (log.clientHeight ? log.scrollHeight - log.scrollTop - log.clientHeight < 80 : !log._keep || log._keep.bottom);
  const d = e.data || {}; let el;
  const add = (html, cls, key) => {
    el = document.createElement("div"); if (cls) el.className = cls; if (key) el.dataset.key = key;
    el.innerHTML = html; log.appendChild(el); return el;
  };
  const s = S.sessions.get(sid) || {};
  switch (e.kind) {
    case "user": {
      if (d.via?.review) {  // a reviewer's briefing, or an automatic update while it watches
        const v = d.via, names = v.review.map((x) => esc(x.title)).join(", ");
        add(`<details><summary>${v.auto ? `Shared new turns from ${names}` : `Briefed on ${v.review.length} chat${v.review.length > 1 ? "s" : ""}: ${names}`}</summary><pre>${esc(d.text)}</pre></details>`
          + (v.question ? `<div class="q">${esc(v.question)}</div>` : ""), "brief" + (v.auto ? " auto" : ""));
        break;
      }
      const v = d.via || {}, from = v.director ? "" : v.wake ? `Wake-up rule, ${esc(v.wake)}` : v.operator ? "From the operator (Claude Code), for you"
        : v.decision ? `Your decision: ${esc(v.decision)}` : v.clarify ? `Asked to make “${esc(v.clarify)}” plain`
        : v.nudge || v.afk ? "Nudge to keep work moving" : v.queue || v.resume ? "From the work queue"
        : v.session || v.title ? `From ${esc(v.provider || "")} session “${esc(v.title || v.session)}”` : "";
      const long = (d.text || "").length > 700;
      const files = (d.files || []).length ? `<div class="att-list">${d.files.map((f) => `<span class="att" title="${esc(f.path || "")}"><span class="nm">${esc(f.name)}</span><span class="t3">${fsize(f.size || 0)}</span></span>`).join("")}</div>` : "";
      add((from ? `<div class="via">${from}</div>` : "") + (long ? `<details><summary>${esc(d.text.slice(0, 280))}… <span class="t3">(${d.text.length.toLocaleString()} characters)</span></summary>${esc(d.text.slice(280))}</details>` : esc(d.text)) + files,
        "msg user" + (d.queued ? " queued" : ""));
      if (d.queued) el.title = "queued";
      break;
    }
    case "delta": {  // streaming text: appended, never rewritten
      let b = $(`.msg.assistant.live[data-item="${CSS.escape(d.item || "x")}"]`, log);
      if (!b) { b = add("", "msg assistant live"); b.dataset.item = d.item || "x"; b.appendChild(document.createTextNode("")); }
      b.firstChild.appendData(d.text || "");
      break;
    }
    case "assistant": {
      $$(".msg.assistant.live", log).forEach((x) => x.remove());
      const rv = s.relation === "review";
      if (rv && NOTHING.test((d.text || "").trim())) { add("Nothing to flag", "sys quiet"); break; }
      add(`<div class="md">${md(d.text)}</div><div class="msg-actions">
        ${rv ? `<button data-act="sendto" data-sendto="${e.id}" title="Send this, edited if you like, to a reviewed agent">Send to agent</button><button data-act="remember" data-remember="${e.id}">Remember</button>`
        : s.relation === "advisor" ? "" : `<button data-act="remember" data-remember="${e.id}">Remember</button><button data-act="handoff" data-handoff="${e.id}">Hand off</button><button data-act="verify" data-verify="${e.id}">Verify</button>`}
        <button data-act="copy" data-copy="${e.id}">Copy</button>${d.pasted ? '<span class="t3">pasted from the app</span>' : ""}</div>`, "msg assistant" + (rv ? " rv" : ""));
      el.dataset.eid = e.id;
      break;
    }
    case "suggestion":
      add(`<div class="sg-head">Reviewer · <a href="#" data-act="open" data-open="${esc(d.reviewer)}" data-split>${esc(d.title || "")}</a></div><div class="md">${md(d.text)}</div>
        <div class="msg-actions"><button data-act="open" data-open="${esc(d.reviewer)}" data-split>Discuss</button></div>`, "suggest");
      break;
    case "reasoning":
      add(`<details><summary>Thinking</summary><div class="md">${md(d.text)}</div></details>`, "reason");
      break;
    case "tool": {
      const key = "tool-" + (d.item || e.id);
      let t = $(`[data-key="${CSS.escape(key)}"]`, log);
      if (!t) {  // consecutive tool calls fold into one run, like a terminal's scrollback
        let g = log.lastElementChild;
        if (!g || !g.classList.contains("run")) {
          g = document.createElement("details"); g.className = "run"; g.innerHTML = `<summary></summary><div class="run-body"></div>`; log.appendChild(g);
        }
        t = document.createElement("details"); t.className = "tool"; t.dataset.key = key; $(".run-body", g).appendChild(t); t._d = {};
      }
      Object.assign(t._d, Object.fromEntries(Object.entries(d).filter(([, v]) => v !== undefined && v !== null)));
      const x = t._d; const bad = x.status === "failed" || (x.exit != null && +x.exit !== 0);
      const body = x.output != null ? (x.name === "edit" || /^(Edit|Write|MultiEdit)$/.test(x.name) ? `<pre class="diff">${diffHtml(x.output)}</pre>` : `<pre>${esc(x.output)}</pre>`)
        : x.input ? `<pre>${esc(JSON.stringify(x.input, null, 2))}</pre>` : "";
      t.innerHTML = `<summary><span class="tst ${x.status === "started" ? "run" : bad ? "bad" : "ok"}"></span><span class="tname" title="${esc(x.name)}">${esc(toolName(x.name))}</span><span class="tsum">${esc(cleanCmd(x.summary || ""))}</span>${x.exit != null && +x.exit !== 0 ? `<span class="texit">exit ${esc(x.exit)}</span>` : ""}</summary>${body}`;
      runSummary(t.closest(".run"));
      el = t;
      break;
    }
    case "approval": {
      const key = "ap-" + d.id;
      let a = $(`[data-key="${CSS.escape(key)}"]`, log);
      if (!a) { a = document.createElement("div"); a.className = "approval"; a.dataset.key = key; log.appendChild(a); }
      a.innerHTML = approvalHtml(d, s); a.classList.toggle("done", d.status !== "pending");
      el = a;
      break;
    }
    case "turn":
      $$(".msg.assistant.live", log).forEach((x) => x.remove());
      add(`${d.status === "completed" ? "Turn finished" : esc(d.status || "turn ended")}${d.duration_ms ? ` · ${Math.round(d.duration_ms / 100) / 10}s` : ""}${d.error ? ` · ${esc(String(d.error).slice(0, 200))}` : ""}`,
        "sys" + (d.status === "failed" ? " err" : d.status === "completed" ? " turn-ok" : ""));
      break;
    case "handoff":
      if (d.prompt) {
        add(`<strong>Paste into ${esc(d.target || "the app")}</strong><pre>${esc(d.prompt)}</pre>
          <div class="row"><button class="btn sm primary" data-act="copytext">Copy prompt</button><span class="t3">${d.prompt.length.toLocaleString()} characters</span></div>
          <textarea rows="4" placeholder="Paste the reply here"></textarea><div><button class="btn sm" data-act="paste" data-paste="${esc(sid)}">File the reply</button></div>`, "handoff");
        el._prompt = d.prompt;
      } else add(`${esc(d.text || "handed over")} ${d.to ? `<a href="#" data-act="open" data-open="${esc(d.to)}">open</a>` : ""}`, "sys");
      break;
    case "verdict":
      add(`<span class="vd ${d.verdict === "confirmed" ? "ok" : d.verdict === "inconclusive" ? "warn" : "bad"}">${esc(d.verdict || "verdict")}</span> ${esc(d.text)} <a href="#" data-act="open" data-open="${esc(d.verifier)}">open</a>`, "verdict");
      break;
    case "error": add(esc(d.text), "sys err"); break;
    case "system": add(esc(d.text) + (d.link ? ` <a href="#" data-act="open" data-open="${esc(d.link)}">open</a>` : ""), "sys"); break;
    default: return;
  }
  if (live && atBottom) {
    if (log.clientHeight) pinBottom(log, e.kind !== "delta");
    else if (log._keep) log._keep.bottom = true;  // hidden: it opens at the latest messages
  }
}
function runSummary(g) {
  if (!g) return;
  const ts = $$(".tool", g).map((t) => t._d || {});
  const fail = ts.filter((x) => x.status === "failed" || (x.exit != null && +x.exit !== 0)).length, running = ts.some((x) => x.status === "started");
  const kinds = {};
  for (const x of ts) {
    const n = toolName(x.name);
    const k = /^(shell|bash|powershell|command|exec)/i.test(n) ? "cmd" : /edit|write|patch/i.test(n) ? "edit"
      : /read|grep|glob|search|ls|fetch|web/i.test(n) ? "read" : (n || "tool").toLowerCase();
    kinds[k] = (kinds[k] || 0) + 1;
  }
  const last = ts[ts.length - 1] || {};
  $("summary", g).innerHTML = `<span class="tst ${running ? "run" : fail ? "bad" : "ok"}"></span><span class="run-n">${ts.length} step${ts.length > 1 ? "s" : ""}</span>
    <span class="run-k">${Object.entries(kinds).map(([k, n]) => `${n} ${esc(k)}`).join(" · ")}${fail ? ` · <span class="bad-t">${fail} failed</span>` : ""}</span><span class="tsum">${esc(cleanCmd(last.summary || ""))}</span>`;
  g.classList.toggle("has-fail", !!fail); g.classList.toggle("is-running", running);
}
function approvalHtml(d, s) {
  const det = d.detail || {};
  const what = det.command ? `<pre>${esc(cleanCmd(det.command))}</pre>${det.cwd ? `<div class="t3 small">in ${esc(det.cwd)}</div>` : ""}`
    : det.input ? `<pre>${esc(JSON.stringify(det.input, null, 2))}</pre>` : det.questions ? det.questions.map((q) => `<p><strong>${esc(q.header || "")}</strong> ${esc(q.question || q)}</p><div class="row wrap">${(q.options || []).map((o) => `<button class="btn sm" data-act="answer" data-answer="${esc(d.id)}" data-v="${esc(o.label || o)}">${esc(o.label || o)}</button>`).join("")}</div>`).join("") : "";
  const reason = det.reason ? `<div class="small">${esc(det.reason)}</div>` : "";
  if (d.status !== "pending") return `<div class="small ap-done"><span class="tst ${d.status === "approved" || d.status === "answered" ? "ok" : "bad"}"></span> ${esc(d.status)} · <code>${esc(det.command ? cleanCmd(det.command) : d.title)}</code>${d.answer ? ` · ${esc(d.answer)}` : ""}</div>`;
  if (d.kind === "question") {
    return `<div class="ap-t">${esc(d.title)}</div>${what}<div class="row"><input class="grow" placeholder="Your answer" data-answer-text>
      <button class="btn sm primary" data-act="answer" data-answer="${esc(d.id)}">Answer</button></div>`;
  }
  const sessionOk = !(det.tool === "Bash" || d.kind === "command");
  return `<div class="ap-t">${esc(det.command ? "Run a command" : d.title)} <span class="t3">${esc(det.agent || s.provider || "")} asks</span></div>${reason}${what}
    <div class="row wrap"><button class="btn sm primary" data-act="decide" data-decide="${esc(d.id)}" data-v="accept">Approve</button>
    ${sessionOk ? `<button class="btn sm" data-act="decide" data-decide="${esc(d.id)}" data-v="acceptForSession">Allow for this session</button>` : ""}
    <button class="btn sm" data-act="decide" data-decide="${esc(d.id)}" data-v="decline">Decline</button>
    <input class="grow" placeholder="Note for the agent (optional)" data-note></div>`;
}

// ---- reviewer pop-ups ---------------------------------------------------------------------------
function popSuggestion(m) {
  notify(`Reviewer: ${m.title || ""}`, plain(m.text).slice(0, 160), m.reviewer);
  const host = $("#pops"); const el = document.createElement("div"); el.className = "pop";
  el.innerHTML = `<div class="pop-head"><span class="kind agents">Reviewer</span><span class="grow ell">${esc(m.title || "")}</span><button class="icon-btn xs" data-x aria-label="Dismiss">${icon("x", 14)}</button></div>
    <div class="pop-body md">${md(m.text)}</div><div class="row wrap"><button class="btn sm primary" data-act="open" data-open="${esc(m.reviewer)}" data-split>Discuss</button>
    ${(m.sessions || []).slice(0, 2).map((t) => `<button class="btn sm" data-act="open" data-open="${esc(t)}">Open ${esc(((S.sessions.get(t) || {}).title || "chat").slice(0, 24))}</button>`).join("")}</div>`;
  el.addEventListener("click", (e) => { if (e.target.closest("[data-x],[data-open]")) el.remove(); });
  host.prepend(el); while (host.children.length > (narrow() ? 1 : 3)) host.lastChild.remove();
  setTimeout(() => el.classList.add("gone"), 30000); setTimeout(() => el.remove(), 30400);
}

// ---- since you last looked ---------------------------------------------------------------------
// After more than two hours with the page closed or hidden, a recap of what happened meanwhile: replies, verdicts, the
// steward's launches, commits and errors. Shown at the top of Labs and of the Sessions overview until dismissed.
let RECAP = null;
const LOOK_GAP = 2 * 3600;
function markLook() { ls.set("mc-lastlook", String(Date.now() / 1000)); }
function checkReturn() {
  const last = +ls.get("mc-lastlook") || 0, now = Date.now() / 1000;
  if (last && now - last > LOOK_GAP) { ls.set("mc-recap", JSON.stringify({ since: last, until: now })); loadRecap(); }
  markLook();
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") checkReturn(); else markLook(); });
window.addEventListener("pagehide", markLook);
setInterval(() => { if (document.visibilityState === "visible") markLook(); }, 60000);
async function loadRecap() {
  const r = ls.json("mc-recap", null);
  if (!r) { RECAP = null; return; }
  try {
    const f = await api("/api/feed?limit=400");
    const ev = f.events.filter((e) => e.ts >= r.since && e.ts <= r.until + 120).sort((a, b) => b.ts - a.ts);
    const latest = new Map();
    for (const e of ev) if (e.kind === "assistant" && S.sessions.has(e.session) && plain(String((e.data || {}).text || "")).length >= 140 && !latest.has(e.session)) latest.set(e.session, e);
    RECAP = { ...r, replies: [...latest.values()], verdicts: ev.filter((e) => e.kind === "verdict"), errors: ev.filter((e) => e.kind === "error"),
      nudges: ev.filter((e) => e.kind === "user" && (((e.data || {}).via || {}).nudge || ((e.data || {}).via || {}).afk)).length,
      launched: ev.filter((e) => e.kind === "system" && /^(The steward started |Started from the work queue)/.test(String((e.data || {}).text || ""))),
      commits: (f.commits || []).filter((c) => Date.parse(c.date) / 1000 >= r.since).length };
  } catch { RECAP = null; return; }
  refresh("sessions"); refresh("labs");
}
function recapHtml() {
  const r = RECAP; if (!r) return "";
  const hrs = (r.until - r.since) / 3600, dur = hrs >= 1 ? `${Math.floor(hrs)} h ${Math.round((hrs % 1) * 60)} min` : `${Math.round(hrs * 60)} min`;
  const decisions = typeof labDecisionCount === "function" ? labDecisionCount() : 0;
  const facts = [`${r.replies.length} session${r.replies.length === 1 ? "" : "s"} reported progress`, r.verdicts.length ? `${r.verdicts.length} verdict${r.verdicts.length > 1 ? "s" : ""}` : "",
    r.commits ? `${r.commits} commit${r.commits > 1 ? "s" : ""}` : "", r.errors.length ? `${r.errors.length} error${r.errors.length > 1 ? "s" : ""}` : "",
    r.nudges ? `${r.nudges} nudge${r.nudges > 1 ? "s" : ""} to keep work moving` : "", (r.launched || []).length ? `${r.launched.length} started by the steward` : "", decisions ? `${decisions} decision${decisions > 1 ? "s" : ""} waiting` : ""].filter(Boolean).join(" · ");
  const title = (sid) => esc((S.sessions.get(sid) || {}).title || sid);
  return `<section class="recap" data-key="recap"><div class="recap-h"><span class="eyebrow">Since you last looked · ${dur}</span><span class="grow"></span><button class="btn ghost sm" data-act="recap-x">Dismiss</button></div>
    <p class="recap-facts">${facts || "Nothing happened."}</p>
    <details class="recap-more"><summary>What happened</summary>
    ${r.replies.slice(0, 5).map((e) => `<a href="#" class="recap-i" data-act="open" data-open="${esc(e.session)}"><b>${title(e.session)}</b> ${esc(plain(String(e.data.text)).slice(0, 180))}</a>`).join("")}
    ${(r.launched || []).slice(0, 4).map((e) => `<div class="recap-i"><b>Started</b> ${esc(String(e.data.text || "").replace(/^(The steward started |Started from the work queue[^:]*: )/, ""))}</div>`).join("")}
    ${r.verdicts.slice(0, 4).map((e) => `<a href="#" class="recap-i" data-act="open" data-open="${esc(e.session)}"><b>Verdict</b> ${esc(String(e.data.text || "").slice(0, 160))}</a>`).join("")}
    ${r.errors.slice(0, 3).map((e) => `<a href="#" class="recap-i bad" data-act="open" data-open="${esc(e.session)}"><b>${title(e.session)}</b> ${esc(String(e.data.text || "").slice(0, 160))}</a>`).join("")}</details></section>`;
}
ACT["recap-x"] = () => { ls.set("mc-recap", ""); RECAP = null; refresh("sessions"); refresh("labs"); };
checkReturn();
loadRecap();

// ---- actions --------------------------------------------------------------------------------------
const paneOf = (t) => t.closest(".pane");
const sidOf = (t) => paneOf(t)?.dataset.sid;
ACT.open = (t) => { closeDialog(); return openSession(t.dataset.open, t.dataset.split !== undefined).catch((e) => toast(e.message, true)); };
ACT.back = () => { $("#app").classList.remove("in-session"); if (narrow()) { SES.panes = []; ls.set("mc-panes", "[]"); renderPanes(); renderSessionList(); } };
ACT.close = (t) => closePane(sidOf(t));
ACT.menu = (t) => menuDialog(sidOf(t));
ACT.new = () => newSessionDialog();
ACT.seg = (t) => { SES.seg = t.dataset.seg; $(".sess").classList.toggle("seg-over", SES.seg === "over"); $$(".seg [data-seg]").forEach((b) => b.classList.toggle("on", b === t)); renderOverview(); };
ACT["select-mode"] = () => { SES.select = !SES.select; if (!SES.select) SES.picked.clear(); renderSessionList(); };
ACT.pick = (t, ev) => { ev.stopPropagation(); const cb = $("input", t); if (ev.target !== cb) cb.checked = !cb.checked; cb.checked ? SES.picked.add(cb.dataset.pick) : SES.picked.delete(cb.dataset.pick); renderSessionList(); return undefined; };
ACT["review-picked"] = () => reviewDialog([...SES.picked]);
ACT.broadcast = () => broadcastDialog([...SES.picked]);
ACT["bulk-archive"] = async () => {
  if (!confirm(`Archive ${SES.picked.size} sessions? They stay findable under "Archived".`)) return;
  await Promise.allSettled([...SES.picked].map((id) => api(`/api/sessions/${id}/archive`, {}))); toast(`Archived ${SES.picked.size}`);
  SES.picked.clear(); SES.select = false; boot();
};
ACT.review = (t) => reviewDialog([t.dataset.review]);
ACT.rename = (t) => startRename(t, sidOf(t));
ACT.reading = (t) => {
  const pane = paneOf(t), on = !pane.classList.contains("reading");
  $$("#panes .pane").forEach((x) => x.classList.toggle("reading", on));
  ls.set("mc-reading", on ? "1" : "0"); SES.panes.forEach(renderPaneHead);
};
ACT.watch = (t) => act(() => api(`/api/sessions/${sidOf(t)}/watch`, { on: t.dataset.watch === "1" }), t.dataset.watch === "1" ? "Watching" : "Stopped watching");
ACT.ask = (t) => act(() => api(`/api/sessions/${sidOf(t)}/send`, { text: t.dataset.ask }));
ACT.sact = (t) => act(() => api(`/api/sessions/${sidOf(t)}/${t.dataset.a}`, {}));
ACT.sendto = (t) => sendToDialog(sidOf(t), t.dataset.sendto);
ACT.path = (t) => {
  if (t.closest("#v-labs, [data-labdlg]")) return SL.labPath?.(t);
  return fileDialog(sidOf(t) || $("#panes .pane:last-child")?.dataset.sid, t.dataset.path);
};
ACT.decide = (t) => { const card = t.closest(".approval"); const note = card ? ($("[data-note]", card) || {}).value || "" : "";
  return act(() => api(`/api/approvals/${t.dataset.decide}`, { decision: t.dataset.v, answer: note })); };
ACT.answer = (t) => {
  const card = t.closest(".approval"); const v = t.dataset.v || ($("[data-answer-text]", card) || {}).value || "";
  if (!v) return toast("Write an answer first", true);
  return act(() => api(`/api/approvals/${t.dataset.answer}`, { decision: "answer", answer: v }));
};
ACT.remember = (t) => rememberDialog(sidOf(t), t.dataset.remember);
ACT.handoff = (t) => handoffDialog(sidOf(t), t.dataset.handoff);
ACT.verify = (t) => verifyDialog(sidOf(t), t.dataset.verify);
ACT.copy = (t) => { const e = cache.get(sidOf(t)).events.find((x) => x.id === +t.dataset.copy); return copy(e?.data.text || ""); };
ACT.copytext = (t) => copy(t.closest(".handoff")._prompt);
ACT.paste = (t) => {
  const box = $("textarea", t.closest(".handoff")); const text = box.value.trim();
  if (!text) return toast("Paste the reply first", true);
  return act(() => api(`/api/sessions/${t.dataset.paste}/paste`, { text }), "Reply filed").then(() => { box.value = ""; });
};
// Click a session's title to rename it in place.
function startRename(titleEl, sid) {
  const s = S.sessions.get(sid); if (!s || titleEl.isContentEditable) return;
  titleEl.textContent = s.title; try { titleEl.contentEditable = "plaintext-only"; } catch { titleEl.contentEditable = "true"; } titleEl.classList.add("editing"); titleEl.focus();
  getSelection().selectAllChildren(titleEl);
  const done = async (save) => {
    titleEl.contentEditable = "false"; titleEl.classList.remove("editing");
    const t = titleEl.textContent.trim();
    if (save && t && t !== s.title) await act(() => api(`/api/sessions/${sid}/rename`, { title: t }), "Renamed").catch(() => {});
    const head = titleEl.closest(".pane-head"); if (head) head._html = undefined;
    renderPaneHead(sid);
  };
  titleEl.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); titleEl.onblur = null; done(true); } else if (e.key === "Escape") { titleEl.onblur = null; done(false); } };
  titleEl.onblur = () => done(true);
}

// ---- dialogs --------------------------------------------------------------------------------------
function agentFields(prefix, def = {}) {
  const P = S.providers;
  const opt = (v, sel) => `<option ${v === sel ? "selected" : ""}>${esc(v)}</option>`;
  const codexModels = (P.codex?.model_info || []).map((m) => `<option value="${esc(m.id)}" ${m.id === def.model ? "selected" : ""}>${esc(m.name)} · ${esc(m.description)}</option>`).join("")
    || (P.codex?.models || []).map((m) => opt(m, def.model)).join("");
  const pick = (name, label, sub, ok) => `<label class="choice"><input type="radio" name="${prefix}provider" value="${name}" ${def.provider === name ? "checked" : ""} ${ok ? "" : "disabled"}><span><strong>${label}</strong><span class="t3">${esc(sub)}</span></span></label>`;
  return `<div class="choices">
      ${pick("claude", "Claude", P.claude?.ok ? "Claude Code, your Claude plan" : P.claude?.detail, P.claude?.ok)}
      ${pick("codex", "Codex / ChatGPT models", P.codex?.ok ? (P.codex.detail || "your ChatGPT plan") : P.codex?.detail, P.codex?.ok)}
      ${pick("manual", "Another app", "copy a prompt, paste the reply", true)}
    </div>
    <div class="row wrap" data-for="claude"><label class="field">Model <select name="${prefix}claude_model">${(P.claude?.models || ["default"]).map((m) => opt(m, def.model)).join("")}</select></label>
      <label class="field">Approvals <select name="${prefix}claude_mode"><option value="auto">auto: Claude Code reviews each action, asks when needed</option><option value="default">ask before edits and commands</option><option value="acceptEdits">edits allowed, ask before commands</option><option value="plan">plan only, no changes</option></select></label></div>
    <div class="row wrap" data-for="codex"><label class="field grow">Model <select name="${prefix}codex_model">${codexModels || "<option value=''>default</option>"}</select></label>
      <label class="field">Sandbox <select name="${prefix}codex_mode"><option>workspace-write</option><option>read-only</option></select></label></div>
    <div class="row wrap" data-for="manual"><label class="field">App <select name="${prefix}target">${(P.manual?.targets || ["ChatGPT app"]).map((t) => opt(t)).join("")}</select></label></div>`;
}
function wireAgentFields(root, prefix) {
  const sync = () => {
    const v = ($(`input[name="${prefix}provider"]:checked`, root) || {}).value;
    $$("[data-for]", root).forEach((el) => { el.hidden = el.dataset.for !== v; });
  };
  $$(`input[name="${prefix}provider"]`, root).forEach((r) => r.addEventListener("change", sync)); sync();
}
function readAgent(root, prefix) {
  const f = (n) => ($(`[name="${prefix}${n}"]`, root) || {}).value;
  const provider = ($(`input[name="${prefix}provider"]:checked`, root) || {}).value;
  if (!provider) throw new Error("choose an agent");
  return { provider, model: provider === "claude" ? f("claude_model") : provider === "codex" ? f("codex_model") : null,
    mode: provider === "claude" ? f("claude_mode") : provider === "codex" ? f("codex_mode") : null, target: provider === "manual" ? f("target") : null };
}
// a dialog's submit button waits visibly; a failure leaves the dialog open
function submitting(form, fn) {
  form.onsubmit = async (e) => {
    e.preventDefault();
    const b = $("button[type=submit], button:not([type])", form);
    try { await busy(b, fn(e)); } catch (err) { if (err && err.message && err.message !== "login required") toast(err.message, true); }
  };
}
// Research launch templates: built in, plus the director's own (kept in this browser).
const TEMPLATES = [
  ["literature check", "Survey prior work on: <topic>\n\nList the 5-10 most relevant papers or known results with links, what each establishes, and how it bears on our claim. Mark what you verified against the source versus recalled."],
  ["reproduce a result", "Independently reproduce: <result>\n\nRe-run it from scratch in this repository. Report the exact commands, the outputs, and any discrepancy with what was claimed. Don't fix anything; report."],
  ["proof check", "Check the proof in <file> line by line. List every unjustified step, every gap and every hidden assumption, with line references. Don't repair it; report, and end with whether the main claim stands."],
  ["experiment plan", "Design the next experiment for: <question>\n\nGive the hypothesis, the result that would falsify it, the exact procedure, the compute budget, and what we do with each outcome. Don't run anything yet."],
  ["status packet", "Write a one-page status packet for this project: what is established (with the evidence), what is open, what is next, and the main risks. Cite files and commits."]];
const myTemplates = () => ls.json("mc-templates", []);
function newSessionDialog(pre = {}) {
  const proj = pre.project ?? (ls.get("mc-project") || (typeof LAB !== "undefined" && LAB.cur) || S.projects[0]?.id || "");
  const firstOk = ["claude", "codex"].find((p) => S.providers[p]?.ok) || "manual";
  const root = dialog("New session", `<p class="small"><a href="#" id="to-adopt">Or bring in a Claude Code chat that's already on this computer</a></p><form class="stack" id="ns">
    ${agentFields("n_", { provider: pre.provider || firstOk })}
    <div class="row wrap"><label class="field">Lab <select name="project"><option value="">no project</option>${S.projects.map((p) => `<option value="${esc(p.id)}" ${p.id === proj ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
      <label class="field">Repository <select name="repo"></select></label></div>
    <div class="row wrap tpls">${[...TEMPLATES, ...myTemplates()].map(([n, txt], i) => `<button type="button" class="chip" data-tpl-i="${i}" title="${esc(txt.slice(0, 160))}">${esc(n)}</button>`).join("")}<a href="#" class="small" data-tpl-save>Save as template</a></div>
    <textarea name="prompt" rows="6" placeholder="What should this session do?" required>${esc(pre.prompt || "")}</textarea>
    <input name="title" placeholder="Title (optional)">
    <div class="row"><button class="btn primary" type="submit">Start</button></div></form>`);
  wireAgentFields(root, "n_");
  $("#to-adopt", root).addEventListener("click", (e) => { e.preventDefault(); adoptDialog(); });
  root.addEventListener("click", (e) => {
    const b = e.target.closest("[data-tpl-i],[data-tpl-save]"); if (!b) return; e.preventDefault();
    const ta = $('[name="prompt"]', root);
    if (b.dataset.tplI !== undefined) {
      ta.value = [...TEMPLATES, ...myTemplates()][+b.dataset.tplI][1]; ta.focus();
      const at = ta.value.indexOf("<"); if (at >= 0) ta.setSelectionRange(at, ta.value.indexOf(">", at) + 1);
    } else {
      if (!ta.value.trim()) return toast("Write the prompt first", true);
      const name = prompt("Template name"); if (!name) return;
      ls.set("mc-templates", JSON.stringify([...myTemplates().filter(([n]) => n !== name), [name, ta.value]])); toast("Template saved");
    }
  });
  const repoSel = $('[name="repo"]', root), projSel = $('[name="project"]', root);
  const fillRepos = () => {
    const p = S.projects.find((x) => x.id === projSel.value);
    repoSel.innerHTML = (p?.repos || []).map((r) => `<option ${r === p.default_repo ? "selected" : ""}>${esc(r)}</option>`).join("") + `<option value="">no repository</option>`;
  };
  projSel.addEventListener("change", fillRepos); fillRepos();
  submitting($("#ns"), async (e) => {
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const a = readAgent(root, "n_");
    const r = await api("/api/sessions", { ...a, project: fd.project, repo: fd.repo || null, prompt: fd.prompt, title: fd.title });
    closeDialog(); SL.openSession(r.session.id);
  });
}
SL.newSessionDialog = newSessionDialog;
async function adoptDialog() {
  const root = dialog("Bring in a Claude Code chat", `<p class="small t2">These are the Claude Code chats stored on the computer Spider Lab runs on. Adopting one shows its history here; your next message continues the same session, in the same folder.</p>
    <input id="ad-q" placeholder="Search titles and folders"><div id="ad-list" class="list small t2">Loading…</div>`);
  let items = [];
  try { items = (await api("/api/claude/local")).sessions; } catch (e) { $("#ad-list").textContent = e.message; return; }
  const draw = () => {
    const q = $("#ad-q").value.toLowerCase();
    const list = items.filter((i) => !q || `${i.title} ${i.cwd} ${i.first_prompt}`.toLowerCase().includes(q)).slice(0, 80);
    $("#ad-list").innerHTML = list.map((i) => `<div class="li ${i.adopted ? "dim" : ""}" data-adopt="${esc(i.id)}"><span class="grow"><span class="li-t">${esc(i.title)}</span>
      <span class="li-m">${i.adopted ? "already in Spider Lab · " : ""}${i.recent ? "changed in the last 10 min · " : ""}${esc(i.cwd || "")}${i.size ? ` · ${(i.size / 1e6).toFixed(1)} MB` : ""}</span></span><span class="t3">${ago(i.modified)}</span></div>`).join("") || '<p class="empty">No chats found.</p>';
  };
  $("#ad-q").addEventListener("input", draw); draw();
  $("#ad-list").addEventListener("click", (e) => {
    const row = e.target.closest("[data-adopt]"); if (!row) return;
    const i = items.find((x) => x.id === row.dataset.adopt); if (!i || i.adopted) return;
    const r2 = dialog(`Adopt “${i.title}”`, `<form class="stack" id="ad">
      <dl class="kv small"><dt>Folder</dt><dd>${esc(i.cwd || "")}</dd><dt>Last change</dt><dd>${ago(i.modified)} ago</dd><dt>Session</dt><dd><code>${esc(i.id)}</code></dd></dl>
      <div class="row wrap"><label class="field">Lab <select name="project"><option value="">no project</option>${S.projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</select></label>
        <label class="field">Approvals <select name="mode"><option value="auto">auto, as in Claude Code</option><option value="default">ask before edits and commands</option><option value="acceptEdits">edits allowed, ask before commands</option><option value="plan">plan only</option></select></label></div>
      <input name="title" value="${esc(i.title)}">
      <p class="small">Close this chat in Claude Code first (and its Remote Control connection). Two programs must not continue the same session at once.</p>
      ${i.recent ? `<label class="check small"><input type="checkbox" name="closed" required> It changed ${ago(i.modified)} ago. I've closed it in Claude Code.</label>` : ""}
      <div class="row"><button class="btn primary" type="submit">Adopt</button></div></form>`);
    const guess = S.projects.find((p) => (i.title + " " + i.cwd).toLowerCase().includes(p.id) || (p.repos || []).some((r) => (i.cwd || "").toLowerCase().includes(r.toLowerCase())));
    if (guess) $('[name="project"]', r2).value = guess.id;
    submitting($("#ad"), async (ev) => {
      const fd = Object.fromEntries(new FormData(ev.target).entries());
      const r = await api("/api/claude/adopt", { ref: i.id, project: fd.project, title: fd.title, mode: fd.mode }); toast("Adopted");
      closeDialog(); SL.openSession(r.session.id);
    });
  });
}
function reviewDialog(pre = [], question = "") {
  const cands = [...S.sessions.values()].filter((s) => s.relation !== "review" && worksOn(s) && !s.archived).sort((a, b) => b.updated - a.updated);
  const first = S.providers.codex?.ok ? "codex" : S.providers.claude?.ok ? "claude" : "manual";
  const root = dialog("Review with a chat agent", `<form class="stack" id="rv">
    <p class="small t2">A read-only agent gets these chats' recent transcripts and talks them over with you: what's solid, what's off, what to do next. It never changes anything. Its drafts go to an agent only when you press <em>Send to agent</em>.</p>
    <div class="picklist">${cands.map((s) => `<label class="pickrow"><input type="checkbox" name="t" value="${esc(s.id)}" ${pre.includes(s.id) ? "checked" : ""}>
      <span class="sdot st-${esc(disp(s)[0])}"></span><span class="grow ell">${esc(s.title)}</span><span class="t3">${esc(provShort(s))} · ${ago(s.updated)}</span></label>`).join("") || '<p class="empty">No sessions to review.</p>'}</div>
    <div class="label">Reviewer</div>
    ${agentFields("r_", { provider: first })}
    <label class="check small"><input type="checkbox" name="watch" checked> Watch: read every new turn and pop up a suggestion when something matters</label>
    <textarea name="q" rows="3" placeholder="What do you want to talk about? Leave empty for a read of where things stand and the next steps.">${esc(question)}</textarea>
    <div class="row"><button class="btn primary" type="submit">Start review</button></div></form>`);
  wireAgentFields(root, "r_");
  $$('[name="r_claude_mode"], [name="r_codex_mode"]', root).forEach((x) => { x.closest("label").hidden = true; });  // reviewers are always read-only
  submitting($("#rv"), async () => {
    const ids = $$('input[name="t"]:checked', root).map((x) => x.value);
    if (!ids.length) throw new Error("Pick at least one chat");
    const a = readAgent(root, "r_");
    const r = await api("/api/review", { sessions: ids, provider: a.provider, model: a.model, watch: $('[name="watch"]', root).checked, question: $('[name="q"]', root).value });
    closeDialog(); SES.picked.clear(); SES.select = false;
    if (ids.length === 1 && !narrow() && !SES.panes.includes(ids[0])) await openSession(ids[0]);
    SL.openSession(r.session, true);
  });
}
SL.reviewDialog = reviewDialog;
const BROADCASTS = [["status check", "Status check: in five lines or fewer, where are you, what's blocking you, and what's next?"],
  ["checkpoint", "Checkpoint: commit or save your work now, note exactly where you stopped, then carry on."],
  ["wrap up", "Wrap up: finish the step you're on, commit, write a short handoff note (what's done, what's next, what's risky), then stop."]];
function broadcastDialog(pre = []) {
  const cands = [...S.sessions.values()].filter((s) => !s.archived && worksOn(s) && s.status !== "ended" && s.provider !== "manual").sort((a, b) => b.updated - a.updated);
  const on = new Set(pre.length ? pre : cands.filter((s) => s.relation !== "review").map((s) => s.id));
  const root = dialog("Message several agents", `<form class="stack" id="bc">
    <p class="small t2">The same message goes to each chosen session as yours. A busy Claude session gets it when its turn ends; Codex takes it mid-turn.</p>
    <div class="row small"><span class="t3">Select</span><a href="#" data-sel="all">all</a><a href="#" data-sel="none">none</a><a href="#" data-sel="ready">ready only</a></div>
    <div class="picklist">${cands.map((s) => `<label class="pickrow"><input type="checkbox" name="t" value="${esc(s.id)}" data-st="${esc(s.status)}" ${on.has(s.id) ? "checked" : ""}>
      <span class="sdot st-${esc(disp(s)[0])}"></span><span class="grow ell">${esc(s.title)}</span><span class="t3">${esc(disp(s)[1])}</span></label>`).join("") || '<p class="empty">No agents to message.</p>'}</div>
    <div class="row wrap">${BROADCASTS.map(([l, t]) => `<button type="button" class="chip" data-tpl="${esc(t)}">${esc(l)}</button>`).join("")}</div>
    <textarea name="text" rows="5" placeholder="Your message to every chosen agent" required></textarea>
    <div class="row"><button class="btn primary" type="submit">Send to <span id="bc-n">0</span></button></div></form>`);
  const count = () => { $("#bc-n").textContent = `${$$('input[name="t"]:checked', root).length} agents`; };
  root.addEventListener("change", count); count();
  root.addEventListener("click", (e) => {
    const a = e.target.closest("[data-sel],[data-tpl]"); if (!a) return; e.preventDefault();
    if (a.dataset.tpl) { $('[name="text"]', root).value = a.dataset.tpl; return; }
    $$('input[name="t"]', root).forEach((x) => { x.checked = a.dataset.sel === "all" || (a.dataset.sel === "ready" && x.dataset.st === "idle"); }); count();
  });
  submitting($("#bc"), async () => {
    const ids = $$('input[name="t"]:checked', root).map((x) => x.value), text = $('[name="text"]', root).value.trim();
    if (!ids.length || !text) throw new Error("Pick agents and write a message");
    const res = await Promise.allSettled(ids.map((id) => api(`/api/sessions/${id}/send`, { text })));
    const bad = res.filter((r) => r.status === "rejected");
    toast(bad.length ? `Sent to ${ids.length - bad.length}; ${bad.length} failed: ${bad[0].reason.message}` : `Sent to ${ids.length} agents`, !!bad.length);
    closeDialog(); SES.picked.clear(); SES.select = false; renderSessionList();
  });
}
function sendToDialog(rid, eid) {
  const r = S.sessions.get(rid); const e = cache.get(rid).events.find((x) => x.id === +eid);
  const targets = ((r.watch || {}).targets || []).map((t) => S.sessions.get(t)).filter(Boolean);
  if (!targets.length) return toast("This reviewer has no chat to send to", true);
  const text = (e?.data.text || "").trim().replace(/^```\w*\n([\s\S]*?)\n```$/, "$1");
  const root = dialog("Send to agent", `<form class="stack" id="st">
    ${targets.map((t, i) => `<label class="pickrow"><input type="radio" name="to" value="${esc(t.id)}" ${i === 0 ? "checked" : ""}><span class="grow ell">${esc(t.title)}</span><span class="t3">${esc(provShort(t))} · ${esc(STATUS[t.status] || t.status)}</span></label>`).join("")}
    <textarea name="text" rows="10">${esc(text)}</textarea>
    <p class="small t3">Sent as your message, marked as coming from the reviewer. Edit it first if you like.</p>
    <div class="row"><button class="btn primary" type="submit">Send</button></div></form>`);
  submitting($("#st"), async () => {
    const to = $('input[name="to"]:checked', root).value, body = $('[name="text"]', root).value.trim();
    if (!body) throw new Error("Nothing to send");
    await api(`/api/sessions/${to}/send`, { text: body, via: { session: rid, title: r.title, provider: "reviewer" } }); toast("Sent");
    closeDialog(); SL.openSession(to, true);
  });
}
function wakeDialog(sid) {
  const s = S.sessions.get(sid), rules = s.wake || [];
  const when = (r) => r.path ? `when ${r.path} exists` : r.every ? `every ${r.every} min (next ${clock(r.at)}${r.fired ? `, sent ${r.fired}×` : ""})` : `at ${clock(r.at)}`;
  const root = dialog("Wake-up rule", `<form class="stack" id="wk">
    <p class="small t2">Send this session a message when a file appears (a long job's done-marker), after a delay, or every N minutes to keep an autonomous research loop going. A rule waits while the agent is mid-turn, and survives restarts.</p>
    ${rules.length ? `<div class="picklist">${rules.map((r) => `<div class="pickrow"><span class="grow">${esc(when(r))}: “${esc(r.text)}”</span><button type="button" class="btn sm" data-unwake="${esc(r.id)}">Cancel</button></div>`).join("")}</div>` : ""}
    <label class="field">When this file exists <input name="path" placeholder="C:\\path\\to\\job.done" class="mono"></label>
    <div class="row wrap"><label class="field">Or after (minutes) <input name="minutes" type="number" min="1" step="1"></label>
      <label class="field">Or every (minutes, a loop) <input name="every" type="number" min="5" step="5"></label></div>
    <textarea name="text" rows="3">The job you were waiting on has finished. Check its results and continue as planned.</textarea>
    <div class="row"><button class="btn primary" type="submit">Set rule</button></div></form>`);
  root.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-unwake]"); if (!b) return;
    await busy(b, act(() => api(`/api/sessions/${sid}/unwake`, { id: b.dataset.unwake }), "Cancelled")).catch(() => {}); b.closest(".pickrow").remove();
  });
  submitting($("#wk"), async (e) => {
    const f = Object.fromEntries(new FormData(e.target).entries());
    await api(`/api/sessions/${sid}/wake`, { path: f.path.trim(), minutes: +f.minutes || null, every: +f.every || null, text: f.text }); toast("Rule set");
    closeDialog();
  });
}
async function fileDialog(sid, path) {
  if (!sid) return toast("Open the file from its session", true);
  const f = await act(() => api(`/api/sessions/${sid}/file?path=${encodeURIComponent(path)}`));
  dialog(f.path.split(/[\\/]/).pop(), `<div class="t3 mono small">${esc(f.path)}</div>` + (f.markdown ? `<div class="md">${md(f.text)}</div>` : `<pre class="small">${esc(f.text)}</pre>`), { wide: true });
}
function verifyDialog(sid, eid) {
  const s = S.sessions.get(sid);
  const other = s.provider === "claude" ? "codex" : "claude";
  const root = dialog("Verify with another agent", `<form class="stack" id="vf">
    <p class="small t2">A new session gets ${eid ? "this message" : "the latest answer"} with instructions to check it independently and end with a verdict, which is shown on this session.</p>
    ${agentFields("v_", { provider: S.providers[other]?.ok ? other : "manual" })}
    <textarea name="focus" rows="3" placeholder="What to focus on (optional)"></textarea>
    <div class="row"><button class="btn primary" type="submit">Start verification</button></div></form>`);
  wireAgentFields(root, "v_");
  submitting($("#vf"), async () => {
    const a = readAgent(root, "v_");
    const r = await api(`/api/sessions/${sid}/verify`, { ...a, focus: $('[name="focus"]', root).value, event_ids: eid ? [+eid] : null });
    closeDialog(); SL.openSession(r.session, true);
  });
}
async function handoffDialog(sid, eid) {
  const others = [...S.sessions.values()].filter((x) => x.id !== sid && x.status !== "ended" && !x.archived && worksOn(x));
  const root = dialog("Hand off", `<form class="stack" id="ho">
    <label class="field">To <select name="to"><option value="">a new session…</option>${others.map((x) => `<option value="${esc(x.id)}">${esc(x.title)} (${esc(provLabel(x))})</option>`).join("")}</select></label>
    <div data-newfields>${agentFields("h_", { provider: "codex" })}</div>
    <textarea name="note" rows="3" placeholder="Your instructions for the receiving agent"></textarea>
    <details><summary class="small">Preview what is sent</summary><pre class="small" id="ho-prev"></pre></details>
    <div class="row"><button class="btn primary" type="submit">Hand off</button></div></form>`);
  wireAgentFields(root, "h_");
  const toSel = $('[name="to"]', root);
  toSel.addEventListener("change", () => { $("[data-newfields]", root).hidden = !!toSel.value; });
  const prev = async () => { const r = await api(`/api/sessions/${sid}/handoff?events=${eid || ""}&note=${encodeURIComponent($('[name="note"]', root).value)}`); $("#ho-prev").textContent = r.text; };
  $("details", root).addEventListener("toggle", prev);
  submitting($("#ho"), async () => {
    const body = { event_ids: eid ? [+eid] : null, note: $('[name="note"]', root).value };
    if (toSel.value) body.to = toSel.value; else body.new = readAgent(root, "h_");
    const r = await api(`/api/sessions/${sid}/transfer`, body); toast("Handed off");
    closeDialog(); SL.openSession(r.session, true);
  });
}
function rememberDialog(sid, eid) {
  const s = S.sessions.get(sid); const e = cache.get(sid).events.find((x) => x.id === +eid);
  const root = dialog("Remember in project memory", `<form class="stack" id="rm">
    <label class="field">Lab <select name="project">${S.projects.map((p) => `<option value="${esc(p.id)}" ${p.id === s.project ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
    <p class="small t2">Every new session in the project starts with its memory. Keep it to the finding, with how it was checked.</p>
    <textarea name="text" rows="8">${esc((e?.data.text || "").slice(0, 2000))}</textarea>
    <div class="row"><button class="btn primary" type="submit">Save to memory</button></div></form>`);
  submitting($("#rm"), async () => {
    await api(`/api/projects/${$('[name="project"]', root).value}/remember`, { text: $('[name="text"]', root).value, source: `${provLabel(s)}, session ${sid}`, session: sid }); toast("Saved to memory");
    closeDialog();
  });
}
async function workspaceDialog(sid) {
  const w = await act(() => api(`/api/sessions/${sid}/workspace`));
  if (!w.available) return dialog("Workspace", `<p class="t2">This session has no repository workspace.</p>`);
  const root = dialog(`Workspace · ${w.branch}`, `<div class="small t2">Branch <code>${esc(w.branch)}</code> from <code>${esc(w.base)}</code></div>
    ${w.commits.length ? `<h3 class="h3">Commits</h3>` + w.commits.map((c) => `<div class="small"><code>${esc(c.sha)}</code> ${esc(c.subject)} <span class="t3">${esc(c.when)}</span></div>`).join("") : '<p class="empty">No commits on the branch yet.</p>'}
    ${w.status ? `<h3 class="h3">Uncommitted</h3><pre class="small">${esc(w.status)}</pre>` : ""}
    ${w.files.length ? `<h3 class="h3">Files</h3>` + w.files.map((f) => `<a href="#" class="small" data-file="${esc(f.path)}">${esc(f.path)}</a>`).join(" · ") : ""}
    ${w.stat ? `<h3 class="h3">Changes</h3><pre class="small">${esc(w.stat)}</pre><pre class="diff small">${diffHtml(w.patch)}</pre>${w.truncated ? '<p class="t3 small">diff truncated</p>' : ""}` : ""}
    <div id="file-view"></div>`, { wide: true });
  $$("[data-file]", root).forEach((a) => a.addEventListener("click", async (e) => {
    e.preventDefault();
    const f = await act(() => api(`/api/sessions/${sid}/file?path=${encodeURIComponent(a.dataset.file)}`));
    $("#file-view").innerHTML = `<h3 class="h3">${esc(f.path)}</h3>` + (f.markdown ? `<div class="md panel">${md(f.text)}</div>` : `<pre class="small">${esc(f.text)}</pre>`);
  }));
}
function menuDialog(sid) {
  const s = S.sessions.get(sid); const live = LIVE.has(s.status);
  const root = dialog(s.title, `<div class="stack">
    <div class="small t2">${esc(provLabel(s))} · ${esc(projName(s.project))} · started ${clock(s.created)}${s.ref ? ` · ref ${esc(s.ref)}` : ""}</div>
    ${s.usage ? `<div class="small t3">${s.usage.turns || 0} turns · ${(s.usage.input_tokens || 0).toLocaleString()} tokens in · ${(s.usage.output_tokens || 0).toLocaleString()} out${s.usage.estimate_usd ? ` · the CLI's API-equivalent estimate $${s.usage.estimate_usd} (not a charge on a plan)` : ""}</div>` : ""}
    <div class="menu">
      ${s.relation === "review" ? "" : `<button data-m="review">${icon("review", 16)}Review with a chat agent</button>`}<button data-m="wake">${icon("bell", 16)}Wake-up rule</button>
      <button data-m="verify">${icon("check", 16)}Verify with another agent</button><button data-m="handoff">${icon("undo", 16)}Hand off</button><button data-m="workspace">${icon("file", 16)}Workspace and diff</button>
      ${!narrow() ? `<button data-m="split">${icon("plus", 16)}Open beside</button>` : ""}
    </div>
    <div class="menu">
      ${live ? `<button data-m="interrupt">${icon("stop", 16)}Stop this turn</button><button data-m="pause">${icon("pause", 16)}Pause</button>` : s.status === "paused" ? `<button data-m="resume">${icon("play", 16)}Resume</button>` : ""}
      <button data-m="rename">Rename</button><button data-m="${s.archived ? "unarchive" : "archive"}">${s.archived ? "Unarchive" : "Archive"}</button>
      ${s.status !== "ended" ? `<button data-m="terminate" class="danger-t">Terminate</button>` : ""}
    </div></div>`, { sheet: narrow() });
  $$("[data-m]", root).forEach((b) => b.addEventListener("click", async () => {
    const m = b.dataset.m;
    if (m === "review") return reviewDialog([sid]);
    if (m === "wake") return wakeDialog(sid);
    if (m === "verify") return verifyDialog(sid);
    if (m === "handoff") return handoffDialog(sid);
    if (m === "workspace") return workspaceDialog(sid);
    if (m === "split") { closeDialog(); return pickSplit(sid); }
    try {
      if (m === "rename") { const t = prompt("New title", s.title); if (!t) return; await busy(b, act(() => api(`/api/sessions/${sid}/rename`, { title: t }))); }
      else if (m === "terminate" && !confirm("Terminate this session? Its history stays and it can be reopened.")) return;
      else await busy(b, act(() => api(`/api/sessions/${sid}/${m}`, {}), m === "interrupt" ? "Stopping" : m[0].toUpperCase() + m.slice(1) + "d"));
      closeDialog();
    } catch { /* toasted */ }
  }));
}
function pickSplit(sid) {
  const others = visibleSessions().filter((x) => x.id !== sid);
  const root = dialog("Open beside", `<div class="list">${others.map((x) => `<div class="li" data-pick="${esc(x.id)}"><span class="sdot st-${esc(disp(x)[0])}"></span><span class="grow ell">${esc(x.title)}</span><span class="t3">${ago(x.updated)}</span></div>`).join("") || "<p class='empty'>No other sessions.</p>"}</div>`);
  $$("[data-pick]", root).forEach((el) => el.addEventListener("click", () => { closeDialog(); SL.openSession(el.dataset.pick, true); }));
}
