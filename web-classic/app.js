"use strict";
// Spider Lab: one page for every conversation with every agent. No framework, no external
// requests. State comes from /api/state and then live from /api/stream (server-sent events).
// Everything agents write is untrusted text: it is escaped before it touches the page.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ls = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};
const S = { sessions: new Map(), approvals: [], projects: [], providers: {}, usage: {}, host: {}, repos: {}, lastEvent: 0 };
const cache = new Map();     // session id -> {events: [], loaded}
let panes = [];              // open session ids (two side by side on a computer)
let view = "chats";
const narrow = () => matchMedia("(max-width: 860px)").matches;
const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
// The bridge's machinery: a brass carriage under the active tab, instruments that power on in sequence when
// a view comes up, and view transitions where the browser has them (a shutter between views, a question's
// title that grows into its page). Purely visual: every action happens the same way without them.
const MORPH = { on: false };
function transition(kind, update, hero) {
  if (!document.startViewTransition || calm() || !boot.ready || transition.active) return update();
  if (hero) hero.style.viewTransitionName = "hero";
  transition.active = true; MORPH.on = kind === "morph"; document.documentElement.dataset.vt = kind;
  document.startViewTransition(update).finished.catch(() => {}).finally(() => {
    transition.active = false; MORPH.on = false; document.documentElement.removeAttribute("data-vt");
    $$('[style*="view-transition-name"]').forEach((e) => { e.style.viewTransitionName = ""; });
  });
}
function cascade(el) {
  if (!el || calm()) return;
  el.classList.remove("cascade"); void el.offsetWidth; el.classList.add("cascade");
  clearTimeout(el._cascade); el._cascade = setTimeout(() => el.classList.remove("cascade"), 1400);
}
function placeCarriage() {
  for (const bar of $$(".tabs-top, .tabs-bottom")) {
    let c = $(".carriage", bar);
    if (!c) { c = document.createElement("span"); c.className = "carriage"; c.setAttribute("aria-hidden", "true"); bar.appendChild(c); }
    const on = $("button.on", bar); if (!on || !bar.offsetWidth) continue;
    c.style.left = on.offsetLeft + "px"; c.style.width = on.offsetWidth + "px";
  }
}
// A pressure gauge: a needle over a 180-degree dial, red past 80%. Self-tests (sweeps) when it powers on. `mark` puts a
// bright tick where the needle should be (a plan's even weekly line).
function gauge(label, pct, sub, mark) {
  const v = pct == null ? null : Math.max(0, Math.min(100, pct));
  const pt = (p, r) => { const t = Math.PI * (1 - p / 100); return [(60 + r * Math.cos(t)).toFixed(2), (60 - r * Math.sin(t)).toFixed(2)]; };
  const ticks = Array.from({ length: 11 }, (_, i) => { const [a, b] = pt(i * 10, i % 5 ? 41 : 37), [c, d] = pt(i * 10, 46); return `<line x1="${a}" y1="${b}" x2="${c}" y2="${d}"/>`; }).join("")
    + (mark == null ? "" : (() => { const m = Math.max(0, Math.min(100, mark)), [a, b] = pt(m, 33), [c, d] = pt(m, 53); return `<line class="g-mark" x1="${a}" y1="${b}" x2="${c}" y2="${d}"/>`; })());
  const [rx, ry] = pt(80, 48);
  return `<div class="gauge ${v == null ? "off" : pct >= 100 ? "bad" : pct >= 80 ? "warn" : ""}" style="--a:${v == null ? -90 : -90 + 1.8 * v}deg">
    <svg viewBox="0 0 120 66" aria-hidden="true"><path class="g-track" d="M12 60 A48 48 0 0 1 108 60"/><path class="g-red" d="M${rx} ${ry} A48 48 0 0 1 108 60"/>
      <path class="g-fill" pathLength="100" stroke-dasharray="${v || 0} 100" d="M12 60 A48 48 0 0 1 108 60"/><g class="g-ticks">${ticks}</g>
      <g class="needle"><line x1="60" y1="60" x2="60" y2="17"/><circle cx="60" cy="60" r="4.5"/></g></svg>
    <b>${v == null ? "—" : Math.round(pct) + "%"}</b><span class="gl">${esc(label)}</span>${sub ? `<span class="tiny muted">${esc(sub)}</span>` : ""}</div>`;
}
// The status rail along the tab bar: indicator lamps for the link, the two plans and the work in flight.
function renderStrip() {
  const el = $("#strip"); if (!el) return;
  const u = S.usage || {}, cl = (u.claude || {}).info, wins = (u.codex || {}).windows || [];
  const lvl = (p) => p == null ? "off" : p >= 100 ? "bad" : p >= 80 ? "warn" : "ok";
  const cp = cl && cl.utilization != null ? 100 * cl.utilization : null, gp = wins.length ? Math.max(...wins.map((w) => w.usedPercent || 0)) : null;
  const work = [...S.sessions.values()].filter((s) => s.status === "running" || s.status === "starting").length;
  const lamp = (cls, label, title) => `<span class="lamp ${cls}" title="${esc(title || label)}"><i></i>${esc(label)}</span>`;
  el.innerHTML = lamp($("#conn").classList.contains("on") ? "ok" : "bad", "Link", "Live link to Spider Lab")
    + lamp(lvl(cp), `Claude ${cp == null ? "—" : Math.round(cp) + "%"}`, "Claude plan used")
    + lamp(lvl(gp), `ChatGPT ${gp == null ? "—" : Math.round(gp) + "%"}`, "ChatGPT plan used (the fuller window)")
    + lamp(work ? "run" : "off", `${work} working`) + (S.approvals.length ? lamp("warn", `${S.approvals.length} need you`) : "");
}
const LIVE = new Set(["starting", "running", "approval"]);
const STATUS = { starting: "starting", running: "working", approval: "needs you", idle: "idle", paused: "paused", ended: "ended", error: "error" };
// What a session is doing, as the director needs to know it: an idle session waiting on background work
// (its own tasks, a wake-up rule) or a watching reviewer isn't "your turn".
function disp(s) {
  const bg = Object.keys(s.bg || {}).length, wk = (s.wake || []).length;
  if (s.status === "idle" && bg) return ["bg", `background ×${bg}`];
  if (s.status === "idle" && wk) return ["bg", (s.wake || []).some((r) => r.every) ? "looping ↻" : "waiting ⏰"];
  if (s.status === "idle" && s.relation === "review" && (s.watch || {}).on) return ["bg", "watching"];
  return [s.status, STATUS[s.status] || s.status];
}
const NOTHING = /^\W*nothing\W*$/i;
// Quick asks under a reviewer's composer.
const ASKS = [["next steps", "What should happen next? Give me the top three next steps, most valuable first, and say which agent should do each."],
  ["evidence check", "Go through the main claims: which are established (and how), which are only claimed or conjectured, and what would falsify each?"],
  ["next experiment", "What is the single most informative next experiment or check, and what result would change our mind?"],
  ["literature", "What prior work or known results should we check this against before trusting it?"],
  ["risks", "What's risky, wrong, or unsupported in this work right now? Be specific."],
  ["summary", "Summarize where things stand in five lines or fewer."],
  ["draft my reply", "Draft my next message to the agent: only the exact text I should send, nothing around it."]];
const picked = new Set();     // sessions ticked on the home board for a review

// ---- api ------------------------------------------------------------------------------------
async function api(path, body, method) {
  const m = method || (body === undefined ? "GET" : "POST");
  const r = await fetch(path, { method: m, credentials: "same-origin",
    headers: m === "GET" ? {} : { "Content-Type": "application/json", "X-MC": "1" },
    body: body === undefined ? undefined : JSON.stringify(body) });
  if (r.status === 401) { showLogin(); throw new Error("login required"); }
  const j = await r.json().catch(() => ({}));
  // a director-only action from a browser that logged in before the director's own session secret existed: an action
  // asks for the login again; a background read just goes without (the page keeps working)
  if (r.status === 403 && j.relogin) {
    if (m === "GET") throw new Error(j.error || "log in again on this device");
    toast("This needs your login code (python -m mc login-code on the PC)", true); showLogin(); throw new Error("login required");
  }
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
async function act(fn, ok) {
  try { const r = await fn(); if (ok) toast(ok); return r; } catch (e) { if (e.message !== "login required") toast(e.message, true); throw e; }
}
function toast(t, bad) {
  const el = $("#toast"); el.textContent = (bad ? "⚠ " : "") + t; el.classList.add("on");
  clearTimeout(toast.h); toast.h = setTimeout(() => el.classList.remove("on"), bad ? 6000 : 2200);
}

// ---- formatting -----------------------------------------------------------------------------
function ago(t) {
  if (!t) return "";
  const ms = typeof t === "number" ? t * 1000 : Date.parse(t);
  const m = Math.round((Date.now() - ms) / 60000);
  if (m < 1) return "now"; if (m < 60) return `${m}m`; if (m < 1440) return `${Math.round(m / 60)}h`; return `${Math.round(m / 1440)}d`;
}
const clock = (t) => new Date(typeof t === "number" ? t * 1000 : t).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
// Why the director stepped in (optional, one tap): kept with the research record (mc/core.py REASONS).
const REASONS = [["", "why? (optional)"], ["correction", "fix an error"], ["redirect", "change approach"], ["scope", "change scope"],
  ["priority", "change priority"], ["resources", "limits or timing"], ["other", "other"]];
const reasonPick = (attrs) => `<select ${attrs} title="Why you're stepping in (optional): kept with the research record">${REASONS.map(([v, t]) => `<option value="${v}">${t}</option>`).join("")}</select>`;
const pill = (st, text) => `<span class="pill ${esc(st)}">${esc(text || STATUS[st] || st)}</span>`;
const provLabel = (s) => s.provider === "manual" ? (s.target || "manual") : s.provider === "codex" ? (s.model || "codex") : `claude${s.model && s.model !== "default" ? " · " + s.model : ""}`;
// A model as people say it: claude-opus-5-5 -> "Opus 5.5", gpt-6.2-sol -> "GPT-6.2 Sol"; anything else as written.
const modelName = (m) => { m = String(m || ""); let x = m.match(/^claude-([a-z]+)-(\d+)(?:-(\d+))?/i);
  if (x) return `${x[1][0].toUpperCase()}${x[1].slice(1)} ${x[2]}${x[3] ? "." + x[3] : ""}`;
  x = m.match(/^gpt-([\d.]+)(?:-([a-z]+))?/i); return x ? `GPT-${x[1]}${x[2] ? " " + x[2][0].toUpperCase() + x[2].slice(1) : ""}` : m; };
const provShort = (s) => s.provider === "manual" ? (s.target || "app") : s.provider === "codex" ? (s.model ? modelName(s.model) : "ChatGPT")
  : s.model && s.model !== "default" ? modelName(s.model) : "Claude";
const projName = (id) => (S.projects.find((p) => p.id === id) || {}).name || id || "no project";
const kfmt = (n) => (n || 0) >= 1e6 ? (n / 1e6).toFixed(1) + "M" : (n || 0) >= 1e3 ? Math.round(n / 1e3) + "k" : String(n || 0);
// Shell wrappers say nothing: show the command inside them.
function cleanCmd(s) {
  s = String(s || "");
  const m = s.match(/^"?[^"\s]*?(?:powershell|pwsh)(?:\.exe)?"?\s+(?:-\w+\s+)*?-Command\s+(['"]?)([\s\S]*)$/i)
    || s.match(/^(?:\/\S*\/)?(?:ba|z)?sh\s+-l?c\s+(['"]?)([\s\S]*)$/);
  let c = m ? m[2].trimEnd() : s;
  if (m && m[1] && c.endsWith(m[1])) c = c.slice(0, -1);
  return c.replace(/\\\\/g, "\\");
}

// One-line previews: the words without markdown or TeX syntax.
const plain = (v) => String(v || "").replace(/\\[()[\]]|\$\$?/g, "").replace(/\*\*|__|`/g, "").replace(/^#+\s*/gm, "")
  .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").replace(/\\(?:mathbb|text|mathrm|operatorname)\{([^}]*)\}/g, "$1")
  .replace(/\\([A-Za-z]+)/g, (a, n) => (TEX[n] && !TEX[n].includes("&") ? TEX[n] : n)).replace(/[{}]/g, "").replace(/\s+/g, " ").trim();
// Attention: what changed since the director last looked, and what has gone quiet mid-turn.
let seen = {};
try { seen = JSON.parse(ls.get("mc-seen") || "null") || null; } catch { seen = null; }
function markSeen(sid) { const s = S.sessions.get(sid); if (!s || !seen) return; seen[sid] = s.updated; ls.set("mc-seen", JSON.stringify(seen)); }
const unread = (s) => !!seen && !panes.includes(s.id) && !LIVE.has(s.status) && s.updated > (seen[s.id] ?? s.updated) + 1;
const stalled = (s) => s.status === "running" && Date.now() / 1000 - s.updated > 600;

// Inline TeX, readably and without a library: symbols, sub/superscripts, fractions, roots, blackboard letters.
const TEX = { alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ε", varepsilon: "ε", zeta: "ζ", eta: "η", theta: "θ", vartheta: "ϑ", iota: "ι", kappa: "κ", lambda: "λ", mu: "μ", nu: "ν", xi: "ξ", pi: "π", rho: "ρ", sigma: "σ", tau: "τ", phi: "φ", varphi: "φ", chi: "χ", psi: "ψ", omega: "ω",
  Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ", Pi: "Π", Sigma: "Σ", Phi: "Φ", Psi: "Ψ", Omega: "Ω", le: "≤", leq: "≤", ge: "≥", geq: "≥", lt: "&lt;", gt: "&gt;", ne: "≠", neq: "≠", approx: "≈", sim: "∼", simeq: "≃", equiv: "≡", cong: "≅", propto: "∝",
  cdot: "·", times: "×", div: "÷", pm: "±", mp: "∓", infty: "∞", in: "∈", notin: "∉", ni: "∋", subset: "⊂", subseteq: "⊆", supset: "⊃", supseteq: "⊇", cup: "∪", cap: "∩", setminus: "∖", emptyset: "∅", varnothing: "∅",
  to: "→", rightarrow: "→", leftarrow: "←", Rightarrow: "⇒", Leftarrow: "⇐", Leftrightarrow: "⇔", iff: "⇔", implies: "⇒", mapsto: "↦", forall: "∀", exists: "∃", neg: "¬", lnot: "¬", land: "∧", lor: "∨", wedge: "∧", vee: "∨", oplus: "⊕", otimes: "⊗",
  sum: "∑", prod: "∏", int: "∫", partial: "∂", nabla: "∇", ldots: "…", cdots: "⋯", dots: "…", vdots: "⋮", mid: "∣", nmid: "∤", lfloor: "⌊", rfloor: "⌋", lceil: "⌈", rceil: "⌉", langle: "⟨", rangle: "⟩", circ: "∘", star: "⋆", ast: "∗", prime: "′", ell: "ℓ", hbar: "ħ",
  bmod: " mod ", pmod: " mod ", mod: " mod ", log: "log", ln: "ln", exp: "exp", max: "max", min: "min", sup: "sup", inf: "inf", lim: "lim", deg: "deg", gcd: "gcd", det: "det", Pr: "Pr", sin: "sin", cos: "cos", tan: "tan", quad: " ", qquad: "  " };
const BB = { R: "ℝ", N: "ℕ", Z: "ℤ", Q: "ℚ", C: "ℂ", F: "𝔽", P: "ℙ", E: "𝔼" };
function tex(src, block) {
  let s = esc(String(src).trim()).replace(/\\(?:left|right|big|Big|bigg|Bigg|displaystyle)\b/g, "")
    .replace(/\\mathbb\{(\w)\}/g, (_, c) => BB[c] || c)
    .replace(/\\(?:text|textrm|mathrm|operatorname|textbf|mathbf)\{([^{}]*)\}/g, '<span class="tx">$1</span>')
    .replace(/\\(?:mathcal|mathit|mathsf|boldsymbol)\{([^{}]*)\}/g, "$1");
  for (let i = 0; i < 4; i++) {
    s = s.replace(/\\[dt]?frac\{([^{}]*)\}\{([^{}]*)\}/g, '<span class="frac"><span>$1</span><span>$2</span></span>')
      .replace(/\\sqrt\{([^{}]*)\}/g, '√<span class="ov">$1</span>')
      .replace(/\^\{([^{}]*)\}/g, "<sup>$1</sup>").replace(/_\{([^{}]*)\}/g, "<sub>$1</sub>");
  }
  s = s.replace(/\\([A-Za-z]+)/g, (all, n) => TEX[n] ?? n).replace(/\\[,;:! ]/g, " ").replace(/\\\\/g, "<br>").replace(/\\([{}%#&_$])/g, "$1")
    .replace(/\^(&[a-z]+;|.)/g, "<sup>$1</sup>").replace(/_(&[a-z]+;|.)/g, "<sub>$1</sub>").replace(/[{}]/g, "");
  return `<span class="tex${block ? " blk" : ""}">${s}</span>`;
}
// A link an agent wrote: web links open in a new tab, paths open in the session's file viewer.
function link(text, url) {
  const t = esc(text);
  if (/^https?:\/\//i.test(url)) return `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${t}</a>`;
  if (/^(\/?[A-Za-z]:[\\/]|[~.]{0,2}[\\/]|[\w.-]+[\\/])/.test(url) || /\.\w{1,5}(#.*)?$/.test(url)) return `<a href="#" data-path="${esc(url.replace(/^\/(?=[A-Za-z]:)/, "").replace(/#.*$/, ""))}">${t}</a>`;
  return `${t} <span class="muted">(${esc(url)})</span>`;
}

// Markdown, safely: headings, lists, quotes, fences, tables, inline code, bold, italics, links, math.
function md(src) {
  const lines = String(src || "").replace(/\r\n/g, "\n").split("\n");
  let out = "", list = null, li = null, para = [], inCode = false, code = [], table = null, quote = [];
  const inline = (raw) => {
    const keep = []; const stash = (h) => `\u0000${keep.push(h) - 1}\u0000`;
    const s = String(raw).replace(/`([^`]+)`/g, (_, c) => stash(`<code>${esc(c)}</code>`))
      .replace(/\\\((.+?)\\\)/g, (_, m) => stash(tex(m))).replace(/\\\[(.+?)\\\]/g, (_, m) => stash(tex(m, true)))
      .replace(/\$\$(.+?)\$\$/g, (_, m) => stash(tex(m, true)))
      .replace(/(^|[^\\$\w])\$([^\s$](?:[^$]*?[^\s$\\])?)\$(?![\w$])/g, (all, pre, m) => /[\\^_{}=<>]|^[A-Za-z]$/.test(m) ? pre + stash(tex(m)) : all)
      .replace(/\[([^\]]+)\]\(<([^>]+)>\)|\[([^\]]+)\]\(([^)\s]+)\)/g, (all, t1, u1, t2, u2) => stash(link(t1 ?? t2, u1 ?? u2)));
    return esc(s).replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/(^|[^*\w])\*([^*\s][^*]*)\*(?!\w)/g, "$1<em>$2</em>")
      .replace(/\u0000(\d+)\u0000/g, (_, i) => keep[+i]);
  };
  const flushPara = () => { if (para.length) { out += `<p>${inline(para.join(" "))}</p>`; para = []; } };
  const flushQuote = () => { if (quote.length) { out += `<blockquote>${inline(quote.join(" "))}</blockquote>`; quote = []; } };
  const flushLi = () => { if (li !== null) { out += `<li>${inline(li)}</li>`; li = null; } };
  const closeList = () => { flushLi(); if (list) { out += `</${list}>`; list = null; } };
  const closeTable = () => {
    if (!table) return;
    const rows = table.filter((r) => !/^\s*\|?\s*:?-{2,}/.test(r));
    out += '<div class="scroll"><table>' + rows.map((r, i) => "<tr>" + r.replace(/^\s*\||\|\s*$/g, "").split("|")
      .map((c) => i === 0 ? `<th>${inline(c.trim())}</th>` : `<td>${inline(c.trim())}</td>`).join("") + "</tr>").join("") + "</table></div>";
    table = null;
  };
  const closeAll = () => { flushPara(); flushQuote(); closeList(); closeTable(); };
  for (const line of lines) {
    if (/^\s*```/.test(line)) {
      if (inCode) { out += `<pre><code>${esc(code.join("\n"))}</code></pre>`; code = []; inCode = false; } else { closeAll(); inCode = true; }
      continue;
    }
    if (inCode) { code.push(line); continue; }
    if (/^\s*\|/.test(line)) { flushPara(); closeList(); (table = table || []).push(line); continue; }
    closeTable();
    let m;
    if (!line.trim()) { flushPara(); flushQuote(); flushLi(); continue; }
    if ((m = line.match(/^>\s?(.*)$/))) { flushPara(); closeList(); quote.push(m[1]); continue; }
    flushQuote();
    if ((m = line.match(/^(#{1,4})\s+(.*)$/))) { closeAll(); const n = Math.min(3, m[1].length); out += `<h${n}>${inline(m[2])}</h${n}>`; continue; }
    if ((m = line.match(/^\s*[-*]\s+(.*)$/)) || (m = line.match(/^\s*\d+[.)]\s+(.*)$/))) {
      const kind = /^\s*[-*]\s/.test(line) ? "ul" : "ol"; flushPara();
      if (list !== kind) { closeList(); out += `<${kind}>`; list = kind; } else flushLi();
      li = m[1]; continue;
    }
    if (list && /^\s+\S/.test(line) && li !== null) { li += " " + line.trim(); continue; }
    closeList(); para.push(line.trim());
  }
  if (inCode) out += `<pre><code>${esc(code.join("\n"))}</code></pre>`;
  closeAll();
  return out;
}
function diffHtml(text) {
  return esc(text).split("\n").map((l) => l.startsWith("+") && !l.startsWith("+++") ? `<span class="add">${l}</span>`
    : l.startsWith("-") && !l.startsWith("---") ? `<span class="del">${l}</span>` : l.startsWith("@@") ? `<span class="hunk">${l}</span>` : l).join("\n");
}

// ---- boot and live stream ---------------------------------------------------------------------
async function boot() {
  try {
    if (!boot.done && !(await fetch("/api/login", { credentials: "same-origin" }).then((r) => r.json()).catch(() => ({}))).authed) return showLogin();
    const st = await api("/api/state" + ($("#f-archived").checked ? "?archived=1" : ""));
    applyState(st);
    $("#login").hidden = true; $("#app").hidden = false;
    if (!boot.done) {
      boot.done = true; const app = $("#app"); app.classList.add("booting");
      setTimeout(() => { app.classList.remove("booting"); boot.ready = true; }, 1800);
      connect(); restore(); if (!panes.length && (ls.get("mc-view") || "lab") !== "chats") setView(ls.get("mc-view") || "lab");
      document.fonts?.ready.then(placeCarriage); addEventListener("resize", placeCarriage);
    }
    renderAll(); placeCarriage();
  } catch (e) { if (e.message !== "login required") toast(e.message, true); }
}
function applyState(st) {
  S.sessions = new Map(st.sessions.map((s) => [s.id, s]));
  if (!seen) { seen = Object.fromEntries(st.sessions.map((s) => [s.id, s.updated])); ls.set("mc-seen", JSON.stringify(seen)); }
  Object.assign(S, { approvals: st.approvals, projects: st.projects, providers: st.providers, usage: st.usage, host: st.host, repos: st.repos, pace: st.pace });
  S.lastEvent = Math.max(S.lastEvent, st.last_event || 0);
  const fp = $("#f-project");
  if (fp.options.length === 1) {
    fp.insertAdjacentHTML("beforeend", S.projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join(""));
    fp.value = ls.get("mc-project") || "";
  }
}
// The browser reconnects by itself and says where it stopped (Last-Event-ID), so missed events are replayed; status
// changes aren't events, so a reconnect also reloads the state. A stream the browser gave up on is reopened from the
// latest cursor.
function connect() {
  const es = new EventSource(`/api/stream?after=${S.lastEvent}`);
  es.onopen = () => {
    $("#conn").classList.add("on"); renderStrip();
    if (connect.lost) { connect.lost = false; boot(); }
  };
  es.onerror = () => {
    $("#conn").classList.remove("on"); renderStrip(); connect.lost = true;
    if (es.readyState === EventSource.CLOSED) setTimeout(connect, 5000);
  };
  es.onmessage = (m) => { try { handle(JSON.parse(m.data)); } catch (e) { console.error(e); } };
}
function handle(msg) {
  if (msg.type === "resync") { location.reload(); return; }  // missed more than the server replays: start fresh
  if (msg.type === "event") {
    const e = msg.event;
    if (e.id) S.lastEvent = Math.max(S.lastEvent, e.id);
    const c = cache.get(e.session);
    if (c && c.loaded) {
      if (e.id && c.events.some((x) => x.id === e.id)) return;
      if (e.kind !== "delta") c.events.push(e);
      if (panes.includes(e.session)) drawEvent(e.session, e, true);
    }
  } else if (msg.type === "session") {
    const before = S.sessions.get(msg.session.id), s = msg.session;
    S.sessions.set(s.id, s);
    if (panes.includes(s.id) && document.visibilityState === "visible") markSeen(s.id);
    if (before && LIVE.has(before.status) && before.status !== s.status && s.relation !== "review")
      notify(s.status === "approval" ? `Needs you: ${s.title}` : s.status === "error" ? `Error: ${s.title}` : `Done: ${s.title}`, plain(s.last).slice(0, 140), s.id);
    renderList(); renderPaneHead(msg.session.id); renderHomeSoon();
  } else if (msg.type === "queue") {
    if (view === "lab" && typeof refreshWork === "function") refreshWork();
  } else if (msg.type === "suggestion") {
    popSuggestion(msg);
  } else if (msg.type === "approvals") {
    S.approvals = msg.approvals; renderNeeds(); renderHomeSoon();
  } else if (msg.type === "usage") {
    S.usage = msg.usage; if (view === "usage") renderUsage(); renderBadges();
  } else if (msg.type === "project") {
    if (view === "projects") loadProjects();
  } else if (msg.type === "notice") toast(msg.text, msg.level === "bad");
}

// ---- the session list ------------------------------------------------------------------------
function renderAll() { renderList(); renderNeeds(); renderBadges(); renderHome(); for (const sid of panes) renderPaneHead(sid); }
function visibleSessions() {
  const p = $("#f-project").value, arch = $("#f-archived").checked;
  return [...S.sessions.values()].filter((s) => (!p || s.project === p) && (arch || !s.archived));
}
function renderList() {
  const ss = visibleSessions().sort((a, b) => b.updated - a.updated);
  const rv = (s) => s.relation === "review";
  const rank = (s) => s.status === "running" || s.status === "starting" ? 0 : disp(s)[0] === "bg" ? 1 : s.status === "idle" ? (unread(s) ? 2 : 3) : 4;
  const rest = ss.filter((s) => s.status !== "approval"), labs = [...new Set(rest.map((s) => s.project || ""))];
  labs.sort((a, b) => Math.min(...rest.filter((s) => (s.project || "") === a).map(rank)) - Math.min(...rest.filter((s) => (s.project || "") === b).map(rank)) || projName(a).localeCompare(projName(b)));
  const groups = [["Needs you", ss.filter((s) => s.status === "approval")],
    ...labs.map((p) => [projName(p) || "No lab", rest.filter((s) => (s.project || "") === p).sort((a, b) => rank(a) - rank(b) || b.updated - a.updated)])];
  const nu = ss.filter(unread).length, nw = ss.filter((s) => s.status === "running" || s.status === "starting").length;
  $("#side-stats").innerHTML = `<span class="ss live">${nw} working</span><span class="ss need">${S.approvals.length} need you</span><span class="ss new">${nu} new</span>
    <span class="grow"></span>${"Notification" in window && Notification.permission === "default" ? '<button class="small ghost" data-notif title="Turn on notifications">🔔</button>' : ""}<button class="small ghost" data-review-picked title="Review chats">◎</button><button class="small ghost" data-broadcast title="Message several agents">⇶</button>`;
  document.title = (S.approvals.length + nu ? `(${S.approvals.length + nu}) ` : "") + "Spider Lab";
  $("#session-list").innerHTML = groups.filter(([, l]) => l.length).map(([g, l]) => `<div class="group">${g} <span>${l.length}</span></div>` + l.map(item).join("")).join("")
    || `<p class="muted small" style="padding:8px">No sessions yet.</p>`;
}
const ROLE = { verify: "checker", continue: "continuation", review: "reviewer", tutor: "tutor", steward: "steward", investigation: "task" };
function item(s) {
  const rel = { verify: "✓ ", continue: "↪ ", review: "◎ ", tutor: "📖 ", steward: "▤ ", investigation: "▶ " }[s.relation] || "";
  const w = s.watch || {};
  const [dc, dt] = disp(s);
  return `<div class="sitem st-${esc(dc)} ${panes.includes(s.id) ? "open" : ""} ${unread(s) ? "unread" : ""}" data-open="${esc(s.id)}">
    <span class="sdot" title="${esc(dt)}"></span><span class="t">${rel}${esc(s.title)}</span><span class="when">${ago(s.updated)}</span>
    <span class="sub">${ROLE[s.relation] ? `${ROLE[s.relation]} · ` : ""}${esc(dt)} · <span class="prov ${esc(s.provider)}">${esc(provShort(s))}</span>${s.relation === "review" && w.on ? ` · ${(w.targets || []).length} chat${(w.targets || []).length > 1 ? "s" : ""}` : ""}${s.verdict ? " · " + esc(s.verdict) : ""}${stalled(s) ? ' · <b class="warnt">stalled?</b>' : ""}</span>
    ${s.last ? `<span class="last">${esc(plain(s.last))}</span>` : ""}</div>`;
}

// ---- the home board: what is happening, and what needs the director ------------------------
function renderHomeSoon() { clearTimeout(renderHomeSoon.t); renderHomeSoon.t = setTimeout(renderHome, 150); }
// One plain sentence for the greeting: what is working and what waits on the director.
function summaryLine() {
  const ss = [...S.sessions.values()].filter((s) => !s.archived && s.relation !== "review");
  const w = ss.filter((s) => s.status === "running" || s.status === "starting").length, bg = ss.filter((s) => disp(s)[0] === "bg").length, a = S.approvals.length;
  const parts = [w ? `${w} ${w === 1 ? "session is" : "sessions are"} working` : "Nothing is running", bg ? `${bg} in the background` : "", a ? `${a} ${a === 1 ? "needs" : "need"} you` : "nothing needs you"].filter(Boolean);
  return parts.join(", ").replace(/, ([^,]*)$/, " and $1") + ".";
}
function renderHome() {
  const el = $("#home"); if (!el || panes.length) return;
  const ss = visibleSessions().sort((a, b) => b.updated - a.updated);
  const work = ss.filter((s) => s.relation !== "review"), rvs = ss.filter((s) => s.relation === "review");
  const n = (f) => ss.filter(f).length;
  const u = S.usage || {}, cl = (u.claude || {}).info, cx = u.codex;
  const card = (s) => {
    const w = s.watch || {};
    const [dc, dt] = disp(s);
    return `<div class="scard st-${esc(dc)} ${picked.has(s.id) ? "picked" : ""} ${unread(s) ? "unread" : ""}" data-open="${esc(s.id)}">
      <div class="sc-top"><span class="sdot"></span><span class="prov ${esc(s.provider)}">${esc(provShort(s))}</span><span class="sc-st">${esc(dt)}${stalled(s) ? ' · <b class="warnt">stalled?</b>' : ""}${unread(s) ? ' · <b class="newt">new</b>' : ""}</span><span class="grow"></span>
        ${s.relation === "review" ? "" : `<label class="pick" title="Select for a review"><input type="checkbox" data-pick="${esc(s.id)}" ${picked.has(s.id) ? "checked" : ""}></label>`}</div>
      <div class="sc-title">${s.relation === "review" ? "◎ " : ""}${esc(s.title)}</div>
      <div class="sc-meta">${esc(projName(s.project))} · ${ago(s.updated)} ago${s.branch ? ` · ⎇ ${esc(s.branch)}` : ""}${s.relation === "review" ? ` · ${w.on ? "watching" : "not watching"} ${(w.targets || []).length}` : ""}${(s.wake || []).length ? " · ⏰ wake-up set" : ""}</div>
      <div class="sc-last">${esc(plain(s.last) || "—")}</div>
      <div class="sc-actions"><button class="small" data-open="${esc(s.id)}">Open</button>${s.relation === "review" ? "" : `<button class="small" data-review="${esc(s.id)}">Review</button>`}</div></div>`;
  };
  const host = S.host || {};
  el.innerHTML = `<div class="home">${recapHtml()}
    <div class="greet"><div class="eyebrow">${esc(new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" }))}</div>
      <h1>${(() => { const h = new Date().getHours(); return h < 5 ? "Good night" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening"; })()}</h1>
      <p>${esc(summaryLine())}</p></div>
    ${flightHtml()}
    ${S.approvals.length ? `<div class="needs-card"><h2>Needs you</h2>${S.approvals.map((a) => `<div class="small"><a href="#" data-open="${esc(a.session)}">${esc((S.sessions.get(a.session) || {}).title || a.session)}</a> · ${esc(cleanCmd(a.title))}</div>`).join("")}</div>` : ""}
    <div class="board-head"><h2>Sessions</h2><span class="grow"></span>
      ${picked.size ? `<span class="tiny muted">${picked.size} selected</span><button class="small" data-review-picked>Review</button><button class="small" data-broadcast>Message</button><button class="small" data-bulk="archive">Archive</button><button class="small ghost" data-bulk="clear">Clear</button>`
      : `<button class="small" data-broadcast title="Send one message to several agents">Message agents</button>`}<button class="small primary" data-new>New session</button></div>
    ${[...new Set(work.map((s) => s.project || ""))].map((p) => `<div class="lab-group"><div class="eyebrow">${esc(projName(p) || "No lab")}</div>
      <div class="board">${work.filter((s) => (s.project || "") === p).map(card).join("")}</div></div>`).join("") || `<p class="muted">No sessions yet. <a href="#" data-new>Start one</a>.</p>`}
    ${rvs.length ? `<div class="board-head"><h2>Reviewers</h2></div><div class="board">${rvs.map(card).join("")}</div>` : ""}
  </div>`;
}
// Desktop notifications while the tab is in the background (the director opts in once).
async function notify(title, body, sid) {
  if (!("Notification" in window) || Notification.permission !== "granted" || (document.visibilityState === "visible" && panes.includes(sid))) return;
  try {
    const reg = await navigator.serviceWorker?.getRegistration();
    if (reg) return await reg.showNotification(title, { body, tag: sid, data: { sid }, icon: "/static/icon-192.png", badge: "/static/icon-192.png" });
  } catch { /* fall back to a page notification */ }
  try { const n = new Notification(title, { body, tag: sid }); n.onclick = () => { window.focus(); openSession(sid); n.close(); }; } catch { /* not supported here */ }
}
async function askNotifications() {
  if (pushable()) { await act(enablePush, "Notifications on: decisions, discoveries and issues reach this device"); renderList(); return renderPush(); }
  const r = await Notification.requestPermission(); toast(r === "granted" ? "Notifications on" : `Notifications ${r}`); renderList();
}
// Push from the server (mc/notify.py): decisions, discoveries and issues reach the phone even with the page closed.
// On an iPhone this works only from the Home Screen app (Share → Add to Home Screen), and the permission prompt
// needs a tap, so it's asked from a button, never on load.
const PUSH = { st: null, on: false };
const pushable = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const standalone = () => window.matchMedia?.("(display-mode: standalone)").matches || navigator.standalone === true;
const iosDevice = () => /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const keyBytes = (b64) => Uint8Array.from(atob((b64 + "===".slice((b64.length + 3) % 4)).replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
async function enablePush() {
  if (!pushable()) throw new Error(iosDevice() && !standalone() ? "add Spider Lab to the Home Screen first (Share → Add to Home Screen), then open it from there" : "this browser can't receive push notifications");
  if (Notification.permission !== "granted" && (await Notification.requestPermission()) !== "granted") throw new Error("notifications weren't allowed");
  const st = await api("/api/push"), reg = await navigator.serviceWorker.ready;
  let sub = await reg.pushManager.getSubscription();
  if (sub && sub.options?.applicationServerKey && btoa(String.fromCharCode(...new Uint8Array(sub.options.applicationServerKey))) !== btoa(String.fromCharCode(...keyBytes(st.key)))) { await sub.unsubscribe(); sub = null; }
  sub = sub || await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(st.key) });
  PUSH.st = await api("/api/push/subscribe", { subscription: sub.toJSON() }); PUSH.on = true;
}
async function disablePush() {
  const sub = pushable() ? await (await navigator.serviceWorker.ready).pushManager.getSubscription() : null;
  if (sub) { PUSH.st = await api("/api/push/unsubscribe", { endpoint: sub.endpoint }); await sub.unsubscribe(); }
  PUSH.on = false;
}
async function loadPush() {
  try {
    PUSH.st = await api("/api/push");
    const sub = pushable() ? await (await navigator.serviceWorker.getRegistration())?.pushManager.getSubscription() : null;
    PUSH.on = !!(sub && (PUSH.st.devices || []).some((d) => d.endpoint === sub.endpoint));
  } catch { /* shown as off */ }
  renderPush();
}
function pushHtml() {
  const st = PUSH.st || {}, s = st.settings || {}, n = (st.devices || []).length;
  if (!pushable()) return `<p class="tiny muted">${iosDevice() && !standalone() ? "On iPhone: Share → Add to Home Screen, open Spider Lab from there, then turn notifications on here." : "This browser can't receive push notifications; open Spider Lab on your phone."}</p>`;
  const box = (k, label, sub) => `<label class="pickrow"><input type="checkbox" data-pushset="${k}" ${s[k] !== false ? "checked" : ""} ${PUSH.on ? "" : "disabled"}><strong>${label}</strong><span class="muted">${sub}</span></label>`;
  return `<div class="row"><span>${pill(PUSH.on ? "ok" : "idle", PUSH.on ? "on" : "off")} for this device</span><span class="grow"></span>
      ${PUSH.on ? '<button class="small ghost" data-push="test">Send a test</button><button class="small ghost" data-push="off">Turn off</button>' : '<button class="small" data-push="on">Turn on</button>'}</div>
    ${box("decision", "Decisions", "a new inbox item, a release ready to publish")}
    ${box("discovery", "Discoveries", "a claim reaching reviewed or higher")}
    ${box("issue", "Issues", "a session crash, a plan's limit, low disk, the farm down")}
    <div class="row"><label class="tiny muted">Quiet hours (only issues come through) <input data-pushquiet value="${esc(s.quiet ?? "23:00-07:00")}" size="11" ${PUSH.on ? "" : "disabled"}></label></div>
    <p class="tiny muted">Short and generic: a push names the lab and what happened, never research content; tapping it opens the page. ${n} device${n === 1 ? "" : "s"} subscribed.</p>`;
}
function renderPush() { const el = $("#notif-panel"); if (el) el.innerHTML = pushHtml(); }
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-push]"); if (!t) return;
  const a = t.dataset.push;
  try {
    if (a === "on") await act(enablePush, "Notifications on");
    else if (a === "off") await act(disablePush, "Notifications off on this device");
    else if (a === "test") await act(async () => {
      const r = await api("/api/push/test", {}), bad = Object.entries(r.sent || {}).filter(([, c]) => !(c >= 200 && c < 300));
      if (bad.length) throw new Error(`the push service answered ${bad.map(([h, c]) => `${h}: ${c || "no connection"}`).join(", ")}`);
    }, "Test sent: it should arrive in a few seconds");
  } catch { /* act showed it */ }
  renderPush(); renderList();
});
document.addEventListener("change", async (ev) => {
  const t = ev.target.closest("[data-pushset],[data-pushquiet]"); if (!t) return;
  const body = t.dataset.pushset !== undefined ? { [t.dataset.pushset]: t.checked } : { quiet: t.value.trim() };
  try { await act(async () => { PUSH.st = await api("/api/push/settings", body); }, "Saved"); } catch { /* act showed it */ }
  renderPush();
});
function popSuggestion(m) {
  notify(`◎ ${m.title || "Reviewer"}`, plain(m.text).slice(0, 160), m.reviewer);
  const host = $("#pops"); const el = document.createElement("div"); el.className = "pop";
  el.innerHTML = `<div class="pop-head"><span>◎ ${esc(m.title || "reviewer")}</span><button class="ghost" data-x aria-label="Dismiss">✕</button></div>
    <div class="pop-body md">${md(m.text)}</div><div class="row"><button class="small primary" data-open="${esc(m.reviewer)}" data-split>Discuss</button>
    ${(m.sessions || []).slice(0, 2).map((t) => `<button class="small" data-open="${esc(t)}">open ${esc(((S.sessions.get(t) || {}).title || "chat").slice(0, 24))}</button>`).join("")}</div>`;
  el.addEventListener("click", (e) => { if (e.target.closest("[data-x],[data-open]")) el.remove(); });
  host.prepend(el); while (host.children.length > (narrow() ? 1 : 3)) host.lastChild.remove();
  setTimeout(() => el.classList.add("gone"), 30000); setTimeout(() => el.remove(), 30600);
}
function renderNeeds() {
  const a = S.approvals;
  $("#needs").innerHTML = a.length ? `<strong>${a.length} waiting for you</strong>` + a.slice(0, 5).map((x) => {
    const s = S.sessions.get(x.session) || {};
    return `<div class="small" style="margin-top:4px"><a href="#" data-open="${esc(x.session)}">${esc(s.title || x.session)}</a>: ${esc(x.title)}</div>`;
  }).join("") : "";
  $("#needs-badge").textContent = a.length || "";
}
function renderBadges() {
  const b = Object.keys((S.usage || {}).blocked || {}).length;
  $("#usage-badge").textContent = b ? "!" : "";
  renderStrip();
}

// ---- a session pane --------------------------------------------------------------------------
async function openSession(sid, split) {
  if (!cache.get(sid)?.loaded) {
    const r = await api(`/api/sessions/${sid}`);
    S.sessions.set(sid, r.session);
    cache.set(sid, { events: r.events, loaded: true });
  }
  if (panes.includes(sid)) { /* already open */ }
  else if (split && !narrow() && panes.length) panes = [panes[panes.length - 1], sid];
  else panes = [sid];
  ls.set("mc-panes", JSON.stringify(panes)); markSeen(sid);
  setView("chats");
  $("#app").classList.add("in-session");
  renderPanes(); renderList();
}
function closePane(sid) {
  panes = panes.filter((x) => x !== sid); ls.set("mc-panes", JSON.stringify(panes));
  if (!panes.length) $("#app").classList.remove("in-session");
  renderPanes(); renderList(); renderHome();
}
function renderPanes() {
  const host = $("#panes");
  for (const el of $$(".pane", host)) if (!panes.includes(el.dataset.sid)) el.remove();
  for (const sid of panes) {
    if (!$(`.pane[data-sid="${sid}"]`, host)) {
      const el = document.createElement("div");
      el.className = "pane" + (ls.get("mc-reading") === "1" ? " reading" : "") + ((S.sessions.get(sid) || {}).relation === "tutor" ? " book" : ""); el.dataset.sid = sid;
      el.innerHTML = `<div class="pane-head"></div><div class="log"></div>
        <form class="composer"><div class="chips"></div><div class="atts"></div><span class="ps1" aria-hidden="true">›</span><textarea rows="1" placeholder="Message…" aria-label="Message"></textarea>
        <div class="row"><input type="file" multiple hidden><button type="button" class="small attach" title="Attach files (or paste or drop them here)" aria-label="Attach files">＋</button><button type="button" class="small mic" title="Dictate" hidden>Mic</button><button type="button" class="small danger stop" hidden>Stop</button>${reasonPick('class="small why" aria-label="Why (optional)"')}<button class="primary send" type="submit">Send</button></div>
        <div class="hint"></div></form>`;
      host.appendChild(el);
      wireComposer(el, sid);
      const log = $(".log", el);
      for (const e of cache.get(sid).events) drawEvent(sid, e, false);
      keepPlace(log);
    }
    renderPaneHead(sid);
  }
  // keep DOM order equal to panes order; moving a pane that's already in place would reset its scroll
  const want = panes.map((sid) => $(`.pane[data-sid="${sid}"]`, host));
  if (want.some((el, i) => host.children[i] !== el)) for (const el of want) host.appendChild(el);
}
// A log remembers where the reader is (at the latest messages, or a place further up) and returns there whenever it
// comes back into view: on a phone, back to the list and reopening, or a tab switch, hides it, and a hidden log loses
// its scroll. A log at the latest messages stays there when it gets shorter (the keyboard) or taller.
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
function pinBottom(log, behavior) {
  log._pin = true; clearTimeout(log._pinT);
  log.scrollTo({ top: log.scrollHeight, behavior });
  log._pinT = setTimeout(() => { log._pin = false; if (log._keep && log.clientHeight) { log._keep.bottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80; log._keep.top = log.scrollTop; } }, 700);
}
function renderPaneHead(sid) {
  const el = $(`.pane[data-sid="${sid}"]`); const s = S.sessions.get(sid);
  if (!el || !s || $(".title.editing", el)) return;
  const live = LIVE.has(s.status);
  const rv = s.relation === "review", w = s.watch || {};
  const us = s.usage || {};
  const tech = [s.id, s.branch ? "branch " + s.branch : "", us.turns ? `${kfmt(us.input_tokens)} tokens in, ${kfmt(us.output_tokens)} out, ${us.turns} turns` : ""].filter(Boolean).join(" · ");
  const targets = rv ? (w.targets || []).map((t) => S.sessions.get(t)).filter(Boolean) : [];
  $(".pane-head", el).innerHTML = `<button class="ghost back" data-back title="Back">‹</button>
    <div class="grow"><div class="title" data-rename title="Click to rename">${rv ? "◎ " : ""}${esc(s.title)}</div>
      <div class="meta" title="${esc(tech)}">${pill(...disp(s))} <span class="prov ${esc(s.provider)}">${esc(provShort(s))}</span> <span>${esc(projName(s.project))}</span>${(s.wake || []).length ? ` <span class="wk" title="${esc((s.wake || []).map((r) => r.path ? "when " + r.path + " exists" : r.every ? "every " + r.every + " min" : "at " + clock(r.at)).join("; "))}">${(s.wake || []).some((r) => r.every) ? "↻" : "⏰"} ${(s.wake || []).length}</span>` : ""}${s.verdict ? ` <span>verdict: ${esc(s.verdict)}</span>` : ""}</div>
      ${Object.keys(s.bg || {}).length ? `<div class="meta bgline">⚙ ${Object.values(s.bg).map((b) => `${esc(b.desc || "task")} <span class="dim">${ago(b.started)}</span>`).join(" · ")}</div>` : ""}
      ${rv ? `<div class="meta">reviewing ${targets.map((t) => `<a href="#" data-open="${esc(t.id)}" data-split>${esc(t.title)}</a>`).join(", ") || "—"}</div>` : ""}</div>
    <div class="row">
      ${rv ? `<button class="small watch ${w.on ? "on" : ""}" data-watch="${w.on ? 0 : 1}" title="${w.on ? "New turns are shared with the reviewer; click to stop" : "Share new turns with the reviewer and pop up its suggestions"}">${w.on ? "◉" : "○"}${panes.length > 1 ? "" : `<span class="lbl">${w.on ? " Watching" : " Watch"}</span>`}</button>`
      : `<button class="small" data-review="${esc(sid)}" title="Talk this chat over with an independent reviewer">◎${panes.length > 1 ? "" : '<span class="lbl"> Review</span>'}</button>`}
      ${s.status === "paused" ? `<button class="small" data-a="resume">Resume</button>` : live ? `<button class="small" data-a="pause">Pause</button>` : ""}
      <button class="small ${el.classList.contains("reading") ? "on" : ""}" data-reading title="Reading mode: hide tool runs and system lines">¶</button>
      <button class="small" data-menu title="More">⋯</button>
      ${panes.length > 1 ? `<button class="small ghost" data-close title="Close pane">✕</button>` : ""}
    </div>`;
  $(".chips", el).innerHTML = rv ? ASKS.map(([label, text]) => `<button type="button" class="chip" data-ask="${esc(text)}">${esc(label)}</button>`).join("") : "";
  const send = $(".send", el), stop = $(".stop", el), hint = $(".hint", el), ta = $(".composer textarea", el);
  stop.hidden = !live;
  const p = s.provider;
  hint.textContent = s.status === "paused" ? "Paused: messages are held until you resume."
    : live && p === "codex" ? "Codex is working: your message joins the running turn."
    : live && p === "claude" ? "Claude is working: your message is queued for the end of this turn."
    : s.status === "ended" ? "Ended: sending a message reopens the session."
    : s.status === "idle" && Object.keys(s.bg || {}).length ? "Waiting on its background work; it carries on by itself when that finishes. You can still message it."
    : s.status === "idle" && (s.wake || []).length ? "Waiting for its wake-up rule; you can still message it."
    : (S.usage.blocked || {})[p] || "";
  ta.placeholder = p === "manual" ? `Message for ${s.target || "the app"}…` : rv ? "Ask the reviewer…" : "Message…";
  $(".attach", el).hidden = p === "manual";  // a pasted prompt can't carry files
  if (!send.disabled) send.textContent = live && p === "codex" ? "Steer" : live && p !== "manual" ? "Queue" : "Send";
}
const fsize = (n) => n < 1024 ? `${n} B` : n < 1048576 ? `${Math.round(n / 1024)} KB` : `${(n / 1048576).toFixed(1)} MB`;
// one attachment, streamed to the session's upload folder on this PC; the message then names its path for the agent
async function uploadFile(sid, f) {
  const r = await fetch(`/api/sessions/${sid}/upload?name=${encodeURIComponent(f.name || "file")}`, { method: "POST", credentials: "same-origin",
    headers: { "X-MC": "1", "Content-Type": "application/octet-stream" }, body: f });
  if (r.status === 401) { showLogin(); throw new Error("login required"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function wireComposer(el, sid) {
  const form = $(".composer", el), ta = $("textarea", form);
  const grow = () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, innerHeight * 0.4) + "px"; };
  ta.addEventListener("input", grow);
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !narrow()) { e.preventDefault(); form.requestSubmit(); } });
  // attachments: the ＋ button, a pasted screenshot, or files dropped on the pane; at most 10 a message, 50 MB each
  const pick = $('input[type="file"]', form), atts = $(".atts", form), files = [];
  const drawAtts = () => { atts.innerHTML = files.map((f, k) => `<span class="att"><span class="nm">${esc(f.name)}</span><span class="tiny muted">${fsize(f.size)}</span><button type="button" class="ghost" data-att-x="${k}" aria-label="Remove ${esc(f.name)}">✕</button></span>`).join(""); };
  const addFiles = (list) => {
    for (const f of list) {
      if (files.length >= 10) { toast("At most 10 files a message", true); break; }
      if (f.size > 50 * 1048576) { toast(`${f.name} is over 50 MB`, true); continue; }
      files.push(f);
    }
    drawAtts();
  };
  $(".attach", form).addEventListener("click", () => pick.click());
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
    send.disabled = true;
    try {
      for (const [k, f] of files.entries()) {  // an upload that worked isn't repeated if the send fails and is retried
        if (files.length > 1 || f.size > 2e6) send.textContent = `${k + 1}/${files.length}…`;
        f._path = f._path || (await uploadFile(sid, f)).path;
      }
      ta.value = ""; grow();
      const why = $(".why", form);
      await api(`/api/sessions/${sid}/send`, { text, files: files.map((f) => f._path), reason: (why && why.value) || undefined });
      if (why) why.value = "";
      files.length = 0; drawAtts();
    } catch (err) { ta.value = text; grow(); if (err.message !== "login required") toast(err.message, true); }
    finally { send.disabled = false; renderPaneHead(sid); }
  });
  $(".stop", form).addEventListener("click", () => act(() => api(`/api/sessions/${sid}/interrupt`, {}), "Stopping"));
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

// one event into a pane's log
function drawEvent(sid, e, live) {
  const pane = $(`.pane[data-sid="${sid}"]`); if (!pane) return;
  const log = $(".log", pane);
  // at the latest messages, or on the way there (a smooth scroll still running): new output keeps it there
  const atBottom = log._pin || (log.clientHeight ? log.scrollHeight - log.scrollTop - log.clientHeight < 80 : !log._keep || log._keep.bottom);
  const d = e.data || {}; let el;
  const add = (html, cls, key) => {
    el = document.createElement("div"); if (cls) el.className = cls; if (key) el.dataset.key = key;
    el.innerHTML = html; if (live) el.classList.add("fresh"); log.appendChild(el); return el;
  };
  const s = S.sessions.get(sid) || {};
  switch (e.kind) {
    case "user": {
      if (d.via?.review) {  // a reviewer's briefing, or an automatic update while it watches
        const v = d.via, names = v.review.map((x) => esc(x.title)).join(", ");
        add(`<details><summary>${v.auto ? `↻ shared new turns from ${names}` : `◎ briefed on ${v.review.length} chat${v.review.length > 1 ? "s" : ""}: ${names}`}</summary><pre>${esc(d.text)}</pre></details>`
          + (v.question ? `<div class="q">${esc(v.question)}</div>` : ""), "brief" + (v.auto ? " auto" : ""));
        break;
      }
      const v = d.via || {}, from = v.wake ? `⏰ wake-up rule, ${esc(v.wake)}` : v.operator ? "↪ from the operator (Claude Code), for you"
        : v.decision ? `✓ your decision: ${esc(v.decision)}` : v.clarify ? `? asked to make “${esc(v.clarify)}” plain`
        : v.nudge || v.afk ? "↻ nudge to keep work moving" : v.queue || v.resume ? "▸ from the work queue"
        : v.session || v.title ? `↪ from ${esc(v.provider || "")} session “${esc(v.title || v.session)}”` : "";
      const via = from ? `<div class="via">${from}</div>` : "";
      const long = (d.text || "").length > 700;
      const files = (d.files || []).length ? `<div class="att-list">${d.files.map((f) => `<span class="att" title="${esc(f.path || "")}"><span class="nm">${esc(f.name)}</span><span class="tiny muted">${fsize(f.size || 0)}</span></span>`).join("")}</div>` : "";
      add(via + (long ? `<details><summary>${esc(d.text.slice(0, 280))}… <span class="tiny muted">(${d.text.length.toLocaleString()} characters)</span></summary>${esc(d.text.slice(280))}</details>` : esc(d.text)) + files,
        "msg user" + (d.queued ? " queued" : ""));
      if (d.queued) el.title = "queued";
      break;
    }
    case "delta": {
      let b = $(`.msg.assistant.live[data-item="${CSS.escape(d.item || "x")}"]`, log);
      if (!b) { b = add("", "msg assistant live"); b.dataset.item = d.item || "x"; b._t = ""; }
      b._t += d.text; b.textContent = b._t;
      break;
    }
    case "assistant": {
      $$(".msg.assistant.live", log).forEach((x) => x.remove());
      const rv = s.relation === "review";
      if (rv && NOTHING.test((d.text || "").trim())) { add("◎ nothing to flag", "sys quiet"); break; }
      add(`<div class="md">${md(d.text)}</div><div class="msg-actions">
        ${rv ? `<button data-sendto="${e.id}" title="Send this, edited if you like, to a reviewed agent">Send to agent ›</button><button data-remember="${e.id}">Remember</button>`
        : `<button data-remember="${e.id}">Remember</button><button data-handoff="${e.id}">Hand off</button><button data-verify="${e.id}">Verify</button>`}
        <button data-copy="${e.id}">Copy</button>${d.pasted ? '<span class="tiny muted">pasted from the app</span>' : ""}</div>`, "msg assistant" + (rv ? " rv" : ""));
      el.dataset.eid = e.id;
      break;
    }
    case "suggestion":
      add(`<div class="sg-head">◎ reviewer · <a href="#" data-open="${esc(d.reviewer)}" data-split>${esc(d.title || "")}</a></div><div class="md">${md(d.text)}</div>
        <div class="msg-actions"><button data-open="${esc(d.reviewer)}" data-split>Discuss</button></div>`, "suggest");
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
      t.innerHTML = `<summary><span class="tst ${x.status === "started" ? "run" : bad ? "bad" : "ok"}">${x.status === "started" ? "…" : bad ? "✗" : "✓"}</span><span class="tname" title="${esc(x.name)}">${esc(toolName(x.name))}</span><span class="tsum">${esc(cleanCmd(x.summary || ""))}</span>${x.exit != null && +x.exit !== 0 ? `<span class="texit">exit ${esc(x.exit)}</span>` : ""}</summary>${body}`;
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
      add(`${d.status === "completed" ? "turn finished" : esc(d.status || "turn ended")}${d.duration_ms ? ` · ${Math.round(d.duration_ms / 100) / 10}s` : ""}${d.error ? ` · ${esc(String(d.error).slice(0, 200))}` : ""}`,
        "sys" + (d.status === "failed" ? " err" : d.status === "completed" ? " turn-ok" : ""));
      break;
    case "handoff":
      if (d.prompt) {
        add(`<strong>Paste into ${esc(d.target || "the app")}</strong><pre>${esc(d.prompt)}</pre>
          <div class="row"><button class="small primary" data-copytext>Copy prompt</button><span class="tiny muted">${d.prompt.length.toLocaleString()} characters</span></div>
          <textarea rows="4" placeholder="Paste the reply here"></textarea><div><button class="small" data-paste="${esc(sid)}">File the reply</button></div>`, "handoff");
        el._prompt = d.prompt;
      } else add(`${esc(d.text || "handed over")} ${d.to ? `<a href="#" data-open="${esc(d.to)}">open</a>` : ""}`, "sys");
      break;
    case "verdict":
      add(`${d.verdict === "confirmed" ? "✓" : d.verdict === "inconclusive" ? "?" : "✗"} ${esc(d.text)} <a href="#" data-open="${esc(d.verifier)}">open</a>`, "verdict");
      break;
    case "error": add(esc(d.text), "sys err"); break;
    case "system": add(esc(d.text) + (d.link ? ` <a href="#" data-open="${esc(d.link)}">open</a>` : ""), "sys"); break;
    default: return;
  }
  if (live && atBottom) {
    if (log.clientHeight) pinBottom(log, e.kind === "delta" ? "auto" : "smooth");
    else if (log._keep) log._keep.bottom = true;  // hidden: it opens at the latest messages
  }
}
// an MCP tool shows its own name: mcp__mission_control__queue_task -> queue_task
const toolName = (n) => String(n || "").replace(/^mcp__.+?__/, "");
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
  $("summary", g).innerHTML = `<span class="tst ${running ? "run" : fail ? "bad" : "ok"}">${running ? "…" : fail ? "✗" : "✓"}</span><span class="run-n">${ts.length} step${ts.length > 1 ? "s" : ""}</span>
    <span class="run-k">${Object.entries(kinds).map(([k, n]) => `${n} ${esc(k)}`).join(" · ")}${fail ? ` · <span class="bad">${fail} failed</span>` : ""}</span><span class="tsum">${esc(cleanCmd(last.summary || ""))}</span>`;
  g.classList.toggle("has-fail", !!fail); g.classList.toggle("is-running", running);
}
function approvalHtml(d, s) {
  const det = d.detail || {};
  const what = det.command ? `<pre>${esc(cleanCmd(det.command))}</pre>${det.cwd ? `<div class="tiny muted">in ${esc(det.cwd)}</div>` : ""}`
    : det.input ? `<pre>${esc(JSON.stringify(det.input, null, 2))}</pre>` : det.questions ? det.questions.map((q) => `<p><strong>${esc(q.header || "")}</strong> ${esc(q.question || q)}</p>${(q.options || []).map((o) => `<button class="small" data-answer="${esc(d.id)}" data-v="${esc(o.label || o)}">${esc(o.label || o)}</button>`).join(" ")}`).join("") : "";
  const reason = det.reason ? `<div class="small">${esc(det.reason)}</div>` : "";
  if (d.status !== "pending") return `<div class="small ap-done"><span class="tst ${d.status === "approved" || d.status === "answered" ? "ok" : "bad"}">${d.status === "approved" || d.status === "answered" ? "✓" : "✗"}</span> ${esc(d.status)} · <code>${esc(det.command ? cleanCmd(det.command) : d.title)}</code>${d.answer ? ` · ${esc(d.answer)}` : ""}</div>`;
  if (d.kind === "question") {
    return `<div><strong>${esc(d.title)}</strong></div>${what}<div class="row"><input class="grow" placeholder="Your answer" data-answer-text>
      <button class="small primary" data-answer="${esc(d.id)}">Answer</button></div>`;
  }
  const sessionOk = !(det.tool === "Bash" || d.kind === "command");
  return `<div><strong>${esc(det.command ? "Run a command" : d.title)}</strong> <span class="tiny muted">${esc(det.agent || s.provider || "")} asks</span></div>${reason}${what}
    <div class="row"><button class="small primary" data-decide="${esc(d.id)}" data-v="accept">Approve</button>
    ${sessionOk ? `<button class="small" data-decide="${esc(d.id)}" data-v="acceptForSession">Allow for this session</button>` : ""}
    <button class="small" data-decide="${esc(d.id)}" data-v="decline">Decline</button>
    <input class="grow" placeholder="note for the agent (optional)" data-note></div>`;
}

// ---- dialogs -----------------------------------------------------------------------------------
function dialog(title, html) {
  $("#dlg-title").textContent = title; $("#dlg-body").innerHTML = html; delete $("#dlg-body").dataset.labdlg;
  const d = $("#dlg"); if (!d.open) d.showModal(); return $("#dlg-body");
}
function agentFields(prefix, def = {}) {
  const P = S.providers;
  const opt = (v, sel) => `<option ${v === sel ? "selected" : ""}>${esc(v)}</option>`;
  const codexModels = (P.codex?.model_info || []).map((m) => `<option value="${esc(m.id)}" ${m.id === def.model ? "selected" : ""}>${esc(m.name)} · ${esc(m.description)}</option>`).join("")
    || (P.codex?.models || []).map((m) => opt(m, def.model)).join("");
  const pick = (name, label, sub, ok) => `<label><input type="radio" name="${prefix}provider" value="${name}" ${def.provider === name ? "checked" : ""} ${ok ? "" : "disabled"}><strong>${label}</strong><span class="muted">${esc(sub)}</span></label>`;
  return `<div class="agent-pick">
      ${pick("claude", "Claude", P.claude?.ok ? "Claude Code, your Claude plan" : P.claude?.detail, P.claude?.ok)}
      ${pick("codex", "Codex / ChatGPT models", P.codex?.ok ? (P.codex.detail || "your ChatGPT plan") : P.codex?.detail, P.codex?.ok)}
      ${pick("manual", "Another app", "copy a prompt, paste the reply", true)}
    </div>
    <div class="row" data-for="claude"><label class="small">model <select name="${prefix}claude_model">${(P.claude?.models || ["default"]).map((m) => opt(m, def.model)).join("")}</select></label>
      <label class="small">approvals <select name="${prefix}claude_mode"><option value="auto">auto: Claude Code reviews each action, asks when needed</option><option value="default">ask before edits and commands</option><option value="acceptEdits">edits allowed, ask before commands</option><option value="plan">plan only, no changes</option></select></label></div>
    <div class="row" data-for="codex"><label class="small grow">model <select name="${prefix}codex_model" style="width:100%">${codexModels || "<option value=''>default</option>"}</select></label>
      <label class="small">sandbox <select name="${prefix}codex_mode"><option>workspace-write</option><option>read-only</option></select></label></div>
    <div class="row" data-for="manual"><label class="small">app <select name="${prefix}target">${(P.manual?.targets || ["ChatGPT app"]).map((t) => opt(t)).join("")}</select></label></div>`;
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
// Research launch templates: built in, plus the director's own (kept in this browser).
const TEMPLATES = [
  ["literature check", "Survey prior work on: <topic>\n\nList the 5-10 most relevant papers or known results with links, what each establishes, and how it bears on our claim. Mark what you verified against the source versus recalled."],
  ["reproduce a result", "Independently reproduce: <result>\n\nRe-run it from scratch in this repository. Report the exact commands, the outputs, and any discrepancy with what was claimed. Don't fix anything; report."],
  ["proof check", "Check the proof in <file> line by line. List every unjustified step, every gap and every hidden assumption, with line references. Don't repair it; report, and end with whether the main claim stands."],
  ["experiment plan", "Design the next experiment for: <question>\n\nGive the hypothesis, the result that would falsify it, the exact procedure, the compute budget, and what we do with each outcome. Don't run anything yet."],
  ["status packet", "Write a one-page status packet for this project: what is established (with the evidence), what is open, what is next, and the main risks. Cite files and commits."]];
const myTemplates = () => { try { return JSON.parse(ls.get("mc-templates") || "[]"); } catch { return []; } };
function newSessionDialog(pre = {}) {
  const proj = pre.project ?? ($("#f-project").value || S.projects[0]?.id || "");
  const firstOk = ["claude", "codex"].find((p) => S.providers[p]?.ok) || "manual";
  const root = dialog("New session", `<div class="small"><a href="#" id="to-adopt">Or bring in a Claude Code chat that's already on this computer ›</a></div><form class="stack" id="ns">
    ${agentFields("n_", { provider: pre.provider || firstOk })}
    <div class="row"><label class="small">project <select name="project"><option value="">no project</option>${S.projects.map((p) => `<option value="${esc(p.id)}" ${p.id === proj ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
      <label class="small">repository <select name="repo"></select></label></div>
    <div class="row tpls">${[...TEMPLATES, ...myTemplates()].map(([n, txt], i) => `<button type="button" class="chip" data-tpl-i="${i}" title="${esc(txt.slice(0, 160))}">${esc(n)}</button>`).join("")}<a href="#" class="tiny" data-tpl-save>save as template</a></div>
    <textarea name="prompt" rows="6" placeholder="What should this session do?" required>${esc(pre.prompt || "")}</textarea>
    <input name="title" placeholder="title (optional)">
    <div><button class="primary" type="submit">Start</button></div></form>`);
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
  $("#ns").onsubmit = async (e) => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const a = readAgent(root, "n_");
    const r = await act(() => api("/api/sessions", { ...a, project: fd.project, repo: fd.repo || null, prompt: fd.prompt, title: fd.title }));
    $("#dlg").close(); openSession(r.session.id);
  };
}
async function adoptDialog() {
  const root = dialog("Bring in a Claude Code chat", `<p class="small muted">These are the Claude Code chats stored on the computer Spider Lab runs on. Adopting one shows its history here; your next message continues the same session, in the same folder.</p>
    <input id="ad-q" placeholder="search titles and folders"><div id="ad-list" class="small muted">Loading…</div>`);
  let items = [];
  try { items = (await api("/api/claude/local")).sessions; } catch (e) { $("#ad-list").textContent = e.message; return; }
  const draw = () => {
    const q = $("#ad-q").value.toLowerCase();
    const list = items.filter((i) => !q || `${i.title} ${i.cwd} ${i.first_prompt}`.toLowerCase().includes(q)).slice(0, 80);
    $("#ad-list").innerHTML = list.map((i) => `<div class="sitem" data-adopt="${esc(i.id)}" ${i.adopted ? 'style="opacity:.5"' : ""}>
      <span class="prov">claude</span><span class="t">${esc(i.title)}</span><span class="when">${ago(i.modified)}</span>
      <span class="sub">${i.adopted ? "already in Spider Lab · " : ""}${i.recent ? "⚠ changed in the last 10 min · " : ""}${esc(i.cwd || "")}${i.size ? ` · ${(i.size / 1e6).toFixed(1)} MB` : ""}</span></div>`).join("") || "No chats found.";
  };
  $("#ad-q").addEventListener("input", draw); draw();
  $("#ad-list").addEventListener("click", (e) => {
    const row = e.target.closest("[data-adopt]"); if (!row) return;
    const i = items.find((x) => x.id === row.dataset.adopt); if (!i || i.adopted) return;
    const r2 = dialog(`Adopt “${i.title}”`, `<form class="stack" id="ad">
      <dl class="kv small"><dt>Folder</dt><dd>${esc(i.cwd || "")}</dd><dt>Last change</dt><dd>${ago(i.modified)} ago</dd><dt>Session</dt><dd><code>${esc(i.id)}</code></dd></dl>
      <div class="row"><label class="small">project <select name="project"><option value="">no project</option>${S.projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</select></label>
        <label class="small">approvals <select name="mode"><option value="auto">auto, as in Claude Code</option><option value="default">ask before edits and commands</option><option value="acceptEdits">edits allowed, ask before commands</option><option value="plan">plan only</option></select></label></div>
      <input name="title" value="${esc(i.title)}">
      <p class="small">Close this chat in Claude Code first (and its Remote Control connection). Two programs must not continue the same session at once.</p>
      ${i.recent ? `<label class="small"><input type="checkbox" name="closed" required> It changed ${ago(i.modified)} ago. I've closed it in Claude Code.</label>` : ""}
      <div><button class="primary" type="submit">Adopt</button></div></form>`);
    const guess = S.projects.find((p) => (i.title + " " + i.cwd).toLowerCase().includes(p.id) || (p.repos || []).some((r) => (i.cwd || "").toLowerCase().includes(r.toLowerCase())));
    if (guess) $('[name="project"]', r2).value = guess.id;
    $("#ad").onsubmit = async (ev) => {
      ev.preventDefault();
      const fd = Object.fromEntries(new FormData(ev.target).entries());
      const r = await act(() => api("/api/claude/adopt", { ref: i.id, project: fd.project, title: fd.title, mode: fd.mode }), "Adopted");
      $("#dlg").close(); openSession(r.session.id);
    };
  });
}
function reviewDialog(pre = [], question = "") {
  const cands = [...S.sessions.values()].filter((s) => s.relation !== "review" && !s.archived).sort((a, b) => b.updated - a.updated);
  const first = S.providers.codex?.ok ? "codex" : S.providers.claude?.ok ? "claude" : "manual";
  const root = dialog("◎ Review with a chat agent", `<form class="stack" id="rv">
    <p class="small muted">A read-only agent gets these chats' recent transcripts and talks them over with you: what's solid, what's off, what to do next. It never changes anything. Its drafts go to an agent only when you press <em>send to agent</em>.</p>
    <div class="picklist">${cands.map((s) => `<label class="pickrow"><input type="checkbox" name="t" value="${esc(s.id)}" ${pre.includes(s.id) ? "checked" : ""}>
      <span class="sdot st-${esc(disp(s)[0])}"></span><span class="prov ${esc(s.provider)}">${esc(provShort(s))}</span><span class="grow">${esc(s.title)}</span><span class="tiny muted">${esc(projName(s.project))} · ${ago(s.updated)}</span></label>`).join("") || '<p class="empty">No sessions to review.</p>'}</div>
    <div class="small muted">reviewer</div>
    ${agentFields("r_", { provider: first })}
    <label class="small"><input type="checkbox" name="watch" checked> watch: read every new turn and pop up a suggestion when something matters</label>
    <textarea name="q" rows="3" placeholder="What do you want to talk about? Leave empty for a read of where things stand and the next steps.">${esc(question)}</textarea>
    <div><button class="primary" type="submit">Start review</button></div></form>`);
  wireAgentFields(root, "r_");
  $$('[name="r_claude_mode"], [name="r_codex_mode"]', root).forEach((x) => { x.closest("label").hidden = true; });  // reviewers are always read-only
  $("#rv").onsubmit = async (e) => {
    e.preventDefault();
    const ids = $$('input[name="t"]:checked', root).map((x) => x.value);
    if (!ids.length) return toast("Pick at least one chat", true);
    const a = readAgent(root, "r_");
    const r = await act(() => api("/api/review", { sessions: ids, provider: a.provider, model: a.model, watch: $('[name="watch"]', root).checked, question: $('[name="q"]', root).value }));
    $("#dlg").close(); picked.clear();
    if (ids.length === 1 && !narrow() && !panes.includes(ids[0])) await openSession(ids[0]);
    openSession(r.session, true);
  };
}
const BROADCASTS = [["status check", "Status check: in five lines or fewer, where are you, what's blocking you, and what's next?"],
  ["checkpoint", "Checkpoint: commit or save your work now, note exactly where you stopped, then carry on."],
  ["wrap up", "Wrap up: finish the step you're on, commit, write a short handoff note (what's done, what's next, what's risky), then stop."]];
function broadcastDialog(pre = []) {
  const cands = [...S.sessions.values()].filter((s) => !s.archived && s.status !== "ended" && s.provider !== "manual").sort((a, b) => b.updated - a.updated);
  const on = new Set(pre.length ? pre : cands.filter((s) => s.relation !== "review").map((s) => s.id));
  const root = dialog("⇶ Message several agents", `<form class="stack" id="bc">
    <p class="small muted">The same message goes to each chosen session as yours. A busy Claude session gets it when its turn ends; Codex takes it mid-turn.</p>
    <div class="row small"><span class="muted">select</span><a href="#" data-sel="all">all</a><a href="#" data-sel="none">none</a><a href="#" data-sel="ready">ready only</a></div>
    <div class="picklist">${cands.map((s) => `<label class="pickrow"><input type="checkbox" name="t" value="${esc(s.id)}" data-st="${esc(s.status)}" ${on.has(s.id) ? "checked" : ""}>
      <span class="sdot st-${esc(disp(s)[0])}"></span><span class="prov ${esc(s.provider)}">${esc(provShort(s))}</span><span class="grow">${esc(s.title)}</span><span class="tiny muted">${esc(disp(s)[1])}</span></label>`).join("") || '<p class="empty">No agents to message.</p>'}</div>
    <div class="row">${BROADCASTS.map(([l, t]) => `<button type="button" class="chip" data-tpl="${esc(t)}">${esc(l)}</button>`).join("")}</div>
    <textarea name="text" rows="5" placeholder="Your message to every chosen agent" required></textarea>
    <div><button class="primary" type="submit">Send to <span id="bc-n">0</span></button></div></form>`);
  const count = () => { $("#bc-n").textContent = `${$$('input[name="t"]:checked', root).length} agents`; };
  root.addEventListener("change", count); count();
  root.addEventListener("click", (e) => {
    const a = e.target.closest("[data-sel],[data-tpl]"); if (!a) return; e.preventDefault();
    if (a.dataset.tpl) { $('[name="text"]', root).value = a.dataset.tpl; return; }
    $$('input[name="t"]', root).forEach((x) => { x.checked = a.dataset.sel === "all" || (a.dataset.sel === "ready" && x.dataset.st === "idle"); }); count();
  });
  $("#bc").onsubmit = async (e) => {
    e.preventDefault();
    const ids = $$('input[name="t"]:checked', root).map((x) => x.value), text = $('[name="text"]', root).value.trim();
    if (!ids.length || !text) return toast("Pick agents and write a message", true);
    const res = await Promise.allSettled(ids.map((id) => api(`/api/sessions/${id}/send`, { text })));
    const bad = res.filter((r) => r.status === "rejected");
    toast(bad.length ? `Sent to ${ids.length - bad.length}; ${bad.length} failed: ${bad[0].reason.message}` : `Sent to ${ids.length} agents`, !!bad.length);
    $("#dlg").close(); picked.clear(); renderHome();
  };
}
// Ctrl/⌘K: jump to any session or action.
function palette() {
  const acts = [["+ new session", () => newSessionDialog()], ["◎ review chats…", () => reviewDialog(panes.slice(0, 1))], ["⇶ message several agents…", () => broadcastDialog()],
    ["⇣ bring in a Claude Code chat…", () => adoptDialog()], ["⌂ home", goHome], ["≡ feed", () => setView("feed")], ["▦ projects", () => setView("projects")], ["% usage", () => setView("usage")]];
  const rank = (s) => (s.status === "approval" ? 0 : unread(s) ? 1 : LIVE.has(s.status) ? 2 : 3);
  if ("Notification" in window && Notification.permission === "default") acts.push(["🔔 turn on notifications", askNotifications]);
  const items = [...[...S.sessions.values()].filter((s) => !s.archived).sort((a, b) => rank(a) - rank(b) || b.updated - a.updated)
    .map((s) => ({ label: (s.relation === "review" ? "◎ " : "") + s.title, sub: `${unread(s) ? "new · " : ""}${provShort(s)} · ${disp(s)[1]} · ${projName(s.project)}`, st: disp(s)[0], run: () => openSession(s.id) })),
  ...acts.map(([label, run]) => ({ label, sub: "action", run }))];
  const root = dialog("jump to", `<input id="pal-q" placeholder="session or action…" autocomplete="off" spellcheck="false"><div id="pal-list" class="pal"></div>`);
  let sel = 0, list = items;
  const draw = () => {
    const q = $("#pal-q").value.toLowerCase().trim();
    list = items.filter((i) => !q || `${i.label} ${i.sub}`.toLowerCase().includes(q)).slice(0, 40); sel = Math.min(sel, Math.max(0, list.length - 1));
    $("#pal-list").innerHTML = list.map((i, k) => `<div class="pal-i ${k === sel ? "on" : ""}" data-k="${k}">${i.st ? `<span class="sdot st-${esc(i.st)}"></span>` : '<span class="sdot"></span>'}<span class="grow">${esc(i.label)}</span><span class="tiny muted">${esc(i.sub)}</span></div>`).join("") || '<p class="empty">Nothing matches.</p>';
    $(".pal-i.on", root)?.scrollIntoView({ block: "nearest" });
  };
  const run = (k) => { const i = list[k]; if (!i) return; $("#dlg").close(); i.run(); };
  $("#pal-q").addEventListener("input", () => { sel = 0; draw(); });
  $("#pal-q").addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); sel = (sel + (e.key === "ArrowDown" ? 1 : -1) + list.length) % Math.max(1, list.length); draw(); }
    else if (e.key === "Enter") { e.preventDefault(); run(sel); }
  });
  $("#pal-list").addEventListener("click", (e) => { const r = e.target.closest("[data-k]"); if (r) run(+r.dataset.k); });
  draw(); $("#pal-q").focus();
}
function goHome() {
  panes = []; ls.set("mc-panes", "[]"); setView("chats"); $("#app").classList.remove("in-session"); renderPanes(); renderList(); renderHome();
}
// Click a session's title to rename it in place.
function startRename(titleEl, sid) {
  const s = S.sessions.get(sid); if (!s || titleEl.isContentEditable) return;
  titleEl.textContent = s.title; try { titleEl.contentEditable = "plaintext-only"; } catch { titleEl.contentEditable = "true"; } titleEl.classList.add("editing"); titleEl.focus();
  getSelection().selectAllChildren(titleEl);
  const done = async (save) => {
    titleEl.contentEditable = "false"; titleEl.classList.remove("editing");
    const t = titleEl.textContent.trim();
    if (save && t && t !== s.title) await act(() => api(`/api/sessions/${sid}/rename`, { title: t }), "Renamed").catch(() => {});
    renderPaneHead(sid);
  };
  titleEl.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); titleEl.onblur = null; done(true); } else if (e.key === "Escape") { titleEl.onblur = null; done(false); } };
  titleEl.onblur = () => done(true);
}
function sendToDialog(rid, eid) {
  const r = S.sessions.get(rid); const e = cache.get(rid).events.find((x) => x.id === +eid);
  const targets = ((r.watch || {}).targets || []).map((t) => S.sessions.get(t)).filter(Boolean);
  if (!targets.length) return toast("This reviewer has no chat to send to", true);
  const text = (e?.data.text || "").trim().replace(/^```\w*\n([\s\S]*?)\n```$/, "$1");
  const root = dialog("Send to agent", `<form class="stack" id="st">
    ${targets.map((t, i) => `<label class="pickrow"><input type="radio" name="to" value="${esc(t.id)}" ${i === 0 ? "checked" : ""}><span class="prov ${esc(t.provider)}">${esc(provShort(t))}</span><span class="grow">${esc(t.title)}</span><span class="tiny muted">${esc(STATUS[t.status] || t.status)}</span></label>`).join("")}
    <textarea name="text" rows="10">${esc(text)}</textarea>
    <p class="tiny muted">Sent as your message, marked as coming from the reviewer. Edit it first if you like.</p>
    <div><button class="primary" type="submit">Send</button></div></form>`);
  $("#st").onsubmit = async (ev) => {
    ev.preventDefault();
    const to = $('input[name="to"]:checked', root).value, body = $('[name="text"]', root).value.trim();
    if (!body) return toast("Nothing to send", true);
    await act(() => api(`/api/sessions/${to}/send`, { text: body, via: { session: rid, title: r.title, provider: "reviewer" } }), "Sent");
    $("#dlg").close(); openSession(to, true);
  };
}
function wakeDialog(sid) {
  const s = S.sessions.get(sid), rules = s.wake || [];
  const when = (r) => r.path ? `when ${r.path} exists` : r.every ? `every ${r.every} min (next ${clock(r.at)}${r.fired ? `, sent ${r.fired}×` : ""})` : `at ${clock(r.at)}`;
  const root = dialog("⏰ Wake-up rule", `<form class="stack" id="wk">
    <p class="small muted">Send this session a message when a file appears (a long job's done-marker), after a delay, or every N minutes to keep an autonomous research loop going. A rule waits while the agent is mid-turn, and survives restarts.</p>
    ${rules.length ? `<div class="picklist">${rules.map((r) => `<div class="pickrow"><span class="grow">${esc(when(r))}: “${esc(r.text)}”</span><button type="button" class="small" data-unwake="${esc(r.id)}">Cancel</button></div>`).join("")}</div>` : ""}
    <label class="small">when this file exists <input name="path" placeholder="C:\\path\\to\\job.done" class="mono" style="width:100%"></label>
    <div class="row small"><label>or after <input name="minutes" type="number" min="1" step="1" style="width:90px"> minutes</label>
      <label>or every <input name="every" type="number" min="5" step="5" style="width:90px"> minutes (a loop)</label></div>
    <textarea name="text" rows="3">The job you were waiting on has finished. Check its results and continue as planned.</textarea>
    <div><button class="primary" type="submit">Set rule</button></div></form>`);
  root.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-unwake]"); if (!b) return;
    await act(() => api(`/api/sessions/${sid}/unwake`, { id: b.dataset.unwake }), "Cancelled"); b.closest(".pickrow").remove();
  });
  $("#wk").onsubmit = async (e) => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target).entries());
    await act(() => api(`/api/sessions/${sid}/wake`, { path: f.path.trim(), minutes: +f.minutes || null, every: +f.every || null, text: f.text }), "Rule set");
    $("#dlg").close();
  };
}
async function fileDialog(sid, path) {
  if (!sid) return toast("Open the file from its session", true);
  const f = await act(() => api(`/api/sessions/${sid}/file?path=${encodeURIComponent(path)}`));
  dialog(f.path.split(/[\\/]/).pop(), `<div class="tiny muted mono">${esc(f.path)}</div>` + (f.markdown ? `<div class="md">${md(f.text)}</div>` : `<pre class="small">${esc(f.text)}</pre>`));
}
function verifyDialog(sid, eid) {
  const s = S.sessions.get(sid);
  const other = s.provider === "claude" ? "codex" : "claude";
  const root = dialog("Verify with another agent", `<form class="stack" id="vf">
    <p class="small muted">A new session gets ${eid ? "this message" : "the latest answer"} with instructions to check it independently and end with a verdict, which is shown on this session.</p>
    ${agentFields("v_", { provider: S.providers[other]?.ok ? other : "manual" })}
    <textarea name="focus" rows="3" placeholder="what to focus on (optional)"></textarea>
    <div><button class="primary" type="submit">Start verification</button></div></form>`);
  wireAgentFields(root, "v_");
  $("#vf").onsubmit = async (e) => {
    e.preventDefault();
    const a = readAgent(root, "v_");
    const r = await act(() => api(`/api/sessions/${sid}/verify`, { ...a, focus: $('[name="focus"]', root).value, event_ids: eid ? [+eid] : null }));
    $("#dlg").close(); openSession(r.session, true);
  };
}
async function handoffDialog(sid, eid) {
  const others = [...S.sessions.values()].filter((x) => x.id !== sid && x.status !== "ended" && !x.archived);
  const root = dialog("Hand off", `<form class="stack" id="ho">
    <label class="small">to <select name="to"><option value="">a new session…</option>${others.map((x) => `<option value="${esc(x.id)}">${esc(x.title)} (${esc(provLabel(x))})</option>`).join("")}</select></label>
    <div data-newfields>${agentFields("h_", { provider: "codex" })}</div>
    <textarea name="note" rows="3" placeholder="your instructions for the receiving agent"></textarea>
    <details><summary class="small">Preview what is sent</summary><pre class="small" id="ho-prev" style="white-space:pre-wrap;max-height:240px;overflow:auto"></pre></details>
    <div><button class="primary" type="submit">Hand off</button></div></form>`);
  wireAgentFields(root, "h_");
  const toSel = $('[name="to"]', root);
  toSel.addEventListener("change", () => { $("[data-newfields]", root).hidden = !!toSel.value; });
  const prev = async () => { const r = await api(`/api/sessions/${sid}/handoff?events=${eid || ""}&note=${encodeURIComponent($('[name="note"]', root).value)}`); $("#ho-prev").textContent = r.text; };
  $("details", root).addEventListener("toggle", prev);
  $("#ho").onsubmit = async (e) => {
    e.preventDefault();
    const body = { event_ids: eid ? [+eid] : null, note: $('[name="note"]', root).value };
    if (toSel.value) body.to = toSel.value; else body.new = readAgent(root, "h_");
    const r = await act(() => api(`/api/sessions/${sid}/transfer`, body), "Handed off");
    $("#dlg").close(); openSession(r.session, true);
  };
}
function rememberDialog(sid, eid) {
  const s = S.sessions.get(sid); const e = cache.get(sid).events.find((x) => x.id === +eid);
  const root = dialog("Remember in project memory", `<form class="stack" id="rm">
    <label class="small">project <select name="project">${S.projects.map((p) => `<option value="${esc(p.id)}" ${p.id === s.project ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
    <p class="small muted">Every new session in the project starts with its memory. Keep it to the finding, with how it was checked.</p>
    <textarea name="text" rows="8">${esc((e?.data.text || "").slice(0, 2000))}</textarea>
    <div><button class="primary" type="submit">Save to memory</button></div></form>`);
  $("#rm").onsubmit = async (ev) => {
    ev.preventDefault();
    await act(() => api(`/api/projects/${$('[name="project"]', root).value}/remember`, { text: $('[name="text"]', root).value, source: `${provLabel(s)}, session ${sid}`, session: sid }), "Saved to memory");
    $("#dlg").close();
  };
}
async function workspaceDialog(sid) {
  const w = await act(() => api(`/api/sessions/${sid}/workspace`));
  if (!w.available) return dialog("Workspace", `<p class="muted">This session has no repository workspace.</p>`);
  const root = dialog(`Workspace · ${w.branch}`, `<div class="small muted">branch <code>${esc(w.branch)}</code> from <code>${esc(w.base)}</code></div>
    ${w.commits.length ? `<h3>Commits</h3>` + w.commits.map((c) => `<div class="small"><code>${esc(c.sha)}</code> ${esc(c.subject)} <span class="muted">${esc(c.when)}</span></div>`).join("") : '<p class="empty">No commits on the branch yet.</p>'}
    ${w.status ? `<h3>Uncommitted</h3><pre class="small">${esc(w.status)}</pre>` : ""}
    ${w.files.length ? `<h3>Files</h3>` + w.files.map((f) => `<a href="#" class="small" data-file="${esc(f.path)}">${esc(f.path)}</a>`).join(" · ") : ""}
    ${w.stat ? `<h3>Changes</h3><pre class="small">${esc(w.stat)}</pre><pre class="diff small">${diffHtml(w.patch)}</pre>${w.truncated ? '<p class="tiny muted">diff truncated</p>' : ""}` : ""}
    <div id="file-view"></div>`);
  $$("[data-file]", root).forEach((a) => a.addEventListener("click", async (e) => {
    e.preventDefault();
    const f = await act(() => api(`/api/sessions/${sid}/file?path=${encodeURIComponent(a.dataset.file)}`));
    $("#file-view").innerHTML = `<h3>${esc(f.path)}</h3>` + (f.markdown ? `<div class="md card">${md(f.text)}</div>` : `<pre class="small">${esc(f.text)}</pre>`);
  }));
}
function menuDialog(sid) {
  const s = S.sessions.get(sid); const live = LIVE.has(s.status);
  const root = dialog(s.title, `<div class="stack">
    <div class="small muted">${esc(provLabel(s))} · ${esc(projName(s.project))} · started ${clock(s.created)}${s.ref ? ` · ref ${esc(s.ref)}` : ""}</div>
    ${s.usage ? `<div class="small muted">${s.usage.turns || 0} turns · ${(s.usage.input_tokens || 0).toLocaleString()} tokens in · ${(s.usage.output_tokens || 0).toLocaleString()} out${s.usage.estimate_usd ? ` · the CLI's API-equivalent estimate $${s.usage.estimate_usd} (not a charge on a plan)` : ""}</div>` : ""}
    <div class="row">
      ${s.relation === "review" ? "" : `<button data-m="review">◎ Review with a chat agent</button>`}<button data-m="wake">⏰ Wake-up rule</button>
      <button data-m="verify">Verify with another agent</button><button data-m="handoff">Hand off</button><button data-m="workspace">Workspace and diff</button>
      ${!narrow() ? `<button data-m="split">Open beside</button>` : ""}
    </div>
    <div class="row">
      ${live ? `<button data-m="interrupt">Stop this turn</button><button data-m="pause">Pause</button>` : s.status === "paused" ? `<button data-m="resume">Resume</button>` : ""}
      <button data-m="rename">Rename</button><button data-m="${s.archived ? "unarchive" : "archive"}">${s.archived ? "Unarchive" : "Archive"}</button>
      ${s.status !== "ended" ? `<button data-m="terminate" class="danger">Terminate</button>` : ""}
    </div></div>`);
  $$("[data-m]", root).forEach((b) => b.addEventListener("click", async () => {
    const m = b.dataset.m;
    if (m === "review") return reviewDialog([sid]);
    if (m === "wake") return wakeDialog(sid);
    if (m === "verify") return verifyDialog(sid);
    if (m === "handoff") return handoffDialog(sid);
    if (m === "workspace") return workspaceDialog(sid);
    if (m === "split") { $("#dlg").close(); return pickSplit(sid); }
    if (m === "rename") { const t = prompt("New title", s.title); if (!t) return; await act(() => api(`/api/sessions/${sid}/rename`, { title: t })); }
    else if (m === "terminate" && !confirm("Terminate this session? Its history stays and it can be reopened.")) return;
    else await act(() => api(`/api/sessions/${sid}/${m}`, {}), m);
    $("#dlg").close();
  }));
}
function pickSplit(sid) {
  const others = visibleSessions().filter((x) => x.id !== sid);
  const root = dialog("Open beside", others.map((x) => `<div class="sitem" data-pick="${esc(x.id)}"><span class="prov">${esc(x.provider)}</span><span class="t">${esc(x.title)}</span><span class="when">${ago(x.updated)}</span></div>`).join("") || "<p class='muted'>No other sessions.</p>");
  $$("[data-pick]", root).forEach((el) => el.addEventListener("click", () => { $("#dlg").close(); openSession(el.dataset.pick, true); }));
}

// ---- other views -------------------------------------------------------------------------------
function setView(v, dir) {  // dir: "next" or "prev" when a swipe moved along the tab rail
  const go = () => {
    if (typeof viewTime === "function") viewTime(false);
    view = v; $("#app").dataset.view = v;
    $$("[data-view]").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
    $$(".view").forEach((el) => { el.hidden = el.id !== "view-" + v; });
    if (v !== "chats") $("#app").classList.remove("in-session");
    if (v === "feed") loadFeed(); if (v === "projects") loadProjects(); if (v === "usage") renderUsage(); if (v === "lab" && typeof loadLab === "function") loadLab();
    ls.set("mc-view", v); if (!MORPH.on && !dir) cascade($("#view-" + v)); placeCarriage();
  };
  v !== view ? transition(dir ? "rail-" + dir : "tab", go) : go();
}
// Swipe between the tabs (phones and tablets): a horizontal swipe moves to the neighbouring tab in the rail's order,
// the page sliding along the rail the way the swipe went while the brass carriage runs to the new tab. Never from a
// field, a slider, a dialog, selected text, anything that scrolls sideways itself, a screen edge (the browser's own
// back gesture), or inside an open conversation.
const TAB_ORDER = ["lab", "chats", "feed", "projects", "usage"];
(() => {
  const app = $("#app"); let s = null;
  const sideways = (el) => { for (let p = el; p && p !== app; p = p.parentElement) if (p.scrollWidth > p.clientWidth + 2 && /auto|scroll/.test(getComputedStyle(p).overflowX)) return true; return false; };
  app.addEventListener("touchstart", (e) => {
    s = null; const t = e.touches[0];
    if (e.touches.length !== 1 || t.clientX < 24 || t.clientX > innerWidth - 24) return;
    if (e.target.closest("input, textarea, select, [contenteditable], dialog, .no-swipe") || sideways(e.target)) return;
    if (view === "chats" && app.classList.contains("in-session")) return;
    s = { x: t.clientX, y: t.clientY, t: Date.now() };
  }, { passive: true });
  app.addEventListener("touchend", (e) => {
    if (!s) return;
    const t = e.changedTouches[0], dx = t.clientX - s.x, dy = t.clientY - s.y, quick = Date.now() - s.t < 700; s = null;
    if (!quick || Math.abs(dx) < 70 || Math.abs(dx) < 2 * Math.abs(dy) || String(getSelection() || "")) return;
    const to = TAB_ORDER[TAB_ORDER.indexOf(view) + (dx < 0 ? 1 : -1)];
    if (to) setView(to, dx < 0 ? "next" : "prev");
  }, { passive: true });
  app.addEventListener("touchcancel", () => { s = null; }, { passive: true });
})();
async function loadFeed() {
  const p = $("#f-project").value;
  const r = await api(`/api/feed${p ? "?project=" + p : ""}`);
  const items = [...r.events.map((e) => ({ ...e, t: e.ts * 1000 })), ...r.commits.map((c) => ({ ...c, t: Date.parse(c.date) }))].sort((a, b) => b.t - a.t).slice(0, 250);
  const line = (e) => {
    if (e.kind === "commit") return `<div class="feed-item k-commit"><time>${ago(e.t / 1000)}</time><div class="body"><div class="small muted">commit · ${esc(e.repo)} · ${esc(String(e.author || "").split("@")[0])}</div><div class="snip"><code>${esc(e.sha.slice(0, 8))}</code> ${esc(e.subject)}</div></div></div>`;
    const d = e.data || {};
    const what = { user: `You: ${d.text || ""}`, assistant: d.text, approval: `${d.status === "pending" ? "Approval requested" : "Approval " + d.status}: ${d.title}`,
      turn: `Turn ${d.status}${d.error ? ": " + d.error : ""}`, system: d.text, error: `Error: ${d.text}`, verdict: d.text, handoff: d.text }[e.kind] || "";
    if (e.kind === "turn" && d.status === "completed") return "";
    return `<div class="feed-item k-${esc(e.kind)}" data-open="${esc(e.session)}"><time title="${clock(e.ts)}">${ago(e.ts)}</time><div class="body">
      <div class="small muted">${esc(projName(e.project))} · ${esc(provShort(e))} · ${esc(e.title)}</div><div class="snip">${esc(plain(String(what)).slice(0, 400))}${e.more ? ` <span class="tiny muted">and ${e.more} more like it</span>` : ""}${e.earlier ? ` <span class="tiny muted">(its latest of ${e.earlier + 1} updates)</span>` : ""}</div></div></div>`;
  };
  const mode = ls.get("mc-feed") || "highlights";
  const routine = (e) => ["system", "turn", "user"].includes(e.kind) || (e.kind === "approval" && (e.data || {}).status !== "pending")
    || (e.kind === "assistant" && plain(String((e.data || {}).text || "")).length < 140);  // "Now the sources." is narration, not news
  const rows = [];
  for (const e of mode === "all" ? items : items.filter((e) => !routine(e))) {
    const last = rows[rows.length - 1];
    if (e.kind === "system" && last && last.kind === "system" && last.session === e.session) { last.more = (last.more || 0) + 1; continue; }
    // highlights: a session's run of messages shows once, as its latest (the report, not the narration before it)
    if (mode !== "all" && e.kind === "assistant" && last && last.kind === "assistant" && last.session === e.session) { last.earlier = (last.earlier || 0) + 1; continue; }
    rows.push({ ...e });
  }
  $("#feed").innerHTML = `<div class="feed-head"><h2>Feed</h2><div class="row seg">${[["highlights", "Highlights"], ["all", "Everything"]].map(([k, l]) =>
    `<button class="chip ${mode === k ? "on" : ""}" data-feedmode="${k}">${l}</button>`).join("")}</div></div>
    <p class="tiny muted">${mode === "all" ? "Every event and commit, newest first; repeated notices from one session are folded." : "Research replies, verdicts, hand-offs, approvals waiting on you, errors and commits. Routine notices are under Everything."}</p>`
    + (rows.map((e, k) => { const day = new Date(e.t).toDateString(), prev = k ? new Date(rows[k - 1].t).toDateString() : null;
        const label = day === new Date().toDateString() ? "Today" : day === new Date(Date.now() - 86400000).toDateString() ? "Yesterday" : new Date(e.t).toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
        return (day !== prev ? `<div class="feed-day">${label}</div>` : "") + line(e); }).join("") || `<p class="empty">Nothing yet.</p>`);
  $$("[data-feedmode]").forEach((b) => { b.onclick = () => { ls.set("mc-feed", b.dataset.feedmode); loadFeed(); }; });
}
async function loadProjects(open) {
  const pid = open || loadProjects.open;
  if (!pid) {
    $("#projects").innerHTML = `<div class="grid">${S.projects.map((p) => {
      const ss = [...S.sessions.values()].filter((s) => s.project === p.id);
      return `<div class="card" data-project="${esc(p.id)}" style="cursor:pointer"><h3>${esc(p.name)}</h3><div class="small muted">${esc(p.phase || "")}</div>
        <dl class="kv" style="margin-top:6px"><dt>Sessions</dt><dd>${ss.filter((s) => LIVE.has(s.status)).length} working · ${ss.length} in all</dd>
        ${typeof LAB !== "undefined" && LAB.list.some((l) => l.id === p.id && l.available) ? `<dt>Research</dt><dd><a href="#" data-goto-lab="${esc(p.id)}">Open in the Lab</a></dd>`
          : `<dt>Focus</dt><dd>${esc(p.focus || "")}</dd><dt>Next</dt><dd>${esc(p.next_milestone || "")}</dd>`}</dl></div>`;
    }).join("")}</div>`;
    return;
  }
  loadProjects.open = pid;
  const r = await api(`/api/projects/${pid}`);
  const p = r.project;
  $("#projects").innerHTML = `<div class="row"><button class="small" data-projects-back>‹ Projects</button><h2 class="grow" style="margin:0">${esc(p.name)}</h2>
      <button class="small primary" data-new-in="${esc(pid)}">New session here</button></div>
    <div class="grid" style="margin-top:12px">
      <div class="card"><h3>Shared memory <button class="small" data-edit-memory="${esc(pid)}">Edit</button></h3><div class="md" id="mem">${md(p.memory)}</div>
        ${r.history.length ? `<details class="small" style="margin-top:8px"><summary>History (${r.history.length})</summary>${r.history.map((h) => `<div><code>${esc(h.sha)}</code> ${esc(h.subject)} <span class="muted">${ago(h.date)}</span></div>`).join("")}</details>` : ""}</div>
      <div class="card"><h3>Sessions</h3>${r.sessions.slice(0, 30).map(item).join("") || '<p class="empty">None yet.</p>'}</div>
      <div class="card"><h3>Overview</h3><div class="md">${md(p.overview)}</div></div>
      <div class="card"><h3>Repositories, last 7 days</h3>${Object.entries(r.repos).map(([n, x]) => `<div class="small" style="margin-top:6px"><strong>${x.url ? `<a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">${esc(n)}</a>` : esc(n)}</strong>${x.error ? ` <span class="muted">${esc(x.error)}</span>` : ""}</div>` + (x.commits || []).slice(0, 6).map((c) => `<div class="tiny"><code>${esc(c.sha.slice(0, 7))}</code> ${esc(c.subject)} <span class="muted">${ago(c.date)}</span></div>`).join("")).join("")}</div>
    </div>`;
}
// The token ledger, summed by lab and role for the Usage page (fetched at most once a minute).
const LEDGER = { t: 0, rows: [] };
async function loadLedger() {
  if (Date.now() - LEDGER.t < 60000) return;
  LEDGER.t = Date.now();
  try { LEDGER.rows = (await api("/api/usage/ledger?days=7")).rows || []; if (view === "usage") renderUsage(); } catch { /* shown as empty */ }
}
function ledgerCard() {
  const by = new Map();
  for (const r of LEDGER.rows) {
    const k = `${r.lab || "none"}|${r.role}`, a = by.get(k) || { lab: r.lab || "none", role: r.role, sessions: 0, turns: 0, i: 0, o: 0 };
    a.sessions += r.sessions; a.turns += r.turns; a.i += r.input_tokens; a.o += r.output_tokens; by.set(k, a);
  }
  const rows = [...by.values()].sort((a, b) => b.i - a.i);
  return `<details class="card fold-card" data-k="compute-ledger" ${openPref("compute-ledger", false)}><summary><h3>Where the tokens went, by role</h3><span class="tiny muted">last 7 days</span></summary>
    ${rows.length ? `<table class="tok"><tr><th>Lab</th><th>Role</th><th class="num">Turns</th><th class="num">In</th><th class="num">Out</th></tr>
      ${rows.map((a) => `<tr><td>${labTag(a.lab)}</td><td>${esc(a.role)}</td><td class="num">${a.turns.toLocaleString()}</td><td class="num" title="${a.i.toLocaleString()}">${bigN(a.i)}</td><td class="num" title="${a.o.toLocaleString()}">${bigN(a.o)}</td></tr>`).join("")}</table>`
      : '<p class="empty">No token use recorded in the last 7 days.</p>'}
    <p class="tiny muted">Every increment of every session's token use is kept, by day, lab, role, model and question; sessions from before the ledger appear once, as a backfill line. Claude's input counts cache reads. The plans' percentages are logged every 15 minutes.
      Download: <a href="/api/usage/ledger?days=7&format=csv">7 days</a> · <a href="/api/usage/ledger?days=30&format=csv">30 days</a> · <a href="/api/usage/ledger?days=3650&format=csv">all</a></p></details>`;
}
// The scorecard: Spider Lab judged as a system, each lab's last 7 days against the 7 before, counted from what it
// already records (mc/scorecard.py). It is the page's one per-lab summary; the token fold below it only splits its
// Tokens row by role.
const SCORE = { t: 0, d: null };
async function loadScore() {
  if (Date.now() - SCORE.t < 60000) return;
  SCORE.t = Date.now();
  try { SCORE.d = await api("/api/scorecard?days=7"); if (view === "usage") renderUsage(); } catch { /* shown as counting */ }
}
const hrs = (h) => h == null ? "–" : h < 1 ? Math.max(1, Math.round(h * 60)) + " min" : h < 48 ? String(+h.toFixed(1)) + " h" : Math.round(h / 24) + " d";
const spent = (s) => s < 3600 ? Math.round(s / 60) + " min" : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
function scoreHtml() {
  const d = SCORE.d;
  if (!d) return `<div class="card"><p class="empty">Counting…</p></div>`;
  const labs = d.labs || [], was = d.known && d.known[0];
  const v = (l, k, w = 1) => (l.rows[k] || [0, 0])[w];
  const vh = (l, k, w = 1) => (l.rows[k] || [null, null])[w];  // a median in hours: missing is "–", never 0
  const some = (l, k, text) => v(l, k) ? `${v(l, k)} ${text}` : "";
  // [label, value for a window, notes on this window, this window only]; a one-item entry starts a group.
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
        return `<td><b>${val(l, 1)}</b>${was && !nowOnly ? `<span class="sc-was">was ${val(l, 0)}</span>` : ""}${n.length ? `<div class="tiny muted">${n.join(" · ")}</div>` : ""}</td>`; }).join("")}</tr>`).join("");
  const since = d.first_record ? new Date(d.first_record * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "";
  const time = d.view_seconds || [0, 0];
  // by model: what each one did this week (checks it ran and their verdicts, steps it finished, its tokens)
  const mrows = labs.flatMap((l) => Object.entries(l.models || {}).map(([m, x]) => `<tr><td>${labTag(l.id)} ${esc(modelName(m))}</td><td class="num">${x.steps}</td>
    <td class="num">${x.checks}${x.checks ? ` <span class="tiny muted">${x.confirmed}✓${x.problems ? ` ${x.problems}✗` : ""}</span>` : ""}</td><td class="num">${bigN(x.tokens)}</td></tr>`));
  const byModel = mrows.length ? `<details class="fold-in" data-k="score-models" ${openPref("score-models", false)}><summary class="small">By model</summary>
    <table class="tok"><tr><th>Model</th><th class="num">Steps</th><th class="num">Checks</th><th class="num">Tokens</th></tr>${mrows.join("")}</table></details>` : "";
  return `<div class="card scorecard"><table class="score"><tr><th></th>${labs.map((l) => `<th>${labTag(l.id)}</th>`).join("")}</tr>${body}</table>${byModel}
    <p class="small" style="margin:10px 0 0">You spent <b>${spent(time[1])}</b> in Spider Lab${was ? `, against ${spent(time[0])} the 7 days before` : ""}${(() => {
      const raised = labs.reduce((n, l) => n + v(l, "claims_up"), 0); return raised ? `, about ${Math.round(time[1] / 60 / raised)} min per claim raised` : ""; })()}.</p>
    <p class="tiny muted">Counted from what Spider Lab already records: the event log, the token ledger, the work queue's step history and each registry's git history. Agents never see it.
      ${was ? "" : `Records begin ${esc(since)}, so “was” appears once there's a full week before to compare with.`} Tokens include Claude's cache reads.</p></div>`;
}
// Compact counts for narrow tables (the exact figure is in the cell's tooltip), a lab as its tag, a plan window by name.
const bigN = (n) => { n = +n || 0; const a = Math.abs(n); return a >= 1e9 ? (n / 1e9).toFixed(1) + "B" : a >= 1e6 ? (n / 1e6).toFixed(1) + "M" : a >= 1e4 ? Math.round(n / 1e3) + "K" : n.toLocaleString(); };
// A lab as its tag: the project's own short tag (`tag` or `prefix` in its PROJECT.md, else its id), coloured by its
// place in the project list, so the page names no particular lab.
const labIdx = (id) => S.projects.findIndex((p) => p.id === id);
const labShort = (id) => { const p = S.projects.find((x) => x.id === id) || {}; return String(p.tag || p.prefix || id || ""); };
const labTag = (id) => labIdx(id) >= 0 ? `<span class="m-lab c${labIdx(id) % 4}">${esc(labShort(id))}</span>` : esc(projName(id) || id);
const WINDOW_NAME = { seven_day: "7 d", five_hour: "5 h", seven_day_opus: "7 d, Opus", seven_day_sonnet: "7 d, Sonnet" };
const winName = (k) => WINDOW_NAME[k] || String(k || "plan").replace(/_/g, " ");
// The Compute page, each figure once: jobs and machines (with this PC's disk), each plan's card (its weekly pace and
// shorter windows), then the scorecard, whose token row the fold below it splits by role.
function renderUsage() {
  loadLedger(); loadScore(); if (!COMPUTE) loadCompute();
  const blocked = Object.entries((S.usage || {}).blocked || {});
  $("#usage").innerHTML = `<div id="compute-panel">${computeHtml()}</div>
  ${blocked.map(([p, why]) => `<div class="card" style="border-color:var(--critical);margin-bottom:10px">${pill("bad", "held")} <strong>${esc(p)}</strong>: ${esc(why)}</div>`).join("")}
  <section class="plans"><div class="board-head"><h2>Plans</h2><span class="tiny muted">each week spread evenly, about 14% a day</span></div>
    <div class="plan-cards">${planCard("codex")}${planCard("claude")}</div>
    <p class="tiny muted">Plans have fixed prices. Spider Lab holds new turns when a provider reports its plan's limit, rather than spending extra usage or credits.</p></section>
  <section class="notif"><div class="board-head"><h2>Notifications</h2><span class="tiny muted">decisions, discoveries and issues, on your phone</span></div>
    <div class="card" id="notif-panel">${pushHtml()}</div></section>
  <section class="improve"><div class="board-head"><h2>Self-improvement</h2><span class="tiny muted">pre-registered experiments on how Spider Lab runs the labs</span></div>
    <div id="improve-panel">${improveHtml()}</div></section>
  <section class="tokens"><div class="board-head"><h2>Scorecard</h2><span class="tiny muted">each lab's last 7 days</span></div>
    ${scoreHtml()}
    ${ledgerCard()}</section>`;
  loadPush(); loadImprove();
}
// Self-improvement (mc/improve.py): the private step records and each experiment's arms against its frozen spec.
// It reads; nothing is adopted from here.
let IMPROVE = null, IMPROVE_ERR = "";
async function loadImprove() {
  try { IMPROVE = await api("/api/improve"); IMPROVE_ERR = ""; } catch (e) { IMPROVE_ERR = e.message || ""; }
  const el = $("#improve-panel"); if (el) el.innerHTML = improveHtml();
  const b = el && el.querySelector("[data-relogin]"); if (b) b.onclick = showLogin;
}
function improveHtml() {
  if (!IMPROVE && /log in again|login code/i.test(IMPROVE_ERR))  // an older login on this device: the dataset needs the director's session
    return '<p class="tiny muted">The research records need your own login on this device (since 2026-11-28). <button class="small" data-relogin>Log in again</button></p>';
  if (!IMPROVE) return '<p class="tiny muted">Loading the research records…</p>';
  const d = IMPROVE.dataset || {}, pct = (x) => x == null ? "–" : `${Math.round(x * 100)}%`, sp = (x) => x == null ? "–" : `${x >= 0 ? "+" : ""}${Math.round(x * 100)}%`;
  const labs = Object.entries(d.by_lab || {}).map(([l, v]) => `${esc(projName(l))} ${v.steps} (${v.live} captured live)`).join(" · ");
  const exp = (e) => {
    const a = e.analysis || {}, names = (e.arms || []).map((x) => x.name), pop = a.population || {}, pw = a.power || {};
    const ops = (n) => { const s = pop[n] || {}, r = s.ran_on || {};
      return `<tr><td><b>${esc(n)}</b><div class="tiny muted">${esc(((e.arms || []).find((x) => x.name === n) || {}).description || "")}</div></td><td>${s.assigned || 0}</td><td>${s.closed || 0}</td><td>${s.withdrawn || 0}${s.withdrawn ? ` <span class="tiny muted">(${pct(s.withdrawal_rate)})</span>` : ""}</td><td class="tiny">${r.claude || 0} Claude · ${r.codex || 0} Codex${s.rerouted ? ` · ${s.rerouted} rerouted` : ""}</td></tr>`; };
    const f = a.final, est = (x, label) => x ? `<tr><td>${label}</td><td>${pct(x.rates[0])} of ${x.n[0]}</td><td>${pct(x.rates[1])} of ${x.n[1]}</td><td><b>${sp(x.difference)}</b> <span class="tiny muted">${sp(x.interval[0])} to ${sp(x.interval[1])}</span></td><td>${esc(x.classification)}</td></tr>` : "";
    const finalHtml = f ? `<table class="tok"><tr><th>Analysis</th><th>${esc(names[0] || "")}</th><th>${esc(names[1] || "")}</th><th>Difference (95%)</th><th>Reading</th></tr>${est(f.itt, "Intention to treat")}${est(f.completion, "Completed steps")}</table>
        <p class="tiny muted">Withdrawals counted as failures (best case for ${esc(names[1] || "")} ${sp((f.bounds || {}).best_case)}, worst case ${sp((f.bounds || {}).worst_case)}). Intervals: the wider of Newcombe (steps independent) and a cluster bootstrap over research questions, stratified by lab.</p>` : "";
    const warn = (a.warnings || []).map((w) => `<p class="tiny" style="color:var(--critical)">⚠ ${esc(w)}</p>`).join("");
    return `<div class="card" style="margin-bottom:10px"><div class="row"><strong>${esc(e.id)} · ${esc(e.title)}</strong><span class="grow"></span>${pill(e.status === "running" ? "running" : "ended", `${e.stage || "pilot"} · ${e.status}`)}</div>
      <p class="tiny muted">${esc(e.hypothesis)}</p>
      <table class="tok"><tr><th>Arm</th><th>Assigned</th><th>Closed</th><th>Withdrawn</th><th>Ran on</th></tr>${names.map(ops).join("")}</table>
      ${finalHtml}${warn}<p class="tiny"><b>${esc(a.reading || "")}</b></p>
      <p class="tiny muted">${pw.n_per_arm ? `Power: about ${pct(pw.power_simulated)} at ${pw.n_per_arm} per arm (assumed ${pct(pw.assumed_rate)} done first pass, margin ${sp(pw.margin)}); 80% power needs about ${pw.n_for_80} per arm, ${pw.n_for_80_icc05_m10} if steps on a question are correlated. ` : ""}Outcomes stay hidden until the planned analysis (the first ${e.min_per_arm} assigned per arm, all closed, or ${e.max_days || 21} days); a harm monitor runs meanwhile.</p>
      <p class="tiny muted">Version ${e.version || 1}${(e.amendments || []).length ? ` (${e.amendments.length} amendment${e.amendments.length > 1 ? "s" : ""})` : ""} · spec SHA-256 ${esc(String(e.sha256 || "").slice(0, 12))}${a.intact ? " (unchanged)" : " (CHANGED: readings invalid)"} · ${esc(e.adoption || "nothing is adopted automatically")}</p></div>`;
  };
  const q = Object.entries(IMPROVE.quality || {}).map(([l, v]) => { const tv = v.tasks_by_linked_verification || {};
    return `<tr><td>${esc(projName(l))}</td><td>${tv.confirmed || 0} / ${tv["problems found"] || 0} / ${tv["no linked check"] || 0}</td><td>${v.reopened_after_done || 0}</td><td>${v.director_messages || 0}</td><td>${v.claims_reached_review || 0} of ${v.claims_tracked || 0}; ${v.claims_refuted_or_superseded || 0} retracted</td><td>${v.median_hours_to_review ?? "–"}</td><td>${v.tokens_per_claim_reaching_review ? Math.round(v.tokens_per_claim_reaching_review / 1e6 * 10) / 10 + "M" : "–"}</td></tr>`; }).join("");
  return `<div class="card" style="margin-bottom:10px"><p><b>${d.steps || 0}</b> step records${labs ? `: ${labs}` : ""}; ${d.claim_snapshots || 0} registry snapshots; ${d.contexts || 0} policy contexts; ${d.assignments || 0} randomized assignments.</p>
      <p class="tiny muted">Private research data (research.db): never shown to agents or sent anywhere. Export: <code>python -m mc dataset</code> (to its private exports folder).</p></div>
    ${q ? `<div class="card" style="margin-bottom:10px"><table class="tok"><tr><th>Lab</th><th>Tasks: confirmed / problems / unchecked</th><th>Reopened after done</th><th>Your messages</th><th>Claims reaching review</th><th>Median hours to review</th><th>Tokens per claim reviewed</th></tr>${q}</table>
      <p class="tiny muted">Separate measurements, deliberately not combined into one score. Tokens cover queued steps only.</p></div>` : ""}
    ${(IMPROVE.experiments || []).map(exp).join("") || '<p class="tiny muted">No experiments yet.</p>'}`;
}

// ---- events ------------------------------------------------------------------------------------
document.addEventListener("click", async (ev) => {
  if (ev.target.closest(".pick")) {  // a home-board checkbox: select, don't open
    const cb = ev.target.closest(".pick").querySelector("input");
    if (ev.target !== cb) return;
    cb.checked ? picked.add(cb.dataset.pick) : picked.delete(cb.dataset.pick);
    return renderHome();
  }
  const t = ev.target.closest("[data-open],button[data-view],[data-new],[data-back],[data-close],[data-menu],[data-a],[data-decide],[data-answer],[data-remember],[data-handoff],[data-verify],[data-copy],[data-copytext],[data-paste],[data-project],[data-projects-back],[data-new-in],[data-edit-memory],[data-review],[data-review-picked],[data-watch],[data-ask],[data-sendto],[data-path],[data-rename],[data-broadcast],[data-bulk],[data-home],[data-palette],[data-reading],[data-notif],#new-btn");
  if (!t) return;
  if (t.matches("a")) ev.preventDefault();
  const pane = t.closest(".pane"); const sid = pane?.dataset.sid;
  try {
    if (t.dataset.open) { if ($("#dlg").open) $("#dlg").close(); await openSession(t.dataset.open, t.dataset.split !== undefined); }
    else if (t.dataset.rename !== undefined) startRename(t, sid);
    else if (t.dataset.home !== undefined) goHome();
    else if (t.dataset.palette !== undefined) palette();
    else if (t.dataset.notif !== undefined) await askNotifications();
    else if (t.dataset.reading !== undefined) {
      const on = !pane.classList.contains("reading"); $$(".pane").forEach((x) => x.classList.toggle("reading", on));
      ls.set("mc-reading", on ? "1" : "0"); panes.forEach(renderPaneHead);
    }
    else if (t.dataset.broadcast !== undefined) broadcastDialog([...picked]);
    else if (t.dataset.bulk) {
      if (t.dataset.bulk === "archive" && confirm(`Archive ${picked.size} sessions? They stay searchable under "archived".`)) {
        await Promise.allSettled([...picked].map((id) => api(`/api/sessions/${id}/archive`, {}))); toast(`Archived ${picked.size}`);
      }
      picked.clear(); boot();
    }
    else if (t.dataset.review) reviewDialog([t.dataset.review]);
    else if (t.dataset.reviewPicked !== undefined) reviewDialog([...picked]);
    else if (t.dataset.watch) await act(() => api(`/api/sessions/${sid}/watch`, { on: t.dataset.watch === "1" }), t.dataset.watch === "1" ? "Watching" : "Stopped watching");
    else if (t.dataset.ask) await act(() => api(`/api/sessions/${sid}/send`, { text: t.dataset.ask }));
    else if (t.dataset.sendto) sendToDialog(sid, t.dataset.sendto);
    else if (t.dataset.path) await fileDialog(sid || $(".pane:last-child")?.dataset.sid, t.dataset.path);
    else if (t.dataset.view) setView(t.dataset.view);
    else if (t.dataset.new !== undefined || t.id === "new-btn") newSessionDialog();
    else if (t.dataset.back !== undefined) $("#app").classList.remove("in-session");
    else if (t.dataset.close !== undefined) closePane(sid);
    else if (t.dataset.menu !== undefined) menuDialog(sid);
    else if (t.dataset.a) await act(() => api(`/api/sessions/${sid}/${t.dataset.a}`, {}));
    else if (t.dataset.decide) {
      const card = t.closest(".approval"); const note = card ? ($("[data-note]", card) || {}).value || "" : "";
      await act(() => api(`/api/approvals/${t.dataset.decide}`, { decision: t.dataset.v, answer: note }));
    } else if (t.dataset.answer) {
      const card = t.closest(".approval"); const v = t.dataset.v || ($("[data-answer-text]", card) || {}).value || "";
      if (!v) return toast("Write an answer first", true);
      await act(() => api(`/api/approvals/${t.dataset.answer}`, { decision: "answer", answer: v }));
    }
    else if (t.dataset.remember) rememberDialog(sid, t.dataset.remember);
    else if (t.dataset.handoff) handoffDialog(sid, t.dataset.handoff);
    else if (t.dataset.verify) verifyDialog(sid, t.dataset.verify);
    else if (t.dataset.copy) { const e = cache.get(sid).events.find((x) => x.id === +t.dataset.copy); await copy(e?.data.text || ""); }
    else if (t.dataset.copytext !== undefined) await copy(t.closest(".handoff")._prompt);
    else if (t.dataset.paste) {
      const box = $("textarea", t.closest(".handoff")); const text = box.value.trim();
      if (!text) return toast("Paste the reply first", true);
      await act(() => api(`/api/sessions/${t.dataset.paste}/paste`, { text }), "Reply filed"); box.value = "";
    }
    else if (t.dataset.project) loadProjects(t.dataset.project);
    else if (t.dataset.projectsBack !== undefined) { loadProjects.open = null; loadProjects(); }
    else if (t.dataset.newIn) newSessionDialog({ project: t.dataset.newIn });
    else if (t.dataset.editMemory) {
      const p = S.projects.find((x) => x.id === t.dataset.editMemory); const r0 = await api(`/api/projects/${p.id}`);
      const root = dialog(`${p.name}: shared memory`, `<form class="stack" id="em"><textarea rows="18" class="mono">${esc(r0.project.memory)}</textarea><div><button class="primary">Save</button></div></form>`);
      $("#em").onsubmit = async (e) => { e.preventDefault(); await act(() => api(`/api/projects/${p.id}/memory`, { text: $("textarea", root).value }, "PUT"), "Saved"); $("#dlg").close(); loadProjects(p.id); };
    }
  } catch (e) { /* toasted */ }
});
async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast("Copied"); }
  catch { dialog("Copy", `<textarea rows="12" class="mono" readonly>${esc(text)}</textarea><p class="small muted">Select all and copy.</p>`); $("#dlg-body textarea").select(); }
}
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); palette(); }
});
$("#f-project").addEventListener("change", () => { ls.set("mc-project", $("#f-project").value); renderList(); renderHome(); if (view === "feed") loadFeed(); });
$("#f-archived").addEventListener("change", boot);
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try { await api("/api/login", { token: $("#token").value.trim() }); boot(); } catch (err) { toast(err.message, true); }
});
function showLogin() { $("#login").hidden = false; $("#app").hidden = true; }
// Where a push (or a link) points: #s=<session>, #lab=<lab id>, #view=<tab>.
function deepLink(url) {
  const p = new URLSearchParams(String(url || "").split("#")[1] || "");
  return { s: p.get("s"), lab: p.get("lab"), view: p.get("view") };
}
function go(url) {
  const d = deepLink(url);
  if (d.s && S.sessions.has(d.s)) return openSession(d.s);
  if (d.lab) { ls.set("mc-lab", d.lab); if (typeof LAB !== "undefined") LAB.cur = null; return setView("lab"); }
  if (d.view && TAB_ORDER.includes(d.view)) return setView(d.view);
}
function restore() {
  const deep = decodeURIComponent((location.hash.match(/^#s=([^&]+)/) || [])[1] || "");
  if (deep && S.sessions.has(deep)) { history.replaceState(null, "", location.pathname); return openSession(deep); }
  const d = deepLink(location.hash);
  if (d.lab || (d.view && TAB_ORDER.includes(d.view))) {  // the boot's setView below opens it
    if (d.lab) { ls.set("mc-lab", d.lab); ls.set("mc-view", "lab"); } else ls.set("mc-view", d.view);
    history.replaceState(null, "", location.pathname); return;
  }
  try { const p = JSON.parse(ls.get("mc-panes") || "[]").filter((x) => S.sessions.has(x)); if (p.length && !narrow()) { p.reduce((pr, sid, i) => pr.then(() => openSession(sid, i > 0)), Promise.resolve()); } } catch { /* */ }
}
setInterval(() => { if (document.visibilityState === "visible") { renderList(); renderHome(); } }, 60000);
const VT = { acc: {}, since: Date.now() };
function viewTime(flush) {
  const now = Date.now();
  if (document.visibilityState === "visible" && boot.done) VT.acc[view] = (VT.acc[view] || 0) + Math.round((now - VT.since) / 1000);
  VT.since = now;
  if (flush && Object.keys(VT.acc).length) {
    fetch("/api/eval/time", { method: "POST", keepalive: true, credentials: "same-origin", headers: { "Content-Type": "application/json", "X-MC": "1" },
      body: JSON.stringify({ seconds: VT.acc }) }).catch(() => {});
    VT.acc = {};
  }
}
setInterval(() => viewTime(true), 60000);
document.addEventListener("visibilitychange", () => viewTime(document.visibilityState === "hidden"));
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") boot(); });
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => { /* http or unsupported: notifications stay page-only */ });
  navigator.serviceWorker.addEventListener("message", (e) => { if (e.data?.open) openSession(e.data.open); else if (e.data?.go) go(e.data.go); });
}
boot();

// "Open in the Lab" on a project card goes straight to that lab.
document.addEventListener("click", (ev) => {
  const a = ev.target.closest("[data-goto-lab]"); if (!a) return;
  ev.preventDefault(); ev.stopPropagation(); setView("lab"); loadLab(a.dataset.gotoLab);
}, true);

// ---- since you last looked ---------------------------------------------------------------------
// After more than two hours with the page closed or hidden, a recap of what happened meanwhile: replies, verdicts, the
// steward's launches, commits and errors. The page only remembers when it was last in view; the lab keeps moving either
// way, at each plan's weekly pace.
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
  let r; try { r = JSON.parse(ls.get("mc-recap") || "null"); } catch { r = null; }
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
  renderHome(); if (typeof renderLab === "function" && view === "lab") renderLab();
}
function recapHtml() {
  const r = RECAP; if (!r) return "";
  const hrs = (r.until - r.since) / 3600, dur = hrs >= 1 ? `${Math.floor(hrs)} h ${Math.round((hrs % 1) * 60)} min` : `${Math.round(hrs * 60)} min`;
  const decisions = typeof LAB !== "undefined" ? Object.values(LAB.data).reduce((n, d) => n + ((d && d.inbox) || []).filter((i) => i.status === "open").length, 0) : 0;
  const facts = [`${r.replies.length} session${r.replies.length === 1 ? "" : "s"} reported progress`, r.verdicts.length ? `${r.verdicts.length} verdict${r.verdicts.length > 1 ? "s" : ""}` : "",
    r.commits ? `${r.commits} commit${r.commits > 1 ? "s" : ""}` : "", r.errors.length ? `${r.errors.length} error${r.errors.length > 1 ? "s" : ""}` : "",
    r.nudges ? `${r.nudges} nudge${r.nudges > 1 ? "s" : ""} to keep work moving` : "", (r.launched || []).length ? `${r.launched.length} started by the steward` : "", decisions ? `${decisions} decision${decisions > 1 ? "s" : ""} waiting` : ""].filter(Boolean).join(" · ");
  const title = (sid) => esc((S.sessions.get(sid) || {}).title || sid);
  return `<div class="recap"><div class="recap-head"><span class="eyebrow">Since you last looked · ${dur}</span><button class="small ghost" data-recap-x>Dismiss</button></div>
    <div class="small muted">${facts || "Nothing happened."}</div>
    ${r.replies.slice(0, 5).map((e) => `<a href="#" class="recap-item" data-open="${esc(e.session)}"><b>${title(e.session)}</b> ${esc(plain(String(e.data.text)).slice(0, 180))}</a>`).join("")}
    ${(r.launched || []).slice(0, 4).map((e) => `<div class="recap-item"><b>Started</b> ${esc(String(e.data.text || "").replace(/^(The steward started |Started from the work queue[^:]*: )/, ""))}</div>`).join("")}
    ${r.verdicts.slice(0, 4).map((e) => `<a href="#" class="recap-item" data-open="${esc(e.session)}"><b>Verdict</b> ${esc(String(e.data.text || "").slice(0, 160))}</a>`).join("")}
    ${r.errors.slice(0, 3).map((e) => `<a href="#" class="recap-item bad" data-open="${esc(e.session)}"><b>${title(e.session)}</b> ${esc(String(e.data.text || "").slice(0, 160))}</a>`).join("")}</div>`;
}
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-recap-x]"); if (!t) return;
  ev.preventDefault(); ev.stopPropagation();
  ls.set("mc-recap", ""); RECAP = null; renderHome(); if (view === "lab" && typeof renderLab === "function") renderLab();
}, true);
checkReturn();
loadRecap();

// ---- the compute desk ----------------------------------------------------------------------------
// Every machine and what it runs, this PC's cores live, and the director's controls for this PC: its farm worker (TCG),
// the math jobs, and the cores reserved for math. Polled every few seconds while the page is open.
let COMPUTE = null;
async function loadCompute() {
  try { COMPUTE = await api("/api/compute"); } catch { COMPUTE = null; }
  const el = $("#compute-panel");
  if (el && !el.contains(document.activeElement)) el.innerHTML = computeHtml();  // never redraw under a slider being moved
}
setInterval(() => { if (view === "usage" && document.visibilityState === "visible") loadCompute(); }, 4000);
function computeHtml() {
  const c = COMPUTE, farm = (S.usage || {}).farm || {};
  const remote = (farm.workers || []).filter((w) => w.name !== "pc");
  // the farm worker's lab (config compute.worker_lab, else the first project) and the lab of this PC's local jobs
  const farmLab = (c && c.worker && c.worker.lab) || (S.projects[0] || {}).id, jobLab = ((c && c.jobs) || []).map((j) => j.lab).find(Boolean);
  const resName = jobLab ? projName(jobLab) : "local jobs";
  const dur = (t) => t < 90 ? t + " s" : t < 5400 ? Math.round(t / 60) + " min" : Math.round(t / 360) / 10 + " h";
  let pc = `<div class="machine"><div class="m-head"><b>This PC</b><span class="tiny muted">loading…</span></div></div>`;
  if (c && !c.available) pc = `<div class="machine"><div class="m-head"><b>This PC</b></div><p class="small muted">This PC's controls need psutil in Spider Lab's environment.</p></div>`;
  else if (c) {
    const reserved = (i) => c.reserve > 0 && i >= c.cpus - c.reserve;
    const h = S.host || {}, low = h.disk_free_gb != null && h.disk_free_gb < 20;  // below 20 GB free, queued steps wait
    pc = `<div class="machine"><div class="m-head"><b>This PC</b><span class="tiny muted">${c.cpus} cores · CPU ${Math.round(c.load)}% · memory ${c.mem}%${h.disk_free_gb != null ? ` · <span class="${low ? "bad" : ""}" title="${low ? "below 20 GB free, queued steps wait" : ""}">disk ${h.disk_free_gb} GB free</span>` : ""}</span></div>
      <div class="cores" aria-label="Load per core">${(c.cores || []).map((v, i) => `<i class="${reserved(i) ? "res" : ""}" style="--v:${Math.round(v)}%" title="core ${i}: ${Math.round(v)}%${reserved(i) ? " · reserved for " + esc(resName) : ""}"></i>`).join("")}</div>
      <div class="m-row">${farmLab ? labTag(farmLab) : ""}<span class="grow">Farm worker <b>${c.worker.running ? "running" : "stopped"}</b>${c.worker.running ? ` <span class="tiny muted">${c.worker.procs} processes${c.reserve ? `, cores 0–${c.cpus - c.reserve - 1}` : ""}</span>` : ""}</span>
        ${c.worker.configured || c.worker.running ? `<button class="small" data-compute="${c.worker.running ? "worker_stop" : "worker_start"}">${c.worker.running ? "Stop" : "Start"}</button>` : ""}</div>
      <div class="m-row m-reserve">${jobLab ? labTag(jobLab) : ""}<span class="grow">Cores reserved for ${esc(resName)} <b data-reserve-v>${c.reserve}</b><span class="tiny muted m-hint">${c.reserve ? "the farm worker stays off them" : "none: every core is shared"}</span></span>
        <input type="range" min="0" max="${c.cpus - 2}" step="1" value="${c.reserve}" data-reserve aria-label="Cores reserved for ${esc(resName)}"></div>
    </div>`;
  }
  const others = remote.length ? `<div class="machine"><div class="m-head"><b>Farm machines</b><span class="tiny muted">read-only here</span></div>
    ${remote.map((w) => { const gone = w.seen > 300;
      return `<div class="m-row m-remote"><span class="grow"><b class="m-name">${esc(w.name)}</b> <span class="tiny muted">${w.cpus ? w.cpus + " cores" : ""}</span></span>
        ${gone ? `<span class="lb warn" title="last seen ${dur(w.seen)} ago">offline ${dur(w.seen)}</span>` : w.job ? `<span class="small">job <b>${esc(w.job)}</b></span>` : `<span class="small muted">${esc(w.note || "idle")}</span>`}
        ${gone && w.job ? `<span class="tiny muted m-note">Its job ${esc(w.job)} goes back to the queue when its lease runs out.</span>` : ""}</div>`; }).join("")}</div>` : "";
  return `${jobsHtml()}<section class="compute"><div class="board-head"><h2>Machines</h2><span class="tiny muted">this PC's controls and the farm's other machines</span></div>
    <div class="machines">${pc}${others}</div>
    ${farm.ok === false ? `<p class="small bad">The farm's coordinator didn't answer: ${esc(farm.error || "")}</p>` : ""}</section>`;
}
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-compute]"); if (!t) return;
  ev.preventDefault();
  const a = t.dataset.compute;
  const warn = { worker_stop: "Stop this PC's farm worker? Its current job goes back to the queue for the other machines.",
    job_stop: t.dataset.resumable === "1" ? `Stop “${t.dataset.job}”?` : `Stop “${t.dataset.job}”? It can't resume: its progress so far is lost and a restart begins again.` }[a];
  if (warn && !confirm(warn)) return;
  t.disabled = true;
  try { COMPUTE = await api("/api/compute", { action: a, name: t.dataset.job || null }); toast("Done"); } catch (e) { toast(e.message, true); }
  const el = $("#compute-panel"); if (el) el.innerHTML = computeHtml();
});
document.addEventListener("input", (ev) => { if (ev.target.matches("[data-reserve]")) { const v = $("[data-reserve-v]"); if (v) v.textContent = ev.target.value; } });
document.addEventListener("change", async (ev) => {
  if (!ev.target.matches("[data-reserve]")) return;
  try { COMPUTE = await api("/api/compute", { action: "reserve", n: +ev.target.value }); toast(`${COMPUTE.reserve} cores reserved for math`); } catch (e) { toast(e.message, true); }
  ev.target.blur(); const el = $("#compute-panel"); if (el) el.innerHTML = computeHtml();
});

// Weekly pace: each plan's use against an even line, 100/7 a day. Computed from the same plan reports Spider Lab
// uses to decide what autopilot may start and on which model.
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
// One card per plan: its weekly use against the even line (what autopilot steers by), any shorter window, and its report.
function planCard(k) {
  const u = S.usage || {}, p = paceOf(u)[k], cl = (u.claude || {}).info, cx = u.codex;
  const info = k === "claude" ? cl : cx;
  const name = k === "claude" ? "Claude" : "ChatGPT";
  if (!info) return `<div class="card plan"><div class="plan-h"><b>${name}</b></div><p class="empty">${k === "claude" ? "Claude Code reports its plan's state during sessions; it appears here after the first one." : "Read from Codex when it connects (first Codex session)."}</p></div>`;
  const badge = p.state === "unknown" ? '<span class="lb dim">not reported</span>'
    : `<span class="lb ${p.state === "over" ? "warn" : p.state === "under" ? "ok" : "rev"}">${p.state === "over" ? "ahead of pace" : p.state === "under" ? "room to spare" : "on pace"}</span>`;
  const word = p.state === "over" ? `${p.ahead.toFixed(0)} points over the line: autopilot holds back on it` : p.state === "under" ? `${(-p.ahead).toFixed(0)} points under the line: autopilot prefers it` : "on pace";
  const week = p.state === "unknown"
    ? `<div class="plan-dial">${gauge("this week", null)}<div class="small muted">${k === "claude" ? "Claude reports its weekly use only near the limit." : "No weekly window reported yet."}${p.resets ? ` The week resets ${clock(p.resets)}.` : ""}</div></div>`
    : `<div class="plan-dial" title="${word}">${gauge("this week", p.used, null, p.target)}
        <div class="small"><b>${p.used.toFixed(0)}% used</b>, the even line is at ${p.target.toFixed(0)}% (the bright tick)<div class="tiny muted">${word} · resets ${clock(p.resets)}</div></div></div>`;
  const short = (label, pct, resets) => { const c = pct >= 100 ? "bad" : pct >= 80 ? "warn" : "";
    return `<div class="plan-w"><span>${esc(label)}</span><span class="tiny muted">${Math.round(pct)}% used${resets ? ` · resets ${clock(resets)}` : ""}</span></div><div class="bar"><span class="${c}" style="width:${Math.min(100, pct)}%"></span></div>`; };
  const shorter = k === "claude" ? (cl.utilization != null && cl.rate_limit_type !== "seven_day" ? short(`${winName(cl.rate_limit_type)} window`, 100 * cl.utilization, cl.resets_at) : "")
    : (cx.windows || []).filter((w) => (w.windowDurationMins || 0) < 7 * 1440 - 60).map((w) => short(`${w.label} window`, w.usedPercent || 0, w.resetsAt)).join("");
  const EXTRA = { org_level_disabled: "turned off for the account", out_of_credits: "out of credits" };
  const extra = cl ? (cl.overage_status === "allowed" ? "on" : cl.overage_status ? "off" : "not reported") + (cl.overage_disabled_reason ? `, ${EXTRA[cl.overage_disabled_reason] || cl.overage_disabled_reason.replace(/_/g, " ")}` : "") : "";
  const kv = k === "claude"
    ? `<dt>Status</dt><dd>${esc((cl.status || "").replace(/_/g, " "))}</dd><dt>Extra usage</dt><dd title="${esc(cl.overage_status || "")} ${esc(cl.overage_disabled_reason || "")}">${esc(extra)}</dd><dt>Reported</dt><dd>${ago((u.claude || {}).ts)} ago</dd>`
    : `<dt>Credits</dt><dd>${cx.credits ? (cx.credits.hasCredits ? `yes${cx.credits.balance ? " (" + esc(cx.credits.balance) + ")" : ""}, never spent` : "none") : "not reported"}</dd><dt>Reported</dt><dd>${ago(cx.ts)} ago</dd>`;
  return `<div class="card plan"><div class="plan-h"><b>${name}</b>${k === "codex" && cx.plan ? `<span class="tiny muted">${esc(cx.plan)} plan</span>` : ""}<span class="grow"></span>${badge}</div>
    ${week}${shorter}<dl class="kv">${kv}</dl></div>`;
}

// ---- work in flight ------------------------------------------------------------------------------
// Per lab and per research direction: every session on it in the last day, with its role, model and state, which ones
// the steward launched, and the flags an overseer needs at a glance: two of a kind running at once on one question, more
// running than the lab's limit, stalled sessions, and idle leftovers tied to no direction.
const FLIGHT = { t: 0, labs: {} };
async function loadFlight() {
  if (Date.now() - FLIGHT.t < 60000) return;
  FLIGHT.t = Date.now();
  try {
    for (const l of ((await api("/api/labs")).labs || []).filter((x) => x.available)) FLIGHT.labs[l.id] = await api(`/api/labs/${l.id}`);
    renderHome();
  } catch { /* the board still shows */ }
}
function flightHtml(only, data) {  // every lab on the Sessions board; one lab (its own data) on its Lab page
  loadFlight();
  const labs = only ? [[only, data || FLIGHT.labs[only]]].filter(([, x]) => x) : Object.entries(FLIGHT.labs); if (!labs.length) return "";
  const day = Date.now() / 1000 - 86400, busy = (s) => LIVE.has(s.status) || Object.keys(s.bg || {}).length > 0;
  const ROLE = { verify: "check", investigation: "task", steward: "steward", review: "reviewer", tutor: "tutor", continue: "continuation" };
  const role = (s) => ROLE[s.relation] || "chat";
  return `<section class="flight"><div class="board-head"><h2${only ? ' class="lab-h"' : ""}>Work in flight</h2><span class="tiny muted">${only ? "by direction" : "by lab and direction"}, the last 24 hours</span></div>
    ${labs.map(([pid, d]) => {
      const qs = d.questions || [], ap = d.autopilot || {}, byAp = new Set(ap.sessions || []);
      const ss = [...S.sessions.values()].filter((s) => s.project === pid && !s.archived);
      const qid = (s) => String(s.target || "").split(":")[2] || (qs.find((q) => String((q.sections || {}).Tasks || "").includes(s.id)) || {}).id || "";
      const recent = ss.filter((s) => s.updated >= day || busy(s));
      const byQ = new Map();
      for (const s of recent) { const k = qid(s) || ""; if (!byQ.has(k)) byQ.set(k, []); byQ.get(k).push(s); }
      const running = ss.filter(busy), flags = [];
      for (const [k, list] of byQ) {
        if (!k) continue;
        const n = {}; for (const s of list.filter(busy)) n[role(s)] = (n[role(s)] || 0) + 1;
        for (const [r, c] of Object.entries(n)) if (c > 1) flags.push(`${c} ${r}s running at once on ${k}: check they aren't duplicating each other`);
      }
      if (running.length > (ap.max_concurrent || 2) + 1) flags.push(`${running.length} sessions running at once`);
      if (ap.enabled && ap.today >= ap.max_per_day) flags.push(`the steward has used all ${ap.max_per_day} of today's launches`);
      for (const x of ap.idle || []) flags.push(`${x.question} is standing still: nothing running${x.hours ? ` for ${x.hours} h` : ""}, no next task recorded, no decision asked. The steward is asked to start or record its next step.`);
      for (const s of ss.filter(stalled)) flags.push(`${s.title} looks stalled`);
      const leftovers = ss.filter((s) => !qid(s) && s.status === "idle" && !busy(s) && !["steward", "tutor"].includes(s.relation) && s.updated < day);
      if (leftovers.length) flags.push(`${leftovers.length} idle session${leftovers.length > 1 ? "s" : ""} tied to no direction: archive ${leftovers.length > 1 ? "them" : "it"} if done`);
      const chip = (s) => { const [dc, dt] = disp(s);
        return `<a href="#" class="fl-s st-${esc(dc)}" data-open="${esc(s.id)}" title="${esc(plain(s.last || "").slice(0, 300))}"><span class="sdot"></span>
          <b>${esc(role(s))}</b> <span class="muted">${esc(provShort(s))}</span> · ${esc(dt)}${byAp.has(s.id) ? ' · <span class="fl-by">by steward</span>' : ""} · ${ago(s.updated)}${s.verdict ? ` · ${esc(s.verdict.split(" (")[0])}` : ""}</a>`; };
      // what's active stays a chip; what finished folds into one line that says what it came to
      const active = (s) => s.status !== "idle" || busy(s) || (s.wake || []).length > 0;
      const tally = (list) => { const r = {}, v = {}; for (const s of list) { r[role(s)] = (r[role(s)] || 0) + 1; const x = (s.verdict || "").split(" (")[0]; if (x && x !== "pending") v[x] = (v[x] || 0) + 1; }
        const roles = Object.entries(r).map(([k, c]) => `${c} ${k}${c > 1 ? "s" : ""}`).join(", "), vs = Object.entries(v).map(([k, c]) => `${c} ${k}`).join(", ");
        return roles + (vs ? ` (${vs})` : ""); };
      const qrow = (k, list) => { const q = qs.find((x) => x.id === k) || {};
        const now = list.filter(active).sort((a, b) => b.updated - a.updated), done = list.filter((s) => !active(s)).sort((a, b) => b.updated - a.updated);
        return `<div class="fl-q"><div class="fl-qh">${k ? `<span class="qid">${esc(k)}</span> ${esc(q.title || "")}${q.priority ? ` <span class="tiny muted">${esc(q.priority)}</span>` : ""}` : '<span class="muted">Not tied to a direction</span>'}</div>
          ${now.length ? `<div class="fl-chips">${now.map(chip).join("")}</div>` : ""}
          ${done.length ? `<details class="fl-done"><summary>${done.length} finished: ${esc(tally(done))}</summary><div class="fl-chips">${done.map(chip).join("")}</div></details>` : ""}</div>`; };
      const rows = [...byQ.entries()].sort(([a], [b]) => (a ? 0 : 1) - (b ? 0 : 1)).map(([k, list]) => qrow(k, list)).join("");
      return `<div class="fl-lab"><div class="fl-head"><b>${esc(projName(pid))}</b><span class="tiny muted">${running.length} running${ap.enabled ? ` · the steward launched ${ap.today} of ${ap.max_per_day} today` : ""}</span></div>
        ${flags.length ? `<ul class="fl-flags">${flags.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : '<div class="tiny fl-ok">Nothing doubled up or stuck.</div>'}
        ${rows || '<div class="empty">Nothing in the last 24 hours.</div>'}</div>`;
    }).join("")}</section>`;
}

// The jobs board: long-running work grouped by project, each with how far along it is. Farm batches are grouped by
// campaign (the first words of their names); a math search shows the share of its CPU budget used, since it ends early
// when it finds an answer.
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
  const bar = (pct, cls = "") => `<div class="job-bar"><span class="${cls}" style="width:${Math.max(0, Math.min(100, pct))}%"></span></div>`;
  const farmRows = [...groups.values()].filter((g) => g.open || g.done < g.total).map((g) => { const pct = 100 * g.done / g.total;
    return `<details class="job" data-k="job-${esc(g.key)}" ${openPref("job-" + g.key, false)}><summary><span class="job-name">${esc(NAMES[g.key] || NAMES[g.key.split("-")[0]] || g.key)}</span><span class="job-pct">${pct.toFixed(0)}%</span>
      ${bar(pct)}<span class="tiny muted">${g.done.toLocaleString()} of ${g.total.toLocaleString()} shards · ${g.batches.length} batch${g.batches.length > 1 ? "es" : ""}${g.running ? ` · ${g.running} running` : ""}${g.failed ? ` · <span class="warnt">${g.failed} failed</span>` : ""}</span></summary>
      ${g.batches.map((b) => `<div class="job-sub"><span class="tiny">batch ${esc(b.id)} ${esc(b.name)}</span>${bar(100 * (b.done || 0) / b.total)}<span class="tiny muted">${b.done || 0}/${b.total}</span></div>`).join("")}</details>`; });
  const jobRows = (c.jobs || []).map((j) => { const pct = j.cpu_h != null && j.cap_cpu_hours ? 100 * j.cpu_h / j.cap_cpu_hours : null;
    const btn = j.running ? `<button class="small" data-compute="job_stop" data-job="${esc(j.name)}" data-resumable="${j.resumable ? 1 : 0}">Stop</button>`
      : j.can_start ? `<button class="small" data-compute="job_start" data-job="${esc(j.name)}">Start</button>` : "";
    return `<div class="job"><div class="job-row"><span class="job-name">${esc(j.name)}</span><span class="job-pct">${pct == null ? "—" : pct.toFixed(0) + "%"}</span></div>
      ${pct == null ? "" : bar(pct, "c" + Math.max(0, labIdx(j.lab)) % 4)}<span class="tiny muted">${j.running ? (j.stopping ? "stopping" : "running on this PC") : "stopped"}${j.cpu_h != null ? ` · ${j.cpu_h.toFixed(1)} of ${j.cap_cpu_hours || "?"} CPU-hours per solver, ${j.workers} solver${j.workers > 1 ? "s" : ""}` : ""} · ends early with a result</span>
      <div class="job-ctl">${(j.last || []).length ? `<details class="job-log" data-k="joblog-${esc(j.name)}" ${openPref("joblog-" + j.name, false)}><summary>Latest log lines</summary>${j.last.map((x) => `<code>${esc(x)}</code>`).join("")}</details>` : "<span></span>"}${btn}</div></div>`; });
  // one column per lab: the farm's batches under the farm worker's lab, this PC's jobs under their own
  const farmLab = (c.worker || {}).lab || (S.projects[0] || {}).id;
  const rows = new Map(S.projects.map((p) => [p.id, []]));
  if (farmLab) rows.set(farmLab, [...(rows.get(farmLab) || []), ...farmRows]);
  (c.jobs || []).forEach((j, k) => { const l = j.lab || farmLab; rows.set(l, [...(rows.get(l) || []), jobRows[k]]); });
  const col = (id, list) => `<div class="job-col"><div class="job-head">${labTag(id)}</div>${list.join("") || '<div class="empty">No long jobs running.</div>'}</div>`;
  return `<section class="jobs"><div class="board-head"><h2>Jobs</h2><span class="tiny muted">long-running work by lab</span></div>
    <div class="job-cols">${[...rows].map(([id, list]) => col(id, list)).join("")}</div></section>`;
}
