"use strict";
// Job Hunter board. All job text is inserted with textContent, never as HTML.

const KEY = document.querySelector('meta[name="jobhunt-key"]').content;

const COLUMNS = [
  { id: "review", name: "To review", hint: "scored, not tailored", statuses: ["new", "scored"], drop: "scored" },
  { id: "ready", name: "Ready", hint: "resume tailored", statuses: ["ready"], drop: "ready" },
  { id: "applied", name: "Applied", hint: "waiting for an answer", statuses: ["applied"], drop: "applied" },
  { id: "replied", name: "Replied", hint: "they got back to you", statuses: ["replied"], drop: "replied" },
  { id: "interviewing", name: "Interviewing", statuses: ["interviewing"], drop: "interviewing" },
  { id: "offer", name: "Offer", statuses: ["offer"], drop: "offer" },
  { id: "closed", name: "Closed", hint: "skipped, rejected, passed", statuses: ["skipped", "rejected", "not_interested", "closed"], drop: "not_interested", optional: true },
];

const state = { jobs: [], settings: null, task: null, statuses: [], selected: null, detail: null };
let pollTimer = null;
let lastTaskSeen = null;

// --- tiny DOM helper -----------------------------------------------------------------
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = v;
    else if (k === "style") el.style.cssText = v; // CSP blocks style attributes, not CSSOM
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const $ = (id) => document.getElementById(id);
// replaceChildren, minus skipped items (it would print a `cond && el` that's false as "false").
const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k !== false && k !== null && k !== undefined && k !== ""));

// --- API -----------------------------------------------------------------------------
async function api(path, body, method = "POST") {
  const opts = { headers: { "X-Jobhunt-Key": KEY } };
  if (body !== undefined) {
    opts.method = method;
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(`/api/${path}`, opts);
  const data = await res.json().catch(() => ({}));
  if (res.status === 403 && !sessionStorage.getItem("jobhunt-reloaded")) {
    // The board was restarted with a new key: reload once to pick it up.
    sessionStorage.setItem("jobhunt-reloaded", "1");
    location.reload();
    return new Promise(() => {});
  }
  if (res.ok) sessionStorage.removeItem("jobhunt-reloaded");
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function toast(msg, bad = false) {
  const el = h("div", { class: bad ? "toast bad" : "toast", text: msg });
  $("toasts").append(el);
  setTimeout(() => el.remove(), bad ? 7000 : 3500);
}

async function attempt(fn) {
  try { return await fn(); } catch (err) { toast(err.message, true); return null; }
}

// --- loading -------------------------------------------------------------------------
async function refresh() {
  let data;
  try {
    data = await api("state");
  } catch (err) {
    // Keep the problem on screen (a toast fades) and keep retrying.
    $("board").replaceChildren(h("div", { class: "load-error" },
      h("b", { text: "Couldn't load your jobs." }),
      h("div", { text: err.message }),
      h("div", { class: "muted", text: "If you updated Job Hunter, restart the board (stop it, then run jobhunt ui). Retrying every 5 seconds…" })));
    clearTimeout(pollTimer);
    pollTimer = setTimeout(refresh, 5000);
    return;
  }
  Object.assign(state, { jobs: data.jobs, settings: data.settings, task: data.task, statuses: data.statuses });
  $("who").textContent = data.resume ? `${data.resume.name} · ${data.resume.headline || ""}` : "No resume imported yet: run jobhunt resume <file>";
  renderRules();
  renderTask();
  renderBoard();
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  const running = state.task && state.task.state === "running";
  pollTimer = setTimeout(refresh, running ? 1200 : 20000);
  if (running && $("dlg-companies").open) { // live progress where you can see it
    $("co-status").textContent = state.task.messages.slice(-1).join("");
  }
  // When a task finishes, refresh the open drawer and say so once.
  if (state.task && state.task.state !== "running" && lastTaskSeen === state.task.id) {
    lastTaskSeen = null;
    const r = state.task.result || {};
    if (state.task.state === "done") toast(`${state.task.label}: done`);
    if ($("dlg-companies").open) {
      loadCompanies();
      $("co-status").textContent = (state.task.messages || []).slice(1).join(" ");
    }
    if (!$("today").hidden) loadToday();
    if (!$("posts").hidden) loadPosts();
    if (!$("explore").hidden) loadExplore();
    else if (r.job_id) select(r.job_id);
    else if (state.selected) select(state.selected);
  }
  if (running) lastTaskSeen = state.task.id;
}

// --- header bits ---------------------------------------------------------------------
function renderRules() {
  const s = state.settings;
  if (!s) return;
  const rules = $("rules");
  put(rules,
    h("span", { text: "Your rules:" }),
    s.remote_only && h("span", { class: "rule", text: "Remote only" }),
    s.job_type && h("span", { class: "rule", text: `${s.job_type[0].toUpperCase()}${s.job_type.slice(1)} only` }),
    h("span", { class: "rule", text: `Apply only at ≥ ${s.min_ats_to_apply}% ATS match${s.apply_on === "required" ? " on required keywords" : ""}` }),
    h("span", { class: "rule", text: `Tailor at fit ≥ ${s.min_fit_to_tailor}` }),
    h("span", { class: "rule", title: s.search_terms.join(", "), text: `${s.search_terms.length} searches: ${s.search_terms.join(", ")}` }),
    h("span", { class: "muted", text: `Change these in ${s.config_path}` }),
  );
}

function renderTask() {
  const t = state.task;
  const box = $("task");
  if (!t) { box.hidden = true; return; }
  box.hidden = false;
  box.className = `task ${t.state === "running" ? "" : t.state}`;
  const msgs = h("div", { class: "msgs" }, (t.messages.length ? t.messages : ["Starting…"]).slice(-6).map((m) => h("div", { text: m })));
  const cost = t.cost_usd ? ` · Claude usage $${t.cost_usd.toFixed(2)}` : "";
  box.replaceChildren(...[ // replaceChildren would print a skipped (false) item as "false"
    t.state === "running" ? h("div", { class: "spinner" }) : h("span", { text: t.state === "done" ? "✓" : "!" }),
    h("div", {}, h("b", { text: t.label }), h("div", { class: "muted", text: t.state === "running" ? "working…" : `${t.state}${cost}` })),
    msgs,
    t.state === "error" && t.label === "Add a job" && lastAdd.link && h("button", { class: "secondary small", onclick: () => openAdd(lastAdd.link, "", "Paste the job description below (open the job, select all of its description, copy), then press Add and score."), text: "Paste description" }),
    t.state !== "running" && h("button", { class: "ghost small", onclick: () => { box.hidden = true; state.task = null; }, text: "Dismiss" }),
  ].filter(Boolean));
  msgs.scrollTop = msgs.scrollHeight;
}

// --- board ---------------------------------------------------------------------------
function visibleJobs() {
  // Every word must appear somewhere, in any order: "python full stack" finds "Full-Stack Python".
  const words = $("q").value.toLowerCase().split(/[\s,]+/).filter(Boolean);
  const flat = (s) => s.toLowerCase().replace(/[-/]/g, " ");
  return state.jobs.filter((j) => {
    if ($("f-remote").checked && !j.remote) return false;
    if ($("f-contract").checked && !j.contract) return false;
    const text = flat(`${j.title} ${j.company || ""} ${j.location || ""} ${j.site || ""} #${j.id}`);
    if (words.some((w) => !text.includes(flat(w)))) return false;
    return true;
  });
}

function atsPill(j) {
  const v = j.apply_score;
  if (v === null || v === undefined) return h("span", { class: "pill", text: "ATS –", title: j.has_resume ? "Re-tailor to measure" : "Not tailored yet" });
  const min = state.settings ? state.settings.min_ats_to_apply : 0;
  const req = state.settings && state.settings.apply_on === "required";
  const cls = v >= min ? "good" : v >= min - 15 ? "warn" : "bad";
  return h("span", { class: `pill ${cls}`, title: `Matches ${v}% of the job's ${req ? "required " : ""}keywords; you apply at ${min}%`, text: `ATS ${v}${req ? " req" : ""}` });
}

function fitPill(j) {
  if (j.fit === null || j.fit === undefined) return h("span", { class: "pill", text: "Fit –" });
  const cls = j.fit >= 75 ? "good" : j.fit >= 50 ? "warn" : "bad";
  return h("span", { class: `pill ${cls}`, title: "How well the job fits your experience", text: `Fit ${j.fit}` });
}

function cardEl(j) {
  const el = h("article", {
    class: `card${state.selected === j.id ? " selected" : ""}`, draggable: "true", tabindex: "0",
    "aria-label": `${j.title} at ${j.company || "unknown"}`,
    onclick: () => select(j.id),
    onkeydown: (e) => { if (e.key === "Enter") select(j.id); },
    ondragstart: (e) => { e.dataTransfer.setData("text/plain", String(j.id)); el.classList.add("dragging"); },
    ondragend: () => el.classList.remove("dragging"),
  },
    h("div", { class: "co" }, h("span", { text: j.company || "Unknown company" }), h("span", { text: `#${j.id}` })),
    h("div", { class: "ti", text: j.title }),
    h("div", { class: "chips" },
      j.remote && h("span", { class: "chip on", text: "Remote" }),
      j.contract && h("span", { class: "chip on", text: "Contract" }),
      j.salary && h("span", { class: "chip", text: j.salary }),
      !j.remote && j.location && h("span", { class: "chip", text: j.location }),
    ),
    h("div", { class: "foot" }, fitPill(j), atsPill(j),
      j.has_contact && h("span", { title: "Recruiter contact in the posting", text: "✉" }),
      h("span", { class: `right${j.follow_up && j.follow_up <= todayIso() ? " due" : ""}`, text: j.follow_up ? (j.follow_up <= todayIso() ? "follow up now" : `follow up ${shortDay(j.follow_up)}`) : j.applied ? `applied ${j.applied}` : j.site || "" })),
  );
  return el;
}

function renderBoard() {
  const jobs = visibleJobs();
  const showClosed = $("f-closed").checked;
  const board = $("board");
  board.replaceChildren(...COLUMNS.filter((c) => !c.optional || showClosed).map((c) => {
    const mine = jobs.filter((j) => c.statuses.includes(j.status));
    const col = h("section", { class: "col", "aria-label": c.name },
      h("div", { class: "col-head" },
        h("h2", {}, c.name, c.hint && h("span", { class: "hint", text: c.hint })),
        h("span", { class: "count", text: mine.length })),
      h("div", { class: "cards" }, mine.length ? mine.map(cardEl) : h("div", { class: "empty", text: jobs.length < state.jobs.length ? "No matches for your search or filters" : c.id === "review" ? "No jobs yet. Use Find jobs or + Add job." : "Drag a card here" })),
    );
    col.addEventListener("dragover", (e) => { e.preventDefault(); col.classList.add("over"); });
    col.addEventListener("dragleave", () => col.classList.remove("over"));
    col.addEventListener("drop", (e) => {
      e.preventDefault();
      col.classList.remove("over");
      const id = Number(e.dataTransfer.getData("text/plain"));
      const job = state.jobs.find((j) => j.id === id);
      if (job && !c.statuses.includes(job.status)) setStatus(id, c.drop);
    });
    return col;
  }));
}

async function setStatus(id, status) {
  const d = await attempt(() => api(`jobs/${id}/status`, { status }));
  if (!d) return;
  toast(`#${id} → ${status.replace("_", " ")}`);
  await refresh();
  if (state.selected === id) renderDrawer(d);
  if (!$("today").hidden) loadToday();
}

async function followUp(id, action) {
  const d = await attempt(() => api(`jobs/${id}/followup`, { action }));
  if (!d) return;
  toast(action === "done" ? `#${id}: noted; next check ${shortDay(d.follow_up)}` : `#${id}: check again ${shortDay(d.follow_up)}`);
  await refresh();
  if (state.selected === id) renderDrawer(d);
  if (!$("today").hidden) loadToday();
}

function todayIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function shortDay(iso) {
  if (!iso) return "";
  return new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
}

// --- drawer --------------------------------------------------------------------------
async function select(id) {
  state.selected = id;
  const d = await attempt(() => api(`jobs/${id}`));
  if (!d) return;
  renderDrawer(d);
  renderBoard();
}

// E-Verify, for STEM OPT: you check E-Verify's own search; Job Hunter keeps your answer.
function everifySection(d) {
  if (!d.stem_opt || !d.company) return null;
  const answer = async (a) => {
    const r = await attempt(() => api("opt/everify", { company: d.company, answer: a }));
    if (r) select(d.id);
  };
  const check = () => { copyText(d.company, `Copied “${d.company}”: paste it into E-Verify's employer search`); window.open(d.everify_page, "_blank", "noopener"); };
  const e = d.everify;
  return section("E-Verify (needed for STEM OPT)",
    h("p", { class: "muted", text: e ? `You checked on ${shortDay(e.day)}: ${e.answer === "enrolled" ? "enrolled" : "not found"} in E-Verify.` : "STEM OPT needs an employer enrolled in E-Verify. Check its public employer search (names can differ: try the legal name from the H-1B record)." }),
    h("div", { class: "t-btns" },
      h("button", { class: "secondary small", onclick: check, text: "Check E-Verify ↗" }),
      h("button", { class: "ghost small", onclick: () => answer("enrolled"), text: "It's enrolled" }),
      h("button", { class: "ghost small", onclick: () => answer("not found"), text: "Not found" }),
      e && h("button", { class: "ghost small", onclick: () => answer(""), text: "Forget" })));
}

// --- H-1B record: the government's own files, imported on this Mac (h1b.py) -------------
function h1bSection(d) {
  if (!d.h1b_ready) return null; // nothing imported: Settings, Connections explains how
  const r = d.h1b;
  if (!r) return section("H-1B record", h("p", { class: "muted", text: `No H-1B filings or approvals under “${d.company || "this company"}” in the files you imported. Small companies, new companies and other legal names can be missing; it doesn't mean they won't sponsor.` }));
  const money = (n) => (n ? `$${Math.round(n / 1000)}k` : "–");
  const l = r.lca;
  const rows = [];
  if (l) {
    const lv = l.levels;
    rows.push(h("div", {}, h("b", { text: `${l.count.toLocaleString()} certified H-1B LCAs in FY${l.fy}` }),
      h("span", { class: "muted", text: ` · median offered ${money(l.median_wage)} · ${l.new_hires} new hires, ${l.transfers} transfers` })));
    rows.push(h("div", { class: "muted", title: "Prevailing-wage level of each filing. Level I-II usually means entry level; the H-1B lottery since March 2026 gives Level I one entry and Level IV four.", text: `Wage levels: I ${lv.I}, II ${lv.II}, III ${lv.III}, IV ${lv.IV}${l.entry_share !== null ? ` (${l.entry_share}% at I-II)` : ""}` }));
    if (l.similar) rows.push(h("div", { text: l.similar.count ? `${l.similar.count} for titles like “${l.similar.title}”, median ${money(l.similar.median_wage)}` : `None for titles like “${l.similar.title}”` }));
    if (l.state) rows.push(h("div", { class: "muted", text: `${l.state.count} with a worksite in ${l.state.state}` }));
    if (l.titles.length) rows.push(h("div", { class: "muted", text: `Most filed: ${l.titles.map(([t, n]) => `${t} (${n})`).join(", ")}` }));
  }
  for (const y of r.uscis) {
    rows.push(h("div", {}, h("b", { text: `USCIS FY${y.fy}: ${y.new_ok} new-employment approvals` }),
      h("span", { class: "muted", text: ` · ${y.new_no} denied${y.transfer_ok !== null ? ` · ${y.transfer_ok} transfers approved` : ""} · ${y.continuing_ok} continuing` })));
  }
  if (r.cap_exempt) rows.push(h("p", { class: "callout", text: `Possibly cap-exempt (no lottery): ${r.cap_exempt} There's no official list; ask them.` }));
  return section("H-1B record (government data)",
    ...rows,
    h("div", { class: "muted", style: "font-size:12px;margin-top:6px", text: `Matched: ${r.names.join(", ")}` }),
    h("details", {}, h("summary", { text: "What this can't tell you" }),
      h("ul", { class: "checks" }, r.caveats.map((c) => h("li", { text: c }))),
      h("p", { class: "muted" }, "Sources: ", h("a", { href: r.sources.dol, target: "_blank", rel: "noopener noreferrer", text: "DOL OFLC disclosure data" }), ", ", h("a", { href: r.sources.uscis, target: "_blank", rel: "noopener noreferrer", text: "USCIS H-1B Employer Data Hub" }), ". New employment includes F-1 (OPT) to H-1B changes of status.")));
}

async function h1bSettings() {
  const st = await attempt(() => api("h1b"));
  if (!st) return [];
  const go = async () => { const t = await runTask("h1b/import", {}); if (t) toast("Importing: a big .xlsx takes a few minutes"); };
  return [
    h("h3", { text: "H-1B records (government files you download)" }),
    h("p", { class: "muted", text: "Adds an H-1B record to each job (filings, wage levels, approvals) and the Explore filter “Filed H-1Bs”. It's research help, not a verdict: it can't say whether a team sponsors new grads. The Labor Department's site refuses automated downloads, so you download the files in your browser and Job Hunter imports them here (~/JobHunt/h1b.db)." }),
    h("div", { class: "conn-row" },
      statusDot(st.lca > 0, `${st.lca.toLocaleString()} LCAs (latest FY${st.lca_latest})`, "No LCA files yet"),
      statusDot(st.uscis > 0, `${st.uscis.toLocaleString()} USCIS rows (latest FY${st.uscis_latest})`, "No USCIS file yet")),
    h("ol", { class: "steps" },
      h("li", {}, "From the ", h("a", { href: st.dol_page, target: "_blank", rel: "noopener noreferrer", text: "Labor Department's disclosure page" }), ", download the LCA files for the latest fiscal year (LCA_Disclosure_Data_FY2026_Q1.xlsx to Q4; each is big)."),
      h("li", {}, "From the ", h("a", { href: st.uscis_page, target: "_blank", rel: "noopener noreferrer", text: "USCIS H-1B Employer Data Hub" }), ", download the data for the last two or three fiscal years as CSV."),
      h("li", { text: "Leave them in your Downloads folder and click Import below (or in Terminal: jobhunt h1b import)." })),
    st.waiting.length ? h("p", { class: "muted", text: `In Downloads: ${st.waiting.join(", ")}` }) : null,
    h("div", { class: "dlg-actions" }, h("button", { class: "primary", disabled: !st.waiting.length, onclick: go, text: st.waiting.length ? `Import ${st.waiting.length} file${st.waiting.length === 1 ? "" : "s"}` : "No files in Downloads yet" })),
    st.files.length ? h("p", { class: "muted", text: `Imported: ${st.files.map((f) => `${f.file} (${f.rows.toLocaleString()})`).join(", ")}` }) : null,
  ];
}

// --- Widen my search: related job titles (O*NET), with how many Explore listings have them --
const widenUi = { term: "", code: "", added: new Set() };

async function openWiden(term) {
  if (term !== undefined) { widenUi.term = term; widenUi.code = ""; }
  const body = $("widen-body");
  const st = await attempt(() => api("widen"));
  if (!st) return;
  if (!widenUi.term) widenUi.term = st.terms[0] || "";
  const head = h("div", { class: "row", style: "display:flex;justify-content:space-between" },
    h("h2", { text: "Widen my search" }),
    h("button", { class: "ghost close", onclick: () => $("dlg-widen").close(), text: "\u00d7" }));
  const foot = h("p", { class: "muted small-print" },
    "Searching titles next to your own finds jobs you'd miss: in a ",
    h("a", { href: st.evidence, target: "_blank", rel: "noopener noreferrer", text: "randomized trial" }),
    ", job seekers shown related occupations searched more broadly and got more interviews. A suggestion is a title to look at, not a promise you're qualified: read the postings. ",
    st.credit);
  if (!$("dlg-widen").open) $("dlg-widen").showModal();
  if (!st.ready) {
    const go = async () => {
      if (!(await runTask("widen/download", {}))) return;
      pane.replaceChildren(h("p", { class: "muted", text: "Downloading O*NET's files (about 7 MB)…" }));
      for (let i = 0; i < 120; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        const s2 = await api("widen").catch(() => null);
        if (s2 && s2.ready) return openWiden();
        if (state.task && state.task.state === "failed") break;
      }
      pane.replaceChildren(h("p", { class: "muted", text: "The download didn't finish: see the message at the bottom of the window, then try again." }));
    };
    const pane = h("div", {},
      h("p", { text: "Job Hunter suggests job titles related to the ones you search, from O*NET, the Labor Department's free occupation database: for each occupation, the ones most related to it and the titles people in them use. It counts how many listings in Explore have each title." }),
      h("p", { class: "muted", text: "First it downloads four O*NET files (about 7 MB) from onetcenter.org, once, to ~/JobHunt/onet/. Nothing about you is sent." }),
      h("div", { class: "dlg-actions" }, h("button", { class: "primary", onclick: go, text: "Download O*NET's files" })));
    body.replaceChildren(head, pane, foot);
    return;
  }
  const typed = h("input", { type: "text", placeholder: "Another job title", value: st.terms.includes(widenUi.term) ? "" : widenUi.term });
  const pick = (t) => { widenUi.term = t; widenUi.code = ""; openWiden(); };
  const chooser = h("div", { class: "widen-terms" },
    ...st.terms.map((t) => h("button", { class: t === widenUi.term ? "chip on" : "chip", onclick: () => pick(t), text: t })),
    h("form", { class: "widen-other", onsubmit: (e) => { e.preventDefault(); if (typed.value.trim()) pick(typed.value.trim()); } },
      typed, h("button", { class: "secondary small", type: "submit", text: "Show" })));
  const result = h("div", {}, h("p", { class: "muted", text: widenUi.term ? "Looking…" : "Pick a title, or type one." }));
  body.replaceChildren(head, h("p", { class: "muted", text: "Your search terms:" }), chooser, result, foot);
  if (!widenUi.term) return;
  const r = await attempt(() => api("widen", { term: widenUi.term, code: widenUi.code }));
  if (!r) return;
  if (!r.occupation) {
    result.replaceChildren(h("p", { text: `O*NET has no clear match for \u201c${r.term}\u201d. Try a more common title, like Software Engineer or Data Analyst (a one-word title like Engineer could be dozens of occupations).` }));
    return;
  }
  const mine = new Set(st.terms.map((t) => t.toLowerCase()));
  const search = (title) => {
    $("dlg-widen").close();
    $("ex-q").value = `title:"${title}"`;
    showView("explore");
  };
  const add = async (title, btn) => {
    const a = await attempt(() => api("widen/add", { title }));
    if (!a) return;
    widenUi.added.add(title.toLowerCase());
    btn.disabled = true;
    btn.textContent = "Added";
    toast(`Added \u201c${title}\u201d to your search terms: the next run looks for it too.`);
  };
  result.replaceChildren(
    h("p", {}, `\u201c${r.term}\u201d reads as O*NET's `, h("b", { text: r.occupation.title }), ".",
      r.others.length ? " Not right? " : "",
      ...r.others.map((o) => h("button", { class: "linkish", onclick: () => { widenUi.code = o.code; openWiden(); }, text: o.title }))
        .flatMap((b, i) => (i ? [", ", b] : [b]))),
    r.related.length ? null : h("p", { class: "muted", text: "O*NET lists no related occupations for it." }),
    h("div", { class: "widen-list" }, r.related.map((o) => h("section", { class: "widen-occ" },
      h("div", { class: "widen-occ-head" },
        h("b", { text: o.title }),
        o.close && h("span", { class: "chip on", title: "One of O*NET's most related occupations", text: "closely related" }),
        h("span", { class: "muted", text: o.count ? `${o.count.toLocaleString()} listing${o.count === 1 ? "" : "s"} in Explore` : "none in Explore yet" })),
      h("ul", { class: "widen-titles" }, o.titles.map((t) => {
        const done = mine.has(t.title.toLowerCase()) || widenUi.added.has(t.title.toLowerCase());
        const btn = h("button", { class: "ghost small", disabled: done, text: done ? "In your searches" : "+ Add to my searches" });
        btn.onclick = () => add(t.title, btn);
        return h("li", {},
          h("span", { class: "widen-title", text: t.title }),
          h("span", { class: "muted", text: t.count.toLocaleString() }),
          h("button", { class: "secondary small", disabled: !t.count, onclick: () => search(t.title), text: "Search in Explore" }),
          btn);
      }))))),
  );
}

// --- Hiring posts you saved: one at a time, from your screen (Chrome helper) or pasted ------
const postsUi = { show: "new" };

async function loadPosts() {
  const d = await attempt(() => api("posts"));
  if (d) renderPosts(d);
}

function renderPosts(d) {
  const busy = state.task && state.task.state === "running";
  const call = async (path, body = {}) => { const r = await attempt(() => api(path, body)); if (r) renderPosts(r); };
  const text = h("textarea", { rows: 5, placeholder: "Paste a hiring post's text (from LinkedIn on your phone, an email, a Slack or Discord message…)", "aria-label": "Post text" });
  const link = h("input", { type: "text", placeholder: "Link to the post (optional)", "aria-label": "Post link" });
  const author = h("input", { type: "text", placeholder: "Who posted it (optional)", "aria-label": "Who posted it" });
  const paste = async () => {
    const r = await attempt(() => api("posts", { text: text.value, url: link.value, author: author.value, pasted: true }));
    if (r) { toast(r.new ? "Post saved" : "Already saved"); loadPosts(); }
  };
  const shown = d.posts.filter((p) => postsUi.show === "all" || p.status === postsUi.show);
  const tab = (key, label) => h("button", { class: postsUi.show === key ? "on" : "", onclick: () => { postsUi.show = key; renderPosts(d); }, text: `${label} · ${key === "all" ? d.posts.length : d.counts[key] || 0}` });
  const chip = (t, cls = "") => h("span", { class: `chip ${cls}`, text: t });
  const card = (p) => {
    const r = p.read;
    const jobLinks = r.links.filter((u) => !/linkedin\.com/.test(u));
    return h("div", { class: "t-row post" },
      h("div", { class: "t-main" },
        h("b", { text: r.roles.length ? r.roles.slice(0, 3).join(" · ") : "Hiring post" }),
        h("div", { class: "sub" },
          [r.company, p.author && `posted by ${p.author}`, p.headline, p.posted && `${p.posted} before you saved it`, `saved ${shortDay(p.saved)}`].filter(Boolean).join(" · ")),
        h("div", { class: "chips" },
          ...r.places.map((x) => chip(x)), ...r.workplace.map((x) => chip(x[0].toUpperCase() + x.slice(1))),
          ...r.kinds.map((k) => chip(OPTION_LABELS.kind[k] || k)),
          ...r.visa.map((v) => h("span", { class: `chip ${v === "sponsors" ? "good" : "warn"}`, title: r.visa_note, text: VISA_LABELS[v] || v })),
          knowChip(p),
          p.status !== "new" && chip(p.status === "added" ? `On board${p.job_id ? ` #${p.job_id}` : ""}` : "Done", "on")),
        h("details", {}, h("summary", { text: "The post" }), h("div", { class: "pre", text: p.text })),
        (jobLinks.length || r.emails.length) ? h("div", { class: "sub" },
          ...jobLinks.slice(0, 3).map((u) => h("a", { href: u, target: "_blank", rel: "noopener noreferrer", text: `${new URL(u).hostname.replace(/^www\./, "")} ↗ ` })),
          r.emails.length ? h("span", { text: ` Email in the post: ${r.emails.join(", ")}` }) : null) : null),
      h("div", { class: "t-btns" },
        p.status === "added" && p.job_id
          ? h("button", { class: "secondary small", onclick: () => { showView("board"); select(p.job_id); }, text: "Open job" })
          : h("button", { class: "primary small", disabled: busy, title: "Reads the job link in the post if there is one, else uses the post's text; then scores it like any job", onclick: () => runTask(`posts/${p.id}/add`), text: "Add to board" }),
        p.url && h("a", { class: "btn ghost small", href: p.url, target: "_blank", rel: "noopener noreferrer", text: "Open post ↗" }),
        p.author_url && h("a", { class: "btn ghost small", href: p.author_url, target: "_blank", rel: "noopener noreferrer", text: "Their profile ↗" }),
        p.status !== "done" && h("button", { class: "ghost small", onclick: () => call(`posts/${p.id}/mark`, { status: "done" }), text: "Done" }),
        h("button", { class: "ghost small", onclick: () => call(`posts/${p.id}/remove`), text: "Remove" })));
  };
  put($("posts"),
    h("section", { class: "t-sec" },
      h("div", { class: "t-head" }, h("h2", { text: "Hiring posts" }), h("span", { class: "muted", text: "“We're hiring” posts you saved, one at a time; kept only on this Mac" })),
      h("p", { class: "muted", text: "On LinkedIn (signed in as you, in your own Chrome), click the Job Hunter button, then click a post: only that post is read, and nothing on LinkedIn is clicked for you. What it reads (roles, company, place, visa wording, links) comes from plain rules, so check it against the post." }),
      h("div", { class: "ex-days" }, tab("new", "New"), tab("added", "On board"), tab("done", "Done"), tab("all", "All")),
      shown.length ? h("div", { class: "t-rows" }, shown.map(card)) : h("div", { class: "muted t-empty", text: d.posts.length ? "None here." : "No posts yet." })),
    h("section", { class: "t-sec" },
      h("div", { class: "t-head" }, h("h2", { text: "Paste a post" })),
      text, h("div", { class: "note-row" }, link, author, h("button", { class: "secondary", onclick: paste, text: "Save" }))));
}

// --- People you know at this job's company: a short message you edit and send yourself ----
const OUTREACH_STATE = (e) => e.replied ? `replied ${shortDay(e.replied)}` : e.closed ? "closed" : e.nudged ? `followed up ${shortDay(e.nudged)}` : `sent ${shortDay(e.sent)}`;

function peopleSection(d) {
  const people = d.people || [];
  const log = d.outreach || [];
  const out = h("div", {});
  const reload = async () => { const nd = await attempt(() => api(`jobs/${d.id}`)); if (nd) renderDrawer(nd); };
  const mark = async (e, what) => { if (await attempt(() => api(`outreach/${e.id}/mark`, { what }))) reload(); };

  const composer = (person) => {
    const how = h("input", { type: "text", placeholder: "How you know them (e.g. classmate at Georgia State)", "aria-label": "How you know them" });
    const own = h("input", { type: "text", placeholder: "One sentence in your own words (why this team)", "aria-label": "In your own words" });
    const text = h("textarea", { rows: 9, "aria-label": "Draft message", placeholder: "The draft appears here. Edit it before you send it." });
    const note = h("div", { class: "muted" });
    const write = async (ai, btn) => {
      btn.disabled = true;
      const r = await attempt(() => api(`jobs/${d.id}/outreach/draft`, { name: person.name, position: person.position || "", how: how.value, own: own.value, ai }));
      btn.disabled = false;
      if (!r) return;
      text.value = r.body;
      note.textContent = r.note || "Check every word: it's your message. Job Hunter never sends it.";
    };
    const plainBtn = h("button", { class: "secondary small", text: "Write a draft" });
    plainBtn.onclick = () => write(false, plainBtn);
    const aiBtn = h("button", { class: "ghost small", title: "About 100 words, from your resume and this posting only. Claude sees their position and what you typed, never their name.", text: "Draft with Claude" });
    aiBtn.onclick = () => write(true, aiBtn);
    const sent = async () => {
      const r = await attempt(() => api("outreach", { name: person.name, company: d.company || person.company || "", url: person.url || "", job_id: d.id, how: how.value }));
      if (r) { toast(`Logged. Today reminds you once if ${person.name.split(" ")[0]} hasn't replied in a week.`); reload(); }
    };
    return h("div", { class: "composer" }, how, own,
      h("div", { class: "t-btns" }, plainBtn, aiBtn),
      text, note,
      h("div", { class: "t-btns" },
        h("button", { class: "ghost small", onclick: () => text.value && copyText(text.value), text: "Copy" }),
        person.url && h("a", { class: "btn ghost small", href: person.url, target: "_blank", rel: "noopener noreferrer", text: "Their LinkedIn ↗" }),
        h("button", { class: "ghost small", onclick: sent, text: "I sent it" })));
  };

  const open = (row, person) => {
    const next = row.nextSibling;
    if (next && next.classList && next.classList.contains("composer")) { next.remove(); return; }
    row.after(composer(person));
  };
  const rows = people.map((p) => {
    const row = h("div", { class: "person" },
      h("span", {}, h("b", { text: p.name }), p.position ? h("span", { class: "muted", text: ` · ${p.position}` }) : null),
      h("button", { class: "ghost small", text: "Message…" }));
    row.lastChild.onclick = () => open(row, p);
    return row;
  });
  const other = h("input", { type: "text", placeholder: "Someone else (their name)", "aria-label": "Someone else" });
  const otherRow = h("div", { class: "person" }, other, h("button", { class: "ghost small", text: "Message…" }));
  otherRow.lastChild.onclick = () => { if (other.value.trim()) open(otherRow, { name: other.value.trim() }); };

  const logRows = log.map((e) => h("div", { class: "person" },
    h("span", {}, h("b", { text: e.name }), h("span", { class: "muted", text: ` · ${OUTREACH_STATE(e)}${e.company && e.company !== d.company ? ` · ${e.company}` : ""}` })),
    !e.replied && !e.closed && h("span", { class: "t-btns" },
      h("button", { class: "ghost small", onclick: () => mark(e, "replied"), text: "They replied" }),
      !e.nudged && h("button", { class: "ghost small", onclick: () => mark(e, "nudged"), text: "I followed up" }),
      h("button", { class: "ghost small", onclick: () => mark(e, "closed"), text: "Stop" }))));

  out.append(
    h("p", { class: "muted", text: people.length
      ? "From your LinkedIn connections, by the company they listed. Ask for advice or a short chat first, not a referral. Job Hunter never sends anything."
      : "Nobody from your connections here (import them in Settings → Connections). Someone else you know works there? Type their name." }),
    ...rows, otherRow);
  if (logRows.length) out.append(h("h4", { text: "What you've sent" }), ...logRows);
  return section(people.length ? `People you know here (${people.length})` : "People", out);
}

function closeDrawer() {
  state.selected = null;
  $("drawer").hidden = true;
  $("scrim").hidden = true;
  renderBoard();
}

function section(title, ...kids) { return h("div", { class: "sec" }, h("h3", { text: title }), ...kids); }

function renderDrawer(d) {
  state.detail = d;
  const busy = state.task && state.task.state === "running";
  const statusSel = h("select", { "aria-label": "Status", onchange: (e) => setStatus(d.id, e.target.value) },
    state.statuses.map((s) => h("option", { value: s, selected: s === d.status, text: s.replace("_", " ") })));

  const applyBtn = h("button", {
    class: "primary", disabled: !d.can_apply || d.status === "applied",
    title: d.can_apply ? "Open the posting and your resume; you submit" : `Needs a tailored resume with ≥ ${d.min_ats}% ATS match${d.apply_on === "required" ? " on required keywords" : ""}`,
    onclick: () => startApply(d), text: d.status === "applied" ? "Applied ✓" : "Apply…",
  });

  const head = h("div", { class: "d-head" },
    h("div", { class: "row" },
      h("div", {}, h("div", { class: "co", text: `${d.company || "Unknown company"} · #${d.id}` })),
      h("button", { class: "ghost close", "aria-label": "Close", onclick: closeDrawer, text: "×" })),
    h("h2", { text: d.title }),
    h("div", { class: "chips" },
      d.remote && h("span", { class: "chip on", text: "Remote" }),
      d.contract && h("span", { class: "chip on", text: "Contract" }),
      d.job_type && !d.contract && h("span", { class: "chip", text: d.job_type }),
      d.salary && h("span", { class: "chip", text: d.salary }),
      d.location && h("span", { class: "chip", text: d.location }),
      d.date_posted && h("span", { class: "chip", text: `posted ${d.date_posted}` }),
      d.applied && h("span", { class: "chip on", text: `applied ${d.applied}` }),
      d.replied && h("span", { class: "chip on", text: `answer ${d.replied}` }),
    ),
    d.status === "applied" && d.follow_up && h("div", { class: "follow" },
      h("span", { text: d.follow_up <= todayIso() ? "No answer yet: time to follow up." : `No answer yet. Follow up ${shortDay(d.follow_up)}.` }),
      d.follow_ups > 0 && h("span", { class: "muted", text: ` Followed up ${d.follow_ups}×.` }),
      h("button", { class: "ghost small", onclick: () => followUp(d.id, "done"), text: "I followed up" }),
      h("button", { class: "ghost small", onclick: () => setStatus(d.id, "replied"), text: "They replied" })),
    h("div", { class: "d-actions" },
      statusSel,
      h("button", { class: "secondary", disabled: busy, onclick: () => runTask(`jobs/${d.id}/tailor`), text: d.has_resume ? "Re-tailor resume" : "Tailor resume" }),
      applyBtn,
      /^https?:\/\//.test(d.url) && h("button", { class: "ghost", onclick: () => window.open(d.url, "_blank", "noopener"), text: "Open posting ↗" }),
      d.has_resume && h("button", { class: "ghost", onclick: () => attempt(() => api(`jobs/${d.id}/reveal`, {})), text: "Show resume in Finder" }),
    ),
  );

  // Scores
  const min = d.min_ats;
  const onRequired = d.apply_on === "required";
  const atsVal = d.apply_score ?? 0;
  const measured = d.apply_score !== null && d.apply_score !== undefined;
  const atsBox = h("div", { class: "score" },
    h("div", { class: "big" }, measured ? `${atsVal}%` : "–", h("small", { text: onRequired ? " ATS, required keywords" : " ATS match" })),
    h("div", { class: "meter" },
      h("div", { style: `width:${Math.min(100, atsVal)}%` }),
      min ? h("div", { class: "mark", style: `left:${min}%`, title: `Your minimum: ${min}%` }) : null),
    h("div", { class: "sub", text: !measured ? (d.has_resume ? "Re-tailor to measure it" : "Tailor the resume to measure it") : atsVal >= min ? `Meets your ${min}% bar` : `${min - atsVal} points below your ${min}% bar` }),
    onRequired && d.ats !== null && h("div", { class: "sub", text: `All keywords, incl. nice-to-have: ${d.ats}%` }),
  );
  const fitBox = h("div", { class: "score" },
    h("div", { class: "big" }, d.fit ?? "–", h("small", { text: " / 100 fit" })),
    h("div", { class: "meter" }, h("div", { style: `width:${d.fit ?? 0}%` })),
    h("div", { class: "sub", text: "How well it fits your experience" }),
  );
  const scores = section("Match",
    h("div", { class: "scores" }, fitBox, atsBox),
    d.reasons && h("p", { class: "reasons", text: d.reasons }),
    d.watch_out && h("div", { class: "callout" }, h("b", { text: "Watch out: " }), d.watch_out),
  );

  // Keywords
  const kwChip = (k) => h("span", { class: `kw ${k.state}${k.kind === "preferred" ? " pref" : ""}`, title: k.kind === "preferred" ? "Preferred (nice to have)" : "Required" },
    k.term,
    k.state === "missing" && h("button", { onclick: () => haveSkill(k.term), title: "Only if you have really used it", text: "+ I have this" }));
  const req = d.keywords.filter((k) => k.kind === "required");
  const pref = d.keywords.filter((k) => k.kind === "preferred");
  const keywords = section("Keywords the job asks for",
    h("div", { class: "kw-legend" },
      h("span", { class: "l-t", text: "in your tailored resume" }),
      h("span", { class: "l-m", text: "on your resume, re-tailor to include" }),
      h("span", { class: "l-x", text: "missing" })),
    req.length ? h("div", { class: "kws" }, req.map(kwChip)) : h("p", { class: "muted", text: "Score the job to see its keywords." }),
    pref.length && h("div", { class: "kws", style: "margin-top:8px" }, h("span", { class: "muted", text: "Nice to have:" }), pref.map(kwChip)),
    h("p", { class: "muted", style: "margin-top:10px;font-size:12px", text: "“I have this” adds the skill to your master resume. Only use it for things you've really done: interviewers ask about every line." }),
  );

  const checks = d.honesty_checks.length && section("Check before sending",
    h("div", { class: "callout bad" }, h("b", { text: "The tailored resume has wording your master doesn't. Keep it only if it's true:" }),
      h("ul", { class: "checks" }, d.honesty_checks.map((c) => h("li", { text: c })))));

  const contact = (d.recruiter_name || d.recruiter_email || d.recruiter_phone) && section("Recruiter (from the posting)",
    h("dl", { class: "contact" },
      d.recruiter_name && [h("dt", { text: "Name" }), h("dd", { text: d.recruiter_name })],
      d.recruiter_email && [h("dt", { text: "Email" }), h("dd", {}, h("a", { href: `mailto:${encodeURIComponent(d.recruiter_email).replace("%40", "@")}`, text: d.recruiter_email }))],
      d.recruiter_phone && [h("dt", { text: "Phone" }), h("dd", {}, h("a", { href: `tel:${d.recruiter_phone.replace(/[^\d+]/g, "")}`, text: d.recruiter_phone }))]));

  const noteInput = h("input", { placeholder: "Add a note (call booked, rate discussed…)", "aria-label": "New note" });
  const addNote = async () => {
    const note = noteInput.value.trim();
    if (!note) return;
    const nd = await attempt(() => api(`jobs/${d.id}/note`, { note }));
    if (nd) { renderDrawer(nd); toast("Note saved"); }
  };
  noteInput.addEventListener("keydown", (e) => { if (e.key === "Enter") addNote(); });
  const notes = section("Notes",
    d.notes && h("div", { class: "notes", text: d.notes }),
    h("div", { class: "note-row" }, noteInput, h("button", { onclick: addNote, text: "Add" })));

  const texts = section("Details",
    d.tailored_text && h("details", {}, h("summary", { text: `Tailored resume (${d.resume_file})` }), h("div", { class: "pre", text: d.tailored_text })),
    d.description && h("details", { style: "margin-top:10px" }, h("summary", { text: "Job description" }), h("div", { class: "pre", text: d.description })),
    h("p", { class: "muted", style: "font-size:12px;margin-top:10px", text: `Found ${d.found || ""} via ${d.search || d.site || "search"}` }),
    h("button", { class: "ghost small", disabled: busy, onclick: () => runTask(`jobs/${d.id}/score`), text: "Re-score against my current resume" }),
  );

  const people = peopleSection(d);
  const visa = [h1bSection(d), everifySection(d)];
  $("drawer").replaceChildren(head, h("div", { class: "d-body" }, scores, keywords, visa, people, checks, contact, notes, texts));
  $("drawer").hidden = false;
  $("scrim").hidden = false;
}

// --- actions -------------------------------------------------------------------------
async function runTask(path, body = {}) {
  const t = await attempt(() => api(path, body));
  if (t) { state.task = t; lastTaskSeen = t.id; renderTask(); schedulePoll(); }
  return t;
}

function confirmBox(title, text, yes = "OK", no = "Cancel") {
  return new Promise((resolve) => {
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text;
    $("confirm-yes").textContent = yes;
    $("confirm-no").textContent = no;
    const dlg = $("dlg-confirm");
    dlg.onclose = () => resolve(dlg.returnValue === "ok");
    dlg.returnValue = "";
    dlg.showModal();
  });
}

async function haveSkill(term) {
  const ok = await confirmBox(`Add “${term}” to your resume?`,
    "It goes into an “Additional skills” group on your master resume and is used for every job from now on. Only add it if you have really worked with it. You can remove it under My resume.",
    "Yes, I have it", "Cancel");
  if (!ok) return;
  const r = await attempt(() => api("resume/skills", { skill: term }));
  if (!r) return;
  toast(r.added ? `Added “${term}”. Re-tailor to update the ATS match.` : `Your resume already mentions “${term}”. Re-tailor to include it.`);
  if (state.selected) select(state.selected);
}

async function startApply(d) {
  const r = await attempt(() => api(`jobs/${d.id}/apply`, {}));
  if (!r) return;
  if (/^https?:\/\//.test(r.url)) window.open(r.url, "_blank", "noopener");
  const done = await confirmBox("Your turn",
    "The posting opened in a new tab (your tailored resume is shown in Finder). Click the site's Apply button, then the Job Hunter button in Chrome's toolbar: it fills the form and attaches this resume. Read everything once and press Submit yourself. Did you submit it?",
    "Yes, I submitted", "Not yet");
  if (done) setStatus(d.id, "applied");
}

// LinkedIn Easy Apply filling: off unless you turn it on (LinkedIn's rules, your account).
function easyApplySwitch(options) {
  const box = checkbox(Boolean(options && options.linkedin_easy_apply));
  box.addEventListener("change", async () => {
    const on = box.checked;
    if (on && !confirm("LinkedIn's help center says it doesn't allow browser extensions that automate its site, and that it can restrict accounts that use them. Turn on filling LinkedIn Easy Apply anyway?")) { box.checked = false; return; }
    if (await attempt(() => api("answers", { options: { linkedin_easy_apply: on } }))) toast(on ? "LinkedIn Easy Apply filling is on" : "LinkedIn Easy Apply filling is off");
  });
  return [
    h("h3", { text: "LinkedIn Easy Apply" }),
    h("label", { class: "toggle" }, box, " Also fill LinkedIn Easy Apply (off by default)"),
    h("p", { class: "muted", text: "LinkedIn says it doesn't allow extensions that automate its site and can restrict accounts that use them, so the helper leaves Easy Apply to you. Better: apply on the company's own site (look the company up in Explore), where the helper fills everything and applications get more replies." }),
  ];
}

async function showHelper() {
  const r = await attempt(() => api("answers"));
  if (!r) return;
  const inputs = new Map();
  const save = async () => {
    const answers = Object.fromEntries([...inputs].map(([k, el]) => [k, el.value]));
    if (await attempt(() => api("answers", { answers }))) toast("Saved your answers");
  };
  const showFolder = async () => {
    const res = await attempt(() => api("extension", {}));
    if (res) toast("The extension folder is open in Finder");
  };
  $("helper-body").replaceChildren(
    h("div", { class: "row", style: "display:flex;justify-content:space-between" },
      h("h2", { text: "Apply helper" }),
      h("button", { class: "ghost close", onclick: () => $("dlg-helper").close(), text: "×" })),
    h("p", { class: "muted", text: "A Chrome button that fills a job application for you: your contact details, the answers below and the tailored resume for that job. It never presses Submit and skips demographic questions; you check the form and submit. It works on Dice, Greenhouse, Lever, Ashby, Workday and most company forms, and in Dice Easy Apply it fills each step as it appears (you click Next and Submit). LinkedIn Easy Apply is off unless you turn it on below. It only fills jobs that meet your ATS rule." }),
    h("p", { class: "muted", text: "On a Dice, LinkedIn or Indeed search results page, the same button offers “Send this search to Explore”: the jobs listed there go into Explore without being scored, so your own saved searches feed it. It uses the browser you're already signed into; it never stores passwords or cookies and never signs in for you." }),
    h("h3", { text: "Set up once (Chrome, Edge, Brave or Arc)" }),
    h("ol", { class: "steps" },
      h("li", {}, "Click ", h("button", { class: "secondary small", onclick: showFolder, text: "Show the extension folder" }), " (it opens in Finder)."),
      h("li", { text: "In Chrome, go to chrome://extensions and turn on Developer mode (top right)." }),
      h("li", { text: "Click Load unpacked and choose that chrome-extension folder." }),
      h("li", { text: "Pin it: puzzle-piece icon in the toolbar → pin “Job Hunter: Fill application”." })),
    h("p", { class: "muted", text: "To apply: on the board click Apply… on a job, click the site's Apply button, then the Job Hunter button. Keep this board running (jobhunt ui) while you apply. Safari can't run it." }),
    h("h3", { text: "Your answers for application forms" }),
    h("p", { class: "muted", text: "Filled in only where a form asks. Leave a box empty to answer that question yourself each time." }),
    h("div", { class: "answers" }, r.fields.map((f) => {
      const input = h("input", { type: "text", value: f.value, placeholder: f.hint || "" });
      inputs.set(f.key, input);
      return h("label", {}, h("span", { text: f.label }), input);
    })),
    h("div", { class: "dlg-actions" }, h("button", { class: "primary", onclick: save, text: "Save answers" })),
    ...easyApplySwitch(r.options),
  );
  $("dlg-helper").showModal();
}

async function showResume() {
  const r = await attempt(() => api("resume"));
  if (!r) return;
  const body = $("resume-body");
  const remove = async (skill) => {
    const res = await attempt(() => api("resume/skills/remove", { skill }));
    if (res) { toast(`Removed “${skill}”`); showResume(); }
  };
  body.replaceChildren(
    h("div", { class: "row", style: "display:flex;justify-content:space-between" },
      h("div", {}, h("h2", { text: r.name }), h("div", { class: "muted", text: r.headline })),
      h("button", { class: "ghost close", onclick: () => $("dlg-resume").close(), text: "×" })),
    h("p", { class: "muted", text: `Tailoring only ever uses this resume (${r.path}). To replace it: jobhunt resume <file>` }),
    h("h3", { text: "Skills you added here" }),
    r.added_skills.length
      ? h("div", { class: "kws" }, r.added_skills.map((s) => h("span", { class: "kw tailored" }, s, h("button", { onclick: () => remove(s), text: "remove" }))))
      : h("p", { class: "muted", text: "None yet. Use “+ I have this” on a job's missing keywords." }),
    h("h3", { text: "Experience" }),
    h("ul", { class: "checks" }, r.experience.map((e) => h("li", { text: `${e.title}, ${e.org} (${e.dates})` }))),
    h("h3", { text: "All skills" }),
    h("div", { class: "skill-groups" }, r.skills.map((g) => h("div", { class: "g" }, h("b", { text: g.category || "Skills" }), g.items.join(", ")))),
  );
  $("dlg-resume").showModal();
}

// --- Settings: tabs ------------------------------------------------------------------
const settingsUi = { tab: "search" };
const SETTINGS_TABS = [["search", "Search"], ["rules", "Apply rules"], ["morning", "Morning run"], ["connections", "Connections"], ["answers", "Answers"], ["opt", "OPT"]];
const SETTINGS_RENDER = {};

function statusDot(on, yes, no) {
  return h("span", { class: on ? "conn on" : "conn", text: on ? `● ${yes}` : `○ ${no}` });
}

async function showSettings(tab) {
  if (tab) settingsUi.tab = tab;
  const body = $("settings-body");
  const tabs = h("nav", { class: "tabs", role: "tablist" }, SETTINGS_TABS.map(([key, label]) => h("button", {
    class: key === settingsUi.tab ? "tab on" : "tab", role: "tab", "aria-selected": String(key === settingsUi.tab),
    onclick: () => showSettings(key), text: label,
  })));
  const pane = h("div", { class: "tab-pane" }, h("p", { class: "muted", text: "Loading…" }));
  body.replaceChildren(
    h("div", { class: "row", style: "display:flex;justify-content:space-between" },
      h("h2", { text: "Settings" }),
      h("button", { class: "ghost close", onclick: () => $("dlg-settings").close(), text: "×" })),
    tabs, pane);
  if (!$("dlg-settings").open) $("dlg-settings").showModal();
  const kids = await SETTINGS_RENDER[settingsUi.tab]();
  if (kids) pane.replaceChildren(...[kids].flat().filter(Boolean));
}

function cmdBox(text) {
  return h("div", { class: "cmd" }, h("code", { text }),
    h("button", { class: "ghost small", text: "Copy", onclick: () => copyText(text, "Copied: paste it into Terminal") }));
}

function gmailSection(g) {
  const address = h("input", { type: "email", value: g.address || "", placeholder: "you@gmail.com", autocomplete: "off" });
  const password = h("input", { type: "password", placeholder: g.ready ? "saved (type a new one to replace it)" : "16 letters", autocomplete: "new-password", spellcheck: "false" });
  const save = async () => {
    const r = await attempt(() => api("mail", { address: address.value, app_password: password.value }));
    if (r) { toast("Saved. Click Check now to read your inbox."); showSettings("connections"); }
  };
  const forget = async () => {
    if (!(await confirmBox("Forget the app password?", "Job Hunter stops reading your email. Suggestions already made stay until you answer them. You can also revoke the password at myaccount.google.com/apppasswords.", "Forget it"))) return;
    if (await attempt(() => api("mail/forget", {}))) { toast("Forgotten"); showSettings("connections"); }
  };
  const check = async () => { if (await runTask("mail/check")) $("dlg-settings").close(); };
  return [
    h("h3", { text: "Gmail (read-only)" }),
    h("p", { class: "muted", text: "Reads your inbox to suggest status updates (“#37 Atash: looks like an interview request”) and pulls job links from LinkedIn, Dice and Indeed alert emails into Explore. It opens the mailbox read-only and never sends, moves, marks or deletes anything, and it never changes a job by itself: you accept each suggestion on Today. Only the sender, subject and date of job emails are kept, never their text." }),
    h("div", { class: "conn-row" },
      statusDot(g.ready, `Connected: ${g.address}`, "Not connected"),
      g.last_check && h("span", { class: "muted", text: `Last check ${g.last_check.replace("T", " ").slice(0, 16)}: ${g.last_summary || ""}` })),
    h("ol", { class: "steps" },
      h("li", { text: "Turn on 2-Step Verification for your Google account (needed for app passwords)." }),
      h("li", {}, "Make an app password at ", h("a", { href: "https://myaccount.google.com/apppasswords", target: "_blank", rel: "noopener noreferrer", text: "myaccount.google.com/apppasswords" }), " (name it Job Hunter)."),
      h("li", { text: "Paste it below. It's kept only on this Mac, in ~/JobHunt/mail.json (readable only by you), and never shown again." })),
    h("div", { class: "form-grid" },
      h("label", {}, "Gmail address", address),
      h("label", {}, "App password", password)),
    h("div", { class: "dlg-actions" },
      g.ready && h("button", { class: "ghost", onclick: forget, text: "Forget" }),
      g.ready && h("button", { class: "secondary", onclick: check, text: "Check now" }),
      h("button", { class: "primary", onclick: save, text: "Save" })),
    h("p", { class: "muted", text: "The first check reads the last 14 days; then only new mail, with every morning run and when you click Check now. Only emails that look like they're about your jobs are shown to Claude." }),
  ];
}

// Search and Apply rules write config.yaml (checked first; the old file is kept as .bak).
async function saveSettings(values, done = "Saved") {
  const r = await attempt(() => api("settings", { values }));
  if (!r) return null;
  toast(done);
  await refresh();
  return r;
}
const listText = (xs) => (xs || []).join(", ");
const listOf = (text) => text.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
function field(label, input, hint) {
  return h("label", { class: "set-field" }, h("span", { text: label }), input, hint && h("small", { class: "muted", text: hint }));
}
function checkbox(checked) { return h("input", { type: "checkbox", checked }); }
function numberBox(value, min, max) { return h("input", { type: "number", value, min, max, step: 1 }); }

SETTINGS_RENDER.search = async () => {
  const r = await attempt(() => api("settings"));
  if (!r) return null;
  const v = r.values;
  const terms = h("textarea", { rows: 3, text: (v.search_terms || []).join("\n") });
  const remote = checkbox(v.remote_only);
  const contract = checkbox(v.job_type === "contract");
  const titles = h("input", { type: "text", value: listText(v.exclude_title_words) });
  const companies = h("input", { type: "text", value: listText(v.exclude_companies) });
  const hours = numberBox(v.hours_old, 1, 720);
  const SITE_NAMES = [["indeed", "Indeed"], ["linkedin", "LinkedIn"], ["dice", "Dice"], ["glassdoor", "Glassdoor"]];
  const siteBoxes = SITE_NAMES.map(([key]) => checkbox((v.sites || []).includes(key)));
  const otherSites = (v.sites || []).filter((s) => !SITE_NAMES.some(([key]) => key === s));
  const save = () => saveSettings({
    sites: [...SITE_NAMES.filter((_, i) => siteBoxes[i].checked).map(([key]) => key), ...otherSites],
    search_terms: listOf(terms.value),
    remote_only: remote.checked,
    job_type: contract.checked ? "contract" : (v.job_type === "contract" ? "" : v.job_type),
    exclude_title_words: listOf(titles.value),
    exclude_companies: listOf(companies.value),
    hours_old: hours.value,
  }, "Saved. Your next search uses these.");
  return [
    h("p", { class: "muted", text: `What Find jobs and the morning run look for. Saved to ${r.path} (the old one is kept as config.yaml.bak; your comments stay).` }),
    field("Search terms (one per line)", terms, "Every term is searched in every location."),
    h("p", {}, h("button", { class: "linkish", onclick: () => { $("dlg-settings").close(); openWiden(); }, text: "Widen my search: titles related to these, with how many listings have them" })),
    h("div", { class: "set-row" },
      h("label", { class: "toggle" }, remote, " Remote only (hybrid and on-site are dropped)"),
      h("label", { class: "toggle" }, contract, " Contract only (C2C, W2 contract, 1099, contract-to-hire)")),
    field("Skip titles with these words", titles, "Comma separated, e.g. senior, lead, manager"),
    field("Skip these companies", companies, "Comma separated"),
    field("Only jobs posted in the last (hours)", hours),
    h("div", { class: "set-field" }, h("span", { text: "Job sites" }),
      h("div", { class: "set-row" }, ...SITE_NAMES.map(([, name], i) => h("label", { class: "toggle" }, siteBoxes[i], ` ${name}`))),
      h("small", { class: "muted", text: "LinkedIn is searched without logging in, slowly: at most 8 searches a run (search term \u00d7 location), 50 results each, a few seconds apart. It often says \u201ctoo many requests\u201d (then it stops until the next run) and doesn't filter remote or contract itself, so Job Hunter checks those afterwards. Company career pages are always checked." })),
    h("div", { class: "dlg-actions" }, h("button", { class: "primary", onclick: save, text: "Save" })),
  ];
};

SETTINGS_RENDER.rules = async () => {
  const r = await attempt(() => api("settings"));
  if (!r) return null;
  const v = r.values;
  const minAts = numberBox(v.min_ats_to_apply, 0, 100);
  const required = checkbox(v.apply_on === "required");
  const minFit = numberBox(v.min_fit_to_tailor, 0, 100);
  const pages = numberBox(v.resume_max_pages, 1, 8);
  const modes = [["honest", "Honest", "Tailors the best fits by itself: reorders, trims and rewords only what's on your master resume, then flags anything to check."],
    ["off", "Off", "Never tailors by itself; tailor a job when you ask (Tailor button, jobhunt tailor, or Claude)."]];
  const radios = modes.map(([key]) => h("input", { type: "radio", name: "resume-mode", value: key, checked: v.resume_mode === key }));
  const save = () => saveSettings({
    min_ats_to_apply: minAts.value,
    apply_on: required.checked ? "required" : "all",
    min_fit_to_tailor: minFit.value,
    resume_max_pages: pages.value,
    resume_mode: radios.find((x) => x.checked).value,
  });
  return [
    field("Minimum ATS match to apply (%)", minAts, "Nothing can be marked applied below this, on the board, in the terminal or through Claude. 0 = no rule."),
    h("label", { class: "toggle" }, required, " Count required keywords only (not the nice-to-haves)"),
    field("Tailor a resume for jobs scoring at least", minFit),
    field("Longest tailored resume (pages)", pages, "Contract roles: 3\u20135."),
    h("fieldset", { class: "set-modes" }, h("legend", { text: "Resume tailoring" }),
      modes.map(([key, label, hint], i) => h("label", { class: "set-mode" }, radios[i], h("b", { text: label }), h("span", { class: "muted", text: hint })))),
    h("p", { class: "muted", text: "There is no other mode: tailoring never adds skills, employers, dates or numbers you don't have, and nothing is ever sent or submitted for you." }),
    h("div", { class: "dlg-actions" }, h("button", { class: "primary", onclick: save, text: "Save" })),
  ];
};

SETTINGS_RENDER.morning = async () => {
  const r = await attempt(() => api("settings"));
  if (!r) return null;
  const sch = r.schedule;
  const time = h("input", { type: "time", value: sch.time, "aria-label": "Time" });
  const set = async (on) => {
    const s = await attempt(() => api("daily/schedule", { on, time: time.value }));
    if (!s) return;
    toast(s.on ? `Morning run on: ${s.days} at ${s.time}` : "Morning run off");
    showSettings("morning");
    if (!$("today").hidden) loadToday();
  };
  return [
    h("div", { class: "conn-row" }, statusDot(sch.on, `On: ${sch.days} at ${sch.time}`, "Off")),
    h("p", { class: "muted", text: "Every weekday your Mac refreshes Explore, runs your saved searches, scores new jobs and tailors the best ones (if tailoring is on), checks Gmail if it's connected, then shows a notification. It never applies to anything. If the Mac is asleep then, it runs when it wakes." }),
    field("Time", time),
    h("div", { class: "dlg-actions" },
      sch.on && h("button", { class: "ghost", onclick: () => set(false), text: "Turn off" }),
      h("button", { class: "primary", onclick: () => set(true), text: sch.on ? "Save" : "Turn on" })),
    ...(await alertsSection()),
  ];
};

async function alertsSection() {
  const a = await attempt(() => api("alerts"));
  if (!a) return [];
  const hourBox = (v) => numberBox(v, 0, 23);
  const from = hourBox(a.from), to = hourBox(a.to);
  const set = async (on) => {
    const s = await attempt(() => api("alerts", { on, from: Number(from.value), to: Number(to.value) }));
    if (!s) return;
    toast(s.on ? `Alerts on: weekdays every ${s.every} hours, ${s.from}:00 to ${s.to}:00` : "Alerts off");
    showSettings("morning");
  };
  const remove = async (name) => {
    if (await attempt(() => api("alerts/searches/remove", { name }))) showSettings("morning");
  };
  const when = (t) => (t ? t.replace("T", " ").slice(0, 16) : "not yet");
  return [
    h("h3", { text: "Alerts between runs" }),
    h("div", { class: "conn-row" },
      statusDot(a.on, `On: Mon\u2013Fri every ${a.every} hours, ${a.from}:00 to ${a.to}:00`, "Off"),
      a.last_check && h("span", { class: "muted", text: `Last check ${when(a.last_check)}` })),
    h("p", { class: "muted", text: "A light check: it reads only the company career pages you watch (no job boards, no AI), then shows a notification when new jobs match a saved search (\u201c3 new matches: Stripe, Notion...\u201d). It skips a turn while the morning run is going. Clicking the notification opens Explore with that search if terminal-notifier is installed (brew install terminal-notifier) and the board is running; otherwise the notification says where to look." }),
    h("div", { class: "form-grid" }, field("From hour", from), field("To hour", to)),
    h("h4", { text: "Saved searches" }),
    a.searches.length
      ? h("ul", { class: "alert-list" }, a.searches.map((s) => h("li", {},
        h("b", { text: s.name }), " ",
        h("span", { class: "muted", text: `last check ${when(s.last_check)}${s.last_check ? `, ${s.last_new || 0} new` : ""}` }), " ",
        h("button", { class: "ghost small", onclick: () => remove(s.name), text: "Remove" }))))
      : h("p", { class: "muted", text: "None yet: set filters in Explore, then click Save search for alerts." }),
    h("div", { class: "dlg-actions" },
      a.on && h("button", { class: "ghost", onclick: () => set(false), text: "Turn off alerts" }),
      h("button", { class: "primary", onclick: () => set(true), text: a.on ? "Save hours" : "Turn on alerts" })),
  ];
}

// --- OPT: your dates and jobs, for the unemployment clock on Today (opt.py) ---------------
SETTINGS_RENDER.opt = async () => {
  const c = await attempt(() => api("opt"));
  if (!c) return null;
  const start = h("input", { type: "date", value: c.start || "" });
  const end = h("input", { type: "date", value: c.end || "" });
  const stem = checkbox(Boolean(c.stem));
  const save = async () => { if (await attempt(() => api("opt", { start: start.value, end: end.value, stem: stem.checked }))) { toast(start.value ? "Saved: the clock is on Today" : "OPT clock off"); showSettings("opt"); } };
  const employer = h("input", { type: "text", placeholder: "Employer", "aria-label": "Employer" });
  const jStart = h("input", { type: "date", "aria-label": "Started" });
  const jEnd = h("input", { type: "date", "aria-label": "Ended (empty: still there)" });
  const addJob = async () => { if (await attempt(() => api("opt/jobs", { employer: employer.value, start: jStart.value, end: jEnd.value }))) showSettings("opt"); };
  const change = async (i, body) => { if (await attempt(() => api(`opt/jobs/${i}`, body))) showSettings("opt"); };
  const jobs = (c.jobs || []).map((j, i) => {
    const endBox = h("input", { type: "date", value: j.end || "", "aria-label": `End of ${j.employer}` });
    return h("div", { class: "person" },
      h("span", {}, h("b", { text: j.employer }), h("span", { class: "muted", text: ` · from ${j.start}${j.end ? ` to ${j.end}` : " (still there)"}` })),
      h("span", { class: "t-btns" }, endBox,
        h("button", { class: "ghost small", onclick: () => change(i, { end: endBox.value }), text: "Save end" }),
        h("button", { class: "ghost small", onclick: () => change(i, { remove: true }), text: "Remove" })));
  });
  return [
    h("p", { class: "muted", text: "For F-1 students on post-completion OPT or the STEM extension: Today counts the days you've been without work against the limit (90 days, or 150 in total with STEM OPT) and reminds you to report a new job, or the end of one, within 10 days. It counts by the published rules; your school's DSO has the final word on your case. Kept only on this Mac (~/JobHunt/opt.json)." }),
    h("div", { class: "answers" },
      h("label", {}, h("span", { text: "OPT start (your EAD's start date)" }), start),
      h("label", {}, h("span", { text: "OPT end (EAD end date)" }), end)),
    h("label", { class: "toggle" }, stem, " I'm on the STEM OPT extension (150 days in total; employers must use E-Verify)"),
    h("div", { class: "dlg-actions" }, h("button", { class: "primary", onclick: save, text: "Save" })),
    h("h3", { text: "Jobs on OPT" }),
    h("p", { class: "muted", text: "A day counts as employed only for work of at least 20 hours a week related to your degree. Add each job with its dates; leave the end empty while you're there." }),
    ...jobs,
    h("div", { class: "person" }, employer, jStart, jEnd, h("button", { class: "secondary small", onclick: addJob, text: "Add job" })),
    h("p", { class: "muted" }, "Rules: ", h("a", { href: c.sources ? c.sources.opt : "https://studyinthestates.dhs.gov/", target: "_blank", rel: "noopener noreferrer", text: "Study in the States (OPT)" }), ", ", h("a", { href: c.sources ? c.sources.stem : "https://www.uscis.gov/", target: "_blank", rel: "noopener noreferrer", text: "USCIS (STEM OPT)" }), "."),
  ];
};

SETTINGS_RENDER.answers = async () => {
  const r = await attempt(() => api("answers"));
  if (!r) return null;
  const inputs = new Map();
  const save = async () => {
    const answers = Object.fromEntries([...inputs].map(([k, el]) => [k, el.value]));
    if (await attempt(() => api("answers", { answers }))) toast("Saved your answers");
  };
  return [
    h("p", { class: "muted", text: "The Apply helper fills these in where a form asks. Leave a box empty to answer that question yourself each time. Demographic questions are always left to you." }),
    h("div", { class: "answers" }, r.fields.map((f) => {
      const input = h("input", { type: "text", value: f.value, placeholder: f.hint || "" });
      inputs.set(f.key, input);
      return h("label", {}, h("span", { text: f.label }), input);
    })),
    h("div", { class: "dlg-actions" }, h("button", { class: "primary", onclick: save, text: "Save answers" })),
    ...easyApplySwitch(r.options),
  ];
};

function adzunaSection(az) {
  return [
    h("h3", { text: "Adzuna (optional, for Explore)" }),
    h("div", { class: "conn-row" },
      statusDot(az.ready, `Key saved (ends in ${az.app_id_end}); ${az.calls_left} of ${az.call_limit} calls left`, "No key")),
    h("p", { class: "muted", text: "Your own free Adzuna key adds one broad search to Explore refreshes, within the call budget you set. The key stays in ~/JobHunt/adzuna.json and is never shown again." }),
    h("div", { class: "dlg-actions" }, h("button", { class: "secondary", onclick: adzunaSettings, text: az.ready ? "Change key or budget…" : "Add a key…" })),
  ];
}

async function linkedinSection() {
  const st = await attempt(() => api("contacts"));
  if (!st) return [];
  const file = h("input", { type: "file", accept: ".csv,text/csv" });
  const load = async () => {
    const f = file.files[0];
    if (!f) return toast("Pick Connections.csv first");
    if (/\.zip$/i.test(f.name)) return toast("Open the .zip LinkedIn sent (double-click it), then pick Connections.csv inside");
    if (f.size > 900000) return toast("That file is too big for the page: use the terminal command below");
    const text = await f.text();
    const r = await attempt(() => api("contacts/import", { text }));
    if (r) { toast(r.report); showSettings("connections"); }
  };
  const forget = async () => {
    if (!(await confirmBox("Forget your contacts?", "Removes every imported contact from this Mac. Your LinkedIn account isn't touched.", "Forget them"))) return;
    if (await attempt(() => api("contacts/forget", {}))) { toast("Forgotten"); showSettings("connections"); }
  };
  const days = Math.ceil((new Date(`${st.export_change}T00:00:00`) - new Date()) / 86400000);
  return [
    h("h3", { text: "LinkedIn connections (you download them)" }),
    h("p", { class: "muted", text: "Shows who you know at each company, on Explore cards and Today (“You know 2 here”), and adds the filter “I know someone there”. Referred applicants get interviews far more often than cold applications, so it's worth a look before you apply. Job Hunter never logs in to LinkedIn or looks anyone up: you download your own data from LinkedIn and pick the file here. It stays on this Mac (~/JobHunt/contacts.db) and is never sent to Claude." }),
    h("div", { class: "conn-row" }, statusDot(st.with_company > 0, `${st.contacts.toLocaleString()} contacts (${st.with_company.toLocaleString()} with a company)`, "No contacts yet")),
    days > 0 ? h("p", { class: "warn", text: `Download it soon: several outlets report (LinkedIn hasn't confirmed) that downloads requested from ${st.export_change} may leave out each contact's company and position, which this needs. ${days} day${days === 1 ? "" : "s"} left.` }) : null,
    h("ol", { class: "steps" },
      h("li", {}, "On LinkedIn: Settings, Data privacy, ", h("a", { href: "https://www.linkedin.com/mypreferences/d/download-my-data", target: "_blank", rel: "noopener noreferrer", text: "Get a copy of your data" }), ", pick Connections and request it. LinkedIn emails a link, usually within minutes."),
      h("li", { text: "Download the .zip and double-click it to open it." }),
      h("li", {}, "Pick Connections.csv below (or in Terminal: ", h("code", { text: "jobhunt contacts import ~/Downloads/Connections.csv" }), ").")),
    h("div", { class: "dlg-actions" },
      file,
      st.contacts > 0 && h("button", { class: "ghost", onclick: forget, text: "Forget contacts" }),
      h("button", { class: "primary", onclick: load, text: st.contacts ? "Import again" : "Import" })),
  ];
}

SETTINGS_RENDER.connections = async () => {
  const r = await attempt(() => api("connections"));
  if (!r) return null;
  const c = r.claude;
  return [
    ...(await linkedinSection()),
    ...(await h1bSettings()),
    ...gmailSection(r.gmail),
    h("h3", { text: "Claude (Desktop or Code)" }),
    h("p", { class: "muted", text: "Talk to your board from Claude: “what should I do today?”, “find remote Django contracts in Explore and add the best two”, “tailor #37”, “I had an interview with Atash”. It runs on this Mac only. Claude can't apply or submit anything: you still do that." }),
    h("div", { class: "conn-row" },
      statusDot(c.desktop, "Claude Desktop connected", "Claude Desktop not connected"),
      statusDot(c.code, "Claude Code connected", "Claude Code not connected")),
    c.sdk ? null : h("p", { class: "bad", text: "The MCP package isn't installed. In the job-hunter folder run: pip install -e ." }),
    h("ol", { class: "steps" },
      h("li", {}, "Claude Desktop: in Terminal, run ", cmdBox(c.install), "then quit and reopen Claude Desktop. (Your other Claude servers are kept; the old settings file is saved as .bak.)"),
      h("li", {}, "Claude Code: run this once ", cmdBox(c.code_command))),
    h("p", { class: "muted", text: `Tools Claude gets: ${c.tools.join(", ")}.` }),
    ...adzunaSection(r.adzuna),
  ];
};

// --- wiring --------------------------------------------------------------------------
let lastAdd = { link: "" }; // so a failed add can be retried with the description
let sentHints = new Map(); // job link -> its card's text, when sent from a results page

function openAdd(link = "", text = "", from = "") {
  $("add-link").value = link;
  $("add-text").value = text;
  $("add-from").hidden = !from;
  $("add-from").textContent = from;
  if (!$("dlg-add").open) $("dlg-add").showModal();
}
$("btn-add").addEventListener("click", () => { sentHints = new Map(); openAdd(); });

// Job links in any text: LinkedIn (any of its link shapes) and Dice. Mirrors posting.job_links.
function jobLinks(text) {
  const out = [];
  const re = /https?:\/\/(?:[a-z]+\.)?linkedin\.com\/(?:comm\/)?jobs\/view\/(?:[^\s"'<>/?]*?-)?(\d{6,})|https?:\/\/www\.dice\.com\/job-detail\/[0-9a-f-]{36}/gi;
  for (const m of String(text).matchAll(re)) {
    const url = m[1] ? `https://www.linkedin.com/jobs/view/${m[1]}` : m[0];
    if (!out.includes(url)) out.push(url);
  }
  return out;
}

// Pasting an email (LinkedIn job alert) keeps only its text, so read the links from the
// pasted HTML instead and list them, one per line.
$("add-text").addEventListener("paste", (e) => {
  const html = e.clipboardData && e.clipboardData.getData("text/html");
  const plain = e.clipboardData ? e.clipboardData.getData("text/plain") : "";
  const links = jobLinks(`${html || ""}\n${plain}`);
  if (links.length < 2) return;
  e.preventDefault();
  sentHints = new Map();
  $("add-text").value = links.join("\n");
  $("add-from").hidden = false;
  $("add-from").textContent = `Found ${links.length} job links in what you pasted. Your rules (remote, contract, titles) are checked before anything is scored.`;
});

// The "Send to Job Hunter" bookmark. On a job page it sends that job; on a results page
// (LinkedIn search, a LinkedIn alert email in Gmail, Dice search) it sends every job
// listed there. It only reads the page you're looking at, and it only fills in the form
// here: nothing is added until you press "Add and score".
function sendToJobHunter(origin) {
  const single = /\/jobs\/view\/|\/job-detail\//.test(location.pathname);
  const jobs = new Map();
  const add = (url, el) => {
    if (!jobs.has(url)) jobs.set(url, ((el && el.innerText) || "").replace(/\s+/g, " ").slice(0, 250));
  };
  if (!single) {
    for (const el of document.querySelectorAll("[data-occludable-job-id],[data-job-id]")) {
      const id = el.getAttribute("data-occludable-job-id") || el.getAttribute("data-job-id");
      if (/^\d{6,}$/.test(id || "")) add("https://www.linkedin.com/jobs/view/" + id, el);
    }
    for (const a of document.querySelectorAll("a[href]")) {
      const li = a.href.match(/linkedin\.com\/(?:comm\/)?jobs\/view\/(?:[^/?]*?-)?(\d{6,})/);
      if (li) add("https://www.linkedin.com/jobs/view/" + li[1], a.closest("li") || a);
      const dice = a.href.match(/https:\/\/www\.dice\.com\/job-detail\/[0-9a-f-]{36}/);
      if (dice) add(dice[0], a.closest("li, article, [data-testid]") || a);
    }
  }
  let data;
  if (jobs.size >= 2) {
    data = { t: document.title, jobs: [...jobs].slice(0, 100).map(([u, h]) => ({ u, h })) };
  } else {
    const sel = String(getSelection()).trim();
    data = { u: location.href, t: document.title, x: (sel.length > 200 ? sel : document.body.innerText).slice(0, 12000) };
  }
  const w = window.open(origin + "/#add=" + encodeURIComponent(JSON.stringify(data)), "jobhunt");
  if (!w) alert("Job Hunter: allow pop-ups for this site, then click again.");
}
const BOOKMARKLET = "javascript:" + encodeURIComponent(`(${sendToJobHunter.toString()})(${JSON.stringify(location.origin)})`);
$("bookmarklet").href = BOOKMARKLET;
$("bookmarklet").addEventListener("click", (e) => { e.preventDefault(); toast("Drag the button to your bookmarks bar, then click it on a job page"); });

function takeSentJob() {
  if (!location.hash.startsWith("#add=")) return;
  let sent = null;
  try { sent = JSON.parse(decodeURIComponent(location.hash.slice(5))); } catch { sent = null; }
  history.replaceState(null, "", location.pathname);
  if (!sent || typeof sent !== "object") return;
  const title = String(sent.t || "").slice(0, 200);
  sentHints = new Map();
  if (Array.isArray(sent.jobs)) {
    const links = [];
    for (const j of sent.jobs) {
      const [url] = jobLinks(j && j.u);
      if (url && !links.includes(url)) { links.push(url); sentHints.set(url, String(j.h || "").slice(0, 300)); }
    }
    openAdd("", links.join("\n"), `${links.length} jobs sent from: ${title}. Your rules (remote, contract, titles) are checked before anything is scored; about a minute per 25 jobs.`);
    return;
  }
  const link = /^https?:\/\//.test(sent.u || "") ? String(sent.u) : "";
  openAdd(link, String(sent.x || "").trim(), title ? `Sent from: ${title}` : "");
}
window.addEventListener("hashchange", takeSentJob);
takeSentJob();
$("dlg-add").addEventListener("close", () => {
  if ($("dlg-add").returnValue !== "ok") return;
  const link = $("add-link").value.trim();
  const text = $("add-text").value.trim();
  if (!link && !text) { toast("Paste a job link or a description", true); return; }
  const many = link ? [] : jobLinks(text);
  // Many links (and little else) in the box: add them all.
  if (many.length >= 2 && text.replace(/\s+/g, "").length < many.join("").length * 3) {
    runTask("add", { links: many.map((url) => ({ url, hint: sentHints.get(url) || "" })), source: $("add-from").textContent.startsWith("Found") ? "pasted links" : "sent from a page" });
    return;
  }
  lastAdd = { link };
  runTask("add", { link, text });
});
$("btn-run").addEventListener("click", async () => {
  const ok = await confirmBox("Search for new jobs?", "Searches your job sites with your settings, scores every new job against your resume and tailors the best ones. It takes a few minutes and uses some of your Claude plan.", "Search", "Cancel");
  if (ok) runTask("run");
});
$("btn-resume").addEventListener("click", showResume);
$("btn-helper").addEventListener("click", showHelper);
$("btn-settings").addEventListener("click", () => showSettings());
$("scrim").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("drawer").hidden && !document.querySelector("dialog[open]")) closeDrawer(); });
for (const id of ["q", "f-remote", "f-contract", "f-closed"]) $(id).addEventListener("input", renderBoard);

// --- Explore: many listings, you filter, nothing is scored until you add -------------
const ex = {
  meta: null, items: [], total: 0, facets: null, seq: 0, loading: false,
  sel: { workplace: new Set(), kind: new Set(), level: new Set(), term: new Set(), source: new Set() },
  days: 0, company: "", picked: new Set(), open: new Set(),
};
const DAY_CHOICES = [[0, "Any time"], [1, "24 h"], [3, "3 days"], [7, "7 days"], [14, "14 days"]];
const OPTION_LABELS = {
  workplace: { remote: "Remote", hybrid: "Hybrid", onsite: "On-site", none: "Not stated" },
  kind: { contract: "Contract", fulltime: "Full-time", c2c: "C2C", w2: "W2", c2h: "Contract-to-hire", parttime: "Part-time", internship: "Internship", newgrad: "New grad" },
  level: { junior: "Junior", mid: "Mid", senior: "Senior", lead: "Lead / principal", none: "Not stated" },
};

// --- Today: what to do now, in order -------------------------------------------------
let todayData = null;

async function loadToday() {
  const d = await attempt(() => api("today"));
  if (!d) return;
  todayData = d;
  renderToday();
}

function ago(n) {
  if (n === null || n === undefined) return "";
  return n === 0 ? "posted today" : n === 1 ? "posted yesterday" : `posted ${n} days ago`;
}

function jobLine(i, ...extra) {
  return h("div", { class: "t-main" },
    h("button", { class: "linkish", onclick: () => select(i.id), text: i.title }),
    h("div", { class: "sub", text: [i.company, `#${i.id}`, i.source].filter(Boolean).join(" · ") }),
    h("div", { class: "chips" },
      i.score !== null && i.score !== undefined && h("span", { class: `pill ${i.score >= todayData.min_ats ? "good" : "warn"}`, text: `ATS ${i.score}` }),
      i.fit !== null && i.fit !== undefined && h("span", { class: "pill", text: `Fit ${i.fit}` }),
      i.salary && h("span", { class: "chip", text: i.salary }),
      i.posted_days !== null && i.posted_days !== undefined && h("span", { class: `chip${i.posted_days <= 2 ? " on" : ""}`, text: ago(i.posted_days) }),
      knowChip(i),
      ...(i.flags || []).map((g) => h("span", { class: "chip warn", title: GHOST_HINTS[g] ? `${GHOST_HINTS[g]}. Check the posting is still open before you apply.` : FLAG_HINTS[g] || "", text: g })),
      ...extra));
}

function tSection(title, hint, count, shown, rows, empty) {
  return h("section", { class: "t-sec" },
    h("div", { class: "t-head" },
      h("h2", {}, title, count ? h("span", { class: "count", text: count }) : null),
      hint && h("span", { class: "muted", text: hint })),
    rows.length ? h("div", { class: "t-rows" }, rows) : h("div", { class: "muted t-empty", text: empty }),
    count > shown && h("div", { class: "muted t-more", text: `…and ${count - shown} more on My board` }));
}

async function copyText(text, done = "Copied: paste it into your message") {
  try { await navigator.clipboard.writeText(text); toast(done); }
  catch { toast("Couldn't copy; select the text in the job's notes instead", true); }
}

function mailto(i) {
  const to = encodeURIComponent(i.recruiter_email).replace("%40", "@");
  return `mailto:${to}?subject=${encodeURIComponent(i.draft.subject)}&body=${encodeURIComponent(i.draft.body)}`;
}

async function answerSuggestion(g, action) {
  const r = await attempt(() => api(`suggestions/${g.id}/${action}`, {}));
  if (!r) return;
  if (action === "accept") toast(`#${g.job_id} is now ${g.status.replace("_", " ")}`);
  await refresh();
  loadToday();
}

function renderToday() {
  const d = todayData;
  const busy = state.task && state.task.state === "running";
  const s = d.stats.total;
  const m = d.morning;
  const sch = d.schedule;

  const morning = h("div", { class: "t-morning" },
    h("div", {},
      h("b", { text: sch.on ? `Morning run: ${sch.days} at ${sch.time}` : "Morning run: off" }),
      h("div", { class: "muted", text: m ? `Last run ${m.at.replace("T", " ").slice(0, 16)}: ${m.headline}` : "Not run yet. It refreshes Explore, runs your saved searches, then scores and tailors the best new jobs." })),
    h("div", { class: "t-actions" },
      h("button", { class: "secondary", disabled: busy, onclick: () => runTask("daily/run"), text: "Run it now" }),
      h("button", { class: "ghost", onclick: scheduleDialog, text: sch.on ? "Change…" : "Turn on…" })));

  const statBox = (n, label) => h("div", { class: "stat" }, h("b", { text: n }), h("span", { text: label }));
  const stats = h("div", { class: "t-stats" },
    statBox(s.this_week, "applied this week"),
    statBox(s.waiting, "waiting for an answer"),
    statBox(s.applied ? `${s.rate}%` : "–", `answered (${s.answered} of ${s.applied})`),
    statBox(s.interviews, "interviews"));

  const follow = d.follow_up.map((i) => h("div", { class: "t-row" },
    jobLine(i, h("span", { class: "chip warn", text: `applied ${i.days_waiting} days ago${i.follow_ups ? `, followed up ${i.follow_ups}×` : ""}` })),
    h("div", { class: "t-btns" },
      i.give_up
        ? h("button", { class: "secondary small", onclick: () => setStatus(i.id, "closed"), title: "No answer after two follow-ups", text: "Close it" })
        : i.recruiter_email
          ? h("a", { class: "btn secondary small", href: mailto(i), onclick: () => toast("Your mail app opened a draft. Edit it and press Send yourself, then click I followed up."), text: "Write email" })
          : h("button", { class: "secondary small", onclick: () => copyText(i.draft.body), title: "For LinkedIn, the site's message box or an email", text: "Copy a note" }),
      h("button", { class: "ghost small", onclick: () => followUp(i.id, "done"), text: "I followed up" }),
      h("button", { class: "ghost small", onclick: () => setStatus(i.id, "replied"), text: "They replied" }),
      h("button", { class: "ghost small", onclick: () => followUp(i.id, "snooze"), text: "Wait 3 days" }))));

  const peopleDue = (d.people_due || []).map((e) => {
    const done = async (what) => { if (await attempt(() => api(`outreach/${e.id}/mark`, { what }))) loadToday(); };
    return h("div", { class: "t-row" },
      h("div", { class: "t-main" },
        e.job_id ? h("button", { class: "linkish", onclick: () => select(e.job_id), text: e.name }) : h("b", { text: e.name }),
        h("div", { class: "sub", text: [e.company, `messaged ${e.days} days ago, no reply`].filter(Boolean).join(" · ") })),
      h("div", { class: "t-btns" },
        h("button", { class: "secondary small", onclick: () => copyText(e.draft), title: "One short nudge; after this, Job Hunter stops reminding you", text: "Copy a nudge" }),
        h("button", { class: "ghost small", onclick: () => done("nudged"), text: "I followed up" }),
        h("button", { class: "ghost small", onclick: () => done("replied"), text: "They replied" }),
        h("button", { class: "ghost small", onclick: () => done("closed"), text: "Stop" })));
  });

  const ready = d.ready.map((i) => h("div", { class: "t-row" },
    jobLine(i),
    h("div", { class: "t-btns" },
      h("button", { class: "primary small", disabled: busy, onclick: () => startApply(i), text: "Apply…" }),
      h("button", { class: "ghost small", onclick: () => select(i.id), text: "Details" }))));

  const almost = d.almost.map((i) => h("div", { class: "t-row" },
    jobLine(i, h("span", { class: "chip", text: `needs ${d.min_ats}` })),
    h("div", { class: "t-btns" },
      i.retailor.length > 0 && h("button", { class: "secondary small", disabled: busy, onclick: () => runTask(`jobs/${i.id}/tailor`), text: "Re-tailor" }),
      h("button", { class: "ghost small", onclick: () => select(i.id), text: "Details" }),
      h("button", { class: "ghost small", onclick: () => setStatus(i.id, "not_interested"), text: "Skip" })),
    h("div", { class: "t-gaps" },
      i.retailor.length > 0 && h("div", {}, h("b", { text: "On your resume, re-tailor to include: " }), i.retailor.join(", ")),
      i.missing.length > 0 && h("div", {}, h("b", { text: "Not on your resume: " }), i.missing.join(", "), h("span", { class: "muted", text: " (add one only if you've really used it)" })))));

  const tailor = d.tailor.map((i) => h("div", { class: "t-row" },
    jobLine(i),
    h("div", { class: "t-btns" },
      h("button", { class: "secondary small", disabled: busy, onclick: () => runTask(`jobs/${i.id}/tailor`), text: "Tailor" }),
      h("button", { class: "ghost small", onclick: () => select(i.id), text: "Details" }),
      h("button", { class: "ghost small", onclick: () => setStatus(i.id, "not_interested"), text: "Skip" }))));

  const suggestions = (d.suggestions || []).map((g) => h("div", { class: "t-row" },
    h("div", { class: "t-main" },
      g.job_id ? h("a", { class: "linkish", href: "#", onclick: (ev) => { ev.preventDefault(); select(g.job_id); }, text: g.text }) : h("b", { text: g.text }),
      h("div", { class: "sub", text: [`“${g.subject}”`, g.sender, g.reason].filter(Boolean).join(" · ") })),
    h("div", { class: "t-btns" },
      g.can_accept && h("button", { class: "primary small", onclick: () => answerSuggestion(g, "accept"), text: `Accept: ${g.status.replace("_", " ")}` }),
      h("button", { class: "ghost small", onclick: () => answerSuggestion(g, "dismiss"), text: "Dismiss" }))));

  const e = d.explore;
  const exploreRows = e.top.map((l) => h("div", { class: "t-row" },
    h("div", { class: "t-main" },
      h("a", { class: "linkish", href: l.url, target: "_blank", rel: "noopener noreferrer", text: l.title }),
      h("div", { class: "sub", text: [l.company, l.salary, l.posted && `posted ${l.posted}`].filter(Boolean).join(" · ") })),
    h("div", { class: "t-btns" },
      h("button", { class: "secondary small", disabled: busy, onclick: () => addListings([l.id]), text: "Add" }))));

  const working = d.stats.sources.length > 0 && h("section", { class: "t-sec" },
    h("div", { class: "t-head" }, h("h2", { text: "What's working" }), h("span", { class: "muted", text: "answers per source, so you know where to spend your time" })),
    h("table", { class: "t-table" },
      h("thead", {}, h("tr", {}, ["Source", "Applied", "Answered", "Rate", "Interviews"].map((c) => h("th", { text: c })))),
      h("tbody", {}, d.stats.sources.map((r) => h("tr", {},
        h("td", { text: r.source }), h("td", { text: r.applied }), h("td", { text: r.answered }),
        h("td", { text: `${r.rate}%` }), h("td", { text: r.interviews }))))));

  const nothing = !d.counts.follow_up && !d.counts.ready && !d.counts.almost && !d.counts.tailor;
  put($("today"),
    h("div", { class: "t-top" }, morning, stats),
    optCard(d.opt),
    weekCard(d.week),
    suggestions.length > 0 && tSection("Suggested updates", "from your email: nothing changes until you accept", suggestions.length, suggestions.length, suggestions, ""),
    tSection("Follow up", "no answer 5 working days after you applied", d.counts.follow_up, d.follow_up.length, follow, "No follow-ups due."),
    peopleDue.length > 0 && tSection("Nudge once", `no reply a week after you messaged them; one nudge, then let it go`, peopleDue.length, peopleDue.length, peopleDue, ""),
    tSection("Apply now", `meet your ${d.min_ats}% rule, newest postings first: contract roles fill fast`, d.counts.ready, d.ready.length, ready, "Nothing ready. Check the jobs below."),
    tSection("Almost there", `within 10 points of ${d.min_ats}%`, d.counts.almost, d.almost.length, almost, "None."),
    tSection("Good fits, not tailored yet", "", d.counts.tailor, d.tailor.length, tailor, "None."),
    h("section", { class: "t-sec" },
      h("div", { class: "t-head" },
        h("h2", {}, "New in Explore", e.new ? h("span", { class: "count", text: e.new }) : null),
        h("span", { class: "muted", text: `remote, contract, open to the US, not on your board · ${e.matching} in all` })),
      exploreRows.length ? h("div", { class: "t-rows" }, exploreRows) : h("div", { class: "muted t-empty", text: e.last ? "Nothing new since yesterday." : "Explore hasn't been refreshed yet." }),
      h("button", { class: "ghost small", onclick: () => showView("explore"), text: "Open Explore →" })),
    working,
    nothing && !e.new && h("p", { class: "muted", text: "All clear. Run the morning run or add jobs from Explore." }),
  );
}

// The week's plan on Today: written once a week, then plan against actual.
const DAY_NAMES = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };
const weekUi = { editing: false };

function weekForm(w) {
  const start = w.plan || w.last_plan || { applications: "", messages: "", days: [], time: "", first: "" };
  const apps = h("input", { type: "number", min: 0, max: 100, value: start.applications, placeholder: "10" });
  const msgs = h("input", { type: "number", min: 0, max: 50, value: start.messages, placeholder: "3" });
  const days = new Set(start.days);
  const dayBtns = Object.entries(DAY_NAMES).map(([k, label]) => {
    const b = h("button", { type: "button", class: days.has(k) ? "chip on" : "chip", "aria-pressed": String(days.has(k)), text: label });
    b.onclick = () => { days.has(k) ? days.delete(k) : days.add(k); b.className = days.has(k) ? "chip on" : "chip"; b.setAttribute("aria-pressed", String(days.has(k))); };
    return b;
  });
  const time = h("input", { type: "text", value: start.time, placeholder: "9\u201311 am", maxlength: 40 });
  const first = h("input", { type: "text", value: start.first, placeholder: "Tailor and send the 3 jobs in Apply now", maxlength: 200 });
  const save = async () => {
    const r = await attempt(() => api("week", { applications: apps.value, messages: msgs.value, days: [...days], time: time.value, first: first.value }));
    if (r) { weekUi.editing = false; toast("Planned. Today shows how the week goes."); loadToday(); }
  };
  const skip = async () => { if (await attempt(() => api("week/skip", {}))) { weekUi.editing = false; loadToday(); } };
  return h("div", { class: "week-form" },
    h("div", { class: "form-grid" },
      h("label", {}, "Applications to send", apps),
      h("label", {}, "People to message", msgs)),
    h("div", { class: "set-field" }, h("span", { text: "Days you'll search" }), h("div", { class: "week-days" }, dayBtns)),
    h("div", { class: "form-grid" },
      h("label", {}, "At what time", time),
      h("label", {}, "First thing you'll do", first)),
    h("div", { class: "dlg-actions" },
      w.ask ? h("button", { class: "ghost", onclick: skip, text: "Not this week" })
        : h("button", { class: "ghost", onclick: () => { weekUi.editing = false; renderToday(); }, text: "Cancel" }),
      h("button", { class: "primary", onclick: save, text: "Save plan" })));
}

function weekMeter(label, got, goal, pace) {
  if (!goal) return null;
  const pct = (n) => Math.min(100, Math.round((100 * n) / goal));
  const note = got >= goal ? "done" : got >= pace ? "on pace" : `${pace - got} behind your pace`;
  return h("div", { class: "week-meter" },
    h("div", {}, h("b", { text: `${got} of ${goal}` }), ` ${label} \u00b7 `, h("span", { class: "muted", text: note })),
    h("div", { class: "meter" }, h("div", { style: `width:${pct(got)}%` }),
      pace > 0 && pace < goal && h("div", { class: "mark", title: "Where you'd be if you spread the plan over your days", style: `left:${pct(pace)}%` })));
}

function weekCard(w) {
  if (!w) return null;
  const head = (sub, ...btns) => h("div", { class: "t-head" }, h("h2", { text: "This week's plan" }),
    sub && h("span", { class: "muted", text: sub }), ...btns);
  const why = h("p", { class: "muted small-print" }, "In a ",
    h("a", { href: w.evidence, target: "_blank", rel: "noopener noreferrer", text: "randomized trial" }),
    ", job seekers who wrote down when they'd search and how many applications they'd send applied about 15% more and got more offers. Counts come from your board (the day you mark a job applied) and the messages you log.");
  const last = w.past[0];
  const lastLine = last && h("p", { class: "muted", text: `Week of ${shortDay(last.week)}: ${last.actual.applications} of ${last.plan.applications} applications, ${last.actual.messages} of ${last.plan.messages} messages${last.actual.interviews ? `, ${last.actual.interviews} interview${last.actual.interviews === 1 ? "" : "s"}` : ""}.` });
  if (w.skipped && !weekUi.editing) {
    return h("section", { class: "t-sec week" },
      head("no plan this week", h("button", { class: "ghost small", onclick: () => { weekUi.editing = true; renderToday(); }, text: "Plan it anyway" })));
  }
  if (w.ask || weekUi.editing) {
    return h("section", { class: "t-sec week" },
      head(w.ask ? "a few lines, once a week: when you'll search and how much" : "change it"),
      lastLine, weekForm(w), why);
  }
  const p = w.plan;
  const a = w.actual;
  const when = `${p.days.map((d) => DAY_NAMES[d]).join(", ")}${p.time ? `, ${p.time}` : ""}`;
  const history = w.past.length > 1 && h("details", {},
    h("summary", { class: "muted", text: "Plan against actual, past weeks" }),
    h("table", { class: "t-table" },
      h("thead", {}, h("tr", {}, ["Week of", "Applications", "Messages", "Interviews"].map((c) => h("th", { text: c })))),
      h("tbody", {}, w.past.map((r) => h("tr", {},
        h("td", { text: shortDay(r.week) }),
        h("td", { text: `${r.actual.applications} of ${r.plan.applications}` }),
        h("td", { text: `${r.actual.messages} of ${r.plan.messages}` }),
        h("td", { text: r.actual.interviews })))),
    h("p", { class: "muted small-print", text: "A few weeks of numbers say little: use them to adjust your plan, not to judge yourself." })));
  return h("section", { class: "t-sec week" },
    head(w.search_today ? `today is a search day: ${p.time || "as planned"}` : `next: ${when}`,
      h("button", { class: "ghost small", onclick: () => { weekUi.editing = true; renderToday(); }, text: "Change" })),
    weekMeter("applications", a.applications, p.applications, w.pace.applications),
    weekMeter("people messaged", a.messages, p.messages, w.pace.messages),
    a.interviews > 0 && h("div", { text: `${a.interviews} interview${a.interviews === 1 ? "" : "s"} this week` }),
    h("div", { class: "muted", text: `Search days: ${when}` }),
    p.first && h("div", {}, h("span", { class: "muted", text: "First: " }), p.first),
    history);
}

// The OPT clock on Today: days without work used against the limit, and reports due.
function optCard(c) {
  if (!c) return null;
  const mark = async (r) => { if (await attempt(() => api(`opt/jobs/${r.job}`, { [r.mark]: true }))) loadToday(); };
  const headline = !c.started ? `OPT starts ${shortDay(c.start)}: the clock begins then.`
    : c.over ? `Your OPT ended ${shortDay(c.end)}.`
      : `${c.used} of ${c.limit} unemployment days used · ${c.left} left`;
  const sub = !c.started || c.over ? "" : c.working_now ? "You're working: the clock is paused."
    : c.runs_out ? `Without work, you'd reach ${c.limit} days on ${shortDay(c.runs_out)}. Talk to your DSO well before then.` : `You've reached the ${c.limit}-day limit: talk to your DSO now.`;
  return h("section", { class: `t-sec opt ${c.started && !c.over ? c.level : ""}` },
    h("div", { class: "t-head" }, h("h2", { text: c.stem ? "STEM OPT clock" : "OPT clock" }),
      h("button", { class: "ghost small", onclick: () => showSettings("opt"), text: "Dates and jobs…" })),
    h("div", {}, h("b", { text: headline }), sub && h("div", { class: "muted", text: sub })),
    c.started && !c.over && h("div", { class: "meter" }, h("div", { style: `width:${Math.min(100, Math.round((100 * c.used) / c.limit))}%` })),
    ...(c.reports || []).map((r) => h("div", { class: "t-row" },
      h("div", { class: "t-main" }, h("b", { text: `Report that you ${r.what} at ${r.employer}` }),
        h("div", { class: `sub${r.late ? " warn" : ""}`, text: r.late ? `It was due ${shortDay(r.by)} (10 days after ${shortDay(r.day)}): report it now` : `By ${shortDay(r.by)}: through your school's DSO or the SEVP Portal` })),
      h("div", { class: "t-btns" }, h("button", { class: "ghost small", onclick: () => mark(r), text: "I reported it" })))));
}

async function scheduleDialog() {
  const sch = todayData.schedule;
  const input = h("input", { type: "time", value: sch.time, "aria-label": "Time" });
  const body = $("helper-body");
  const save = async (on) => {
    const r = await attempt(() => api("daily/schedule", { on, time: input.value }));
    if (!r) return;
    $("dlg-helper").close();
    toast(r.on ? `Morning run on: ${r.days} at ${r.time}` : "Morning run off");
    loadToday();
  };
  put(body,
    h("div", { class: "row", style: "display:flex;justify-content:space-between" },
      h("h2", { text: "Morning run" }),
      h("button", { class: "ghost close", onclick: () => $("dlg-helper").close(), text: "×" })),
    h("p", { class: "muted", text: "Every weekday your Mac refreshes Explore (free job sites), runs your saved searches, scores new jobs and tailors the best ones with Claude, then shows a notification: how many are ready to apply and how many follow-ups are due. It never applies to anything. If the Mac is asleep at that time, it runs when it wakes." }),
    h("label", {}, "Time ", input),
    h("p", { class: "muted", text: "It uses some of your Claude plan each morning, about the same as clicking Find jobs. The board doesn't need to be open." }),
    h("div", { class: "dlg-actions" },
      sch.on && h("button", { class: "ghost", onclick: () => save(false), text: "Turn off" }),
      h("button", { class: "primary", onclick: () => save(true), text: sch.on ? "Save" : "Turn on" })));
  $("dlg-helper").showModal();
}

const VIEWS = ["today", "board", "explore", "posts"];
function showView(name) {
  if (!VIEWS.includes(name)) name = "today";
  for (const v of VIEWS) {
    $(v).hidden = v !== name;
    $(`v-${v}`).classList.toggle("on", v === name);
    $(`v-${v}`).setAttribute("aria-pressed", String(v === name));
  }
  $("board-filters").hidden = name !== "board";
  if (name !== "board") closeDrawer();
  if (name === "explore") loadExplore();
  if (name === "today") loadToday();
  if (name === "posts") loadPosts();
  sessionStorage.setItem("jobhunt-view", name);
}

// Explore asks the server for 50 listings at a time: search, filters, counts and sorting
// all happen there, so it stays fast with tens of thousands of listings.
async function loadExplore() {
  const d = await attempt(() => api("explore"));
  if (!d) return;
  ex.meta = d;
  const sort = $("ex-sort");
  sort.querySelector('option[value="match"]').disabled = !d.has_resume;
  if (!savedFilters().sort) sort.value = d.has_resume ? "match" : "newest";
  if (sort.value === "match" && !d.has_resume) sort.value = "newest";
  $("ex-co-manage").textContent = `Companies (${(d.companies_watched || 0).toLocaleString()})`;
  renderAdzuna();
  searchExplore(true);
}

function filterBody() {
  const list = (name) => [...ex.sel[name]];
  return {
    q: $("ex-q").value, location: $("ex-loc").value, us: $("ex-us").checked,
    workplace: list("workplace"), kind: list("kind"), level: list("level"), term: list("term"), source: list("source"),
    days: ex.days, pay: $("ex-pay").checked, software: $("ex-soft").checked,
    hide_excluded: $("ex-rules").checked, hide_board: $("ex-hide-board").checked,
    hide_agency: $("ex-hide-agency").checked, hide_ghost: $("ex-hide-ghost").checked,
    hide_no_sponsor: $("ex-hide-nosponsor").checked, sponsors: $("ex-sponsors").checked,
    know_someone: $("ex-know").checked, has_h1b: $("ex-h1b").checked,
    company: ex.company || $("ex-company").value, hide_companies: $("ex-hide-co").value,
    sort: $("ex-sort").value,
  };
}

async function searchExplore(reset) {
  if (!reset && (ex.loading || ex.items.length >= ex.total)) return;
  const seq = ++ex.seq;
  ex.loading = true;
  $("ex-list").classList.toggle("loading", reset);
  saveFilters();
  const body = { ...filterBody(), offset: reset ? 0 : ex.items.length, limit: 50 };
  const r = await attempt(() => api("explore/search", body));
  if (seq !== ex.seq) return; // a newer search has started
  ex.loading = false;
  $("ex-list").classList.remove("loading");
  if (!r) return;
  ex.items = reset ? r.items : ex.items.concat(r.items);
  ex.total = r.total;
  ex.facets = r.facets;
  if (reset) $("ex-list").scrollTop = 0;
  renderExploreSide();
  renderExplore();
}

let searchTimer = null;
function searchSoon() { // typing: wait until a pause (300 ms)
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => searchExplore(true), 300);
}

function ageDays(l) {
  const day = l.posted || l.found;
  if (!day) return null;
  return Math.max(0, Math.round((Date.now() - new Date(`${day}T12:00:00`)) / 86400000));
}

function ageText(l) {
  const n = ageDays(l);
  if (n === null) return "";
  return n === 0 ? "today" : n === 1 ? "1 day ago" : `${n} days ago`;
}

function optionBoxes(box, name, labels, counts) {
  const set = ex.sel[name];
  const keys = Object.keys(labels).filter((k) => (counts[k] || 0) > 0 || set.has(k));
  box.replaceChildren(...keys.map((k) => {
    const input = h("input", { type: "checkbox" });
    input.checked = set.has(k);
    input.addEventListener("change", () => { if (input.checked) set.add(k); else set.delete(k); searchExplore(true); });
    return h("label", { class: "toggle" }, input, labels[k], h("span", { class: "n muted", text: (counts[k] || 0).toLocaleString() }));
  }));
  if (!keys.length) box.replaceChildren(h("span", { class: "muted", text: "none" }));
}

function renderExploreSide() {
  const f = ex.facets;
  const d = ex.meta;
  if (!f || !d) return;
  optionBoxes($("ex-workplace"), "workplace", OPTION_LABELS.workplace, f.workplace);
  optionBoxes($("ex-kind"), "kind", OPTION_LABELS.kind, f.kind);
  optionBoxes($("ex-level"), "level", OPTION_LABELS.level, f.level);
  const termLabels = Object.fromEntries(Object.keys(f.term || {}).map((t) => [t, t.replace(/^(\w)(\w*)-(\d+)$/, (_, a, b, y) => `${a.toUpperCase()}${b} ${y}`)]));
  optionBoxes($("ex-term"), "term", termLabels, f.term || {});
  const sourceLabels = Object.fromEntries(Object.keys({ ...d.sources, ...f.source }).map((k) => [k, d.sources[k] || k]));
  optionBoxes($("ex-sources"), "source", sourceLabels, f.source);
  $("ex-days").replaceChildren(...DAY_CHOICES.map(([n, label]) => h("button", {
    class: ex.days === n ? "on" : "", text: `${label} · ${(f.days[String(n)] || 0).toLocaleString()}`,
    onclick: () => { ex.days = n; searchExplore(true); },
  })));
  for (const k of ["us", "pay", "software", "hide_excluded", "hide_board", "hide_agency", "hide_ghost", "hide_no_sponsor", "sponsors", "know_someone", "has_h1b"]) $(`n-${k}`).textContent = (f[k] || 0).toLocaleString();
  $("ex-top-co").replaceChildren(...f.company.map(([name, n]) => h("button", {
    class: ex.company === name ? "on" : "", text: `${name} · ${n}`,
    onclick: () => { ex.company = ex.company === name ? "" : name; $("ex-company").value = ""; searchExplore(true); },
  })));
}

function renderAdzuna() {
  const d = ex.meta;
  const az = d.adzuna;
  $("ex-az-wrap").hidden = !az.ready;
  $("ex-az").disabled = az.calls_left <= 0;
  if (az.calls_left <= 0) $("ex-az").checked = false;
  $("ex-az-text").textContent = az.calls_left > 0
    ? `Use Adzuna this time (${d.adzuna_per_refresh} of ${az.calls_left} calls left)`
    : "Adzuna: no calls left";
  $("ex-az-settings").textContent = az.ready ? "Adzuna key…" : "Add Adzuna key…";
}

function exploreRow(l) {
  const box = h("input", { type: "checkbox", "aria-label": `Pick ${l.title}` });
  box.checked = ex.picked.has(l.id);
  box.disabled = Boolean(l.job_id);
  box.addEventListener("change", () => {
    if (box.checked) ex.picked.add(l.id); else ex.picked.delete(l.id);
    updateAddButton();
  });
  const where = OPTION_LABELS.workplace[l.workplace];
  const row = h("div", { class: `ex-row${l.job_id ? " on-board" : ""}` },
    box,
    h("div", {},
      h("a", { class: "t", href: l.url, target: "_blank", rel: "noopener noreferrer", text: l.title }),
      h("div", { class: "sub", text: [l.company, l.location].filter(Boolean).join(" · ") }),
      h("div", { class: "chips" },
        l.match !== null && l.match !== undefined && h("span", { class: "chip match", title: "How much of your resume's skills and title words this listing mentions (no AI)", text: `${l.match}% match` }),
        where && l.workplace && h("span", { class: `chip${l.workplace === "remote" ? " on" : ""}`, text: where }),
        ...(l.kinds || []).map((k) => h("span", { class: `chip${k === "contract" ? " on" : ""}`, text: OPTION_LABELS.kind[k] || k })),
        ...(l.terms || []).map((t) => h("span", { class: "chip", text: t.replace(/^(\w)(\w*)-(\d+)$/, (_, a, b, y) => `${a.toUpperCase()}${b} ${y}`) })),
        l.level && h("span", { class: "chip", text: OPTION_LABELS.level[l.level] }),
        l.salary && h("span", { class: "chip", text: l.salary }),
        l.search && h("span", { class: "chip", text: `search: ${l.search}` }),
        l.excluded && h("span", { class: "chip warn", title: "Your excluded titles/companies in Settings", text: `excluded: ${l.excluded}` }),
        l.agency && h("span", { class: "chip", title: `Looks like a staffing agency: ${l.agency}`, text: "Agency" }),
        ...(l.ghost || []).map((g) => h("span", { class: "chip warn", title: GHOST_HINTS[g] || "", text: g })),
        knowChip(l),
        h1bChip(l),
        ...(l.visa || []).map((v) => h("span", { class: v === "sponsors" ? "chip good" : "chip warn", title: `${FLAG_HINTS[VISA_LABELS[v]]} The posting says: ${l.visa_note}`, text: VISA_LABELS[v] })),
      )),
    h("div", { class: "side" },
      h("span", { text: `${ageText(l)} · ${ex.meta.sources[l.source] || l.source}` }),
      l.job_id
        ? h("button", { class: "ghost small", onclick: () => { showView("board"); select(l.job_id); }, text: `On board #${l.job_id}` })
        : h("button", { class: "secondary small", onclick: () => addListings([l.id]), text: "Add" }),
      l.text_len > 0 && h("button", { class: "ghost small", onclick: () => toggleText(l, row), text: ex.open.has(l.id) ? "Hide text" : "Preview" })),
  );
  if (ex.open.has(l.id)) showText(l, row);
  return row;
}

async function showText(l, row) {
  const d = await attempt(() => api(`explore/${l.id}`));
  if (d && ex.open.has(l.id)) row.append(h("div", { class: "pre", text: d.description || "(no text)" }));
}

function toggleText(l, row) {
  if (ex.open.has(l.id)) ex.open.delete(l.id); else ex.open.add(l.id);
  row.replaceWith(exploreRow(l));
}

function updateAddButton() {
  const n = ex.picked.size;
  $("ex-add").disabled = n === 0;
  $("ex-add").textContent = n ? `Add ${n} selected` : "Add selected";
}

// --- Explore filters: nothing is on until you pick it; your picks are remembered --------
// "You know 2": the people from your LinkedIn connections at this company.
// "H-1B: 41 LCAs": the company's latest-year government records (h1b.py), if imported.
function h1bChip(item) {
  const r = item.h1b;
  if (!r) return null;
  const parts = [r.lca && `${r.lca.toLocaleString()} LCA${r.lca === 1 ? "" : "s"}`, r.new_ok && `${r.new_ok.toLocaleString()} new approved`].filter(Boolean);
  return h("span", { class: "chip", title: "From the Labor Department's LCA files and USCIS's Employer Data Hub you imported (latest year), matched by company name. Not a promise that this role sponsors: open the job for the details.", text: `H-1B: ${parts.join(", ")}` });
}

function knowChip(item) {
  if (!item.contacts || !item.contacts.length) return null;
  const n = item.contacts_n || item.contacts.length;
  const names = item.contacts.map((p) => (p.position ? `${p.name} (${p.position})` : p.name)).join(", ");
  const more = n > item.contacts.length ? ` and ${n - item.contacts.length} more` : "";
  return h("span", { class: "chip good", title: `From your LinkedIn connections: ${names}${more}. By the company they listed when you downloaded the file; check they still work there before you ask.`, text: n === 1 ? `You know ${item.contacts[0].name}` : `You know ${n} here` });
}

const VISA_LABELS = { "no-sponsor": "No sponsorship", citizens: "US citizens only", clearance: "Clearance", sponsors: "Mentions sponsorship" };
const FLAG_HINTS = {
  "No sponsorship": "The posting says it can't sponsor a visa (now or later).",
  "US citizens only": "The posting says the job is for US citizens (or citizens and green card holders) only.",
  Clearance: "The posting asks for a security clearance, which needs US citizenship.",
  "Mentions sponsorship": "The posting says it sponsors visas or that sponsorship is available; not a promise for every role or candidate.",
};
const GHOST_HINTS = {
  Reposted: "The same company and title came back after being gone, or it is on several of the company's own boards",
  Old: "Posted more than 45 days ago, or open in Explore that long",
  "Possibly evergreen": "A standing ad (talent pool, general application) rather than one opening",
};
const FILTER_BOXES = ["ex-us", "ex-pay", "ex-soft", "ex-rules", "ex-hide-board", "ex-hide-agency", "ex-hide-ghost", "ex-hide-nosponsor", "ex-sponsors", "ex-know", "ex-h1b"];
const FILTER_TEXTS = ["ex-q", "ex-loc", "ex-company", "ex-hide-co"];
const FILTER_KEY = "jobhunt-explore-filters-v2";

function savedFilters() {
  try { return JSON.parse(localStorage.getItem(FILTER_KEY) || "{}"); } catch { return {}; }
}

function pageState() {
  return {
    boxes: Object.fromEntries(FILTER_BOXES.map((id) => [id, $(id).checked])),
    texts: Object.fromEntries(FILTER_TEXTS.map((id) => [id, $(id).value])),
    sel: Object.fromEntries(Object.entries(ex.sel).map(([k, v]) => [k, [...v]])),
    days: ex.days, company: ex.company, sort: $("ex-sort").value, side: !$("ex-side").hidden,
  };
}

function saveFilters() {
  localStorage.setItem(FILTER_KEY, JSON.stringify(pageState()));
}

function restoreFilters(state) {
  const f = state || savedFilters();
  for (const set of Object.values(ex.sel)) set.clear();
  for (const id of FILTER_BOXES) $(id).checked = Boolean((f.boxes || {})[id]);
  for (const id of FILTER_TEXTS) $(id).value = (f.texts || {})[id] || "";
  for (const [k, set] of Object.entries(ex.sel)) for (const v of (f.sel || {})[k] || []) set.add(v);
  ex.days = f.days || 0;
  ex.company = f.company || "";
  if (f.sort) $("ex-sort").value = f.sort;
  $("ex-side").hidden = f.side === false;
}

function activeFilters() {
  let n = FILTER_BOXES.filter((id) => $(id).checked).length;
  n += FILTER_TEXTS.filter((id) => $(id).value.trim()).length;
  n += Object.values(ex.sel).filter((s) => s.size).length;
  if (ex.days) n++;
  if (ex.company) n++;
  return n;
}

function clearFilters() {
  for (const id of FILTER_BOXES) $(id).checked = false;
  for (const id of FILTER_TEXTS) $(id).value = "";
  for (const set of Object.values(ex.sel)) set.clear();
  ex.days = 0;
  ex.company = "";
  searchExplore(true);
}

function renderExplore() {
  const d = ex.meta;
  const n = activeFilters();
  $("ex-filters").textContent = n ? `Filters (${n})` : "Filters";
  $("ex-filters").setAttribute("aria-expanded", String(!$("ex-side").hidden));
  if (!d) return;
  $("ex-count").textContent = `${ex.total.toLocaleString()} of ${d.count.toLocaleString()} listings`;
  $("ex-last").textContent = d.last ? `· refreshed ${d.last.at.replace("T", " ").slice(0, 16)}` : "· never refreshed";
  const list = $("ex-list");
  if (!d.count) {
    list.replaceChildren(h("div", { class: "ex-empty" },
      h("p", { text: "No listings yet. Click Refresh listings: it reads several job sites and company career pages (a few minutes, no AI)." })));
  } else if (!ex.items.length) {
    list.replaceChildren(h("div", { class: "ex-empty" },
      h("p", { text: "Nothing matches these filters." }),
      h("button", { class: "secondary small", onclick: clearFilters, text: "Clear all filters" })));
  } else {
    const more = ex.items.length < ex.total;
    put(list, ex.items.map(exploreRow),
      more && h("button", { class: "ghost ex-more", onclick: () => searchExplore(false), text: `Load ${Math.min(50, ex.total - ex.items.length)} more (${(ex.total - ex.items.length).toLocaleString()} left)` }));
  }
  updateAddButton();
}

async function addListings(ids) {
  if (ids.length > 1) {
    const ok = await confirmBox(`Add ${ids.length} jobs to your board?`,
      "Each one is read in full and scored against your resume, which uses some of your Claude plan (about the same as adding them one by one).",
      "Add and score", "Cancel");
    if (!ok) return;
  }
  await runTask("explore/add", { ids });
  for (const id of ids) ex.picked.delete(id);
  updateAddButton();
}

async function adzunaSettings() {
  const az = await attempt(() => api("adzuna"));
  if (!az) return;
  $("az-id").value = "";
  $("az-key").value = "";
  $("az-id").placeholder = az.ready ? `saved (ends in ${az.app_id_end})` : "";
  $("az-key").placeholder = az.ready ? "saved (leave empty to keep)" : "";
  $("az-limit").value = az.call_limit;
  $("az-status").textContent = az.ready ? `Used ${az.calls_used} of ${az.call_limit} calls.` : "No key saved yet.";
  $("az-forget").hidden = !az.ready;
  $("dlg-adzuna").returnValue = "";
  $("dlg-adzuna").showModal();
}

$("dlg-adzuna").addEventListener("close", async () => {
  const v = $("dlg-adzuna").returnValue;
  if (v !== "ok" && v !== "forget") return;
  const body = v === "forget" ? { forget: true } : { app_id: $("az-id").value, app_key: $("az-key").value, call_limit: $("az-limit").value };
  $("az-key").value = "";
  const r = await attempt(() => api("adzuna", body));
  if (r) { toast(v === "forget" ? "Adzuna key removed" : r.ready ? "Adzuna key saved on this Mac" : "Saved"); loadExplore(); }
  if ($("dlg-settings").open && settingsUi.tab === "connections") showSettings("connections");
});

// --- company career pages -------------------------------------------------------------
const VIA = { config: "in config.yaml", you: "added by you", link: "found from a link", name: "found by name", crawl: "found in Common Crawl", list: "from a list you imported" };
let companies = null;

async function loadCompanies() {
  const d = await attempt(() => api("companies"));
  if (!d) return;
  companies = d;
  const inactive = d.companies.length - d.active;
  $("co-summary").textContent = [
    `${d.active.toLocaleString()} active`,
    inactive && `${inactive} inactive (3 failed runs in a row)`,
    d.queued && `${d.queued.toLocaleString()} found in Common Crawl, waiting to be checked`,
    d.last_seed && `Common Crawl last looked ${d.last_seed.replace("T", " ").slice(0, 16)}`,
  ].filter(Boolean).join(" · ");
  renderCompanies();
}

function renderCompanies() {
  const d = companies;
  if (!d) return;
  const q = $("co-search").value.trim().toLowerCase();
  const rows = d.companies.filter((c) => !q || `${c.name} ${c.slug} ${c.portal_name}`.toLowerCase().includes(q));
  const list = $("co-list");
  if (!rows.length) {
    list.replaceChildren(h("p", { class: "muted", text: d.companies.length ? "No company matches that." : "None yet. Refresh Explore or click Find more to look for some, or add one above." }));
    return;
  }
  const shown = rows.slice(0, 300);
  list.replaceChildren(...shown.map((c) => h("div", { class: "co-row" },
    h("div", { class: "co-name" },
      h("b", { text: c.name }),
      c.status !== "active" && h("span", { class: "chip warn", text: "inactive" }),
      h("div", { class: "muted", text: [
        `${c.portal_name}: ${c.slug}`,
        VIA[c.via] || c.via,
        c.checked ? `checked ${c.checked.replace("T", " ").slice(0, 16)}` : "not checked yet",
        c.jobs === null || c.jobs === undefined ? (c.checked ? "couldn't read last time" : "") : `${c.jobs} jobs found`,
      ].filter(Boolean).join(" · ") })),
    c.via === "config"
      ? h("span", { class: "muted", text: "edit config.yaml" })
      : h("button", { class: "ghost small", onclick: () => removeCompany(c), text: "Remove" }),
  )), rows.length > shown.length ? h("p", { class: "muted", text: `…and ${rows.length - shown.length} more: search to narrow it down.` }) : "");
}

async function removeCompany(c) {
  const r = await attempt(() => api("companies", { portal: c.portal, slug: c.slug }, "DELETE"));
  if (r) { toast(`${c.name} removed (it won't be added back automatically)`); loadCompanies(); loadExplore(); }
}

$("ex-co-manage").addEventListener("click", () => { $("co-status").textContent = ""; loadCompanies(); $("dlg-companies").showModal(); });
$("co-close").addEventListener("click", () => $("dlg-companies").close());
$("co-search").addEventListener("input", renderCompanies);
$("co-seed").addEventListener("click", async () => {
  $("co-status").textContent = "Starting…";
  const t = await runTask("companies/seed", { crawls: 1, pages: 1, check: 200 });
  if (!t) $("co-status").textContent = "";
});
$("co-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const url = $("co-text").value.trim();
  if (!url) return;
  $("co-status").textContent = "Looking (a few seconds)…";
  const t = await runTask("companies", { url });
  if (!t) $("co-status").textContent = "";
  else $("co-text").value = "";
});

$("v-today").addEventListener("click", () => showView("today"));
$("v-board").addEventListener("click", () => showView("board"));
$("v-explore").addEventListener("click", () => showView("explore"));
$("v-posts").addEventListener("click", () => showView("posts"));
$("ex-refresh").addEventListener("click", () => runTask("explore/refresh", {
  adzuna: $("ex-az").checked, indeed: $("ex-indeed").checked, linkedin: $("ex-linkedin").checked,
}).then(() => { $("ex-az").checked = false; $("ex-linkedin").checked = false; }));
$("ex-add").addEventListener("click", () => addListings([...ex.picked]));
$("ex-az-settings").addEventListener("click", adzunaSettings);
for (const id of FILTER_TEXTS) $(id).addEventListener("input", () => { if (id === "ex-company") ex.company = ""; searchSoon(); });
for (const id of FILTER_BOXES) $(id).addEventListener("change", () => searchExplore(true));
$("ex-sort").addEventListener("change", () => searchExplore(true));
$("ex-list").addEventListener("scroll", () => { // near the bottom: the next 50
  const l = $("ex-list");
  if (l.scrollTop + l.clientHeight > l.scrollHeight - 400) searchExplore(false);
});
$("ex-clear").addEventListener("click", clearFilters);
$("ex-widen").addEventListener("click", () => openWiden());

// Alerts: save what's on screen; a notification's link (#alert=<name>) opens it again.
async function saveAlertSearch() {
  const name = window.prompt("Name this search (a notification tells you about new matches for it):", $("ex-q").value.trim() || "My search");
  if (!name || !name.trim()) return;
  const r = await attempt(() => api("alerts/searches", { name: name.trim(), filters: filterBody(), page: pageState() }));
  if (!r) return;
  toast(r.on ? `Saved "${name.trim()}": new matches will show up as notifications` : `Saved "${name.trim()}". Turn alerts on in Settings, Morning run`);
}
$("ex-alert").addEventListener("click", saveAlertSearch);

async function takeAlertLink() {
  if (!location.hash.startsWith("#alert=")) return;
  let name = "";
  try { name = decodeURIComponent(location.hash.slice(7)); } catch { name = ""; }
  history.replaceState(null, "", location.pathname);
  if (!name) return;
  const r = await attempt(() => api(`alerts/searches/${encodeURIComponent(name)}`));
  if (!r) return;
  restoreFilters(r.page);
  saveFilters();
  toast(`Explore: ${r.name}`);
  if ($("explore").hidden) showView("explore"); else searchExplore(true);
}
window.addEventListener("hashchange", takeAlertLink);
$("ex-filters").addEventListener("click", () => { $("ex-side").hidden = !$("ex-side").hidden; saveFilters(); renderExplore(); });
restoreFilters();
takeAlertLink();

refresh();
showView(sessionStorage.getItem("jobhunt-view") || "today");
