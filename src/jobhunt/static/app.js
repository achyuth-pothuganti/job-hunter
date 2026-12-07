"use strict";
// Job Hunter board. All job text is inserted with textContent, never as HTML.

const KEY = document.querySelector('meta[name="jobhunt-key"]').content;

const COLUMNS = [
  { id: "review", name: "To review", hint: "scored, not tailored", statuses: ["new", "scored"], drop: "scored" },
  { id: "ready", name: "Ready", hint: "resume tailored", statuses: ["ready"], drop: "ready" },
  { id: "applied", name: "Applied", hint: "you submitted", statuses: ["applied"], drop: "applied" },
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

// --- API -----------------------------------------------------------------------------
async function api(path, body) {
  const opts = { headers: { "X-Jobhunt-Key": KEY } };
  if (body !== undefined) {
    opts.method = "POST";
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
  // When a task finishes, refresh the open drawer and say so once.
  if (state.task && state.task.state !== "running" && lastTaskSeen === state.task.id) {
    lastTaskSeen = null;
    const r = state.task.result || {};
    if (state.task.state === "done") toast(`${state.task.label}: done`);
    if (r.job_id) select(r.job_id);
    else if (state.selected) select(state.selected);
  }
  if (running) lastTaskSeen = state.task.id;
}

// --- header bits ---------------------------------------------------------------------
function renderRules() {
  const s = state.settings;
  if (!s) return;
  const rules = $("rules");
  rules.replaceChildren(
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
  box.replaceChildren(
    t.state === "running" ? h("div", { class: "spinner" }) : h("span", { text: t.state === "done" ? "✓" : "!" }),
    h("div", {}, h("b", { text: t.label }), h("div", { class: "muted", text: t.state === "running" ? "working…" : `${t.state}${cost}` })),
    msgs,
    t.state === "error" && t.label === "Add a job" && lastAdd.link && h("button", { class: "secondary small", onclick: () => openAdd(lastAdd.link, "", "Paste the job description below (open the job, select all of its description, copy), then press Add and score."), text: "Paste description" }),
    t.state !== "running" && h("button", { class: "ghost small", onclick: () => { box.hidden = true; state.task = null; }, text: "Dismiss" }),
  );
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
      h("span", { class: "right", text: j.applied ? `applied ${j.applied}` : j.site || "" })),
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
}

// --- drawer --------------------------------------------------------------------------
async function select(id) {
  state.selected = id;
  const d = await attempt(() => api(`jobs/${id}`));
  if (!d) return;
  renderDrawer(d);
  renderBoard();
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
    ),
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

  $("drawer").replaceChildren(head, h("div", { class: "d-body" }, scores, keywords, checks, contact, notes, texts));
  $("drawer").hidden = false;
  $("scrim").hidden = false;
}

// --- actions -------------------------------------------------------------------------
async function runTask(path, body = {}) {
  const t = await attempt(() => api(path, body));
  if (t) { state.task = t; lastTaskSeen = t.id; renderTask(); schedulePoll(); }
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
    h("p", { class: "muted", text: "A Chrome button that fills a job application for you: your contact details, the answers below and the tailored resume for that job. It never presses Submit and skips demographic questions; you check the form and submit. It works on Dice, Greenhouse, Lever, Ashby, Workday and most company forms. It only fills jobs that meet your ATS rule." }),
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
$("scrim").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("drawer").hidden && !document.querySelector("dialog[open]")) closeDrawer(); });
for (const id of ["q", "f-remote", "f-contract", "f-closed"]) $(id).addEventListener("input", renderBoard);

refresh();
