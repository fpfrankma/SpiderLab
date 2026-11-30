"use strict";
// The research view: each lab's registry (`lab/` in its repository, kept by its steward), read the way a
// principal investigator needs it: the program first, then questions, evidence and decisions. Agent
// sessions stay one tap away but are not the organizing unit here. Everything shown comes from the
// repository; nothing is invented or scored here.

const LAB = { list: [], cur: null, data: {}, q: null, level: ls.get("mc-level") || "Executive", openDec: {}, shownQ: null,
  sent: (() => { try { return JSON.parse(ls.get("mc-sent") || "{}"); } catch { return {}; } })(),  // answers awaiting the steward
  asked: (() => { try { return JSON.parse(ls.get("mc-asked") || "{}"); } catch { return {}; } })(),  // decisions sent back to be made plain
  drafts: (() => { try { return JSON.parse(ls.get("mc-drafts") || "{}"); } catch { return {}; } })() };  // answers being written
const LEVELS = [["Executive", "executive"], ["Non-specialist", "non-specialist"], ["Technical", "technical"]];
const STANDING = { speculation: 0, hypothesis: 1, preliminary: 2, computational: 3, candidate: 4, written: 5, reviewed: 6,
  reproduced: 7, formalized: 8, external: 9, refuted: -1, superseded: -2 };
const standingCls = (s) => { const r = STANDING[String(s || "").toLowerCase()]; return r == null ? "" : r < 0 ? "bad" : r >= 6 ? "ok" : r >= 3 ? "warn" : "dim"; };
const STAGES_DEFAULT = ["discovery", "screening", "investigation", "construction", "verification", "novelty", "publication"];

async function loadLab(pid, fresh) {
  try {
    if (!LAB.list.length) LAB.list = (await api("/api/labs")).labs;
    pid = pid || LAB.cur || ls.get("mc-lab") || (LAB.list.find((l) => l.available) || LAB.list[0] || {}).id;
    if (!pid) { $("#lab").innerHTML = '<p class="muted">No project has a repository for a lab yet.</p>'; return; }
    if (LAB.cur !== pid) LAB.q = null;
    LAB.cur = pid; ls.set("mc-lab", pid);
    if (!LAB.data[pid]) $("#lab").innerHTML = '<p class="loading"><span class="sdot st-running"></span> Opening the lab…</p>';
    LAB.data[pid] = await api(`/api/labs/${pid}${fresh ? "/refresh" : ""}`, fresh ? {} : undefined);
    renderLab();
  } catch (e) {
    $("#lab").innerHTML = `<div class="error-card"><strong>The lab didn't load.</strong> <span class="muted">${esc(e.message)}</span>
      <div class="row" style="margin-top:8px"><button class="small" data-labrefresh>Try again</button></div></div>`;
  }
}

// The Lab overview, in the order the director reads it: the objective, the decisions waiting on them, the active
// directions, what the lab claims and how well each claim stands, and the latest briefing. The backlog, decision
// history, learning aids and the lab's machinery sit behind folds or in the side rail.
const ACTIVE = ["primary", "secondary", "active"];
const prio = (q) => String(q.priority || "").toLowerCase();
const openPref = (k, dflt) => { const v = ls.get("mc-open-" + k); return (v == null ? dflt : v === "1") ? "open" : ""; };
const chev = '<span class="chev" aria-hidden="true">›</span>';

function labHead(d) {
  const st = d.steward, issues = (d.audit || []).length;
  return `<div class="lab-top"><div class="row lab-chips">${LAB.list.map((l) => `<button class="chip ${l.id === LAB.cur ? "on" : ""}" data-labsel="${esc(l.id)}">${esc(l.name)}</button>`).join("")}</div>
    <span class="grow"></span>
    ${issues ? `<a href="#lab-status" class="lb warn" title="Rules for the registry that code checks: see Lab status">${issues} registry issue${issues > 1 ? "s" : ""}</a>` : ""}
    ${d.available ? `<button class="small" data-lesson title="A five-minute lesson from this lab's learning path">Lesson</button>` : ""}
    ${st ? `<button class="small" data-open="${esc(st.id)}" title="The session that keeps this lab's registry: ${esc(disp(st)[1])}"><span class="sdot st-${esc(disp(st)[0])}"></span> Steward</button>` : ""}
    <button class="small ghost" data-labrefresh title="Fetch the repository now" aria-label="Refresh">↻</button></div>`;
}

function renderLab() {
  const d = LAB.data[LAB.cur]; if (!d) return;
  const el = $("#lab");
  if (LAB.q) return renderQuestion(d, d.questions.find((q) => q.id === LAB.q));
  if (!d.available) {
    el.innerHTML = labHead(d) + `<div class="card lab-empty"><h2>No registry yet</h2>
      <p class="muted">${esc(d.reason || "")}</p>
      <p>The <strong>lab steward</strong> is an agent that reads this lab's repository and keeps a registry in <code>lab/</code> on its own
      <code>${esc(d.spec?.branch || "lab")}</code> branch: each research question explained at three levels, where it stands, the evidence,
      the open decisions, a glossary, and a weekly briefing. It never touches the researchers' files.</p>
      ${d.steward ? `<p>The steward is working on it: <a href="#" data-open="${esc(d.steward.id)}">open its session</a>. This page fills in once it pushes.</p>`
      : `<div class="row"><button class="primary" data-steward="claude">Start the steward (Claude)</button><button data-steward="codex">Start it with Codex</button></div>`}</div>`;
    return;
  }
  LAB.shownQ = null;
  const L = d.lab || {}, qs = d.questions || [], stages = L.stages || STAGES_DEFAULT;
  const active = qs.filter((q) => ACTIVE.includes(prio(q))).sort((a, b) => ACTIVE.indexOf(prio(a)) - ACTIVE.indexOf(prio(b)));
  const rest = qs.filter((q) => !ACTIVE.includes(prio(q)));
  const open = (d.inbox || []).filter((i) => i.status === "open"), done = (d.inbox || []).filter((i) => i.status !== "open");
  const sent = LAB.sent[LAB.cur] || {};
  for (const t of Object.keys(sent)) if (!open.some((i) => i.title === t)) delete sent[t];  // recorded by the steward: gone
  const asked = LAB.asked[LAB.cur] || {};
  for (const t of Object.keys(asked)) if (!open.some((i) => i.title === t)) delete asked[t];
  el.innerHTML = labHead(d) + `<div class="lab-grid"><div class="lab lab-main">${typeof recapHtml === "function" ? recapHtml() : ""}
    ${glanceHtml(d, active)}
    <div class="obj"><div class="eyebrow">${esc(L.discipline || "Research")} · objective</div><div class="obj-t">${md(L.objective || "—")}</div></div>
    <section id="lab-dec"><h2 class="lab-h">Decisions for you${open.length ? ` <span class="count">${open.length}</span>` : ""}</h2>
      ${open.length ? open.map((i, k) => decisionCard(i, k, sent[i.title], open.length, ((d.work || {}).decision_holds || {})[i.title])).join("") : '<p class="empty">Nothing needs your decision.</p>'}</section>
    <section id="lab-dirs"><h2 class="lab-h">Research directions</h2><div class="dirs">${active.map((q) => directionCard(q, stages, d)).join("") || '<p class="empty">No active directions.</p>'}</div>
      ${active.length ? `<p class="tiny muted legend"><span class="lb warn">not yet verified</span> preliminary to written · <span class="lb rev">reviewed</span> one independent reader · <span class="lb ok">independently verified</span> reproduced, formalized or confirmed outside. Open: <b>●</b> running · <b>↩</b> handed back · <b>○</b> queued · <b>◇</b> needed before publication.</p>` : ""}</section>
    ${workCard(d)}
    ${publications(d)}
    ${d.briefing ? briefingBlock(d) : ""}
    <section><details class="fold" data-k="lab-registry" ${openPref("lab-registry", false)}><summary><h2 class="lab-h">Backlog and registry <span class="count">${rest.length}</span>${chev}</h2></summary>${registryTree(rest)}</details></section>
    ${done.length ? `<section><details class="fold" data-k="lab-history" ${openPref("lab-history", false)}><summary><h2 class="lab-h">Decision history <span class="count">${done.length}</span>${chev}</h2></summary>
      ${done.map((i) => `<details class="hist"><summary><span class="tiny muted">${esc(i.date || "")}</span> ${esc(i.title)}</summary><div class="md small">${md(i.body)}</div></details>`).join("")}</details></section>` : ""}
  </div>${labRail(d, active)}</div>`;
  glossaryList("");
  linkTerms($(".lab-main", el), d.glossary);
  if (LAB.scroll != null) { $("#view-lab").scrollTop = LAB.scroll; LAB.scroll = null; }
}

// Right now: whether the lab is moving, whether it needs the director, and what comes next, before any detail. The
// Work section below has the steps themselves; this is the only place their state is summed up.
function glanceHtml(d, active) {
  const w = d.work; if (!w) return "";
  const a = w.availability || {}, q = w.queue || [], n = (k, one, many) => `${k} ${k === 1 ? one : many || one + "s"}`;
  const started = q.filter((i) => i.status === "started"), queued = q.filter((i) => i.status === "queued"), held = q.filter((i) => i.status === "held");
  const ready = queued.filter((i) => !i.block), jobs = ((a.cpu || {}).jobs || []).filter((j) => j.running);
  const open = (d.inbox || []).filter((i) => i.status === "open"), pubs = (w.road || []).filter((r) => r.ready);
  const why = (b) => String(b || "").replace(/\s*\(.*$/, "").replace(/^./, (c) => c.toLowerCase());
  const [cls, word, line] = started.length ? ["ok", "Working", `${n(started.length, "step")} running${queued.length ? `, ${queued.length} queued behind ${started.length === 1 ? "it" : "them"}` : ", nothing queued after"}`]
    : ready.length ? ["ok", "Starting", a.gate ? `${n(ready.length, "step")} ready, held: ${a.gate}` : `${n(ready.length, "step")} ready, starting within two minutes`]
    : queued.length ? ["warn", "Waiting", `${n(queued.length, "step")} queued, none can start: ${why(queued[0].block)}`]
    : held.length ? ["warn", "Held", `${n(held.length, "step")} held by you, nothing else queued`]
    : ["dim", "Idle", "nothing running or queued"];
  const cpu = jobs.map((j) => `${esc(j.name)}${j.cpu_h != null && j.cap_cpu_hours ? ` (${Math.round(100 * j.cpu_h / j.cap_cpu_hours)}% of its budget)` : ""}`);
  const you = [open.length ? `<a href="#" data-goto-dec>${n(open.length, "decision")}</a>` : "", pubs.length ? `<a href="#" data-goto-pubs>${n(pubs.length, "publication")} ready to review</a>` : "",
    held.length ? `${held.length} held step${held.length > 1 ? "s" : ""}` : ""].filter(Boolean);
  // what stands in the way, operationally: steps that failed lately, blocked ones, a shut gate, a plan its steps wait on,
  // registry checks. (What stands in the way mathematically is on each direction below.)
  const day = Date.now() / 1000 - 86400;
  const failed = q.filter((i) => i.status === "failed" && (i.closed || 0) > day), blocked = q.filter((i) => i.status === "blocked");
  const over = Object.entries(a.providers || {}).filter(([, v]) => v.state === "over").map(([p]) => PROV_NAME[p] || p);
  const issues = (d.audit || []).length;
  const att = [failed.length ? `<a href="#" data-goto-closed>${n(failed.length, "step")} failed in the last day</a>` : "",
    blocked.length ? `${n(blocked.length, "step")} blocked` : "", a.gate && !queued.length ? `new starts held: ${esc(why(a.gate))}` : "",
    over.length ? `${over.join(" and ")} ahead of ${over.length > 1 ? "their" : "its"} even weekly pace, so ${over.length > 1 ? "their" : "its"} steps wait` : "",
    issues ? `<a href="#lab-status">${n(issues, "registry issue")}</a>` : ""].filter(Boolean);
  const room = !queued.length && (w.starving || []).length ? `${w.starving.join(" and ")} ${w.starving.length > 1 ? "have" : "has"} room for more work; the steward is asked to queue some.` : "";
  return `<div class="glance ${cls}"><div class="gl-state"><span class="lamp ${cls === "dim" ? "off" : cls}"><i></i></span><b>${word}</b><span>${esc(line)}</span></div>
    ${cpu.length ? `<div class="gl-row"><span class="gl-k">Computing</span><span>${cpu.join(" · ")}</span></div>` : ""}
    <div class="gl-row"><span class="gl-k">Needs you</span><span>${you.join(" · ") || "nothing"}</span></div>
    ${att.length ? `<div class="gl-row warn"><span class="gl-k">In the way</span><span>${att.join(" · ")}</span></div>` : ""}
    ${w.idle_report ? `<div class="gl-row"><span class="gl-k">Steward</span><span>${esc(w.idle_report.text || "nothing worthwhile left to queue")}</span></div>` : ""}
    ${room ? `<div class="gl-row"><span class="gl-k">Room</span><span>${esc(room)}</span></div>` : ""}</div>`;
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
// background and the technical case folded. The director answers in their own words, or approves or rejects (with a
// note if they like; those take a second tap, so nothing is sent by accident), or asks the steward to make it plain.
function decisionCard(i, k, sent, n, holds) {
  const b = briefParts(i.body);
  const P = (key, label, cls = "") => b.parts[key] && b.parts[key].trim() ? `<div class="dec-p ${cls}"><span class="dec-k">${label}</span><div class="md">${md(b.parts[key].trim())}</div></div>` : "";
  const peek = plain(b.parts.ask || b.parts.rec || b.brief).slice(0, 200);
  const rec = !!(b.parts.rec && b.parts.rec.trim()) || /\brecommend/i.test(b.brief);
  const asked = (LAB.asked[LAB.cur] || {})[i.title], draft = LAB.drafts[LAB.cur + "\n" + i.title] || "";
  const body = b.structured
    ? `${P("ask", "The decision", "lead")}${P("rec", "Recommendation")}${P("why", "Why it matters", "clamp")}${P("risks", "Costs, risks and alternatives", "clamp")}
      ${b.parts.goal || b.parts.sofar || b.parts.success ? `<details class="dec-more"><summary>${chev} Background</summary>${P("goal", "What we're trying to accomplish")}${P("sofar", "Where we are")}${P("success", "What success looks like")}</details>` : ""}`
    : `<div class="dec-p clamp"><div class="md">${md(b.brief.trim().split(/\n\s*\n/)[0])}</div></div><details class="dec-more"><summary>${chev} Read it all</summary><div class="dec-p"><div class="md">${md(b.brief)}</div></div></details>`;  // written before the brief format: its opening, then the rest
  return `<details class="decision" data-title="${esc(i.title)}" data-rec="${rec ? 1 : 0}" ${(LAB.openDec[i.title] ?? (k === 0 || n <= 2)) ? "open" : ""}><summary><span class="dec-t">${esc(i.title)}</span><span class="dec-peek">${esc(peek)}</span></summary>
    <div class="dec-body">${body}
      ${rec ? "" : `<div class="dec-p norec"><span class="dec-k">No recommendation stated</span><div>Tap <b>Unclear? Ask</b> and the steward rewrites it with the options and the one it recommends, or answer in your own words below.</div></div>`}
      ${holds && holds.length ? `<div class="dec-p holds"><span class="dec-k">What waits on it</span><div>${holds.length} queued step${holds.length > 1 ? "s" : ""} (${esc(holds.join(", "))}) start once you decide; everything else keeps running.</div></div>` : ""}
      ${b.tech ? `<details class="dec-tech"><summary>${chev} Technical details</summary><div class="md small">${md(b.tech)}</div></details>` : ""}
      ${sent ? `<div class="dec-actions"><span class="small muted">Sent to the steward: ${esc(sent)}. It disappears from here once recorded.</span></div>` : `
      <div class="dec-reply"><textarea rows="2" data-k="${k}" placeholder="Your answer in your own words, or a note to send with Approve or Reject">${esc(draft)}</textarea></div>
      <div class="dec-actions">
        <button class="small ${draft.trim() ? "primary" : ""}" data-dec="answer" data-k="${k}">Send my answer</button>
        <button class="small ${draft.trim() ? "" : "primary"}" data-dec="approve" data-k="${k}">Approve</button>
        <button class="small" data-dec="reject" data-k="${k}">Reject</button>
        <button class="small ghost" data-dec="clarify" data-k="${k}" title="The steward rewrites it: what's asked, what approving or rejecting would do, the options, and the one it recommends">Unclear? Ask</button>
        <button class="small ghost" data-dec="defer" data-k="${k}" title="Keep it open for the next weekly briefing">Defer</button>
        <button class="small ghost" data-dec="discuss" data-k="${k}" title="Talk it over with the steward">Discuss</button>
        ${asked ? `<span class="tiny muted dec-asked">Asked the steward to make it plain ${sinceT(asked)}; the brief updates here when it pushes.</span>` : ""}
      </div>`}
    </div></details>`;
}
async function decideLab(t) {
  const d = LAB.data[LAB.cur], k = +t.dataset.k, i = (d.inbox || []).filter((x) => x.status === "open")[k];
  const card = t.closest(".decision"), ta = $(".dec-reply textarea", card), a = t.dataset.dec;
  const note = ta ? ta.value.trim() : "", key = LAB.cur + "\n" + i.title;
  const send = async (answer) => {
    await act(() => api(`/api/labs/${LAB.cur}/decide`, { title: i.title, answer }), "Sent to the steward");
    (LAB.sent[LAB.cur] ||= {})[i.title] = answer.split("\n")[0].slice(0, 90);
    ls.set("mc-sent", JSON.stringify(LAB.sent)); delete LAB.drafts[key]; saveDrafts(); renderLab();
  };
  if (a === "approve" || a === "reject") {
    if (!t.classList.contains("confirm")) {  // a consequential answer takes a second tap within five seconds
      $$(".dec-actions .confirm", card).forEach((x) => { x.classList.remove("confirm"); x.textContent = x.dataset.label; });
      t.dataset.label = t.textContent; t.classList.add("confirm");
      t.textContent = a === "approve" ? (note ? "Confirm approval with your note" : "Confirm approval") : (note ? "Confirm rejection with your note" : "Confirm rejection");
      clearTimeout(t._t); t._t = setTimeout(() => { t.classList.remove("confirm"); t.textContent = t.dataset.label; }, 5000);
      return;
    }
    const rec = card.dataset.rec === "1";
    return send((a === "approve" ? (rec ? "Approved, as recommended." : "Approved.") : "Rejected.") + (note ? "\n\n" + note : ""));
  }
  if (a === "answer") {
    if (!note) { toast("Write your answer in the box first", true); ta && ta.focus(); return; }
    return send(note);
  }
  if (a === "clarify") {
    await act(() => api(`/api/labs/${LAB.cur}/clarify`, { title: i.title, note }), "Asked the steward to make it plain");
    (LAB.asked[LAB.cur] ||= {})[i.title] = Date.now() / 1000; ls.set("mc-asked", JSON.stringify(LAB.asked));
    delete LAB.drafts[key]; saveDrafts(); renderLab();
    return;
  }
  if (a === "defer") return send("Deferred: keep this open and raise it again in the next weekly briefing." + (note ? "\n\n" + note : ""));
  if (a === "discuss") {
    if (!d.steward) return toast("This lab has no steward to discuss it with", true);
    await openSession(d.steward.id);
    const box = $(`.pane[data-sid="${d.steward.id}"] .composer textarea`);
    if (box) { box.value = `About the inbox item “${i.title}”: ${note}`; box.focus(); box.dispatchEvent(new Event("input", { bubbles: true })); }
  }
}
// what the director is typing into a decision survives the page redrawing (it redraws as work moves), and the redraw
// waits until they leave the box
function saveDrafts() { ls.set("mc-drafts", JSON.stringify(LAB.drafts)); }
const typingDecision = () => !!(document.activeElement && document.activeElement.closest && document.activeElement.closest("#lab .dec-reply"));
document.addEventListener("input", (e) => {
  const ta = e.target.closest && e.target.closest("#lab .dec-reply textarea"); if (!ta) return;
  const card = ta.closest(".decision"); LAB.drafts[LAB.cur + "\n" + card.dataset.title] = ta.value; saveDrafts();
  const v = !!ta.value.trim();
  $('[data-dec="answer"]', card)?.classList.toggle("primary", v); $('[data-dec="approve"]', card)?.classList.toggle("primary", !v);
});
document.addEventListener("focusout", (e) => {
  if (!(e.target.closest && e.target.closest("#lab .dec-reply")) || !LAB.redraw) return;
  setTimeout(() => { if (!typingDecision() && LAB.redraw) { LAB.redraw = false; if (view === "lab" && !LAB.q) renderLab(); } }, 300);
});

// What the lab claims and how well each claim stands, from each question's Claims and Claim standing sections.
const TIER = (st) => ["refuted", "superseded"].includes(st) ? ["bad", "withdrawn"] : ["reproduced", "formalized", "external"].includes(st) ? ["ok", "independently verified"]
  : st === "reviewed" ? ["rev", "reviewed"] : st ? ["warn", "not yet verified"] : ["dim", "standing not recorded"];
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
// How a claim has been checked, on three axes that never stand in for each other: a proof checked by an independent
// reader, its computations re-run, and Lean (kernel-checked, whole or part; "listed" until a check is recorded).
function axesHtml(a) {
  if (!a) return "";
  const m = (on, label, title) => `<span class="ax ${on ? "on" : ""}" title="${esc(title)}">${on ? "✓" : "·"} ${label}</span>`;
  const f = a.formal, ft = f === "full" ? "Lean" : f === "part" ? "Lean: parts only" : f === "kernel" ? "Lean: kernel only" : f === "registered" ? "Lean, listed" : "Lean";
  const tip = f === "full" ? "kernel-checked in Lean 4 + Mathlib and statement-audited (formal-claims.json)"
    : f === "part" ? "some named parts are kernel-checked in Lean and statement-audited; the claim as a whole is not"
    : f === "kernel" ? "kernel-checked in Lean, but no statement audit is recorded as confirmed"
    : f === "registered" ? "a theorem is listed in formal-claims.json; no passing kernel check is recorded" : "not formalized in Lean";
  return `<span class="axes">${m(a.informal, "proof checked", "an independent derivation or adversarial audit completed")}${m(a.computational, "re-run", "its computations reproduced independently")}`
    + `<span class="ax ${f === "full" ? "on" : f === "part" || f === "kernel" ? "part" : ""}" title="${esc(tip)}">${f === "full" ? "✓" : f === "part" || f === "kernel" ? "◐" : "·"} ${ft}</span></span>`;
}
function claimRow(c, q) {
  const [cls, tier] = TIER(c.st), tag = q ? "a" : "div";
  return `<${tag} ${q ? `href="#" data-q="${esc(q.id)}"` : ""} class="finding"><span class="lb ${cls}" title="${esc(tier)}${c.by ? " · verified by " + esc(c.by) : ""}">${esc(c.st || "—")}</span>
    <span class="grow"><span class="qid">${q ? esc(q.id) + " " : ""}${esc(c.id)}</span> ${esc(plain(c.text)).slice(0, 240)}${c.by ? `<span class="tiny muted"> · verified by ${esc(c.by)}</span>` : ""}
    ${axesHtml(((q || LAB.data[LAB.cur]?.questions?.find((x) => x.id === LAB.q) || {}).axes || {})[c.id])}</span></${tag}>`;
}
// Publications: results the steward prepared for the director to publish. A result or note goes to the public GitHub
// repository from here, once Spider Lab's checks pass and the director confirms; the post on X and any note to a
// paper's authors open pre-filled for the director to send themselves. Agents never publish, post or write to anyone.
function publications(d) {
  const ps = d.publications || [], named = new Set(ps.flatMap((p) => [].concat(p.claims || []).map(String)));
  // verified claims with no record yet: offered on their direction's card ("Draft it"), and listed here only for
  // questions that aren't an active direction (so nothing is shown twice)
  const activeIds = new Set((d.questions || []).filter((q) => ACTIVE.includes(prio(q))).map((q) => q.id));
  const cands = (d.questions || []).filter((q) => !activeIds.has(q.id)).flatMap((q) => claimsOf(q).filter((c) => ["reviewed", "reproduced", "formalized", "external"].includes(c.st) && !named.has(`${q.id}:${c.id}`)).map((c) => ({ ...c, q })));
  if (!ps.length && !cands.length) return "";
  const card = (p) => {
    const kind = String(p.kind || "result").toLowerCase(), isPublic = ["result", "note"].includes(kind), st = String(p.status || "draft").toLowerCase();
    const sec = p.sections || {}, post = String(sec.Post || "").trim(), note = String(sec["Author note"] || "").trim();
    const link = (href, label) => `<a class="small btnlink" href="${esc(href)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    const actions = isPublic
      ? (st === "published" && p.url ? link(p.url, "View on GitHub") + (post ? link(`https://x.com/intent/post?text=${encodeURIComponent(post)}&url=${encodeURIComponent(p.url)}`, "Draft the post on X") : "")
          + (/^[\w.-]+\/[\w.-]+$/.test(d.publish_to || "") ? link(`https://github.com/${d.publish_to}/releases/new?tag=${encodeURIComponent(p.slug + "-v1")}&target=main&title=${encodeURIComponent(p.title || p.slug)}&body=${encodeURIComponent(`${p.title || p.slug}\n\n${p.url}\n\nA GitHub release is archived by Zenodo, which gives it a citable DOI.`)}`, "Make a citable release (DOI)") : "")
          + `<button class="small ghost" data-withdraw="${esc(p.slug)}">Withdraw…</button>`
        : `<button class="small primary" data-publish="${esc(p.slug)}" ${(p.gate || []).length || !d.publish_to ? "disabled" : ""}>Publish to GitHub…</button>`)
      : (note ? `<a class="small btnlink" href="mailto:${esc(p.author_email || "")}?subject=${encodeURIComponent(p.title || "")}&body=${encodeURIComponent(note)}">Draft the email</a>` : "");
    const checks = !isPublic || st === "published" ? "" : (p.gate || []).length
      ? `<ul class="gate">${gateLines(p.gate).map((g) => `<li>${esc(g)}</li>`).join("")}</ul>`
      : `<div class="small gate-ok">Clears the checks: every claim reviewed or better and verified; novelty checked ${esc(String(p.novelty_checked || ""))}.</div>`;
    return `<div class="pubcard ${st}"><div class="row"><span class="lb ${st === "published" ? "ok" : st === "ready" ? "rev" : "dim"}">${esc(st)}</span>
        <span class="tiny muted">${esc(isPublic ? kind : kind + " · private, to the authors")}</span></div>
      <div class="dec-t">${esc(p.title || p.slug)}</div>${checks}
      ${isPublic && !d.publish_to ? '<div class="tiny muted">No public repository is set up yet.</div>' : ""}
      <details class="dec-more"><summary>${chev} ${isPublic ? "What readers will see" : "The note"}</summary>
        <div class="md">${md((isPublic ? sec["Public text"] : note) || "*Not written yet.*")}</div>
        ${post && isPublic ? `<span class="dec-k">Post · ${post.length} characters, plus the link</span><div class="small">${esc(post)}</div>` : ""}</details>
      ${actions ? `<div class="dec-actions">${actions}</div>` : ""}</div>`;
  };
  const ready = ps.some((p) => String(p.status || "").toLowerCase() === "ready") || cands.length > 0;
  const candHtml = cands.length ? `<div class="pubcands"><span class="dec-k">Verified, not yet prepared for publication</span>
    ${cands.map((c) => `<div class="finding"><span class="lb ${TIER(c.st)[0]}">${esc(c.st)}</span><span class="grow"><span class="qid">${esc(c.q.id)} ${esc(c.id)}</span> ${esc(plain(c.text)).slice(0, 200)}</span>
      <button class="small" data-pubask="${esc(c.q.id)}:${esc(c.id)}">Ask the steward to draft it</button></div>`).join("")}</div>` : "";
  return `<section><details class="fold" data-k="lab-pubs" ${openPref("lab-pubs", ready)}><summary><h2 class="lab-h">Publications <span class="count">${ps.length}</span>${chev}</h2></summary>
    ${candHtml}${ps.map(card).join("")}</details></section>`;
}
function publishDialog(slug) {
  const d = LAB.data[LAB.cur], p = (d.publications || []).find((x) => x.slug === slug); if (!p) return;
  const root = dialog(`Publish “${p.title || slug}”`, `<form class="stack" id="pubf">
    <p class="small">This goes public on GitHub (<strong>${esc(d.publish_to)}</strong>), exactly as below, with ${(p.files || []).length} file${(p.files || []).length === 1 ? "" : "s"}. Withdrawing later removes it from the repository, but copies and git history may persist.</p>
    <div class="md pubpreview">${md(p.preview || "")}</div>
    ${(p.files || []).length ? `<div class="tiny muted">Files: ${p.files.map(esc).join(", ")}</div>` : ""}
    ${String(p.formal_exception || "").trim() ? `<div class="small gate"><b>Not formalized in Lean</b> (the record's formal_exception): ${esc(String(p.formal_exception).trim())}</div>` : ""}
    ${(p.sections || {}).Post ? `<div class="tiny muted">The post you can send afterwards: “${esc(String(p.sections.Post).trim())}”</div>` : ""}
    <label class="small"><input type="checkbox" name="read"> I've read what goes public above, files included</label>
    <label class="small"><input type="checkbox" name="authors"> The authors whose work this concerns have been told, or it isn't needed</label>
    <div class="row"><button class="primary" type="submit">Publish</button><button type="button" class="ghost" data-pubcancel>Cancel</button></div></form>`);
  $("[data-pubcancel]", root).onclick = () => $("#dlg").close();
  $("#pubf", root).onsubmit = async (e) => {
    e.preventDefault();
    if (!e.target.read.checked || !e.target.authors.checked) return toast("Tick both boxes first", true);
    const go = e.target.querySelector("button[type=submit]");
    if (go.disabled) return;  // one click publishes once
    go.disabled = true; go.textContent = "Publishing…";
    const r = await act(() => api(`/api/labs/${LAB.cur}/publish`, { slug, authors_ok: true, manifest: p.manifest }), "Published");
    $("#dlg").close();
    if (r && r.url) window.open(r.url, "_blank", "noopener");
  };
}

// The weekly briefing: its first section, then the rest on request.
function briefingBlock(d) {
  const body = String(d.briefing.body || ""), cut = body.search(/\n##\s/);
  const head = cut > 0 ? body.slice(0, cut) : body, rest = cut > 0 ? body.slice(cut) : "";
  return `<section><h2 class="lab-h">Briefing · ${esc(d.briefing.date)}</h2><div class="brief-card" data-base="${esc(d.spec.path)}/briefings">
    <div class="md">${md(head)}</div>
    ${rest ? `<details class="fold-more" data-k="brief-rest" ${openPref("brief-rest", false)}><summary>${chev} Read the full briefing</summary><div class="md">${md(rest)}</div></details>` : ""}
    ${d.briefings.length > 1 ? `<div class="tiny muted brief-earlier">Earlier: ${d.briefings.slice(1, 15).map((b) => `<a href="#" data-labfile="${esc(d.spec.path)}/briefings/${esc(b)}.md">${esc(b)}</a>`).join(" · ")}</div>` : ""}</div></section>`;
}

// The side rail: learning around the current work, and the lab's machinery (status, registry checks, usage, team).
function labRail(d, active) {
  const L = d.lab || {}, qs = d.questions || [];
  const terms = [...new Set(active.flatMap((q) => [].concat(q.terms || [])).map(String))].slice(0, 18);
  const n = (f) => qs.filter(f).length;
  return `<aside class="lab-rail">
    <div class="rail-card"><h3>Learning</h3>
      ${terms.length ? `<div class="tiny muted">Concepts behind the current directions</div><div class="row chips-wrap">${terms.map((t) => `<a href="#" class="chip" data-term="${esc(t)}">${esc(t)}</a>`).join("")}</div>` : ""}
      <input placeholder="Look up a term" data-gl-q aria-label="Look up a term"><div data-gl-list class="small chips-wrap"></div>
      <button class="small" data-lesson>Today's lesson</button></div>
    <div class="rail-card" id="lab-status"><h3>Lab status</h3>
      <dl class="kv small"><dt>Questions</dt><dd>${n((q) => ACTIVE.includes(prio(q)))} active · ${n((q) => prio(q) === "backlog")} in the backlog</dd>
        <dt>Updated</dt><dd>${ago(d.updated)} ago · <span class="mono">${esc(d.sha || "")}</span></dd>
        ${d.steward ? `<dt>Steward</dt><dd><a href="#" data-open="${esc(d.steward.id)}">${esc(d.steward.title)}</a> · ${esc(disp(d.steward)[1])}</dd>` : ""}</dl>
      <div class="rail-checks">${auditLine(d)}</div>${usageLine(d)}</div>
    ${(L.team || []).length || d.overview ? `<details class="rail-card" data-k="lab-about" ${openPref("lab-about", false)}><summary><h3>About the lab ${chev}</h3></summary>
      ${(L.team || []).map((t) => `<div class="small">${esc(t)}</div>`).join("")}${(L.resources || []).map((t) => `<div class="small muted">${esc(t)}</div>`).join("")}
      ${d.overview ? `<div class="md small" style="margin-top:8px">${md(d.overview)}</div>` : ""}</details>` : ""}
  </aside>`;
}

// An inbox decision: the director's brief (seven plain questions, a one-minute read) in full, its technical section
// folded underneath. An item written before the brief existed keeps everything folded.
function inboxBody(body) {
  const m = String(body || "").match(/^#{3,4}[ \t]*technical details?\b.*$/im);
  if (!m) return `<details><summary class="tiny muted">Context and recommendation</summary><div class="md small">${md(body)}</div></details>`;
  return `<div class="md ib-brief">${md(body.slice(0, m.index))}</div>
    <details class="ib-tech"><summary class="tiny muted">Technical details</summary><div class="md small">${md(body.slice(m.index + m[0].length))}</div></details>`;
}

// Registry rules checked by code (labs.audit), and what the lab's sessions have used.
function auditLine(d) {
  const a = d.audit || [];
  if (!a.length) return `<span class="lb ok" title="Evidence links, standings, modes, focus and recorded checks all pass">Registry checks pass</span>`;
  return `<details class="audit"><summary><span class="lb warn">Registry checks: ${a.length} to look at</span></summary>
    ${a.map((x) => `<div class="small"><span class="qid">${esc(x.where)}</span> ${esc(x.text)}</div>`).join("")}
    <div class="tiny muted">Caught by code, not by a model. The steward fixes these on its next update; ask it to if they matter now.</div></details>`;
}
function usageLine(d) {
  const t = (d.usage || {}).today || {};
  const parts = Object.entries(t).filter(([, v]) => v.in || v.out).map(([p, v]) => `${PROV_NAME[p] || p} ${kfmt(v.in)} in, ${kfmt(v.out)} out`);
  return `<span class="tiny dim" title="tokens used by this lab's sessions today">Tokens today: ${parts.join(" · ") || "none yet"}</span>`;
}
function pipeline(stage, stages) {
  const i = stages.findIndex((s) => String(s).toLowerCase() === String(stage || "").toLowerCase());
  return `<div class="pipe" title="stage: ${esc(stage || "?")}">${stages.map((s, k) => `<span class="${k < i ? "done" : k === i ? "now" : ""}"><i></i><em>${esc(s)}</em></span>`).join("")}</div>`;
}
function badges(q) {
  // plain words on the card; who verified it is in Findings (and the tooltip)
  const rep = String(q.reproducibility || "").toLowerCase(), words = (s) => String(s).toLowerCase().replace(/[-_]+/g, " ");
  return `<span class="lb lb-wrap ${standingCls(q.standing)}" title="evidence standing of the main claim${q.verified_by ? ": " + esc(q.verified_by) : ""}">${esc(q.standing || "standing not recorded")}${q.verified_by ? " · checked" : ""}</span>
    ${q.novelty ? `<span class="lb nov" title="novelty class ${esc(q.novelty)}">novelty: ${esc(words(q.novelty))}</span>` : ""}${rep && rep !== "n/a" ? `<span class="lb" title="reproducibility">${rep === "reproduced" ? "re-run ✓" : rep === "not-attempted" ? "not re-run yet" : "re-run: " + esc(words(rep))}</span>` : ""}`;
}
function explain(q) {
  const s = q.sections || {};
  return s[LAB.level] || s.Executive || s["Plain English"] || s["Non-specialist"] || s.Technical || s.Statement || "";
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
const firstSentence = (t, max = 150) => { t = plain(String(t || "")).replace(/\s+/g, " ").trim(); const m = t.match(/^(.{60,}?[.;])(\s|$)/);
  t = m && m[1].length <= max ? m[1] : t; return t.length > max ? t.slice(0, t.lastIndexOf(" ", max - 1) > 40 ? t.lastIndexOf(" ", max - 1) : max - 1) + "…" : t; };
// One research direction, the mathematics only: what it is after, what is established (each claim's standing and how it
// was checked), and what is open, which is the obligations its running and queued steps advance (each step's own `why`,
// said once) and what publication still needs. The steps themselves, with their controls, are under Work.
function directionCard(q, stages, d) {
  const p = prio(q), w = d.work || {}, road = (w.road || []).find((r) => r.question === q.id);
  const named = new Set((d.publications || []).flatMap((x) => [].concat(x.claims || []).map(String)));
  const ORDER = { started: 0, interrupted: 0, review: 1, queued: 2, held: 3 }, MARK = ["●", "↩", "○", "‖"], WORD = ["running", "handed back", "queued", "held"];
  const obl = new Map();
  for (const i of (w.queue || []).filter((i) => i.question === q.id && i.status in ORDER)) {
    const k = String(i.why || "").trim() || firstSentence(i.text, 120), s = ORDER[i.status];
    const o = obl.get(k) || { k, s, n: 0, wait: "" };
    o.n++; o.s = Math.min(o.s, s); if (i.status === "queued" && i.block && /your decision/.test(i.block)) o.wait = "waits on your decision";
    obl.set(k, o);
  }
  const oblRows = [...obl.values()].sort((a, b) => a.s - b.s);
  let pubLeft = road && !road.published ? gateLines(road.steps.filter((s) => !s.ok && !s.optional).map((s) => s.text)) : [];
  if (pubLeft.some((t) => /^(not )?formalized in Lean( yet)? ?[(:]/.test(t) && !/^not formalized in Lean yet: /.test(t))) pubLeft = pubLeft.filter((t) => !/^not formalized in Lean yet: /.test(t));
  const claims = claimsOf(q).map((c) => {
    const [cls, tier] = TIER(c.st), ax = (q.axes || {})[c.id];
    return `<div class="cl"><span class="lb ${cls}" title="${esc(tier)}${c.by ? " · verified by " + esc(c.by) : ""}">${esc(c.st || "—")}</span>
      <span class="cl-b"><span class="qid">${esc(c.id)}</span> <span title="${esc(plain(c.text))}">${esc(firstSentence(c.text, 160))}</span> ${axesHtml(ax)}</span></div>`;
  }).join("");
  const unrecorded = claimsOf(q).filter((c) => ["reviewed", "reproduced", "formalized", "external"].includes(c.st) && !named.has(`${q.id}:${c.id}`)).map((c) => c.id);
  const stale = q.updated && (Date.now() - Date.parse(q.updated)) > 36 * 3600 * 1000;
  return `<article class="dir ${p === "primary" ? "primary" : ""}" data-q="${esc(q.id)}">
    <div class="row dir-top">${["primary", "secondary"].includes(p) ? `<span class="lb ${p === "primary" ? "ok" : ""}">${p}</span>` : ""}<span class="qid">${esc(q.id)}</span><span class="tiny muted">${esc([q.field, q.direction].filter(Boolean).join(" › "))}</span></div>
    <div class="qt"${MORPH.on && q.id === LAB.lastQ ? ' style="view-transition-name:hero"' : ""}><span>${esc(q.title || q.id)}</span></div>
    ${pipeline(q.stage, stages)}<div class="row">${badges(q)}</div>
    <div class="md small qx">${md(String(explain(q)).split("\n\n")[0])}</div>
    ${claims ? `<div class="dir-k">Established</div><div class="cls">${claims}</div>` : ""}
    <div class="dir-k">Open</div>
    <div class="obl">${oblRows.map((o) => `<div class="ob s${o.s}"><span class="ob-m" title="${WORD[o.s]}">${MARK[o.s]}</span><span>${esc(o.k)}${o.n > 1 ? ` <span class="tiny muted">· ${o.n} steps</span>` : ""}${o.wait ? ` <span class="tiny warn">· ${o.wait}</span>` : ""}</span></div>`).join("")
      || `<div class="ob"><span class="ob-m">·</span><span class="muted">No steps running or queued on it.</span></div>`}
      ${pubLeft.map((t) => `<div class="ob pub"><span class="ob-m" title="before publication">◇</span><span>${esc(t.replace(/^./, (c) => c.toUpperCase()))}</span></div>`).join("")}
      ${unrecorded.length ? `<div class="ob pub"><span class="ob-m" title="before publication">◇</span><span>${esc(unrecorded.join(", "))} ${unrecorded.length > 1 ? "are" : "is"} reviewed or better with no publication record <button class="small ghost" data-pubask="${esc(unrecorded.map((c) => q.id + ":" + c).join(", "))}">Ask the steward to draft ${unrecorded.length > 1 ? "them" : "it"}</button></span></div>` : ""}
      ${q.obstacle ? `<div class="ob obst"><span class="ob-m" title="the registry's obstacle">!</span><span>${esc(q.obstacle)}</span></div>` : ""}</div>
    <div class="tiny muted dir-foot">${milestoneLine(q).replace(/<[^>]+>/g, "")}${q.next_milestone ? `${milestoneLine(q) ? " · " : ""}next milestone: ${esc(q.next_milestone)}` : ""}${stale ? ` · registry entry from ${esc(q.updated)}` : ""}</div>
  </article>`;
}
// Milestones are counted, never turned into a percentage.
function milestoneLine(q) {
  const m = String((q.sections || {}).Milestones || "");
  const n = (tag) => (m.match(new RegExp(`\\[${tag}\\]`, "gi")) || []).length;
  const done = n("done"), next = n("next"), later = n("later");
  return done + next + later ? `<div class="tiny muted">Milestones: ${done} done · ${next} next · ${later} later</div>` : "";
}
function registryTree(qs) {
  const tree = {};
  for (const q of qs) ((tree[q.field || "unfiled"] ||= {})[q.direction || "—"] ||= []).push(q);
  return `<div class="tree">${Object.entries(tree).map(([f, dirs]) => `<details open><summary>${esc(f)} <span class="tiny muted">${Object.values(dirs).flat().length}</span></summary>
    ${Object.entries(dirs).map(([dir, list]) => `<div class="tdir"><div class="tiny muted">${esc(dir)}</div>${list.map((q) => `<a href="#" class="trow" data-q="${esc(q.id)}">
      <span class="qid">${esc(q.id)}</span><span class="grow">${esc(q.title || "")}</span><span class="tiny muted">${esc(q.priority || "")} · ${esc(q.stage || "")}</span><span class="lb ${standingCls(q.standing)}">${esc(q.standing || "?")}</span></a>`).join("")}</div>`).join("")}</details>`).join("")}</div>`;
}

// A research question, in reading order: the question, why it matters, where it stands (best-supported finding, every
// claim's standing, what is unresolved, the next milestone), the evidence and its verification, the explanations at
// three levels, the literature, attempts and history, and the people and sessions on it. Long sections fold; the
// director's choice of what stays open is remembered.
function renderQuestion(d, q) {
  if (!q) { LAB.q = null; return renderLab(); }
  const s = q.sections || {}, stages = (d.lab || {}).stages || STAGES_DEFAULT;
  const num = String(q.id).replace(/\D+/g, "").replace(/^0+/, "");
  const related = [...S.sessions.values()].filter((x) => x.project === LAB.cur && x.relation !== "steward"
    && (x.target === `lab:${LAB.cur}:${q.id}` || `${x.title} ${x.last || ""}`.includes(q.id) || (num && new RegExp(`#${num}\\b`).test(x.title))));
  const claims = claimsOf(q), live = claims.filter((c) => c.st && !["refuted", "superseded"].includes(c.st));
  const best = live.slice().sort((a, b) => (STANDING[b.st] ?? -1) - (STANDING[a.st] ?? -1))[0];
  const known = new Set(["", "Statement", "Executive", "Non-specialist", "Technical", "Plain English", "Graduate", "Why it matters", "Claims",
    "Claim standing", "Obligations", "Milestones", "Verification", "Our results", "Preregistration", "Prerequisites", "Established before us",
    "Literature", "Failed approaches", "History", "Tasks"]);
  const other = Object.keys(s).filter((k) => !known.has(k));
  const sec = (k) => s[k] ? `<div class="md">${md(s[k])}</div>` : "";
  const fold = (key, title, html, dflt = false) => html ? `<details class="qfold" data-k="q-${key}" ${openPref("q-" + key, dflt)}><summary>${chev} ${title}</summary><div class="qfold-b">${html}</div></details>` : "";
  const fable = (k) => (d.checks || {})[k]?.model === "claude-fable-5-1" ? " · Fable" : "";
  $("#lab").innerHTML = labHead(d) + `<div class="lab qpage" data-base="${esc(dirOf(q.file))}">
    <a href="#" class="qback" data-qback>‹ ${esc((d.lab || {}).name || "Lab")}</a>
    <div class="row"><span class="qid big">${esc(q.id)}</span><span class="tiny muted">${esc([q.field, q.direction].filter(Boolean).join(" › "))}${q.priority ? " · " + esc(q.priority) : ""}</span></div>
    <h1 class="qh"${MORPH.on ? ' style="view-transition-name:hero"' : ""}>${esc(q.title || q.id)}</h1>
    ${pipeline(q.stage, stages)}
    <div class="row">${badges(q)}</div>
    ${q.format_error ? `<div class="bad small">This file's header doesn't parse: ${esc(q.format_error)}</div>` : ""}
    ${s.Statement ? `<section class="qsec stmt"><h3>The question</h3><div class="md">${md(s.Statement)}</div></section>` : ""}
    ${s["Why it matters"] || q.significance ? `<section class="qsec"><h3>Why it matters</h3>${q.significance ? `<p class="small muted">${esc(q.significance)}</p>` : ""}${sec("Why it matters")}</section>` : ""}
    <section class="qsec"><h3>Where it stands</h3>
      ${best ? `<div class="best"><span class="dec-k">Best-supported finding</span>${claimRow(best)}</div>` : ""}
      ${claims.length ? `<div class="findings">${claims.filter((c) => c !== best).map((c) => claimRow(c)).join("")}</div>` : s.Claims ? sec("Claims") : '<p class="empty">No claims recorded yet.</p>'}
      <div class="kvrow">${q.obstacle ? `<div><span class="muted">Unresolved</span><span>${esc(q.obstacle)}</span></div>` : ""}${q.next_milestone ? `<div><span class="muted">Next milestone</span><span>${esc(q.next_milestone)}</span></div>` : ""}
        ${q.decision ? `<div><span class="muted">Waits on you</span><span>${esc(q.decision)}</span></div>` : ""}${(q.owners || []).length ? `<div><span class="muted">Researchers</span><span>${esc([].concat(q.owners).join(", "))}</span></div>` : ""}</div>
      ${fold("obligations", "Open obligations", sec("Obligations"))}${fold("milestones", "The plan: every milestone", sec("Milestones"))}</section>
    <section class="qsec"><h3>Evidence and verification</h3>
      ${(q.evidence || []).length ? `<div class="evid">${[].concat(q.evidence).map(evidence).join("")}</div>` : ""}
      ${fold("standing", "Claim standing, as recorded", standingTable(s["Claim standing"]))}${fold("verification", "Verification record", sec("Verification"))}
      ${fold("results", "Our results in detail", sec("Our results"))}${fold("prereg", "Preregistration", sec("Preregistration"))}
      <div class="qchecks"><span class="tiny muted">Ask for an independent check, by a different model family from the authors:</span>
        <div class="row"><button class="small" data-qcheck="derivation" title="Gets only the claims, definitions and background: no manuscript, no proposed proof">Blind derivation${fable("derivation")}</button>
        <button class="small" data-qcheck="audit" title="Gets the proposed proof and tries to break it">Adversarial audit${fable("audit")}</button>
        <button class="small" data-qcheck="reproduction" title="Re-runs computations, re-validates certificates, reproduces results from the artifacts">Reproduce evidence</button>
        <button class="small" data-qcheck="formalization" title="States and proves the claims in Lean 4 + Mathlib; Spider Lab's kernel check decides the verdict">Formalize in Lean</button>
        <button class="small" data-qcheck="statement" title="Checks that each Lean statement says exactly what its claim says; runs on the other model family from the formalizer">Statement audit</button></div></div></section>
    <section class="qsec"><h3>Understanding it</h3><div class="row levels">${LEVELS.map(([k, label]) => `<button class="chip ${LAB.level === k ? "on" : ""}" data-level="${k}">${label}</button>`).join("")}</div>
      <div class="md">${md(s[LAB.level] || `*No ${LAB.level.toLowerCase()} explanation yet; the steward adds it on its next update.*`)}</div>
      ${!s[LAB.level] && explain(q) ? `<div class="md muted small">${md(explain(q))}</div>` : ""}
      ${(q.terms || []).length ? `<div class="row chips-wrap"><span class="tiny muted">Concepts:</span>${[].concat(q.terms).map((t) => `<a href="#" class="chip" data-term="${esc(t)}">${esc(t)}</a>`).join("")}</div>` : ""}
      ${fold("prereq", "What to know first", sec("Prerequisites"))}</section>
    ${s["Established before us"] || s.Literature ? `<section class="qsec"><h3>Literature</h3>${fold("lit-prior", "Established before us", sec("Established before us"))}${fold("lit", "Literature", sec("Literature"))}</section>` : ""}
    ${s["Failed approaches"] || s.History ? `<section class="qsec"><h3>Attempts and history</h3>${fold("failed", "Approaches that failed", sec("Failed approaches"))}${fold("history", "History (append-only)", sec("History"))}</section>` : ""}
    <section class="qsec"><h3>Researchers and sessions</h3>
      <div class="fl-chips">${related.sort((a, b) => b.updated - a.updated).map((x) => `<a href="#" class="fl-s st-${esc(disp(x)[0])}" data-open="${esc(x.id)}" title="${esc(plain(x.last || "").slice(0, 300))}"><span class="sdot"></span>
        <b>${esc(String(x.title).replace(/^(Adversarial audit|Blind derivation|Evidence reproduction|Formalization|Statement audit): Q-[\w-]+ ?·? ?/, "$1 ").replace(new RegExp("^" + q.id + ":\\s*"), ""))}</b>
        <span class="muted">${esc(provShort(x))}</span> · ${esc(disp(x)[1])}${((d.autopilot || {}).sessions || []).includes(x.id) ? ' · <span class="fl-by">by steward</span>' : ""}${x.verdict ? ` · ${esc(String(x.verdict).split(" (")[0])}` : ""} · ${ago(x.updated)}</a>`).join("") || '<span class="empty">No sessions linked to this question.</span>'}</div>
      ${fold("tasks", "Assignments, as the registry records them", sec("Tasks"), !related.length)}
      <div class="row" style="margin-top:8px"><button class="small primary" data-qinvest title="Assign one researcher a concrete task toward the next milestone, briefed from the registry and linked to this question">New task</button>
        <button class="small" data-qdiscuss="${esc(q.id)}">Discuss with a reviewer</button></div></section>
    ${other.length ? `<section class="qsec"><h3>Other notes</h3>${other.map((k) => fold("x-" + k.toLowerCase().replace(/\W+/g, "-"), esc(k), sec(k))).join("")}</section>` : ""}
    <div class="tiny muted mono qfile">${esc(q.file)}${q.updated ? ` · updated ${esc(q.updated)}` : ""}</div></div>`;
  linkTerms($("#lab"), d.glossary);
  if (LAB.shownQ !== q.id) { $("#view-lab").scrollTop = 0; LAB.shownQ = q.id; }  // a new question starts at the top; a re-render keeps your place
}
function evidence(item) {
  let s = String(item), kind = "";
  const k = s.match(/^\s*(supports|challenges)\s*:\s*/i); if (k) { kind = k[1].toLowerCase(); s = s.slice(k[0].length); }
  const tag = kind ? `<span class="lb ${kind === "supports" ? "ok" : "bad"}">${kind}</span> ` : "";
  const [label, target] = s.includes("|") ? s.split("|").map((x) => x.trim()) : [s, s];
  if (/^https?:\/\//.test(target)) return `<div>${tag}<a class="ev" href="${esc(target)}" target="_blank" rel="noopener noreferrer">↗ ${esc(label)}</a></div>`;
  return `<div>${tag}<a class="ev" href="#" data-labfile="${esc(target)}">▤ ${esc(label)}<span class="tiny dim mono"> ${esc(target)}</span></a></div>`;
}

// Glossary: terms in lab text link to their entries.
function termIndex(glossary) {
  const idx = [];
  for (const g of glossary || []) for (const t of [g.term, ...[].concat(g.aliases || [])]) if (t && String(t).length > 2) idx.push([String(t), g]);
  return idx.sort((a, b) => b[0].length - a[0].length);
}
function linkTerms(root, glossary) {
  const idx = termIndex(glossary); if (!idx.length) return;
  const re = new RegExp(`\\b(${idx.map(([t]) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})\\b`, "i");
  const used = new Set();
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, { acceptNode: (n) => n.parentElement.closest("a,code,pre,.tex,button,summary,input,h1,.qid") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT });
  const nodes = []; while (walk.nextNode()) nodes.push(walk.currentNode);
  for (const node of nodes) {
    const m = node.nodeValue.match(re); if (!m) continue;
    const g = (idx.find(([t]) => t.toLowerCase() === m[1].toLowerCase()) || [])[1]; if (!g || used.has(g.slug)) continue;
    used.add(g.slug);
    const a = document.createElement("a"); a.href = "#"; a.className = "term"; a.dataset.term = g.slug; a.textContent = m[1];
    const after = node.splitText(m.index); after.nodeValue = after.nodeValue.slice(m[1].length); node.parentNode.insertBefore(a, after);
  }
}
function glossaryList(q) {
  const d = LAB.data[LAB.cur], box = $("[data-gl-list]"); if (!d || !box) return;
  if (!q) { box.innerHTML = ""; return; }  // the whole glossary only on a search, never as a wall of chips
  const list = (d.glossary || []).filter((g) => !q || `${g.term} ${[].concat(g.aliases || []).join(" ")}`.toLowerCase().includes(q.toLowerCase())).slice(0, 30);
  box.innerHTML = list.map((g) => `<a href="#" class="chip" data-term="${esc(g.slug)}">${esc(g.term)}</a>`).join(" ") || '<span class="muted">none</span>';
}
function termDialog(key) {
  const d = LAB.data[LAB.cur];
  const g = (d.glossary || []).find((x) => x.slug === key || String(x.term).toLowerCase() === String(key).toLowerCase()
    || [].concat(x.aliases || []).some((a) => String(a).toLowerCase() === String(key).toLowerCase()));
  if (!g) return toast(`“${key}” isn't in the glossary yet`, true);
  const s = g.sections || {};
  const root = labDialog(g.term, `${g.field ? `<div class="eyebrow">${esc(g.field)}</div>` : ""}${Object.entries(s).map(([k, v]) => `<section class="qsec">${k ? `<h3>${esc(k)}</h3>` : ""}<div class="md">${md(v)}</div></section>`).join("")}
    <div class="tiny muted">used in: ${(d.questions || []).filter((q) => [].concat(q.terms || []).some((t) => String(t).toLowerCase() === String(g.term).toLowerCase())).map((q) => `<a href="#" data-q="${esc(q.id)}">${esc(q.id)}</a>`).join(" · ") || "—"}</div>`);
  root.dataset.base = dirOf(g.file);
  linkTerms(root, (d.glossary || []).filter((x) => x !== g));
}
function labDialog(title, html) { const root = dialog(title, html); root.dataset.labdlg = "1"; return root; }
// Links inside a registry file are relative to that file (e.g. ../../candidates/x.md from lab/questions/);
// evidence entries in a header are relative to the repository root.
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
  const root = labDialog(f.path.split("/").pop(), `<div class="tiny muted mono">${esc(f.path)} · ${esc(f.branch)}</div>` + (f.markdown ? `<div class="md">${md(f.text)}</div>` : `<pre class="small">${esc(f.text)}</pre>`));
  root.dataset.base = dirOf(f.path);
  linkTerms(root, LAB.data[LAB.cur]?.glossary);
}

$("#lab").addEventListener("input", (e) => { if (e.target.matches("[data-gl-q]")) glossaryList(e.target.value); });
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-labsel],[data-labrefresh],[data-steward],[data-q],[data-qback],[data-level],[data-term],[data-labfile],[data-dec],[data-publish],[data-withdraw],[data-pubask],[data-prio],[data-prio-q],[data-qdiscuss],[data-qcheck],[data-qinvest],[data-lesson],#lab [data-path],#dlg [data-path]");
  if (!t || (!t.closest("#lab") && !t.closest("#dlg"))) return;
  if (t.matches("[data-path]") && !t.closest("#lab, [data-labdlg]")) return;  // a session's file link: app.js handles it
  ev.preventDefault(); ev.stopPropagation();
  try {
    if (t.dataset.labsel) await loadLab(t.dataset.labsel);
    else if (t.dataset.labrefresh !== undefined) { await loadLab(LAB.cur, true); toast("Fetched"); }
    else if (t.dataset.steward) {
      const r = await act(() => api(`/api/labs/${LAB.cur}/steward`, { provider: t.dataset.steward }), "Steward started");
      await loadLab(LAB.cur); if (r.session) openSession(r.session);
    } else if (t.dataset.q) {
      if ($("#dlg").open) $("#dlg").close();
      const id = t.dataset.q; LAB.lastQ = id;
      if (!LAB.q) LAB.scroll = $("#view-lab").scrollTop;  // come back to the same place in the overview
      history.pushState({ mcq: id }, "");  // the phone's back gesture returns to the overview
      transition("morph", () => { LAB.q = id; setView("lab"); renderLab(); }, $(".qt", t));
    } else if (t.dataset.qback !== undefined) {
      if ((history.state || {}).mcq) history.back(); else closeQuestion();
    }
    else if (t.dataset.level) { LAB.level = t.dataset.level; ls.set("mc-level", LAB.level); renderLab(); }
    else if (t.dataset.term) termDialog(t.dataset.term);
    else if (t.dataset.labfile) await labFileDialog(t.dataset.labfile);
    else if (t.dataset.path) await labFileDialog(t.dataset.path, t.closest("[data-base]")?.dataset.base || "");
    else if (t.dataset.dec) await decideLab(t);
    else if (t.dataset.publish) publishDialog(t.dataset.publish);
    else if (t.dataset.withdraw) {
      if (!confirm("Withdraw this publication from the public repository? It's removed in a new commit; git history and copies may keep the old version.")) return;
      const r = await act(() => api(`/api/labs/${LAB.cur}/withdraw`, { slug: t.dataset.withdraw }), "Withdrawn");
      if (r) toast(`Removed ${r.withdrawn.join(", ")}`);
    } else if (t.dataset.pubask) {
      const st = LAB.data[LAB.cur].steward; if (!st) return toast("This lab has no steward", true);
      await act(() => api(`/api/sessions/${st.id}/send`, { text: `The director asks you to draft a publication record for ${t.dataset.pubask}: it is reviewed or better. Prepare lab/publications/<slug>.md as the format describes (public text, post, files, checklist, dated novelty check), leave it at status draft or ready as the contribution standard allows, and say what is still missing if anything.` }), "Asked the steward");
    } else if (t.dataset.lesson !== undefined) {
      const r = await act(() => api(`/api/labs/${LAB.cur}/lesson`, { provider: "claude" }));
      openSession(r.session);
    } else if (t.dataset.qcheck) {
      const kind = t.dataset.qcheck, qid = LAB.q;
      const about = { derivation: ["⟡ Blind derivation", "The checker gets only the claims, the definitions and the established background, never the manuscript or proposed solution, and derives (or refutes) the claims itself."],
        audit: ["⚖ Adversarial audit", "The checker gets the proposed proof or manuscript and tries to break it: every step, the statement actually proved, counterexamples to the weakest steps."],
        reproduction: ["⟲ Evidence reproduction", "The checker finds the artifact behind every number, bound or certificate, re-runs or re-validates it, and reports match or mismatch."],
        formalization: ["∎ Formalization", "The agent states and proves the claims in the lab's pinned Lean 4 + Mathlib project. Its verdict is Spider Lab's own kernel check: pins unchanged, no sorry or extra axioms, a clean build, #print axioms."],
        statement: ["≡ Statement audit", "The checker compares each Lean statement and its definitions with the informal claim: quantifiers, hypotheses, encodings, boundary cases, anything weakened. It runs on the other model family from the formalizer."] }[kind];
      const root = dialog(`${about[0]} of ${qid}`, `<form class="stack" id="qc">
        <p class="small muted">${about[1]} It ends with a verdict, which goes to the lab steward to record with its mode. Pick a different model family from the authors.</p>
        ${agentFields("c_", { provider: (LAB.data[LAB.cur].checks || {})[kind]?.provider || (S.providers.claude?.ok ? "claude" : "codex"), model: (LAB.data[LAB.cur].checks || {})[kind]?.model || undefined })}
        <textarea name="focus" rows="2" placeholder="anything to focus on (optional)"></textarea>
        <div><button class="primary" type="submit">Start the check</button></div></form>`);
      wireAgentFields(root, "c_");
      $$('[name="c_claude_mode"], [name="c_codex_mode"]', root).forEach((x) => { x.closest("label").hidden = true; });
      $("#qc").onsubmit = async (e) => {
        e.preventDefault();
        const a = readAgent(root, "c_");
        const r = await act(() => api(`/api/labs/${LAB.cur}/check`, { question: qid, kind, provider: a.provider, model: a.model, focus: $('[name="focus"]', root).value }));
        $("#dlg").close(); openSession(r.session);
      };
    } else if (t.dataset.qinvest !== undefined) {
      const q = LAB.data[LAB.cur].questions.find((x) => x.id === LAB.q);
      const root = dialog(`▶ New task: ${q.id}`, `<form class="stack" id="qi">
        <p class="small muted">A task is a concrete assignment to one researcher toward a milestone. The researcher is briefed from the registry (statement, standing, milestones, claims, obligations, evidence) and the session is linked to ${esc(q.id)}, so its results land under the direction. Say what counts as done.</p>
        ${agentFields("i_", { provider: S.providers.codex?.ok ? "codex" : "claude" })}
        <textarea name="task" rows="4" required>${esc(q.next_milestone ? `Work toward the next milestone: ${q.next_milestone}\nDone when: ` : "")}</textarea>
        <div><button class="primary" type="submit">Start</button></div></form>`);
      wireAgentFields(root, "i_");
      $("#qi").onsubmit = async (e) => {
        e.preventDefault();
        const a = readAgent(root, "i_");
        const r = await act(() => api(`/api/labs/${LAB.cur}/investigate`, { question: q.id, provider: a.provider, model: a.model, task: $('[name="task"]', root).value }));
        $("#dlg").close(); openSession(r.session);
      };
    } else if (t.dataset.qdiscuss) {
      const q = LAB.data[LAB.cur].questions.find((x) => x.id === t.dataset.qdiscuss);
      const num = String(q.id).replace(/\D+/g, "").replace(/^0+/, "");
      const ids = [...S.sessions.values()].filter((x) => x.project === LAB.cur && x.relation !== "review"
        && (`${x.title} ${x.last || ""}`.includes(q.id) || (num && new RegExp(`#${num}\\b`).test(x.title)))).map((x) => x.id);
      reviewDialog(ids, `Let's talk about ${q.id}, ${q.title}. Where does it really stand, what is established versus claimed, and what should happen next? Explain anything I may not know.`);
    }
  } catch (e) { /* toasted */ }
}, true);
if (view === "lab") loadLab();  // app.js may have chosen the lab view before this file loaded

function closeQuestion() { LAB.lastQ = LAB.q; transition("morph", () => { LAB.q = null; renderLab(); }, $(".qh")); }
addEventListener("popstate", () => {  // the browser's back and forward move between the overview and question pages
  const want = (history.state || {}).mcq || null;
  if (want === LAB.q) return;
  if (!want) closeQuestion(); else if (view === "lab") { LAB.q = want; renderLab(); }
});
// Remember which folds the director keeps open (sections of the Lab and of question pages).
document.addEventListener("toggle", (ev) => {
  const el = ev.target;
  if (el.tagName === "DETAILS" && el.classList.contains("decision")) LAB.openDec[el.dataset.title] = el.open;
  else if (el.tagName === "DETAILS" && el.dataset.k && !el.closest(".decision")) ls.set("mc-open-" + el.dataset.k, el.open ? "1" : "0");
}, true);

// ---- the work queue -------------------------------------------------------------------------------
// What's running, what's next in order, and what each waiting step waits on, against what the lab can spend now: today's
// launches, each plan against its even weekly line, the day's Fable run, this PC's CPU. The steward queues the plan's
// next steps; the director moves, holds, removes or starts them; Spider Lab starts the first one that can run.
const PROV_NAME = { claude: "Claude", codex: "ChatGPT" };
const LOAD_NAME = { tokens: "tokens", cpu: "CPU", both: "tokens + CPU" }, LOAD_NEXT = { tokens: "cpu", cpu: "both", both: "tokens" };
const loadBadge = (load, id) => `<${id ? "button" : "span"} class="ld ld-${esc(load || "tokens")}"${id ? ` data-work="load" data-load="${LOAD_NEXT[load || "tokens"]}" data-id="${esc(id)}" title="What it mostly uses: tap to change"` : ""}>${LOAD_NAME[load || "tokens"]}</${id ? "button" : "span"}>`;
const hhmm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const sinceT = (t) => { const m = Math.max(0, (Date.now() / 1000 - t) / 60); return m < 1 ? "just now" : m < 90 ? Math.round(m) + " min ago" : (m / 60).toFixed(1) + " h ago"; };
function workCard(d) {
  const w = d.work; if (!w) return "";
  const a = w.availability || {}, qs = d.questions || [], qOf = (id) => qs.find((q) => q.id === id) || {};
  const av = (cls, label, sub) => `<div class="av ${cls}"><b>${esc(label)}</b><span>${esc(sub)}</span></div>`;
  const what = (i) => i.kind === "check" ? `${{ derivation: "Blind derivation", audit: "Adversarial audit", reproduction: "Reproduction", formalization: "Formalization", statement: "Statement audit" }[i.mode] || "Check"}` : "Task";
  // a step's row says what it is for (its `why`), the steward's full brief one tap away
  const brief = (i) => i.text || i.done_when ? `<details class="wk-brief"><summary>Brief${i.done_when ? " · done when" : ""}</summary>${i.text ? `<div>${esc(i.text)}</div>` : ""}${i.done_when ? `<div><b>Done when</b> ${esc(i.done_when)}</div>` : ""}</details>` : "";
  const chips = [];
  // (a daily cap of a thousand or more is no cap: only the at-once limit is worth a chip then)
  if (a.enabled) chips.push(a.launches.cap >= 1000 ? av(a.running >= a.max_concurrent ? "warn" : "ok", `${a.running} of ${a.max_concurrent} running`, "at once · no daily cap")
    : av(a.launches.frees ? "warn" : "ok", `${Math.max(0, a.launches.cap - a.launches.used)} of ${a.launches.cap} starts left today`,
      a.launches.frees ? `next frees ${hhmm(a.launches.frees)}` : `${a.running} of ${a.max_concurrent} at once running`));
  for (const [p, v] of Object.entries(a.providers || {})) chips.push(v.state === "unknown"
    ? (v.cap ? av(v.today >= v.cap ? "warn" : "dim", PROV_NAME[p] || p, `${Math.max(0, v.cap - v.today)} of ${v.cap} starts left today (weekly use not reported)`)
      : av("dim", PROV_NAME[p] || p, `${v.today} started today, no cap · weekly use not reported`))
    : av(v.state === "over" ? "warn" : v.state === "under" ? "ok" : "dim", `${PROV_NAME[p] || p}: ${Math.round(v.used)}% of the week`,
      v.state === "over" ? `ahead of the even ${Math.round(v.target)}%: its steps wait` : v.state === "under" ? `under the even ${Math.round(v.target)}%: room to spare` : `on the even ${Math.round(v.target)}%`));
  if (a.fable && a.fable.cap) chips.push(av(a.fable.used >= a.fable.cap ? "warn" : "ok", "Fable", a.fable.used >= a.fable.cap ? `used today · frees ${hhmm(a.fable.frees)}` : `${a.fable.cap - a.fable.used} of ${a.fable.cap} left today`));
  const room = a.cpu_room || {};
  if (a.cpu) chips.push(av(room.free != null && room.free < 2 ? "warn" : "ok", `CPU ${Math.round(a.cpu.load)}%`,
    room.free != null ? `about ${room.free} of ${a.cpu.cpus} cores free · ${a.cpu.reserve} kept for math` : `${a.cpu.reserve} of ${a.cpu.cpus} cores kept for math`));
  // running: this lab's working sessions (not the steward or tutor) and its long jobs
  const busy = (s) => LIVE.has(s.status) || Object.keys(s.bg || {}).length > 0 || ((s.wake || []).length > 0 && s.target);
  // (the steward's own session isn't a step running, even when it ran one that is now blocked)
  const run = [...S.sessions.values()].filter((s) => s.project === LAB.cur && !s.archived && busy(s) && !["steward", "tutor", "review"].includes(s.relation)
    && s.id !== (d.steward || {}).id);
  const qid = (s) => String(s.target || "").split(":")[2] || "";
  const runRows = run.map((s) => { const [dc, dt] = disp(s);
    const item = (w.queue || []).find((i) => i.session === s.id && i.status === "started");
    return `<a href="#" class="wk wk-run" data-open="${esc(s.id)}"><span class="sdot st-${esc(dc)}"></span><span class="wk-b"><span class="wk-t" title="${esc(s.title)}">${item ? `<span class="lb dim">${esc(what(item))}</span> ` : ""}${esc(item && item.why ? item.why : s.title)}</span>
      <span class="wk-meta"><b class="wk-doing">${esc(item && item.doing ? item.doing : dt)}</b> · ${esc(provShort(s))} · started ${sinceT(s.created)}${qid(s) ? ` · ${esc(qid(s))}` : ""}${item ? " · step " + esc(item.id) : ""}</span></span></a>`; });
  for (const j of ((a.cpu || {}).jobs || []).filter((j) => j.running)) {
    const pct = j.cpu_h != null && j.cap_cpu_hours ? Math.round(100 * j.cpu_h / j.cap_cpu_hours) : null;
    runRows.push(`<div class="wk wk-run"><span class="sdot st-running"></span><span class="wk-b"><span class="wk-t">${loadBadge("cpu")} ${esc(j.name)}</span>
      <span class="wk-meta">this PC${pct != null ? ` · ${pct}% of its ${j.cap_cpu_hours} CPU-hour budget` : ""}${j.workers ? ` · ${j.workers} solvers` : ""} · <a href="#" data-goto-compute>controls</a></span></span></div>`);
  }
  // a step's first sentence on the row (the steward's full brief is in its history and the title tooltip)
  const short = (t) => { t = String(t || "").trim(); const m = t.match(/^([\s\S]{20,180}?[.;:])(\s|$)/); return m ? m[1] : t.length > 180 ? t.slice(0, 177) + "…" : t; };
  const stepT = (i) => `<span title="${esc(i.text || "")}">${esc(String(i.why || "").trim() || short(i.text) || "as the plan says")}</span>`;
  // started steps whose session isn't among the busy ones (it errored, or sits idle about to hand back)
  for (const i of (w.queue || []).filter((i) => i.status === "started" && !run.some((s) => s.id === i.session))) {
    runRows.push(`<a href="#" class="wk wk-run" data-open="${esc(i.session || "")}"><span class="sdot st-${/stopped|gone/.test(i.doing || "") ? "error" : "idle"}"></span><span class="wk-b"><span class="wk-t">${loadBadge(i.load)} ${stepT(i)}</span>
      <span class="wk-meta">${esc(i.question)} · step ${esc(i.id)} · ${esc(i.doing || "started")}</span></span></a>`);
  }
  // interrupted steps: their session stopped mid-step; Spider Lab resumes them when their plan has room
  for (const i of (w.queue || []).filter((i) => i.status === "interrupted")) {
    const h = (i.history || []).slice(-1)[0] || {};
    runRows.push(`<div class="wk wk-run"><span class="sdot st-error"></span><span class="wk-b"><span class="wk-t">${loadBadge(i.load)} ${stepT(i)}</span>
      <span class="wk-meta">${esc(i.question)} · step ${esc(i.id)} · interrupted${h.note ? ": " + esc(h.note) : ""} · Spider Lab resumes it when its plan has room (attempt ${(i.attempts || 0) + 1} of 2)</span></span>
      <span class="wk-btns"><button class="small ghost" data-work="cancel" data-id="${esc(i.id)}" aria-label="Cancel">✕</button></span></div>`);
  }
  // waiting, in order
  const waiting = (w.queue || []).filter((i) => i.status === "queued" || i.status === "held");
  const firstGo = waiting.find((i) => i.status === "queued" && !i.block);
  const stId = (d.steward || {}).id;
  const who = (by) => by === "director" ? "you" : by === "mission control" ? "Spider Lab" : by && by === stId ? "steward" : by ? "an agent" : "";
  const runsOn = (i) => i.run_model ? modelName(i.run_model) : PROV_NAME[i.run_provider] || i.run_provider || "";
  const STEP = /your decision|comes after|waits for step|steps this week/;
  const byId = Object.fromEntries((w.queue || []).map((i) => [i.id, i]));
  const shortBlock = (b) => String(b || "").replace(/waits for step ([0-9a-f]{8}) \(.*\) to be done/i, (m, id) => `waits for step ${id}${(byId[id] || {}).why ? ` (${byId[id].why})` : ""}`);
  const wRows = waiting.map((i, k) => {
    const why = i.status === "held" ? `<div class="wk-why">Held${i.note ? `: ${esc(i.note)}` : " by you"}</div>`
      : !i.block ? `<div class="wk-why go">${i !== firstGo ? "Ready; waits its turn" : a.gate ? "Next in line" : "Starts within two minutes"}</div>`
      : `<div class="wk-why warn">${STEP.test(i.block) ? esc(shortBlock(i.block).replace(/^./, (c) => c.toUpperCase())) : "Waiting: " + esc(i.block)}</div>`;
    return `<div class="wk ${i.status === "held" ? "held" : ""}"><span class="wk-n">${k + 1}</span><span class="wk-b">
      <span class="wk-t"><span class="lb dim">${esc(what(i))}</span> ${loadBadge(i.load, i.id)} ${stepT(i)}</span>
      <span class="wk-meta"><a href="#" class="qid" data-q="${esc(i.question)}">${esc(i.question)}</a> · step ${esc(i.id)} · on ${esc(runsOn(i))}${who(i.by) ? " · queued by " + who(i.by) : ""} ${sinceT(i.added)}</span>
      ${why}${brief(i)}</span>
      <span class="wk-btns"><button class="small ghost" data-work="up" data-id="${esc(i.id)}" aria-label="Move up" ${k ? "" : "disabled"}>▲</button><button class="small ghost" data-work="down" data-id="${esc(i.id)}" aria-label="Move down" ${k < waiting.length - 1 ? "" : "disabled"}>▼</button>
        <button class="small ghost" data-work="${i.status === "held" ? "resume" : "hold"}" data-id="${esc(i.id)}">${i.status === "held" ? "Resume" : "Hold"}</button>
        ${i.kind === "task" ? `<button class="small ghost" data-work="provider" data-provider="${i.run_provider === "claude" ? "codex" : "claude"}" data-id="${esc(i.id)}" title="Run it on the other plan">On ${i.run_provider === "claude" ? "ChatGPT" : "Claude"}</button>` : ""}
        <button class="small" data-work="start" data-id="${esc(i.id)}" data-fable="${/fable/i.test(i.run_model || "") ? 1 : 0}">Start now</button>
        <button class="small ghost" data-work="cancel" data-id="${esc(i.id)}" aria-label="Cancel">✕</button></span></div>`; });
  // handed back: an agent stopped; the steward closes the step with its evidence (or you do)
  const review = (w.queue || []).filter((i) => i.status === "review");
  const revRows = review.map((i) => `<div class="wk review"><span class="wk-n">↩</span><span class="wk-b"><span class="wk-t"><span class="lb dim">${esc(what(i))}</span> ${stepT(i)}</span>
      <span class="wk-meta"><a href="#" class="qid" data-q="${esc(i.question)}">${esc(i.question)}</a> · step ${esc(i.id)} · handed back ${i.finished ? sinceT(i.finished) : ""}${i.session ? ` · <a href="#" data-open="${esc(i.session)}">its report</a>` : ""} · the steward closes it with its evidence</span>${brief(i)}</span>
      <span class="wk-btns"><button class="small ghost" data-work="done" data-id="${esc(i.id)}">Done…</button><button class="small ghost" data-work="failed" data-id="${esc(i.id)}">Failed…</button><button class="small ghost" data-work="reopen" data-id="${esc(i.id)}">Reopen</button></span></div>`);
  const idle = (w.idle || []).map((x) => `<div class="wk-flag"><b>${esc(x.question)}</b> has nothing running or queued${x.hours ? ` (quiet ${x.hours} h)` : ""} and waits on no decision. The steward is asked to queue its next steps.</div>`);
  // closed: every step's outcome, evidence and history (kept two weeks here, then archived, never deleted)
  const MARK = { done: "✓", failed: "✗", blocked: "⏸", cancelled: "–" }, CLS = { done: "ok", failed: "bad", blocked: "warn", cancelled: "dim" };
  const when = (t) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const closed = (w.queue || []).filter((i) => MARK[i.status]).sort((x, y) => (y.closed || 0) - (x.closed || 0));
  const closedRows = closed.map((i) => { const o = i.outcome || {};
    return `<details class="wk-closed"><summary><span class="wk-n">${MARK[i.status]}</span><span class="wk-b"><span class="wk-t"><span class="lb ${CLS[i.status]}">${esc(i.status)}</span> ${stepT(i)}</span>
      <span class="wk-meta">${esc(i.question)} · step ${esc(i.id)}${i.closed ? " · " + when(i.closed) : ""}${o.by ? " · by " + esc(who(o.by)) : ""}${o.note ? " · " + esc(o.note) : ""}</span></span></summary>
      <div class="wk-hist"><div><b>The step</b> ${esc(i.text || "")}</div>${o.evidence ? `<div><b>Evidence</b> ${esc(o.evidence)}</div>` : ""}${i.why ? `<div><b>Why it existed</b> ${esc(i.why)}</div>` : ""}
        ${(i.history || []).map((h) => `<div><span class="tiny muted">${when(h.ts)}</span> ${esc(h.status)}${h.by ? " · " + esc(who(h.by)) : ""}${h.note ? ": " + esc(h.note) : ""}</div>`).join("")}
        <div>${(i.sessions || [i.session]).filter(Boolean).map((x) => `<a href="#" data-open="${esc(x)}">session ${esc(x)}</a>`).join(" · ")}
        ${i.status !== "cancelled" ? ` <button class="small ghost" data-work="reopen" data-id="${esc(i.id)}">Reopen</button>` : ""}</div></div></details>`; });
  // the queue in order: the first few in full, the rest one tap away (what to accomplish and what's in the way is on the
  // directions above; how far each claim is from publication too)
  const SHOW = 5, more = wRows.length - SHOW;
  const nFailed = closed.filter((i) => i.status === "failed" && (i.closed || 0) > Date.now() / 1000 - 86400).length;
  return `<section class="work" id="lab-work"><div class="board-head"><h2 class="lab-h">Work</h2><span class="tiny muted">running, handed back, next in order</span><span class="grow"></span>${reasonPick('id="work-reason" class="small" aria-label="Why, for your next change (optional)"')}</div>
    <div class="avail">${chips.join("")}</div>
    <h3 class="wk-h">Running <span class="count">${runRows.length}</span></h3>${runRows.join("") || '<div class="empty">Nothing running.</div>'}
    ${revRows.length ? `<h3 class="wk-h">Handed back <span class="count">${revRows.length}</span></h3>${revRows.join("")}` : ""}
    <h3 class="wk-h">Up next <span class="count">${waiting.length}</span></h3>${idle.join("")}
    ${a.gate && (waiting.length || !a.enabled) ? `<div class="wk-flag">Nothing new starts yet: ${esc(a.gate)}.</div>` : ""}
    ${wRows.slice(0, SHOW).join("") || `<div class="empty">Nothing queued.${w.idle_report ? "" : " The steward adds the plan’s next steps here; Spider Lab starts them in this order whenever the limits allow."}</div>`}
    ${more > 0 ? `<details class="fold-more wk-more" data-k="work-more" ${openPref("work-more", false)}><summary>${chev} ${more} more queued</summary>${wRows.slice(SHOW).join("")}</details>` : ""}
    ${closedRows.length ? `<details class="fold" id="work-closed" data-k="work-done" ${openPref("work-done", false)}><summary><h3 class="wk-h">Closed <span class="count">${closedRows.length}</span>${nFailed ? ` <span class="lb bad">${nFailed} failed in the last day</span>` : ""}${chev}</h3></summary>${closedRows.join("")}</details>` : ""}</section>`;
}
async function refreshWork() {
  const pid = LAB.cur, d = LAB.data[pid]; if (!d || !d.available) return;
  try { d.work = await api(`/api/labs/${pid}/work`); } catch { return; }
  if (view === "lab" && !LAB.q && LAB.cur === pid) { if (typingDecision()) LAB.redraw = true; else renderLab(); }
}
setInterval(() => { if (view === "lab" && !LAB.q && document.visibilityState === "visible") refreshWork(); }, 60000);
$("#lab").addEventListener("click", async (e) => {
  const g = e.target.closest("[data-goto-compute]");
  if (g) { e.preventDefault(); setView("usage"); return; }
  const gd = e.target.closest("[data-goto-dec]");
  if (gd) { e.preventDefault(); const s = document.getElementById("lab-dec"); if (s) s.scrollIntoView({ behavior: "smooth", block: "start" }); return; }
  const gc = e.target.closest("[data-goto-closed]");
  if (gc) { e.preventDefault(); const f = document.getElementById("work-closed"); if (f) { f.open = true; f.scrollIntoView({ behavior: "smooth", block: "start" }); } return; }
  const gp = e.target.closest("[data-goto-pubs]");
  if (gp) { e.preventDefault(); const f = document.querySelector('[data-k="lab-pubs"]'); if (f) { f.open = true; f.scrollIntoView({ behavior: "smooth", block: "start" }); } return; }
  const t = e.target.closest("[data-work]"); if (!t) return;
  e.preventDefault(); e.stopPropagation();
  const action = t.dataset.work;
  if (action === "start" && !confirm(`Start this step now?${t.dataset.fable === "1" ? " It runs on Fable and uses the day's Fable run." : ""} Your tap doesn't count against autopilot's daily launches.`)) return;
  if ((action === "remove" || action === "cancel") && !confirm("Cancel this step? It stays in the record as cancelled.")) return;
  let evidence = null, note = null;
  if (action === "done") { evidence = prompt("Done: the commit, branch or file that shows the result"); if (!evidence) return; note = prompt("What it showed (optional)") || ""; }
  if (action === "failed") { note = prompt("Failed: what it found or why it failed (kept as a negative result)"); if (note === null) return; }
  if (action === "reopen") { note = prompt("Reopen: why it goes round again (e.g. a check found a gap)"); if (note === null) return; }
  t.disabled = true;
  try {
    const why = $("#work-reason");
    LAB.data[LAB.cur].work = await api(`/api/labs/${LAB.cur}/work`, { action, id: t.dataset.id, provider: t.dataset.provider || null, load: t.dataset.load || null, evidence, note, reason: (why && why.value) || null });
    if (action === "start") toast("Started");
  } catch (err) { toast(err.message, true); }
  renderLab();
});

// A question's Claim standing section as a table: claim, standing, who verified it, and the evidence (a link).
function standingTable(text) {
  const rows = String(text || "").split("\n").map((line) => line.match(/^\s*(?:[-*]\s*)?[*`]*(C\d+)[*`]*\s*[:|\u2013-]\s*[*`]*([A-Za-z-]+)[*`]*(.*)$/)).filter(Boolean);
  if (!rows.length) return text ? `<div class="md">${md(text)}</div>` : "";
  const field = (rest, key) => ((rest.split("|").map((x) => x.trim()).find((x) => x.toLowerCase().startsWith(key + ":")) || "").slice(key.length + 1).trim());
  const link = (ev) => !ev ? "—" : /^https?:\/\//.test(ev) ? `<a href="${esc(ev)}" target="_blank" rel="noopener noreferrer">${esc(ev.replace(/^https?:\/\/(www\.)?/, "").slice(0, 48))}…</a>`
    : `<a href="#" data-labfile="${esc(ev)}" class="mono">${esc(ev.split("/").pop())}</a>`;
  return `<table class="cs-table"><tr><th>Claim</th><th>Standing</th><th>Verified by</th><th>Evidence</th></tr>
    ${rows.map(([, c, st, rest]) => `<tr><td class="qid">${esc(c)}</td><td><span class="lb ${TIER(st.toLowerCase())[0]}">${esc(st.toLowerCase())}</span></td>
      <td>${esc(field(rest, "verified_by").replace(/, Spider Lab session \S+/, "") || "—")}</td><td>${link(field(rest, "evidence"))}</td></tr>`).join("")}</table>`;
}
