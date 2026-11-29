"use strict";
// Advisor: the director's read-only, cross-lab analyst (mc/advisor.py). It stays quiet: the Right-now digest is computed
// (no model call) and fetched only on entering this place or on Refresh; the model runs only when the director asks.
// The conversation is an ordinary session (relation "advisor"), so its replies stream like any other. The chat (the ask
// box, or the open conversation) comes first; the digest is under it.

const ADV = { digest: null, sessions: [], at: 0, err: "", conv: ls.get("sl-adv") || null, starting: false };
const STARTERS = ["What is stuck or spinning its wheels right now?", "Where did this week's tokens and compute go, and was it worth it?",
  "Is any work duplicated across labs or sessions?", "Does each steward's plan fit what I asked for?"];

V.advisor = {
  bar() { return { title: "Advisor", actions: ADV.conv ? `<button class="btn ghost sm" data-act="adv-new">${icon("plus", 15)}New conversation</button>` : "" }; },
  enter(opts = {}) {
    if (opts.conv) setConv(opts.conv);
    if (ADV.conv && !S.sessions.has(ADV.conv)) setConv(null);  // a conversation that's gone (or from another browser's state)
    if (!$("#v-advisor .adv")) buildAdvisor();
    loadDigest();
  },
  render() { renderAdvisor(); },
};
SL.openAdvisor = (sid) => go("advisor", { conv: sid });
function setConv(sid) { ADV.conv = sid; if (sid) ls.set("sl-adv", sid); else ls.del("sl-adv"); }
function buildAdvisor() {
  $("#v-advisor").innerHTML = `<div class="page wide adv">
    <header class="page-h"><div class="eyebrow">Read-only · across every lab</div>
      <p class="lede">It reads every lab, session, queue and ledger, answers when you ask, and never acts on its own.</p></header>
    <div class="adv-cols"><div class="adv-main"><section class="adv-conv" id="adv-conv" aria-label="Conversation"></section><section class="digest panel" id="adv-digest" aria-label="Right now"></section></div>
      <aside class="adv-rail" id="adv-past"></aside></div></div>`;
}
function loadDigest() {
  return single("advisor", async () => {
    try { const r = await api("/api/advisor"); ADV.digest = r.digest; ADV.sessions = r.sessions || []; ADV.at = Date.now(); ADV.err = ""; }
    catch (e) { ADV.err = e.message; }
    refresh("advisor");
  });
}
ACT["adv-refresh"] = () => loadDigest();
ACT["adv-new"] = () => { setConv(null); $("#adv-conv").innerHTML = ""; renderAdvisor(); SL.topbar(); setTimeout(() => $("#adv-ask textarea")?.focus(), 50); };
ACT["adv-open"] = (t) => openConv(t.dataset.conv);
ACT["adv-starter"] = (t) => { const ta = $("#adv-conv textarea"); if (ta) { ta.value = t.dataset.text; ta.dispatchEvent(new Event("input", { bubbles: true })); ta.focus(); } };
async function openConv(sid) {
  setConv(sid);
  if (!cache.get(sid)?.loaded) {
    try { const r = await api(`/api/sessions/${sid}`); S.sessions.set(sid, r.session); cache.set(sid, { events: r.events, loaded: true }); }
    catch (e) { toast(e.message, true); setConv(null); }
  }
  $("#adv-conv").innerHTML = "";
  renderAdvisor(); SL.topbar();
}
// The director's message: from his browser only (POST /api/advisor), so the advisor can quote him when he asks it to relay.
async function askAdvisor(text, sid) {
  const r = await api("/api/advisor", sid ? { text, session: sid } : { text, new: true });
  const s = r.session;
  S.sessions.set(s.id, s);
  if (!sid) {
    if (!cache.get(s.id)?.loaded) { const x = await api(`/api/sessions/${s.id}`); cache.set(s.id, { events: x.events, loaded: true }); }
    setConv(s.id); $("#adv-conv").innerHTML = ""; renderAdvisor(); SL.topbar();
  }
}
function digestHtml() {
  const d = ADV.digest;
  if (!d) return `<div class="digest-h"><h2 class="h2">Right now</h2><span class="grow"></span><button class="btn ghost sm" data-act="adv-refresh">${icon("refresh", 15)}Refresh</button></div>
    <p class="t3 small">${ADV.err ? esc(ADV.err) : "Reading Spider Lab's records…"}</p>`;
  const group = (k, lines) => {
    if (!lines || !lines.length) return "";
    const items = []; for (const l of lines) { const m = String(l).match(/^\s+-\s+(.*)$/); if (m && items.length) items[items.length - 1].sub.push(m[1]); else items.push({ t: String(l), sub: [] }); }
    return `<div class="dg-row"><div class="dg-k">${k}</div><ul class="dg-v">${items.map((i) => `<li>${esc(i.t)}${i.sub.length ? `<ul>${i.sub.map((x) => `<li class="${/^failed|^blocked/.test(x) ? "warn-t" : ""}">${esc(x)}</li>`).join("")}</ul>` : ""}</li>`).join("")}</ul></div>`;
  };
  return `<div class="digest-h"><h2 class="h2">Right now</h2><span class="t3 small" title="Computed from Spider Lab's records: no model call">as of ${d.at ? hhmm(d.at) : "—"} · no model call</span><span class="grow"></span>
      <button class="btn ghost sm" data-act="adv-refresh">${icon("refresh", 15)}Refresh</button></div>
    ${group("Running", d.running && d.running.length ? d.running : ["nothing running"])}${group("Labs", d.labs)}${group("Plans", d.plans)}${group("Machine", d.machine)}${group("Errors, 6 h", d.errors)}`;
}
function renderAdvisor() {
  if (!$("#v-advisor .adv")) buildAdvisor();
  patch($("#adv-digest"), digestHtml());
  const convs = [...new Map([...ADV.sessions, ...[...S.sessions.values()].filter((s) => s.relation === "advisor")].map((s) => [s.id, S.sessions.get(s.id) || s])).values()]
    .sort((a, b) => (b.updated || 0) - (a.updated || 0));
  patch($("#adv-past"), `<div class="rail-card"><div class="row"><h3 class="label grow">Conversations</h3>${ADV.conv ? `<button class="btn ghost sm" data-act="adv-new">${icon("plus", 14)}New</button>` : ""}</div>
    ${convs.length ? `<div class="list">${convs.map((s) => `<a href="#" class="li ${s.id === ADV.conv ? "on" : ""}" data-key="ac-${esc(s.id)}" data-act="adv-open" data-conv="${esc(s.id)}"><span class="sdot st-${esc(disp(s)[0])}"></span><span class="grow"><span class="li-t">${esc(String(s.title || "").replace(/^Advisor:\s*/, ""))}</span><span class="li-m">${ago(s.updated)} ago · ${esc(disp(s)[1])}</span></span></a>`).join("")}</div>`
      : '<p class="t3 small">None yet. Each costs tokens on your Claude plan only while you talk to it.</p>'}</div>`);
  const host = $("#adv-conv"), s = ADV.conv && S.sessions.get(ADV.conv);
  if (s && cache.get(s.id)?.loaded) {
    let pane = $(".pane", host);
    if (!pane || pane.dataset.sid !== s.id) {
      host.innerHTML = `<div class="adv-head" id="adv-head"></div>`;
      pane = SL.makePane(s.id, { advisor: true, send: (text) => askAdvisor(text, s.id) });
      host.appendChild(pane);
    }
    patch($("#adv-head"), `<span class="dec-t serif ell">${esc(String(s.title || "").replace(/^Advisor:\s*/, ""))}</span>${pill(...disp(s))}<span class="t3 small">${esc(provShort(s))}</span>`);
    SL.composerState(pane, s);
  } else if (ADV.conv && !cache.get(ADV.conv)?.loaded && S.sessions.has(ADV.conv)) {
    openConv(ADV.conv);
  } else if (!$("#adv-ask", host)) {
    host.innerHTML = `<form class="adv-ask panel" id="adv-ask"><h2 class="h2">Ask the advisor</h2>
      <p class="t3 small">Lead with the question; it reads what the question needs. It never runs unless you send something.</p>
      <div class="chips">${STARTERS.map((x) => `<button type="button" class="chip" data-act="adv-starter" data-text="${esc(x)}">${esc(x)}</button>`).join("")}</div>
      <div class="cbox"><textarea rows="2" placeholder="Ask the advisor anything about the labs…" aria-label="Ask the advisor"></textarea>
        <div class="c-row"><span class="grow"></span><button class="btn primary sm" type="submit">${icon("send", 15)}Ask</button></div></div></form>`;
    const form = $("#adv-ask", host), ta = $("textarea", form);
    ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !narrow()) { e.preventDefault(); form.requestSubmit(); } });
    ta.addEventListener("input", () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, innerHeight * 0.4) + "px"; });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = ta.value.trim(); if (!text) return;
      try { await busy($("button[type=submit]", form), askAdvisor(text)); } catch (err) { if (err.message !== "login required") toast(err.message, true); }
    });
  }
}
