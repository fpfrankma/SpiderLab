"use strict";
// Spider Lab's page (redesigned 2026-11-29): five places (Labs, Sessions, Advisor, Activity, Compute), no framework,
// no build step, no external requests. State comes from /api/state and then live from /api/stream (server-sent events).
// Everything agents write is untrusted text: it goes through esc() or the escaping md() renderer before the page.
//
// Fluidity rules (see docs/REDESIGN.md): only the visible view renders; live messages schedule work for the next
// frame (one render per container per frame); a container is patched in place (identical markup is skipped, changed
// markup is morphed so unchanged nodes, open folds, field values, focus and scroll survive); a container under a pressed
// pointer or a focused field waits until it's released; fetches are single-flight; async buttons show a pending state
// from the tap until the answer.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ls = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* */ } },
  json(k, d) { try { return JSON.parse(localStorage.getItem(k) || "null") ?? d; } catch { return d; } },
};
const S = { sessions: new Map(), approvals: [], projects: [], providers: {}, usage: {}, host: {}, repos: {}, pace: null, lastEvent: 0 };
const cache = new Map();   // session id -> {events, loaded}
let view = "labs";
const VIEWS = ["labs", "sessions", "advisor", "activity", "compute"];
const V = {};              // view name -> {render, enter, leave, dirty, scroll}
const narrow = () => matchMedia("(max-width: 860px)").matches;
const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const SL = {};             // the page's handles (also what the tests and the bench drive)

// ---- icons: one line-icon set, inline (CSP allows no external files and no inline script) -------------
const ICONS = {
  labs: '<path d="M9 3h6"/><path d="M10 3v6.2L4.7 18a2 2 0 0 0 1.7 3h11.2a2 2 0 0 0 1.7-3L14 9.2V3"/><path d="M7.3 15h9.4"/>',
  sessions: '<path d="M3.5 6.5A2.5 2.5 0 0 1 6 4h8a2.5 2.5 0 0 1 2.5 2.5v5A2.5 2.5 0 0 1 14 14H9l-3.5 3v-3A2.5 2.5 0 0 1 3.5 11.5z"/><path d="M16.5 8.5H18a2.5 2.5 0 0 1 2.5 2.5v5A2.5 2.5 0 0 1 18 18.5v2.5l-3-2.5h-3a2.5 2.5 0 0 1-2-1"/>',
  advisor: '<path d="M11 3.5l1.9 5 5 1.9-5 1.9-1.9 5-1.9-5-5-1.9 5-1.9z"/><path d="M18.5 14.5l.9 2.1 2.1.9-2.1.9-.9 2.1-.9-2.1-2.1-.9 2.1-.9z"/>',
  activity: '<rect x="3.5" y="3.5" width="17" height="17" rx="4"/><path d="M7.5 13.5l3-3 2.5 2.5 3.5-4.5"/>',
  compute: '<rect x="6.5" y="6.5" width="11" height="11" rx="2"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/><path d="M9.5 3v3.5M14.5 3v3.5M9.5 17.5V21M14.5 17.5V21M3 9.5h3.5M3 14.5h3.5M17.5 9.5H21M17.5 14.5H21"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  back: '<path d="M14.5 18l-6-6 6-6"/>',
  chev: '<path d="M9.5 6l6 6-6 6"/>',
  down: '<path d="M6 9.5l6 6 6-6"/>',
  more: '<circle cx="5.5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="18.5" cy="12" r="1.3"/>',
  refresh: '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4.5H15"/>',
  x: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  reading: '<path d="M3.5 5.5H9a3 3 0 0 1 3 3v11a2.5 2.5 0 0 0-2.5-2.5h-6z"/><path d="M20.5 5.5H15a3 3 0 0 0-3 3v11a2.5 2.5 0 0 1 2.5-2.5h6z"/>',
  pause: '<path d="M9 6v12M15 6v12"/>',
  play: '<path d="M8 5.5l10.5 6.5L8 18.5z"/>',
  eye: '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/>',
  review: '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="3.5"/>',
  clip: '<path d="M20 11.5l-8 8a5 5 0 0 1-7.1-7.1l8.6-8.6a3.3 3.3 0 0 1 4.7 4.7l-8.6 8.6a1.7 1.7 0 0 1-2.4-2.4l7.9-7.9"/>',
  mic: '<rect x="9" y="3.5" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/>',
  send: '<path d="M12 19V5.5M6 11.5l6-6 6 6"/>',
  stop: '<rect x="7" y="7" width="10" height="10" rx="2"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  up: '<path d="M12 18.5v-13M6.5 11L12 5.5l5.5 5.5"/>',
  dn: '<path d="M12 5.5v13M6.5 13l5.5 5.5 5.5-5.5"/>',
  ext: '<path d="M14 4.5h5.5V10M19.5 4.5L11 13M17.5 14v4.5a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1v-11a1 1 0 0 1 1-1H10"/>',
  file: '<path d="M14 3.5H7a1.5 1.5 0 0 0-1.5 1.5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8z"/><path d="M14 3.5V8h4.5"/>',
  bell: '<path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 2h-15z"/><path d="M10 20.5a2 2 0 0 0 4 0"/>',
  undo: '<path d="M9 7.5L4.5 12 9 16.5"/><path d="M5 12h9.5a5 5 0 0 1 0 10H12"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 13.5a7.6 7.6 0 0 0 0-3l2-1.6-2-3.4-2.4 1a7.4 7.4 0 0 0-2.6-1.5L14 2.5h-4l-.4 2.5A7.4 7.4 0 0 0 7 6.5l-2.4-1-2 3.4 2 1.6a7.6 7.6 0 0 0 0 3l-2 1.6 2 3.4 2.4-1a7.4 7.4 0 0 0 2.6 1.5l.4 2.5h4l.4-2.5a7.4 7.4 0 0 0 2.6-1.5l2.4 1 2-3.4z"/>',
};
const icon = (n, s = 18) => `<svg class="i" width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[n] || ""}</svg>`;

// ---- api ------------------------------------------------------------------------------------
// GETs of big payloads the page refetches on every live change carry the last ETag, and a 304 hands back what the
// page already holds (`same: true`), so nothing is parsed or redrawn twice (mc/web.py j_tagged).
const TAGS = new Map();
async function api(path, body, method) {
  const m = method || (body === undefined ? "GET" : "POST");
  const r = await fetch(path, { method: m, credentials: "same-origin",
    headers: m === "GET" ? {} : { "Content-Type": "application/json", "X-MC": "1" },
    body: body === undefined ? undefined : JSON.stringify(body) });
  return answer(r, m);
}
async function answer(r, m) {
  if (r.status === 401) { showLogin(); throw new Error("login required"); }
  const j = await r.json().catch(() => ({}));
  // a director-only action from a browser that logged in before the director's own session secret existed: an action
  // asks for the login again; a background read just goes without (the page keeps working)
  if (r.status === 403 && j.relogin) {
    if (m === "GET") { const e = new Error(j.error || "log in with your login code on this device"); e.relogin = true; throw e; }
    toast("Log in with your login code to confirm it's you", true); showLogin(); throw new Error("login required");
  }
  if (!r.ok) { const e = new Error(j.error || r.statusText); if (j.fields && Object.keys(j.fields).length) e.fields = j.fields; throw e; }
  return j;
}
async function getTagged(path) {
  const had = TAGS.get(path);
  const r = await fetch(path, { credentials: "same-origin", headers: had ? { "If-None-Match": had.tag } : {} });
  if (r.status === 304 && had) return { data: had.data, same: true };
  const data = await answer(r, "GET");
  const tag = r.headers.get("ETag");
  if (tag) TAGS.set(path, { tag, data }); else TAGS.delete(path);
  return { data, same: false };
}
// One request at a time per key: a call while one runs asks for one more run after it (the latest state wins, and a
// burst of live messages costs at most two fetches).
const FLIGHT = new Map();
function single(key, fn) {
  const f = FLIGHT.get(key);
  if (f) { f.again = true; return f.p; }
  const rec = { again: false };
  rec.p = (async () => {
    try { return await fn(); }
    finally { FLIGHT.delete(key); if (rec.again) single(key, fn); }
  })();
  FLIGHT.set(key, rec);
  return rec.p;
}
async function act(fn, ok) {
  try { const r = await fn(); if (ok) toast(ok); return r; } catch (e) { if (e.message !== "login required") toast(e.message, true); throw e; }
}
function toast(t, bad) {
  const el = $("#toast"); el.textContent = t; el.classList.toggle("bad", !!bad); el.classList.add("on");
  clearTimeout(toast.h); toast.h = setTimeout(() => el.classList.remove("on"), bad ? 6000 : 2200);
}
// A control that waits on the server shows it at once: dimmed, a spinner, aria-busy, not tappable twice.
function busy(el, p) {
  if (!el || !el.matches || !el.matches("button, .btn")) return p;
  const was = el.disabled;
  el._own = "busy"; el._want = null; el.classList.add("pending"); el.setAttribute("aria-busy", "true"); el.disabled = true;
  return Promise.resolve(p).finally(() => {
    el._own = false; el.removeAttribute("aria-busy");
    if (el._want) { el.setAttribute("class", el._want.cls); el.disabled = el._want.dis; el._want = null; }  // a redraw happened meanwhile
    else { el.classList.remove("pending"); el.disabled = was; }
    USER.until = performance.now() + 40; release();  // the answer to the director's own tap is drawn now
  });
}

// ---- formatting -----------------------------------------------------------------------------
function ago(t) {
  if (!t) return "";
  const ms = typeof t === "number" ? t * 1000 : Date.parse(t);
  const m = Math.round((Date.now() - ms) / 60000);
  if (m < 1) return "now"; if (m < 60) return `${m}m`; if (m < 1440) return `${Math.round(m / 60)}h`; return `${Math.round(m / 1440)}d`;
}
const clock = (t) => new Date(typeof t === "number" ? t * 1000 : t).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
const hhmm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const sinceT = (t) => { const m = Math.max(0, (Date.now() / 1000 - t) / 60); return m < 1 ? "just now" : m < 90 ? Math.round(m) + " min ago" : (m / 60).toFixed(1) + " h ago"; };
const kfmt = (n) => (n || 0) >= 1e6 ? (n / 1e6).toFixed(1) + "M" : (n || 0) >= 1e3 ? Math.round(n / 1e3) + "k" : String(n || 0);
const bigN = (n) => { n = +n || 0; const a = Math.abs(n); return a >= 1e9 ? (n / 1e9).toFixed(1) + "B" : a >= 1e6 ? (n / 1e6).toFixed(1) + "M" : a >= 1e4 ? Math.round(n / 1e3) + "K" : n.toLocaleString(); };
const plural = (k, one, many) => `${k} ${k === 1 ? one : many || one + "s"}`;
const fsize = (n) => n < 1024 ? `${n} B` : n < 1048576 ? `${Math.round(n / 1024)} KB` : `${(n / 1048576).toFixed(1)} MB`;
// Why the director stepped in (optional, one tap): kept with the research record (mc/core.py REASONS).
const REASONS = [["", "Why? (optional)"], ["correction", "Fix an error"], ["redirect", "Change approach"], ["scope", "Change scope"],
  ["priority", "Change priority"], ["resources", "Limits or timing"], ["other", "Other"]];
const reasonPick = (attrs) => `<select ${attrs} title="Why you're stepping in (optional): kept with the research record">${REASONS.map(([v, t]) => `<option value="${v}">${t}</option>`).join("")}</select>`;
const LIVE = new Set(["starting", "running", "approval"]);
const STATUS = { starting: "starting", running: "working", approval: "needs you", idle: "idle", paused: "paused", ended: "ended", error: "error" };
// What a session is doing, as the director needs to know it: an idle session waiting on background work (its own
// tasks, a wake-up rule) or a watching reviewer isn't "your turn".
function disp(s) {
  const bg = Object.keys(s.bg || {}).length, wk = (s.wake || []).length;
  if (s.status === "idle" && bg) return ["bg", `background ×${bg}`];
  if (s.status === "idle" && wk) return ["bg", (s.wake || []).some((r) => r.every) ? "looping" : "waiting"];
  if (s.status === "idle" && s.relation === "review" && (s.watch || {}).on) return ["bg", "watching"];
  return [s.status, STATUS[s.status] || s.status];
}
const pill = (st, text) => `<span class="pill st-${esc(st)}"><i></i>${esc(text || STATUS[st] || st)}</span>`;
const provLabel = (s) => s.provider === "manual" ? (s.target || "manual") : s.provider === "codex" ? (s.model || "codex") : `claude${s.model && s.model !== "default" ? " · " + s.model : ""}`;
// A model as people say it: claude-opus-5-5 -> "Opus 5.5", gpt-6.2-sol -> "GPT-6.2 Sol"; anything else as written.
const modelName = (m) => { m = String(m || ""); let x = m.match(/^claude-([a-z]+)-(\d+)(?:-(\d+))?/i);
  if (x) return `${x[1][0].toUpperCase()}${x[1].slice(1)} ${x[2]}${x[3] ? "." + x[3] : ""}`;
  x = m.match(/^gpt-([\d.]+)(?:-([a-z]+))?/i); return x ? `GPT-${x[1]}${x[2] ? " " + x[2][0].toUpperCase() + x[2].slice(1) : ""}` : m; };
const provShort = (s) => s.provider === "manual" ? (s.target || "app") : s.provider === "codex" ? (s.model ? modelName(s.model) : "ChatGPT")
  : s.model && s.model !== "default" ? modelName(s.model) : "Claude";
const projName = (id) => (S.projects.find((p) => p.id === id) || {}).name || id || "no project";
const PROV_NAME = { claude: "Claude", codex: "ChatGPT" };
const labIdx = (id) => S.projects.findIndex((p) => p.id === id);
const labShort = (id) => { const p = S.projects.find((x) => x.id === id) || {}; return String(p.tag || p.prefix || id || ""); };
const labTag = (id) => labIdx(id) >= 0 ? `<span class="tag c${labIdx(id) % 4}">${esc(labShort(id))}</span>` : esc(projName(id) || id);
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
const firstSentence = (t, max = 150) => { t = plain(String(t || "")).replace(/\s+/g, " ").trim(); const m = t.match(/^(.{60,}?[.;])(\s|$)/);
  t = m && m[1].length <= max ? m[1] : t; return t.length > max ? t.slice(0, t.lastIndexOf(" ", max - 1) > 40 ? t.lastIndexOf(" ", max - 1) : max - 1) + "…" : t; };

// Inline TeX, readably and without a library: symbols, sub/superscripts, fractions, roots, blackboard letters.
const TEX = { alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ε", varepsilon: "ε", zeta: "ζ", eta: "η", theta: "θ", vartheta: "ϑ", iota: "ι", kappa: "κ", lambda: "λ", mu: "μ", nu: "ν", xi: "ξ", pi: "π", rho: "ρ", sigma: "σ", tau: "τ", phi: "φ", varphi: "φ", chi: "χ", psi: "ψ", omega: "ω",
  Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ", Pi: "Π", Sigma: "Σ", Phi: "Φ", Psi: "Ψ", Omega: "Ω", le: "≤", leq: "≤", ge: "≥", geq: "≥", lt: "&lt;", gt: "&gt;", ne: "≠", neq: "≠", approx: "≈", sim: "∼", simeq: "≃", equiv: "≡", cong: "≅", propto: "∝",
  cdot: "·", times: "×", div: "÷", pm: "±", mp: "∓", infty: "∞", in: "∈", notin: "∉", ni: "∋", subset: "⊂", subseteq: "⊆", supset: "⊃", supseteq: "⊇", cup: "∪", cap: "∩", setminus: "∖", emptyset: "∅", varnothing: "∅",
  to: "→", rightarrow: "→", leftarrow: "←", Rightarrow: "⇒", Leftarrow: "⇐", Leftrightarrow: "⇔", iff: "⇔", implies: "⇒", mapsto: "↦", forall: "∀", exists: "∃", neg: "¬", lnot: "¬", land: "∧", lor: "∨", wedge: "∧", vee: "∨", oplus: "⊕", otimes: "⊗",
  sum: "∑", prod: "∏", int: "∫", partial: "∂", nabla: "∇", ldots: "…", cdots: "⋯", dots: "…", vdots: "⋮", mid: "∣", nmid: "∤", lfloor: "⌊", rfloor: "⌋", lceil: "⌈", rceil: "⌉", langle: "⟨", rangle: "⟩", circ: "∘", star: "⋆", ast: "∗", prime: "′", ell: "ℓ", hbar: "ħ",
  bmod: " mod ", pmod: " mod ", mod: " mod ", log: "log", ln: "ln", exp: "exp", max: "max", min: "min", sup: "sup", inf: "inf", lim: "lim", deg: "deg", gcd: "gcd", det: "det", Pr: "Pr", sin: "sin", cos: "cos", tan: "tan", quad: " ", qquad: "  " };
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
  s = s.replace(/\\([A-Za-z]+)/g, (all, n) => TEX[n] ?? n).replace(/\\[,;:! ]/g, " ").replace(/\\\\/g, "<br>").replace(/\\([{}%#&_$])/g, "$1")
    .replace(/\^(&[a-z]+;|.)/g, "<sup>$1</sup>").replace(/_(&[a-z]+;|.)/g, "<sub>$1</sub>").replace(/[{}]/g, "");
  return `<span class="tex${block ? " blk" : ""}">${s}</span>`;
}
// A link an agent wrote: web links open in a new tab, paths open in the session's file viewer.
function link(text, url) {
  const t = esc(text);
  if (/^https?:\/\//i.test(url)) return `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${t}</a>`;
  if (/^(\/?[A-Za-z]:[\\/]|[~.]{0,2}[\\/]|[\w.-]+[\\/])/.test(url) || /\.\w{1,5}(#.*)?$/.test(url)) return `<a href="#" data-act="path" data-path="${esc(url.replace(/^\/(?=[A-Za-z]:)/, "").replace(/#.*$/, ""))}">${t}</a>`;
  return `${t} <span class="t3">(${esc(url)})</span>`;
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
    out += '<div class="scroll-x"><table>' + rows.map((r, i) => "<tr>" + r.replace(/^\s*\||\|\s*$/g, "").split("|")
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
    if ((m = line.match(/^(#{1,4})\s+(.*)$/))) { closeAll(); const n = Math.min(3, m[1].length) + 2; out += `<h${n}>${inline(m[2])}</h${n}>`; continue; }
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

// ---- rendering: patch in place --------------------------------------------------------------
// A pointer pressed (and 350 ms after it lifts) or a text field focused inside a container holds its redraw; it runs
// once on release. Where nothing holds it, the new markup is morphed into the old: elements match by data-key (or id),
// otherwise by position and tag; open <details>, typed text, a select's choice and the scroll stay as the reader left them.
const PTR = { down: null, last: null, until: 0 };
const USER = { until: 0 };  // just after the director's own tap or its answer: draw now, whatever would hold it
const HELD = new Set();
document.addEventListener("click", () => { PTR.down = null; PTR.until = 0; USER.until = performance.now() + 40; setTimeout(release, 0); }, true);
document.addEventListener("pointerdown", (e) => { PTR.down = e.target; PTR.last = e.target; }, true);
const lift = () => { PTR.down = null; PTR.until = performance.now() + 350; setTimeout(release, 370); };
document.addEventListener("pointerup", lift, true);
document.addEventListener("pointercancel", lift, true);
document.addEventListener("focusout", () => setTimeout(release, 60), true);
const typing = (a) => a && a !== document.body && a.matches && a.matches("input:not([type=checkbox]):not([type=radio]):not([type=range]), textarea, [contenteditable=true], [contenteditable=plaintext-only]");
function holds(el) {
  if (performance.now() < USER.until) return false;
  if (PTR.down && el.contains(PTR.down)) return true;
  if (PTR.last && performance.now() < PTR.until && el.contains(PTR.last)) return true;
  const a = document.activeElement;
  return !!(typing(a) && el.contains(a));
}
function release() { for (const el of [...HELD]) if (!holds(el)) { HELD.delete(el); const f = el._held; el._held = null; if (f) f(); } }
function patch(el, html, force) {
  if (!el) return false;
  if (!force && el._html === html) return false;
  if (!force && holds(el)) { el._held = () => patch(el, html); HELD.add(el); return false; }
  const t0 = performance.now();
  if (el._html === undefined || !el.firstChild) el.innerHTML = html;
  else { const t = document.createElement("template"); t.innerHTML = html; morphKids(el, t.content); }
  el._html = html;
  const P = window.__slperf;
  if (P) { const k = "patch " + (el.id || el.className.split(" ")[0] || el.tagName); const r = P.renders[k] || (P.renders[k] = { n: 0, t: 0, max: 0 }); const d = performance.now() - t0; r.n++; r.t += d; r.max = Math.max(r.max, d); }
  return true;
}
const keyOf = (n) => n.nodeType !== 1 ? null : n.getAttribute("data-key") || (n.id ? "#" + n.id : null);
const sameNode = (a, b) => a.nodeType === b.nodeType && (a.nodeType !== 1 || (a.tagName === b.tagName && keyOf(a) === keyOf(b)));
function morphKids(from, to) {
  const keyed = new Map(), loose = [];
  for (const n of from.childNodes) { const k = keyOf(n); if (k != null) keyed.set(k, n); else loose.push(n); }
  let li = 0, cur = from.firstChild;
  for (const nn of [...to.childNodes]) {
    const k = keyOf(nn); let m = null;
    if (k != null) { m = keyed.get(k) || null; if (m) { keyed.delete(k); if (!sameNode(m, nn)) m = null; } }
    else for (let j = li; j < Math.min(loose.length, li + 4); j++) if (sameNode(loose[j], nn)) { m = loose[j]; li = j + 1; break; }
    if (m) { if (m === cur) cur = cur.nextSibling; else from.insertBefore(m, cur); morphNode(m, nn); }
    else from.insertBefore(nn, cur);
  }
  while (cur) { const nx = cur.nextSibling; from.removeChild(cur); cur = nx; }
}
function morphNode(m, nn) {
  if (m.nodeType !== 1) { if (m.nodeValue !== nn.nodeValue) m.nodeValue = nn.nodeValue; return; }
  if (m._own === true || m.hasAttribute("data-keep")) return;  // owned by code for now: a confirming button, a live log
  const det = m.tagName === "DETAILS", pend = m._own === "busy";  // a pending button keeps its look until its answer
  const mine = (n) => (det && n === "open") || (pend && (n === "class" || n === "disabled" || n === "aria-busy"));
  for (const a of [...m.attributes]) if (!nn.hasAttribute(a.name) && !mine(a.name)) m.removeAttribute(a.name);
  for (const a of nn.attributes) if (!mine(a.name) && m.getAttribute(a.name) !== a.value) m.setAttribute(a.name, a.value);
  if (pend) m._want = { cls: nn.getAttribute("class") || "", dis: nn.hasAttribute("disabled") };
  if (m.tagName === "TEXTAREA") return;  // what's typed stays
  if (m.tagName === "SELECT") {
    const sig = nn.innerHTML;
    if (m._sig !== sig) { const v = m.value; m.innerHTML = sig; m._sig = sig; if ([...m.options].some((o) => o.value === v)) m.value = v; }
    return;
  }
  if (det && m.dataset.lazy !== undefined && !m.open) {  // a closed lazy fold keeps only its summary until it's opened
    const s = nn.querySelector(":scope > summary"), ms = m.querySelector(":scope > summary");
    if (s && ms) morphNode(ms, s);
    m._lazy = nn; return;
  }
  morphKids(m, nn);
}
// Folds whose body is built only when opened (two weeks of closed steps, long lists): data-lazy on the <details>.
document.addEventListener("toggle", (e) => {
  const d = e.target;
  if (d.tagName === "DETAILS" && d.open && d._lazy) { const nn = d._lazy; d._lazy = null; morphKids(d, nn); }
}, true);

// ---- the frame scheduler: one render per job per frame, hidden tabs wait ------------------------
const JOBS = new Map(); let raf = 0;
function schedule(key, fn) {
  JOBS.set(key, fn);
  if (!raf) raf = requestAnimationFrame(runJobs);
}
function runJobs() {
  raf = 0;
  if (document.visibilityState === "hidden") return;  // picked up on visibilitychange
  const jobs = [...JOBS.values()]; JOBS.clear();
  for (const f of jobs) { try { f(); } catch (e) { console.error(e); } }
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && JOBS.size && !raf) raf = requestAnimationFrame(runJobs); });
// A view's render runs only while it's the view on screen; otherwise it's marked and runs when the view comes back.
function refresh(name) {
  const v = V[name]; if (!v) return;
  if (view === name && boot.done) schedule("view:" + name, () => v.render());
  else v.dirty = true;
}

// ---- views and navigation ---------------------------------------------------------------------
const VIEW_ALIAS = { lab: "labs", chats: "sessions", feed: "activity", projects: "labs", usage: "compute" };
function go(name, opts = {}) {
  name = VIEW_ALIAS[name] || name;
  if (!V[name]) name = "labs";
  const prev = view, el = $("#v-" + name);
  if (prev !== name) {
    viewTime(false);
    const pe = $("#v-" + prev); if (pe && V[prev]) { V[prev].scroll = pe.scrollTop; V[prev].leave?.(); }
  }
  view = name; $("#app").dataset.view = name; ls.set("sl-view", name);
  for (const v of VIEWS) { const e = $("#v-" + v); if (e) e.hidden = v !== name; }
  for (const b of $$("[data-nav]")) { const on = b.dataset.nav === name; b.classList.toggle("on", on); if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current"); }
  if (name !== "sessions") $("#app").classList.remove("in-session");
  const v = V[name];
  v.dirty = false;
  v.enter?.(opts);
  v.render();
  if (prev !== name && v.scroll != null && !opts.keepScroll) el.scrollTop = v.scroll;
  topbar();
}
SL.go = go;
// The bar above the content: where you are and what you can do there (each view fills it through its `bar()`).
function topbar() {
  const v = V[view] || {}, b = v.bar ? v.bar() : { title: view };
  patch($("#bar-title"), `${b.crumb ? `<span class="crumb">${b.crumb}</span><span class="crumb-sep">/</span>` : ""}<span class="bar-t">${b.title || ""}</span>`);
  patch($("#bar-actions"), b.actions || "");
}
SL.topbar = () => schedule("topbar", topbar);

// Swipe between the tabs on phones: a quick horizontal swipe moves to the neighbouring tab. Never from a field, a
// slider, a dialog, selected text, anything that scrolls sideways, a screen edge (the browser's back gesture), or
// inside an open conversation.
(() => {
  let s = null;
  const sideways = (el) => { for (let p = el; p && p !== document.body; p = p.parentElement) if (p.scrollWidth > p.clientWidth + 2 && /auto|scroll/.test(getComputedStyle(p).overflowX)) return true; return false; };
  document.addEventListener("touchstart", (e) => {
    s = null; const t = e.touches[0];
    if (e.touches.length !== 1 || t.clientX < 24 || t.clientX > innerWidth - 24 || !narrow()) return;
    if (e.target.closest("input, textarea, select, [contenteditable], dialog, .no-swipe, .tabbar") || sideways(e.target)) return;
    if ($("#app").classList.contains("in-session")) return;
    s = { x: t.clientX, y: t.clientY, t: Date.now() };
  }, { passive: true });
  document.addEventListener("touchend", (e) => {
    if (!s) return;
    const t = e.changedTouches[0], dx = t.clientX - s.x, dy = t.clientY - s.y, quick = Date.now() - s.t < 700; s = null;
    if (!quick || Math.abs(dx) < 70 || Math.abs(dx) < 2 * Math.abs(dy) || String(getSelection() || "")) return;
    const to = VIEWS[VIEWS.indexOf(view) + (dx < 0 ? 1 : -1)];
    if (to) go(to);
  }, { passive: true });
  document.addEventListener("touchcancel", () => { s = null; }, { passive: true });
})();

// ---- the shell: sidebar counts, status, tab bar --------------------------------------------------
const seenInit = ls.json("mc-seen", null);
let seen = seenInit;
function markSeen(sid) { const s = S.sessions.get(sid); if (!s || !seen) return; seen[sid] = s.updated; ls.set("mc-seen", JSON.stringify(seen)); }
const unread = (s) => !!seen && !SL.panes().includes(s.id) && !LIVE.has(s.status) && s.updated > (seen[s.id] ?? s.updated) + 1;
const stalled = (s) => s.status === "running" && Date.now() / 1000 - s.updated > 600;
const worksOn = (s) => s.relation !== "advisor";  // advisor conversations live in the Advisor, not in Sessions
function renderShell() {
  const ss = [...S.sessions.values()].filter((s) => !s.archived && worksOn(s));
  const working = ss.filter((s) => s.status === "running" || s.status === "starting").length, nu = ss.filter(unread).length;
  const decisions = typeof labDecisionCount === "function" ? labDecisionCount() : 0;
  const blocked = Object.keys((S.usage || {}).blocked || {}).length;
  const count = (n, cls = "") => n ? `<span class="nav-n ${cls}">${n}</span>` : "";
  for (const el of $$("[data-count]")) {
    const k = el.dataset.count;
    patch(el, k === "labs" ? count(decisions, "you") : k === "sessions" ? count(S.approvals.length, "you") || count(working, "run") : k === "compute" ? (blocked ? '<span class="nav-n warn">!</span>' : "") : "");
  }
  document.title = (S.approvals.length + nu ? `(${S.approvals.length + nu}) ` : "") + "Spider Lab";
  const u = S.usage || {}, cl = (u.claude || {}).info, wins = (u.codex || {}).windows || [];
  const cp = cl && cl.utilization != null ? 100 * cl.utilization : null, gp = wins.length ? Math.max(...wins.map((w) => w.usedPercent || 0)) : null;
  const lvl = (p) => p == null ? "off" : p >= 100 ? "bad" : p >= 80 ? "warn" : "ok";
  const on = $("#app").classList.contains("live");
  patch($("#side-status"), `<div class="st-row"><span class="dot ${on ? "ok" : "bad"}"></span>${on ? "Live" : "Reconnecting…"}<span class="grow"></span><span class="t3">${working} working</span></div>
    <div class="st-row"><span class="dot ${lvl(cp)}"></span>Claude<span class="grow"></span><span class="num">${cp == null ? "–" : Math.round(cp) + "%"}</span></div>
    <div class="st-row"><span class="dot ${lvl(gp)}"></span>ChatGPT<span class="grow"></span><span class="num">${gp == null ? "–" : Math.round(gp) + "%"}</span></div>`);
}
SL.shell = () => schedule("shell", renderShell);
// The sidebar's labs: every project, so a project's memory and sessions have a home now that Projects is gone.
function renderSideLabs() {
  const cur = typeof LAB !== "undefined" ? LAB.cur : null;
  const row = (p) => {
    const n = typeof labDecisionCount === "function" ? labDecisionCount(p.id) : 0, paused = (p.lab || {}).paused && !(p.lab || {}).archived;
    return `<button class="side-lab ${view === "labs" && cur === p.id ? "on" : ""}" data-key="sl-${esc(p.id)}" data-act="lab" data-lab="${esc(p.id)}"><span class="tag c${labIdx(p.id) % 4}">${esc(labShort(p.id))}</span><span class="grow ell">${esc(p.name)}</span>${paused ? '<span class="t3 small" title="Paused">paused</span>' : ""}${n ? `<span class="nav-n you">${n}</span>` : ""}</button>`;
  };
  const arch = S.projects.filter((p) => (p.lab || {}).archived);
  patch($("#side-labs"), S.projects.filter((p) => !(p.lab || {}).archived).map(row).join("")
    + (arch.length ? `<details class="side-arch" data-key="side-arch"><summary class="side-lab"><span class="grow t3">Archived</span><span class="t3 small">${arch.length}</span></summary>${arch.map(row).join("")}</details>` : ""));
}
SL.sideLabs = () => schedule("sidelabs", renderSideLabs);

// ---- actions: one delegated click handler --------------------------------------------------------
// Elements name their action with data-act; an action that returns a promise keeps its button pending until it settles.
const ACT = {};
document.addEventListener("click", (ev) => {
  const t = ev.target.closest("[data-act]");
  if (!t || t.disabled) return;
  const f = ACT[t.dataset.act]; if (!f) return;
  if (t.matches("a")) ev.preventDefault();
  let r;
  try { r = f(t, ev); } catch (e) { console.error(e); return; }
  if (r && typeof r.then === "function") busy(t, r).catch(() => { /* toasted where it failed */ });
});
document.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.matches && e.target.matches("[data-act][tabindex]")) { e.preventDefault(); e.target.click(); } });
ACT.nav = (t) => { go(t.dataset.nav); if (t.dataset.nav === "sessions" && narrow()) SL.backToList?.(); };
ACT.palette = () => palette();
ACT.lab = (t) => { closeDialog(); go("labs", { lab: t.dataset.lab }); };
ACT.relogin = () => showLogin();

// ---- dialogs and sheets -------------------------------------------------------------------------
function dialog(title, html, opts = {}) {
  const d = $("#dlg");
  $("#dlg-title").textContent = title;
  const old = $("#dlg-body"), body = old.cloneNode(false); old.replaceWith(body); body.innerHTML = html;
  delete body.dataset.labdlg; d.className = opts.wide ? "wide" : opts.sheet ? "sheet" : "";
  if (!d.open) d.showModal();
  return body;
}
const closeDialog = () => { const d = $("#dlg"); if (d.open) d.close(); };
$("#dlg").addEventListener("click", (e) => { if (e.target === $("#dlg")) closeDialog(); });  // a tap outside closes it

// Ctrl/⌘K: jump to any place, session, lab question or action.
function palette() {
  const rank = (s) => (s.status === "approval" ? 0 : unread(s) ? 1 : LIVE.has(s.status) ? 2 : 3);
  const acts = [["Labs", () => go("labs")], ["Sessions", () => go("sessions")], ["Advisor", () => go("advisor")], ["Activity", () => go("activity")], ["Compute", () => go("compute")],
    ["New session…", () => newSessionDialog()], ["New lab…", () => ACT["new-lab"]()], ["Review chats…", () => reviewDialog(SL.panes().slice(0, 1))], ["Message several agents…", () => broadcastDialog()],
    ["Bring in a Claude Code chat…", () => adoptDialog()], ["Classic view (the page before the redesign)", () => { location.href = "/classic"; }]];
  if ("Notification" in window && Notification.permission === "default") acts.push(["Turn on notifications", askNotifications]);
  const qs = typeof LAB !== "undefined" ? Object.entries(LAB.data).flatMap(([pid, d]) => (d && d.questions || []).map((q) => ({ label: `${q.id} ${q.title || ""}`, sub: `${projName(pid)} · ${q.priority || ""} · ${q.stage || ""}`, run: () => SL.openQuestion(q.id, pid) }))) : [];
  const items = [...acts.map(([label, run]) => ({ label, sub: "go", run })), ...qs,
    ...[...S.sessions.values()].filter((s) => !s.archived).sort((a, b) => rank(a) - rank(b) || b.updated - a.updated)
      .map((s) => ({ label: s.title, sub: `${unread(s) ? "new · " : ""}${provShort(s)} · ${disp(s)[1]} · ${s.relation === "advisor" ? "advisor" : projName(s.project)}`, st: disp(s)[0], run: () => s.relation === "advisor" ? SL.openAdvisor(s.id) : SL.openSession(s.id) }))];
  const root = dialog("Jump to", `<input id="pal-q" class="pal-q" placeholder="A place, session, question or action…" autocomplete="off" spellcheck="false"><div id="pal-list" class="pal"></div>`, { sheet: narrow() });
  $("#dlg").classList.add("palette");
  let sel = 0, list = items;
  const draw = () => {
    const q = $("#pal-q").value.toLowerCase().trim();
    list = items.filter((i) => !q || `${i.label} ${i.sub}`.toLowerCase().includes(q)).slice(0, 40); sel = Math.min(sel, Math.max(0, list.length - 1));
    $("#pal-list").innerHTML = list.map((i, k) => `<div class="pal-i ${k === sel ? "on" : ""}" data-k="${k}"><span class="sdot st-${esc(i.st || "none")}"></span><span class="grow ell">${esc(i.label)}</span><span class="t3 ell pal-sub">${esc(i.sub)}</span></div>`).join("") || '<p class="empty">Nothing matches.</p>';
    $(".pal-i.on", root)?.scrollIntoView({ block: "nearest" });
  };
  const run = (k) => { const i = list[k]; if (!i) return; closeDialog(); i.run(); };
  $("#pal-q").addEventListener("input", () => { sel = 0; draw(); });
  $("#pal-q").addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); sel = (sel + (e.key === "ArrowDown" ? 1 : -1) + list.length) % Math.max(1, list.length); draw(); }
    else if (e.key === "Enter") { e.preventDefault(); run(sel); }
  });
  $("#pal-list").addEventListener("click", (e) => { const r = e.target.closest("[data-k]"); if (r) run(+r.dataset.k); });
  draw(); $("#pal-q").focus();
}
document.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); palette(); } });
async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast("Copied"); }
  catch { dialog("Copy", `<textarea rows="12" class="mono" readonly>${esc(text)}</textarea><p class="t3 small">Select all and copy.</p>`); $("#dlg-body textarea").select(); }
}

// ---- boot and the live stream ---------------------------------------------------------------------
// A one-time login link from a notification (#login=<code>): log in with it, then carry on as usual.
async function linkLogin(url) {
  const code = new URLSearchParams(String(url || "").split("#")[1] || "").get("login");
  if (!code) return false;
  history.replaceState(null, "", location.pathname);
  const r = await fetch("/api/login", { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-MC": "1" }, body: JSON.stringify({ link: code }) }).catch(() => null);
  const j = r ? await r.json().catch(() => ({})) : {};
  toast(r && r.ok ? "Logged in" : (j.error || "That login link didn't work: send a new one"), !(r && r.ok));
  return true;
}
async function boot() {
  try {
    if (/[#&]login=/.test(location.hash)) await linkLogin(location.hash);
    if (!boot.done && !(await fetch("/api/login", { credentials: "same-origin" }).then((r) => r.json()).catch(() => ({}))).authed) return showLogin();
    const st = await api("/api/state" + (ls.get("sl-archived") === "1" ? "?archived=1" : ""));
    applyState(st);
    $("#login").hidden = true; $("#app").hidden = false;
    if (!boot.done) {
      boot.done = true;
      connect();
      SL.restorePanes?.();
      const start = restore();
      go(start.view || ls.get("sl-view") || "labs", start);
      if (start.session) SL.openSession(start.session);
    } else {
      for (const n of VIEWS) refresh(n);
    }
    renderShell(); renderSideLabs();
  } catch (e) { if (e.message !== "login required") toast(e.message, true); }
}
function applyState(st) {
  S.sessions = new Map(st.sessions.map((s) => [s.id, s]));
  if (!seen) { seen = Object.fromEntries(st.sessions.map((s) => [s.id, s.updated])); ls.set("mc-seen", JSON.stringify(seen)); }
  Object.assign(S, { approvals: st.approvals, projects: st.projects, providers: st.providers, usage: st.usage, host: st.host, repos: st.repos, pace: st.pace });
  S.lastEvent = Math.max(S.lastEvent, st.last_event || 0);
}
// The browser reconnects by itself and says where it stopped (Last-Event-ID), so missed events are replayed; status
// changes aren't events, so a reconnect also reloads the state. A stream the browser gave up on is reopened.
function connect() {
  const es = new EventSource(`/api/stream?after=${S.lastEvent}`);
  es.onopen = () => { $("#app").classList.add("live"); SL.shell(); if (connect.lost) { connect.lost = false; boot(); } };
  es.onerror = () => {
    $("#app").classList.remove("live"); SL.shell(); connect.lost = true;
    if (es.readyState === EventSource.CLOSED) setTimeout(connect, 5000);
  };
  es.onmessage = (m) => { try { handle(JSON.parse(m.data)); } catch (e) { console.error(e); } };
}
// Every live message updates the store and schedules what depends on it; nothing hidden redraws.
function handle(msg) {
  switch (msg.type) {
    case "resync": location.reload(); return;
    case "event": {
      const e = msg.event;
      if (e.id) S.lastEvent = Math.max(S.lastEvent, e.id);
      const c = cache.get(e.session);
      if (c && c.loaded) {
        if (e.id && c.events.some((x) => x.id === e.id)) return;
        if (e.kind !== "delta") c.events.push(e);
        drawEvent(e.session, e, true);
      }
      if (e.kind !== "delta") SL.onEvent?.(e);
      return;
    }
    case "session": {
      const before = S.sessions.get(msg.session.id), s = msg.session;
      S.sessions.set(s.id, s);
      if (SL.panes().includes(s.id) && document.visibilityState === "visible") markSeen(s.id);
      if (before && LIVE.has(before.status) && before.status !== s.status && s.relation !== "review")
        notify(s.status === "approval" ? `Needs you: ${s.title}` : s.status === "error" ? `Error: ${s.title}` : `Done: ${s.title}`, plain(s.last).slice(0, 140), s.id);
      SL.onSession?.(s);
      SL.shell();
      return;
    }
    case "queue": SL.onQueue?.(); return;
    case "suggestion": popSuggestion(msg); return;
    case "approvals": S.approvals = msg.approvals; SL.onApprovals?.(); SL.shell(); return;
    case "usage": S.usage = msg.usage; SL.shell(); SL.onUsage?.(); return;
    case "project": SL.onProject?.(msg.project); return;
    case "notice": toast(msg.text, msg.level === "bad"); return;
  }
}
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const b = $("#login-form button");
  // the login code goes in the same field the token always used (and as `code`), so either server accepts it; the
  // token alone gives ordinary access, and the director's actions then ask for the code
  const v = $("#token").value.trim();
  try {
    // not api(): it reads every 401 as "login required", and here a 401 means the code was refused (2026-11-29)
    const r = await busy(b, fetch("/api/login", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-MC": "1" }, body: JSON.stringify({ token: v, code: v }) })
      .then(async (x) => {
        const j = await x.json().catch(() => ({}));
        if (x.status === 401) throw new Error("That code isn't right. On the PC, python -m mc login-code prints the current one");
        if (!x.ok) throw new Error(j.error || x.statusText);
        return j;
      }));
    if (r && r.director === false) toast("Logged in without your login code: actions that need you will ask for it");
    boot();
  } catch (err) { toast(err.message, true); }
});
$("#login-link")?.addEventListener("click", async (e) => {
  try {
    const r = await busy(e.currentTarget, fetch("/api/login/link", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-MC": "1" }, body: "{}" }).then(async (x) => {
      const j = await x.json().catch(() => ({}));
      if (!x.ok) throw new Error(j.error || x.statusText);
      return j;
    }));
    toast(`Sent to ${r.devices} device${r.devices === 1 ? "" : "s"}: tap the notification to log in`);
  } catch (err) { toast(err.message, true); }
});
function showLogin() { $("#login").hidden = false; $("#app").hidden = true; setTimeout(() => $("#token")?.focus(), 50); }
// Where a push (or a link) points: #s=<session>, #lab=<lab id>, #view=<place> (old names map to the new places).
function deepLink(url) {
  const p = new URLSearchParams(String(url || "").split("#")[1] || "");
  return { s: p.get("s"), lab: p.get("lab"), view: p.get("view") };
}
function followLink(url) {
  if (/[#&]login=/.test(String(url))) return linkLogin(url).then(() => boot());
  const d = deepLink(url);
  if (d.s && S.sessions.has(d.s)) return S.sessions.get(d.s).relation === "advisor" ? SL.openAdvisor(d.s) : SL.openSession(d.s);
  if (d.lab) return go("labs", { lab: d.lab });
  if (d.view) return go(d.view);
}
function restore() {
  const d = deepLink(location.hash);
  if (d.s || d.lab || d.view) history.replaceState(null, "", location.pathname);
  if (d.s && S.sessions.has(d.s)) return S.sessions.get(d.s).relation === "advisor" ? { view: "advisor", conv: d.s } : { view: "sessions", session: d.s };
  if (d.lab) return { view: "labs", lab: d.lab };
  if (d.view) return { view: VIEW_ALIAS[d.view] || d.view };
  return {};
}
setInterval(() => { if (document.visibilityState === "visible") { SL.shell(); refresh(view); } }, 60000);  // "5m ago" stays true
// The evaluation plan's passive measure: seconds per view per day (mc/web.py eval_time).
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
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && boot.done) boot(); });
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => { /* http or unsupported: notifications stay page-only */ });
  navigator.serviceWorker.addEventListener("message", (e) => { if (e.data?.open) SL.openSession(e.data.open); else if (e.data?.go) followLink(e.data.go); });
}

// ---- notifications --------------------------------------------------------------------------------
async function notify(title, body, sid) {
  if (!("Notification" in window) || Notification.permission !== "granted" || (document.visibilityState === "visible" && SL.panes().includes(sid))) return;
  try {
    const reg = await navigator.serviceWorker?.getRegistration();
    if (reg) return await reg.showNotification(title, { body, tag: sid, data: { sid }, icon: "/static/icon-192.png", badge: "/static/icon-192.png" });
  } catch { /* fall back to a page notification */ }
  try { const n = new Notification(title, { body, tag: sid }); n.onclick = () => { window.focus(); SL.openSession(sid); n.close(); }; } catch { /* not supported here */ }
}
// Push from the server (mc/notify.py): decisions, discoveries and issues reach the phone even with the page closed. On an
// iPhone this works only from the Home Screen app, and the permission prompt needs a tap, so it's asked from a button.
const PUSH = { st: null, on: false, t: 0 };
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
// At most once a minute, and only when Compute shows it (never per `usage` message)
function loadPush(force) {
  if (!force && Date.now() - PUSH.t < 60000) return Promise.resolve();
  PUSH.t = Date.now();
  return single("push", async () => {
    try {
      PUSH.st = await api("/api/push");
      const sub = pushable() ? await (await navigator.serviceWorker.getRegistration())?.pushManager.getSubscription() : null;
      PUSH.on = !!(sub && (PUSH.st.devices || []).some((d) => d.endpoint === sub.endpoint));
    } catch { /* shown as off */ }
    SL.onPush?.();
  });
}
async function askNotifications() {
  if (pushable()) { await act(enablePush, "Notifications on: decisions, discoveries and issues reach this device"); SL.onPush?.(); return; }
  const r = await Notification.requestPermission(); toast(r === "granted" ? "Notifications on" : `Notifications ${r}`);
}
document.addEventListener("DOMContentLoaded", () => {
  for (const b of $$("[data-icon]")) b.insertAdjacentHTML("afterbegin", icon(b.dataset.icon, +(b.dataset.size || 18)));
  boot();
});
