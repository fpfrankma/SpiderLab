"use strict";
// Lab management: a new lab (create or import) in five short steps, a lab's settings (its own, next to the platform's
// shared ones, read-only here), pausing, resuming and archiving, and the lab switcher. Every change is the director's,
// from his browser (mc/manage.py, mc/web.py); a new lab starts paused and its steward starts only from his click.

const OB = { step: 0, data: null, plan: null, errors: {}, created: null, busy: false };
const OB_STEPS = ["Identity", "Repository", "Methodology", "Resources", "Review"];
const OB_METHODS = [["derivation", "Blind derivation", "a checker derives the claim from its statement alone"],
  ["audit", "Adversarial audit", "a checker attacks the argument and the analysis"],
  ["reproduction", "Evidence reproduction", "a checker re-runs the computations from the artifacts"],
  ["formalization", "Formalization (Lean 4)", "claims proved in a pinned Lean + Mathlib project; needs lean/ in the repository"],
  ["statement", "Statement audit (Lean)", "checks each Lean statement says what its claim says; with formalization"]];
const OB_STAGES = "discovery, screening, investigation, construction, verification, novelty, publication";
const STATE_WORD = { autonomous: "Autonomous", paused: "Paused", manual: "Manual", archived: "Archived" };
const STATE_HELP = { autonomous: "Spider Lab starts its queued steps within the limits; its steward keeps the queue moving.",
  paused: "Nothing automatic runs: no steps start by themselves, no nudges, no steward wake-ups. Start now still works.",
  manual: "Autonomous operation is off: steps start when you tap Start now.",
  archived: "Kept with all its history; nothing runs. Unarchive to bring it back (paused)." };
const obDraft = () => OB.data || (OB.data = ls.json("sl-onboard", null) || { identity: {}, repository: { mode: "new" }, methodology: { stages: OB_STAGES, methods: ["derivation", "audit", "reproduction"] }, resources: {} });
const obSave = () => ls.set("sl-onboard", JSON.stringify(OB.data));

// ---- the lab switcher (and on a phone, the only way between labs without the sidebar) ------------------------
ACT["lab-switch"] = async () => {
  let all = [];
  try { all = (await api("/api/labs?all=1")).labs || []; } catch { /* the projects list below still works */ }
  const live = S.projects.filter((p) => !((p.lab || {}).archived));
  const arch = S.projects.filter((p) => (p.lab || {}).archived);
  const row = (p) => { const l = all.find((x) => x.id === p.id) || {}, st = (p.lab || {}).archived ? "archived" : (p.lab || {}).paused ? "paused" : "";
    return `<button class="li" data-act="lab" data-lab="${esc(p.id)}"><span class="tag c${labIdx(p.id) % 4}">${esc(labShort(p.id))}</span><span class="grow"><span class="li-t">${esc(p.name)}</span><span class="li-m">${esc(l.objective || p.phase || "")}</span></span>${st ? `<span class="badge">${STATE_WORD[st]}</span>` : ""}${labDecisionCount(p.id) ? `<span class="nav-n you">${labDecisionCount(p.id)}</span>` : ""}</button>`; };
  dialog("Labs", `<div class="list">${live.map(row).join("")}</div>
    ${arch.length ? `<details class="fold-in"><summary>${icon("chev", 14)}Archived <span class="t3">${arch.length}</span></summary><div class="list">${arch.map(row).join("")}</div></details>` : ""}
    <div class="row"><button class="btn primary" data-act="new-lab">${icon("plus", 15)}New lab</button><span class="t3 small">Create a lab, or import research you already have.</span></div>`, { sheet: narrow() });
};

// ---- a new lab ---------------------------------------------------------------------------------------------
ACT["new-lab"] = () => { OB.step = 0; OB.errors = {}; OB.created = null; obDraft(); renderOnboard(); };
function obField(path, label, opts = {}) {
  const [sec, key] = path.split("."), v = (obDraft()[sec] || {})[key] ?? opts.value ?? "", err = OB.errors[opts.err || key];
  const input = opts.area ? `<textarea rows="${opts.rows || 3}" data-ob="${path}" placeholder="${esc(opts.ph || "")}">${esc(v)}</textarea>`
    : `<input data-ob="${path}" value="${esc(v)}" placeholder="${esc(opts.ph || "")}" ${opts.type ? `type="${opts.type}" min="${opts.min}" max="${opts.max}"` : ""}>`;
  return `<label class="field ob-f ${err ? "bad" : ""}"><span>${label}${opts.req ? "" : ' <span class="t3">optional</span>'}</span>${input}${err ? `<span class="ob-err">${esc(err)}</span>` : opts.help ? `<span class="t3 small">${opts.help}</span>` : ""}</label>`;
}
function obStepHtml() {
  const d = obDraft(), rep = d.repository, m = d.methodology;
  if (OB.created) return obStewardHtml();
  switch (OB.step) {
    case 0: return `<p class="t2 small">What the lab is for. The steward builds the lab's registry from this charter.</p>
      ${obField("identity.name", "Name", { req: true, ph: "e.g. Ecology Lab" })}
      ${obField("identity.discipline", "Discipline", { req: true, ph: "e.g. computational ecology" })}
      ${obField("identity.objective", "Objective", { req: true, area: true, rows: 2, ph: "One sentence: what the lab exists to produce" })}
      ${obField("identity.directions", "Initial research directions", { area: true, rows: 3, ph: "One per line; the steward proposes them if you leave this empty" })}
      <details class="fold-in"><summary>${icon("chev", 14)}More</summary>
        ${obField("identity.description", "Description", { area: true, rows: 3 })}
        ${obField("identity.id", "Short name", { ph: "from the name", help: "Lowercase letters, digits and dashes; used in links and the config." })}</details>`;
    case 1: return `<div class="seg">${[["new", "Create a new repository"], ["import", "Import existing research"]].map(([k, l]) => `<button class="${rep.mode === k ? "on" : ""}" data-act="ob-mode" data-mode="${k}">${l}</button>`).join("")}</div>
      ${rep.mode === "import" ? `${obField("repository.url", "Repository URL or folder", { req: true, err: "url", ph: "https://github.com/you/research.git or C:\\research\\project",
          help: "Cloned with your own git credentials. Spider Lab never writes its branches: the registry goes on a branch of its own." })}`
        : `<p class="t2 small">A new git repository on this computer, with a local origin under Spider Lab's home. Attaching a GitHub remote later is your own step.</p>`}
      <details class="fold-in"><summary>${icon("chev", 14)}More</summary>
        ${obField("repository.name", "Repository name", { err: "repo_name", ph: rep.mode === "import" ? "from the URL" : "short-name-research" })}
        ${rep.mode === "import" ? obField("repository.base", "Research branch", { ph: "the repository's default branch" }) : ""}
        ${obField("repository.branch", "Registry branch", { ph: "lab", help: "Where the steward keeps lab/: never the research branch." })}</details>`;
    case 2: return `<p class="t2 small">Sensible defaults; change what your discipline needs.</p>
      ${obField("methodology.stages", "Pipeline stages", { req: true, help: "In order, comma-separated." })}
      <div class="field ob-f ${OB.errors.methods ? "bad" : ""}"><span>Verification methods</span>
        ${OB_METHODS.map(([k, l, h]) => `<label class="check"><input type="checkbox" data-obm="${k}" ${(m.methods || []).includes(k) ? "checked" : ""}><span><b>${l}</b> <span class="t3 small">${h}</span></span></label>`).join("")}
        ${OB.errors.methods ? `<span class="ob-err">${esc(OB.errors.methods)}</span>` : ""}</div>
      ${(m.methods || []).includes("formalization") ? `<label class="check"><input type="checkbox" data-obf ${m.require_formal ? "checked" : ""}><span>Lean before publishing <span class="t3 small">every published claim formalized first</span></span></label>` : ""}
      <details class="fold-in"><summary>${icon("chev", 14)}Evidence and publication criteria</summary>
        ${obField("methodology.evidence", "Evidence requirements", { area: true, ph: "e.g. every claim names its data, code, seed and run" })}
        ${obField("methodology.publication", "Publication criteria", { area: true, ph: "e.g. reviewed or better by an independent checker, novelty checked" })}</details>`;
    case 3: { const use = (LIM.d || {}).use || {}, lim = Object.fromEntries(((LIM.d || {}).limits || []).map((x) => [x.key, x.value]));
      return `<div class="panel ob-shared"><div class="label">Shared across labs</div>
        <p class="small">${["claude", "codex"].map((p) => `${PROV_NAME[p]}: ${use[p] && use[p].used != null ? `${Math.round(use[p].used)}% of the week used` : "use not reported"}, hard stop ${lim["pace.hard_stop." + p] ?? "–"}%`).join(" · ")}. Steps at once per lab: ${lim["autopilot.max_concurrent"] ?? 2}.</p>
        <p class="small">${["claude", "codex"].map((p) => `<span class="${S.providers[p]?.ok ? "ok-t" : "t3"}">${PROV_NAME[p]}: ${S.providers[p]?.ok ? "set up" : esc(S.providers[p]?.detail || "not set up")}</span>`).join(" · ")}</p>
        <p class="t3 small">Plans, hard stops, tolerance and launch gates are platform-wide: <a href="#" data-act="nav" data-nav="compute">Compute → Limits</a>. Both a Claude and a ChatGPT subscription are recommended (independent cross-checks, load spread); either one works${["claude", "codex"].filter((p) => S.providers[p]?.ok).length === 1 ? ": with one, the lab's independent checks are same-family audits, marked as such" : ""}.</p></div>
      <div class="row wrap">${obField("resources.max_concurrent", "Steps at once in this lab", { type: "number", min: 1, max: 10, ph: `platform: ${lim["autopilot.max_concurrent"] ?? 2}`, err: "max_concurrent" })}
        ${obField("resources.max_per_day", "Launches a day (0: no cap)", { type: "number", min: 0, max: 10000, ph: `platform: ${lim["autopilot.max_per_day"] === 0 ? "no cap" : lim["autopilot.max_per_day"] ?? 4}`, err: "max_per_day" })}</div>
      <p class="note">The lab starts <b>paused</b>: nothing runs by itself until you resume it from its settings, after you've approved the steward's plan.</p>`; }
    case 4: { const p = OB.plan;
      if (!p) return `<p class="loading"><span class="sdot st-running"></span>Checking…</p>`;
      return `<dl class="kv"><dt>Lab</dt><dd><b>${esc(p.name)}</b> <span class="t3">(${esc(p.id)})</span> · ${esc(p.discipline)}</dd><dt>Objective</dt><dd>${esc(p.objective)}</dd>
        ${p.directions.length ? `<dt>Directions</dt><dd>${p.directions.map(esc).join("<br>")}</dd>` : ""}
        <dt>Repository</dt><dd>${p.repo.mode === "new" ? `new: <span class="mono">${esc(p.repo.key)}</span>` : `import: <span class="mono">${esc(p.repo.url)}</span> (${esc(p.repo.base)})`} · registry on <span class="mono">${esc(p.repo.branch)}</span></dd>
        <dt>Stages</dt><dd>${p.stages.map(esc).join(" → ")}</dd><dt>Verification</dt><dd>${p.methods.map((x) => esc((OB_METHODS.find((y) => y[0] === x) || [])[1])).join(", ")}${p.require_formal ? " · Lean before publishing" : ""}</dd>
        <dt>Resources</dt><dd>${p.max_concurrent ? `${p.max_concurrent} at once` : "platform's steps at once"} · ${p.max_per_day === 0 ? "no daily launch cap" : p.max_per_day ? `${p.max_per_day} launches a day` : "platform's daily launches"}</dd>
        <dt>Runs on</dt><dd>${(p.providers || []).length ? p.providers.map((x) => PROV_NAME[x]).join(" and ") + ((p.providers || []).length === 1 ? " (checks are same-family audits)" : "") : '<span class="warn-t">no provider set up yet</span>'}</dd><dt>Starts</dt><dd>paused</dd></dl>
        ${OB.fail ? `<div class="note bad">${esc(OB.fail)}</div>` : ""}`; }
  }
}
function obStewardHtml() {
  const c = OB.created;
  return `<p class="ok-t"><b>${esc(c.name || c.lab)} is created</b>, paused.</p>
    <p class="t2 small">Last step: the steward reads ${c.mode === "import" ? "the research in the repository" : "the new repository"}, builds the lab's registry on <span class="mono">${esc(c.branch)}</span>, and proposes an initial research plan in the lab's inbox for your approval. It queues and starts nothing before you approve; the lab stays paused until you resume it.</p>
    <div class="choices">${[["claude", "Claude"], ["codex", "Codex / ChatGPT"]].map(([k, l]) => `<label class="choice"><input type="radio" name="ob-st" value="${k}" ${k === (S.providers.claude?.ok ? "claude" : "codex") ? "checked" : ""} ${S.providers[k]?.ok ? "" : "disabled"}><span><strong>${l}</strong><span class="t3">${S.providers[k]?.ok ? "available" : esc(S.providers[k]?.detail || "not connected")}</span></span></label>`).join("")}</div>
    ${c.stewardError ? `<div class="note bad">The steward didn't start: ${esc(c.stewardError)}. Try again, or start it later from the lab's page.</div>` : ""}
    ${c.steward ? `<p class="ok-t small">The steward is working: <a href="#" data-act="open" data-open="${esc(c.steward)}">open its session</a>.</p>` : ""}`;
}
function obFooter() {
  if (OB.created) return `<div class="row"><button class="btn" data-act="lab" data-lab="${esc(OB.created.lab)}">Open the lab</button><span class="grow"></span>
    ${OB.created.steward ? "" : `<button class="btn primary" data-act="ob-steward">${OB.created.stewardError ? "Try again" : "Start the steward"}</button>`}</div>`;
  return `<div class="row">${OB.step ? '<button class="btn ghost" data-act="ob-back">Back</button>' : '<button class="btn ghost" data-act="ob-discard">Discard</button>'}<span class="grow"></span>
    ${OB.step < 4 ? '<button class="btn primary" data-act="ob-next">Continue</button>' : `<button class="btn primary" data-act="ob-create" ${OB.plan ? "" : "disabled"}>${OB.fail ? "Try again" : "Create lab"}</button>`}</div>`;
}
function renderOnboard() {
  const root = $("#dlg").open && $("#dlg-body").dataset.ob ? $("#dlg-body") : dialog("New lab", "", { wide: !narrow(), sheet: narrow() });
  root.dataset.ob = "1";
  patch(root, `<ol class="ob-steps">${[...OB_STEPS, "Steward"].map((s, i) => `<li class="${OB.created ? (i === 5 ? "on" : "done") : i === OB.step ? "on" : i < OB.step ? "done" : ""}">${esc(s)}</li>`).join("")}</ol>
    <div class="ob-body">${obStepHtml()}</div><div class="ob-foot">${obFooter()}</div>`, true);
  if (OB.step === 3 && !LIM.d) loadLimits().then(() => renderOnboard());
}
document.addEventListener("input", (e) => {
  const f = e.target.closest && e.target.closest("[data-ob]"); if (!f) return;
  const [sec, key] = f.dataset.ob.split("."); obDraft()[sec][key] = f.value; delete OB.errors[key]; obSave();
});
document.addEventListener("change", (e) => {
  if (e.target.matches("[data-obm]")) { const m = obDraft().methodology, k = e.target.dataset.obm; m.methods = (m.methods || []).filter((x) => x !== k); if (e.target.checked) m.methods.push(k); obSave(); renderOnboard(); }
  else if (e.target.matches("[data-obf]")) { obDraft().methodology.require_formal = e.target.checked; obSave(); }
});
ACT["ob-mode"] = (t) => { obDraft().repository.mode = t.dataset.mode; obSave(); renderOnboard(); };
ACT["ob-back"] = () => { OB.step = Math.max(0, OB.step - 1); OB.fail = null; renderOnboard(); };
ACT["ob-discard"] = () => { if (!confirm("Discard this new lab? Nothing has been created.")) return; OB.data = null; ls.del("sl-onboard"); closeDialog(); };
const OB_STEP_OF = { name: 0, id: 0, discipline: 0, objective: 0, url: 1, repo_name: 1, branch: 1, mode: 1, stages: 2, methods: 2, require_formal: 2, max_concurrent: 3, max_per_day: 3 };
ACT["ob-next"] = () => {
  const d = obDraft(), need = [["identity", ["name", "discipline", "objective"]], ["repository", d.repository.mode === "import" ? ["url"] : []], ["methodology", ["stages"]], ["resources", []]][OB.step];
  OB.errors = {};
  for (const k of need[1]) if (!String(d[need[0]][k] || "").trim()) OB.errors[k] = "Needed";
  if (OB.step === 2 && !(d.methodology.methods || []).length) OB.errors.methods = "Choose at least one method";
  if (Object.keys(OB.errors).length) return renderOnboard();
  OB.step++; OB.plan = null; OB.fail = null; renderOnboard();
  if (OB.step === 4) return obCheck();
};
function obPayload() {
  const d = JSON.parse(JSON.stringify(obDraft()));
  for (const k of ["max_concurrent", "max_per_day"]) d.resources[k] = d.resources[k] === "" || d.resources[k] == null ? null : +d.resources[k];
  return d;
}
async function obCheck() {
  try { OB.plan = (await api("/api/onboard/check", obPayload())).plan; }
  catch (e) { return obRefused(e); }
  renderOnboard();
}
// a refusal names the fields: back to the first step with one, the reasons beside the fields
function obRefused(e) {
  OB.errors = e.fields || {};
  const steps = Object.keys(OB.errors).map((k) => OB_STEP_OF[k] ?? 4);
  if (steps.length) { OB.step = Math.min(...steps); OB.fail = null; }
  else OB.fail = e.message;
  renderOnboard();
}
ACT["ob-create"] = async () => {
  try {
    const r = await api("/api/onboard", obPayload());
    OB.created = { ...r, name: OB.plan.name }; OB.data = null; ls.del("sl-onboard");
    const st = await api("/api/state"); applyState(st); LAB.list = []; SL.sideLabs(); SL.shell();
    toast(`${OB.plan.name} created, paused`);
  } catch (e) { if (e.message !== "login required") obRefused(e); return; }
  renderOnboard();
};
ACT["ob-steward"] = async () => {
  const c = OB.created, prov = ($('input[name="ob-st"]:checked', $("#dlg-body")) || {}).value || "claude";
  try { const r = await api(`/api/labs/${c.lab}/steward`, { provider: prov }); c.steward = r.session; c.stewardError = null; toast("Steward started"); }
  catch (e) { c.stewardError = e.message; }
  renderOnboard();
};
// ---- a lab's settings ----------------------------------------------------------------------------------------
const LS = { pid: null, v: null, edit: {}, errors: {} };
ACT["lab-settings"] = async (t) => {
  LS.pid = t.dataset.lab || LAB.cur; LS.edit = {}; LS.errors = {};
  try { LS.v = await api(`/api/labs/${LS.pid}/settings`); } catch (e) { return toast(e.message, true); }
  renderLabSettings();
};
function renderLabSettings() {
  const v = LS.v, o = v.own, p = v.platform, st = v.state, ed = (k, d) => (k in LS.edit ? LS.edit[k] : d);
  const err = (k) => LS.errors[k] ? `<span class="ob-err">${esc(LS.errors[k])}</span>` : "";
  const methods = ed("methods", o.methods);
  const html = `<div class="ls-state st-${st}"><span class="badge ${st === "autonomous" ? "ok" : st === "archived" ? "" : "warn"}">${STATE_WORD[st]}</span><span class="small">${STATE_HELP[st]}</span>
      <span class="grow"></span>${st === "archived" ? "" : st === "autonomous" ? '<button class="btn" data-act="lab-run" data-on="0">Pause</button>' : '<button class="btn primary" data-act="lab-run" data-on="1">Resume</button>'}</div>
    <section class="ls-sec"><h3 class="label">This lab</h3>
      <label class="field">Name<input data-ls="name" value="${esc(ed("name", v.name))}">${err("name")}</label>
      <label class="field">Discipline <span class="t3">shapes the steward's wording</span><input data-ls="discipline" value="${esc(ed("discipline", o.discipline))}" placeholder="mathematics">${err("discipline")}</label>
      <div class="field"><span>Verification methods</span>${OB_METHODS.map(([k, l]) => `<label class="check"><input type="checkbox" data-lsm="${k}" ${methods.includes(k) ? "checked" : ""}><span>${l}</span></label>`).join("")}${err("methods")}</div>
      ${methods.includes("formalization") ? `<label class="check"><input type="checkbox" data-lsf ${ed("require_formal", o.require_formal) ? "checked" : ""}><span>Lean before publishing</span></label>${err("require_formal")}` : ""}
      <div class="row wrap"><label class="field">Steps at once<input type="number" min="1" max="10" data-ls="max_concurrent" value="${esc(ed("max_concurrent", o.max_concurrent) ?? "")}" placeholder="platform: ${p.max_concurrent}">${err("max_concurrent")}</label>
        <label class="field">Launches a day <span class="t3">0: no cap</span><input type="number" min="0" max="10000" data-ls="max_per_day" value="${esc(ed("max_per_day", o.max_per_day) ?? "")}" placeholder="platform: ${p.max_per_day || "no cap"}">${err("max_per_day")}</label></div>
      <details class="fold-in"><summary>${icon("chev", 14)}Checkers for this lab</summary><p class="t3 small">Empty: the platform's default checker for the mode.</p>
        ${methods.filter((m) => m !== "statement").map((m) => { const c = (ed("checks", o.checks) || {})[m] || {}, pd = p.checks[m] || {};
          return `<div class="row wrap ls-check"><span class="small grow">${esc((OB_METHODS.find((x) => x[0] === m) || [])[1])}</span>
            <select data-lsc="${m}" data-f="provider" class="sel-sm"><option value="">platform (${esc(pd.provider || "auto")})</option>${["claude", "codex"].map((x) => `<option value="${x}" ${c.provider === x ? "selected" : ""}>${PROV_NAME[x]}</option>`).join("")}</select>
            <select data-lsc="${m}" data-f="model" class="sel-sm" aria-label="model">${modelOptions((v.models || {})[c.provider || pd.provider || "claude"], c.model || "", `platform (${pd.model || "default model"})`)}</select></div>`; }).join("")}${err("checks")}</details>
      <div class="row"><span class="grow"></span><button class="btn primary" data-act="lab-save" ${Object.keys(LS.edit).length ? "" : "disabled"}>Save</button></div></section>
    <section class="ls-sec ls-shared"><h3 class="label">Shared across labs</h3>
      <p class="small">${["claude", "codex"].map((x) => { const u = p.use[x] || {}; return `${PROV_NAME[x]}: ${u.used != null ? `${Math.round(u.used)}% of the week` : "use not reported"}, hard stop ${u.hard_stop}%, ${u.allowed ?? "–"} points of tolerance`; }).join(" · ")}.
        Steps at once per lab ${p.max_concurrent}, ${p.max_per_day ? `launches a day ${p.max_per_day}` : "no daily launch cap"}; nothing starts below ${p.gates.disk_gb} GB free.</p>
      <p class="t3 small">Plans, limits, gates and experiments are platform-wide: <a href="#" data-act="limits">change them on Compute</a>.</p></section>
    <section class="ls-sec"><h3 class="label">Repository</h3><p class="small mono">${(o.repos || []).map(esc).join(", ")} · registry on ${esc(o.branch || "the base branch")}</p>
      <label class="field">Publishes to <span class="t3">a GitHub owner/name, a git URL or a folder (#branch optional); empty: the platform's</span>
        <input data-ls="publish" value="${esc(ed("publish", o.publish ? (o.publish.repo || o.publish.url || "") + (o.publish.branch && o.publish.branch !== "main" ? "#" + o.publish.branch : "") : ""))}" placeholder="${esc(v.platform_publish || "no public repository")}">${err("publish")}</label>
      <p class="t3 small">${esc((v.providers || {}).text || "")}</p>
      <div class="row">${st === "archived" ? '<button class="btn" data-act="lab-archive" data-archived="0">Unarchive</button>' : '<button class="btn ghost danger-t" data-act="lab-archive" data-archived="1">Archive this lab</button>'}
        <span class="t3 small">${st === "archived" ? "" : "Kept with all its history; nothing runs."}</span></div></section>`;
  const root = $("#dlg").open && $("#dlg-body").dataset.ls === LS.pid ? $("#dlg-body") : dialog(`${v.name}: settings`, "", { sheet: narrow() });
  root.dataset.ls = LS.pid;
  patch(root, html, true);
}
document.addEventListener("input", (e) => {
  if (!e.target.closest || !e.target.closest("[data-ls]")) return;
  LS.edit[e.target.dataset.ls] = e.target.value; delete LS.errors[e.target.dataset.ls];
  const b = $('[data-act="lab-save"]'); if (b) b.disabled = false;
});
document.addEventListener("change", (e) => {
  if (e.target.matches("[data-lsm]")) { const cur = ("methods" in LS.edit ? LS.edit.methods : LS.v.own.methods).filter((x) => x !== e.target.dataset.lsm); if (e.target.checked) cur.push(e.target.dataset.lsm); LS.edit.methods = cur; renderLabSettings(); }
  else if (e.target.matches("[data-lsf]")) { LS.edit.require_formal = e.target.checked; renderLabSettings(); }
  else if (e.target.matches("[data-lsc]")) {
    const m = e.target.dataset.lsc, checks = JSON.parse(JSON.stringify("checks" in LS.edit ? LS.edit.checks : (LS.v.own.checks || {})));
    checks[m] = { ...(checks[m] || {}), [e.target.dataset.f]: e.target.value || null };
    if (!checks[m].provider && checks[m].model && e.target.dataset.f === "model") checks[m].provider = (LS.v.platform.checks[m] || {}).provider || "claude";  // a model alone: on the platform's checker
    if (!checks[m].provider) checks[m] = null;
    LS.edit.checks = checks; const b = $('[data-act="lab-save"]'); if (b) b.disabled = false;
    if (e.target.dataset.f === "provider") renderLabSettings();  // the model list is the new provider's
  }
});
ACT["lab-save"] = async () => {
  const ch = { ...LS.edit };
  for (const k of ["max_concurrent", "max_per_day"]) if (k in ch) ch[k] = ch[k] === "" ? null : +ch[k];
  try { LS.v = await api(`/api/labs/${LS.pid}/settings`, { changes: ch }); LS.edit = {}; LS.errors = {}; toast("Saved"); afterLabChange(); }
  catch (e) { LS.errors = e.fields || { _: e.message }; if (!e.fields) toast(e.message, true); }
  renderLabSettings();
};
ACT["lab-run"] = async (t) => {
  const on = t.dataset.on === "1";
  if (on && !confirm("Resume this lab? Spider Lab will start its queued steps within the limits, its steward will keep the queue moving and get its weekly update, and its research sessions are nudged to continue. Publishing stays your click.")) return;
  try { LS.v = await api(`/api/labs/${LS.pid}/running`, { on }); toast(on ? "Resumed: autonomous" : "Paused"); afterLabChange(); }
  catch (e) { return toast(e.message, true); }
  renderLabSettings();
};
ACT["lab-archive"] = async (t) => {
  const on = t.dataset.archived === "1";
  if (on && !confirm("Archive this lab? It leaves the lists and nothing runs for it. Its repository, registry, sessions and research records are all kept; you can unarchive it.")) return;
  try { LS.v = await api(`/api/labs/${LS.pid}/archive`, { archived: on }); toast(on ? "Archived" : "Unarchived (paused)"); afterLabChange(); }
  catch (e) { return toast(e.message, true); }
  renderLabSettings();
};
ACT.limits = () => { closeDialog(); go("compute"); setTimeout(() => $("#c-limits")?.scrollIntoView({ block: "start" }), 300); };
// a lab's state changed: the lists, the lab page and the sidebar learn it
async function afterLabChange() {
  try { applyState(await api("/api/state")); } catch { /* the next refresh brings it */ }
  LAB.list = []; delete LAB.data[LS.pid]; SL.sideLabs(); SL.shell();
  if (view === "labs") V.labs.enter({}); refresh("sessions");
}
