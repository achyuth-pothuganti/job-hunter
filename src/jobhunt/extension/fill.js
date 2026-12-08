// Job Hunter: fills the application form on this page (and only when you click the button).
// It fills contact details, your saved answers and the tailored resume, highlights what it
// filled, and never presses Next or Submit. Demographic (EEO) questions are always left to you.
// In Dice Easy Apply and Workday applications (workday.js) it fills each step as it appears;
// you click Next/Submit. LinkedIn Easy Apply is filled only if you turned that on in the
// board's Settings: LinkedIn doesn't allow extensions that automate its site.
// On a Dice, LinkedIn or Indeed results page it offers to send that search to Explore.
// Elsewhere on LinkedIn (the feed, a post) it saves the one hiring post you pick (posts.js).
// It never reads or stores passwords or cookies and never signs in for you.
(() => {
  const BLUE = "2px solid #3b82f6";
  const ORANGE = "2px solid #f59e0b";
  const isTop = window === window.top;
  const host = location.hostname.replace(/^www\./, "");
  const path = location.pathname;
  if (window.__jobhuntStop) window.__jobhuntStop(); // a step watcher from an earlier click

  // --- reading the form ----------------------------------------------------------------
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && (r.width > 0 || r.height > 0 || el.type === "file");
  };
  const textOf = (el) => (el ? (el.innerText || el.textContent || "") : "").replace(/\s+/g, " ").trim();
  function describe(el) {
    const parts = [];
    if (el.labels) for (const l of el.labels) parts.push(textOf(l));
    const by = el.getAttribute("aria-labelledby");
    if (by) for (const id of by.split(/\s+/)) parts.push(textOf(document.getElementById(id)));
    parts.push(el.getAttribute("aria-label"), el.placeholder, el.name, el.id, el.getAttribute("autocomplete"),
      el.getAttribute("data-automation-id"));
    if (!parts.some((p) => p && p.length > 2)) {
      const box = el.closest("label, fieldset, [role=group], .field, .form-group, li, div");
      if (box) parts.push(textOf(box).slice(0, 200));
    }
    return parts.filter(Boolean).join(" | ").toLowerCase();
  }
  const SKIP = /gender|race|ethnic|veteran|disabilit|hispanic|latino|pronoun|sexual|orientation|password|captcha|search|coupon|promo/;
  const EXCLUDE_NAME = /company|employer|user ?name|reference|school|university|file|manager|recruiter|referr|emergency|contact person/;

  // [answer key, test on the field's description]; earlier rules win.
  const RULES = [
    ["email", (d, el) => el.type === "email" || /e-?mail/.test(d)],
    ["phone", (d, el) => (el.type === "tel" || /phone|mobile|cell/.test(d)) && !/extension|country.?(phone.?)?code|device|phone.?type/.test(d)],
    ["first_name", (d) => /first.?name|given.?name|fname/.test(d)],
    ["last_name", (d) => /last.?name|surname|family.?name|lname/.test(d)],
    ["linkedin", (d) => /linked.?in/.test(d)],
    ["github", (d) => /github/.test(d)],
    ["website", (d) => /website|portfolio|personal (site|url|page)/.test(d)],
    ["full_name", (d) => /full.?name|legal name|your name|candidate name|^name\b|\bname\s*\*?$/.test(d) && !EXCLUDE_NAME.test(d)],
    ["need_sponsorship", (d) => /sponsor/.test(d)],
    ["authorized_us", (d) => /authori[sz]ed to work|legally (authori|eligible|able)|eligible to work|right to work/.test(d)],
    ["work_authorization", (d) => /work authori[sz]ation|visa (status|type)|immigration status|citizenship status/.test(d)],
    ["relocate", (d) => /relocat/.test(d)],
    ["notice", (d) => /notice period|start date|available to start|earliest start|when can you start|availability/.test(d)],
    ["employment_types", (d) => /employment type|tax term|engagement type|c2c|corp.to.corp|w-?2|1099/.test(d)],
    ["hourly_rate", (d) => /hourly|bill rate|pay rate|\brate\b/.test(d)],
    ["salary", (d) => /salary|compensation|pay expectation|desired pay|expected pay/.test(d)],
    ["years_experience", (d) => /(total|overall|professional) (years of )?experience|years of (professional )?experience\s*\*?\??\s*$|how many years of experience do you have/.test(d)],
    ["zip", (d) => /zip|postal/.test(d)],
    ["city", (d) => /\bcity\b|\btown\b/.test(d)],
    ["state", (d) => /\bstate\b|province/.test(d) && !/statement/.test(d)],
    ["country", (d) => /country/.test(d)],
    ["location", (d) => /location|current address|where.*(live|located|based)/.test(d)],
  ];
  const YES_NO = new Set(["authorized_us", "need_sponsorship", "relocate"]);

  function valueFor(key, data) {
    const p = data.profile || {};
    const a = data.answers || {};
    if (key === "location") return p.location || [a.city, a.state].filter(Boolean).join(", ");
    if (key === "salary") return a.salary;
    if (key === "github") return a.github || p.github;
    return p[key] !== undefined && p[key] !== "" ? p[key] : a[key];
  }

  // --- writing (works with React/Angular forms too) ---------------------------------------
  function setValue(el, value) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : el.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, value);
    for (const t of ["input", "change", "blur"]) el.dispatchEvent(new Event(t, { bubbles: true }));
  }
  function pickOption(select, answer) {
    const want = String(answer).toLowerCase();
    const opts = [...select.options].filter((o) => o.value !== "" && !/select|choose|--/.test(o.text.toLowerCase()));
    const hit = opts.find((o) => o.text.trim().toLowerCase() === want)
      || opts.find((o) => o.text.toLowerCase().startsWith(want))
      || (want.length > 2 && opts.find((o) => o.text.toLowerCase().includes(want)));
    if (!hit) return false;
    setValue(select, hit.value);
    return true;
  }
  function attachResume(input, file) {
    const bytes = Uint8Array.from(atob(file.base64), (c) => c.charCodeAt(0));
    const dt = new DataTransfer();
    dt.items.add(new File([bytes], file.name, { type: file.type }));
    input.files = dt.files;
    for (const t of ["input", "change"]) input.dispatchEvent(new Event(t, { bubbles: true }));
    return input.files.length === 1;
  }

  // --- where the form is: an Easy Apply window, a dialog, or the page ---------------------
  const WD = window.JobHuntWorkday;
  const onWorkday = Boolean(WD && WD.isWorkday(host));
  const EASY_APPLY = ".jobs-easy-apply-modal, [data-test-modal-id='easy-apply-modal'], .jobs-easy-apply-content";
  function formRoot() {
    const li = [...document.querySelectorAll(EASY_APPLY)].find(visible);
    if (li) return { root: li, flow: "LinkedIn Easy Apply" };
    if (host.endsWith("dice.com") && /\/(job-applications|apply)\b/.test(path)) return { root: document.body, flow: "Dice Easy Apply" };
    if (onWorkday) return { root: document.body, flow: "Workday" };
    const dlg = [...document.querySelectorAll("[role=dialog], dialog[open]")].find(
      (d) => visible(d) && d.querySelector("input:not([type=hidden]), select, textarea"));
    return { root: dlg || document.body, flow: "" };
  }
  const formFields = (root, flow) => [...root.querySelectorAll("input, textarea, select")].filter(
    // Easy Apply hides its resume upload box behind a button: still fill it.
    (el) => !el.disabled && !el.readOnly && el.type !== "hidden" && el.type !== "password" && (visible(el) || (flow && el.type === "file")),
  );
  const stepKey = (root, flow) => formFields(root, flow).map((el) => `${el.name}|${el.id}|${el.type}`).join(",");

  function fillForm(data, root = document.body, flow = "", { resumeDone = false } = {}) {
    const done = [];
    let resumeAttached = false;
    const fields = formFields(root, flow);
    // Resume upload.
    const files = fields.filter((el) => el.type === "file");
    const resumeInput = files.find((el) => /resume|cv\b|curriculum/.test(describe(el)) && !/cover/.test(describe(el)))
      || files.find((el) => !/cover|photo|image|transcript/.test(describe(el)));
    if (resumeInput && data.resume && resumeInput.files.length === 0 && !resumeDone) {
      try { resumeAttached = attachResume(resumeInput, data.resume); } catch { resumeAttached = false; }
      if (resumeAttached) { resumeInput.style.outline = BLUE; done.push("resume"); }
    }
    // Text boxes and dropdowns.
    for (const el of fields) {
      if (el.type === "file" || el.type === "checkbox" || el.type === "radio") continue;
      const d = describe(el);
      if (!d || SKIP.test(d)) continue;
      if (el.tagName !== "SELECT" && el.value.trim()) continue; // already filled: leave it
      const rule = RULES.find(([, test]) => test(d, el));
      if (!rule) continue;
      const value = valueFor(rule[0], data);
      if (!value) continue;
      const ok = el.tagName === "SELECT"
        ? (el.selectedIndex <= 0 || !el.value) && pickOption(el, value)
        : (setValue(el, value), true);
      if (ok) { el.style.outline = BLUE; done.push(rule[0]); }
    }
    // Yes/No radio questions (authorized, sponsorship, relocate).
    const groups = new Map();
    for (const r of fields.filter((el) => el.type === "radio" && el.name)) {
      if (!groups.has(r.name)) groups.set(r.name, []);
      groups.get(r.name).push(r);
    }
    for (const radios of groups.values()) {
      if (radios.some((r) => r.checked)) continue;
      const box = radios[0].closest("fieldset, [role=radiogroup], [role=group], .field, .form-group, li") || radios[0].parentElement;
      const question = textOf(box).toLowerCase();
      if (SKIP.test(question)) continue;
      const rule = RULES.find(([key, test]) => YES_NO.has(key) && test(question, radios[0]));
      const answer = rule && String(valueFor(rule[0], data) || "").toLowerCase();
      if (!answer) continue;
      const choice = radios.find((r) => describe(r).split(" | ").some((t) => t.trim().startsWith(answer)));
      if (choice) { choice.click(); choice.style.outline = BLUE; done.push(rule[0]); }
    }
    // Required questions still empty: orange, for you to answer.
    let open = 0;
    for (const el of fields) {
      const required = el.required || el.getAttribute("aria-required") === "true";
      const empty = el.type === "file" ? el.files.length === 0 : el.type === "radio" || el.type === "checkbox" ? false : !String(el.value || "").trim();
      if (required && empty) { el.style.outline = ORANGE; open += 1; }
    }
    return { count: done.length, resumeAttached, hasResumeInput: Boolean(resumeInput), open };
  }

  // --- the panel -------------------------------------------------------------------------
  function panel() {
    document.getElementById("jobhunt-fill-panel")?.remove();
    const host = document.createElement("div");
    host.id = "jobhunt-fill-panel";
    host.style.cssText = "position:fixed;top:12px;right:12px;z-index:2147483647;";
    const root = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = `
      .p{font:13px/1.45 -apple-system,system-ui,sans-serif;width:340px;background:#fff;color:#1f2330;
        border:1px solid #d7dbe6;border-radius:12px;box-shadow:0 8px 30px rgba(0,0,0,.18);padding:14px 16px}
      b.t{font-size:14px} .m{color:#5b6275;margin:6px 0} .ok{color:#1a7f37} .warn{color:#b45309} .bad{color:#b91c1c}
      button{font:inherit;border-radius:8px;border:1px solid #c9cede;background:#f4f6fb;padding:6px 10px;cursor:pointer;margin:8px 6px 0 0}
      button.pri{background:#3b5bdb;color:#fff;border-color:#3b5bdb} select{font:inherit;width:100%;margin-top:6px;padding:4px}
      .x{float:right;border:0;background:none;font-size:18px;margin:0;padding:0 2px;line-height:1}`;
    const box = document.createElement("div");
    box.className = "p";
    root.append(style, box);
    document.documentElement.append(host);
    return box;
  }
  const el = (tag, props = {}, ...kids) => {
    const n = document.createElement(tag);
    Object.assign(n, props);
    n.append(...kids.filter(Boolean));
    return n;
  };
  const add = (parent, ...kids) => parent.append(...kids.filter(Boolean)); // skips empty items
  const ask = (msg) => new Promise((resolve) => chrome.runtime.sendMessage(msg, resolve));

  function jobPicker(data, onPick) {
    if (!data.jobs || !data.jobs.length) return null;
    const sel = el("select", {});
    sel.append(el("option", { value: "", textContent: "Pick the job you're applying for…" }));
    for (const j of data.jobs) sel.append(el("option", { value: String(j.id), textContent: j.label, selected: data.job && j.id === data.job.id }));
    sel.addEventListener("change", () => sel.value && onPick(sel.value));
    return sel;
  }

  async function run(jobId) {
    const reply = await ask({ type: "data", jobId });
    const { root, flow } = formRoot();
    const fieldCount = root.querySelectorAll("input:not([type=hidden]), textarea, select").length;
    if (!reply || !reply.ok) {
      if (isTop) { const p = panel(); add(p, el("b", { className: "t", textContent: "Job Hunter" }), el("div", { className: "m bad", textContent: reply ? reply.error : "No answer from the extension." })); }
      return;
    }
    const data = reply.data;
    if (/(^|\.)linkedin\.com$/.test(host) && !data.linkedin_easy_apply) {
      // Off by default: LinkedIn restricts accounts for extensions that automate its site.
      if (!isTop) return;
      const p = panel();
      add(p, el("button", { className: "x", textContent: "×", onclick: () => p.getRootNode().host.remove() }),
        el("b", { className: "t", textContent: "Job Hunter" }),
        el("div", { className: "m warn", textContent: "Not filled: LinkedIn doesn't allow extensions that fill its forms, and it can restrict your account. Apply on the company's own site instead (look the company up in Explore): Job Hunter fills those, and they get more replies. You can turn LinkedIn Easy Apply filling on in the board's Settings → Answers." }));
      return;
    }
    if (fieldCount < 2 && !(flow === "Workday" && isTop)) {
      // No form in this frame. The top page says so, unless a form inside a frame answers.
      if (!isTop) return;
      setTimeout(() => {
        if (window.__jobhuntFrameFilled) return;
        const p = panel();
        add(p, el("button", { className: "x", textContent: "×", onclick: () => p.getRootNode().host.remove() }),
          el("b", { className: "t", textContent: "Job Hunter" }),
          el("div", { className: "m", textContent: "No application form on this page yet. Click the site's Apply button first, then click the Job Hunter button again." }));
      }, 1500);
      return;
    }
    if (!isTop) window.top.postMessage({ jobhunt: "filled" }, "*");
    const p = panel();
    const close = el("button", { className: "x", textContent: "×", onclick: () => p.getRootNode().host.remove() });
    add(p, close, el("b", { className: "t", textContent: "Job Hunter" }));
    if (data.needs_pick || !data.job) {
      add(p, el("div", { className: "m", textContent: "Which job is this application for?" }), jobPicker(data, run));
      return;
    }
    add(p, el("div", { className: "m", textContent: data.job.label }));
    if (data.blocked) {
      add(p, el("div", { className: "m bad", textContent: `Not filled: ${data.blocked}` }), jobPicker(data, run));
      return;
    }
    if (flow === "Workday") {
      if (!isTop) return;
      workdayRun(data, p);
      return;
    }
    const r = fillForm(data, root, flow);
    const stepLine = el("div", { className: "m ok", textContent: flow ? `${flow}: this step is filled. Check it, then click Next (or Review / Submit) yourself; the next step is filled when it appears.` : "" });
    add(p, 
      flow ? stepLine : null,
      el("div", { className: "m ok", textContent: `Filled ${r.count} field${r.count === 1 ? "" : "s"} (outlined blue).` }),
      el("div", { className: r.resumeAttached ? "m ok" : "m warn", textContent: r.resumeAttached
        ? `Resume attached: ${data.resume.name}`
        : r.hasResumeInput ? `Attach the resume yourself: ${data.resume.name} (Show resume in Finder on the board).`
          : "No resume upload on this step; it may come on the next page (click the button again there)." }),
      r.open ? el("div", { className: "m warn", textContent: `${r.open} required question${r.open === 1 ? "" : "s"} still empty (outlined orange): answer ${r.open === 1 ? "it" : "them"} yourself.` }) : null,
      el("div", { className: "m", textContent: "Check every field, then press the site's Submit button yourself. Demographic questions are always left to you." }),
    );
    markButtons(p, data);
    if (flow) watchSteps(root, flow, data, stepLine);
  }

  function markButtons(p, data) {
    const mark = el("button", { className: "pri", textContent: "I submitted it: mark Applied" });
    mark.addEventListener("click", async () => {
      mark.disabled = true;
      const res = await ask({ type: "applied", jobId: data.job.id });
      mark.replaceWith(el("div", { className: res && res.ok ? "m ok" : "m bad", textContent: res && res.ok ? `Marked #${data.job.id} applied on your board ✓` : `Couldn't mark it: ${res ? res.error : "no answer"}` }));
    });
    const again = el("button", { textContent: "Fill again", onclick: () => run(data.job.id) });
    add(p, mark, again, el("div", { className: "m", textContent: "Wrong job?" }), jobPicker(data, run));
  }

  // Calls onChange (debounced) when the page changes, for up to 20 minutes or until the next
  // click on the Job Hunter button. onChange returns false to stop watching.
  function watch(target, onChange) {
    let timer = null;
    const observer = new MutationObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(() => { if (onChange() === false) stop(); }, 700);
    });
    const stop = () => { observer.disconnect(); clearTimeout(timer); clearTimeout(giveUp); window.__jobhuntStop = null; };
    const giveUp = setTimeout(stop, 20 * 60 * 1000);
    observer.observe(target, { childList: true, subtree: true });
    window.__jobhuntStop = stop;
  }

  // Easy Apply shows one step at a time. When the fields change (you clicked Next), fill the
  // new step the same way. It only fills: it never clicks Next, Review or Submit.
  function watchSteps(root, flow, data, line) {
    let last = stepKey(root, flow);
    let step = 1;
    watch(root === document.body ? document.body : root.parentElement || root, () => {
      if (!root.isConnected || (root !== document.body && !visible(root))) {
        line.textContent = `${flow} closed. If you submitted it, click “I submitted it” below.`;
        return false;
      }
      const key = stepKey(root, flow);
      if (key === last) return true;
      last = key;
      step += 1;
      const r = fillForm(data, root, flow);
      line.textContent = `Step ${step}: filled ${r.count} field${r.count === 1 ? "" : "s"}`
        + (r.resumeAttached ? ", resume attached" : "")
        + (r.open ? `; ${r.open} required question${r.open === 1 ? "" : "s"} for you (orange)` : "")
        + ". Check it, then click Next or Submit yourself.";
      return true;
    });
  }

  // --- Workday: one step at a time, its own dropdowns (workday.js) ------------------------
  const WORKDAY_SAY = {
    start: "Pick how to apply yourself (Apply Manually, or Autofill with Resume). Job Hunter fills each step once the form appears.",
    signin: "Sign in or create your Workday account yourself: Job Hunter never touches passwords. It fills each step once the form appears.",
    eeo: "Left to you on purpose: demographic, veteran and disability questions, and any signature. Answer them, then click Next yourself.",
    review: "Check every answer, then click Submit yourself. Afterwards, click “I submitted it” below.",
    none: "Waiting for the application form. It is filled step by step as it appears.",
  };
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

  async function workdayStep(data) {
    const at = WD.where();
    if (WORKDAY_SAY[at.kind]) return { cls: at.kind === "review" || at.kind === "eeo" ? "m warn" : "m", text: `${at.title}: ${WORKDAY_SAY[at.kind]}` };
    const already = WD.resumeUploaded();
    const r = fillForm(data, document.body, "Workday", { resumeDone: already });
    const dd = await WD.fillDropdowns(document.body, { describe, rules: RULES, valueFor, skip: SKIP, data, blue: BLUE, orange: ORANGE });
    const count = r.count + dd.done.length;
    const open = r.open + dd.open;
    let text = `${at.title}: filled ${plural(count, "field")} (blue)`;
    if (r.resumeAttached) text += `, resume attached (${data.resume.name})`;
    else if (already && r.hasResumeInput) text += `; a resume is already uploaded: make sure it is ${data.resume.name}`;
    else if (r.hasResumeInput) text += `; attach ${data.resume.name} yourself`;
    if (open) text += `; ${plural(open, "required question")} for you (orange)`;
    return { cls: open ? "m warn" : "m ok", text: `${text}. Check it, then click Next (Save and Continue) yourself.` };
  }

  function workdayRun(data, p) {
    const line = el("div", { className: "m", textContent: "Reading this Workday step…" });
    add(p, line, el("div", { className: "m", textContent: "Workday: each step is filled as it appears. You check it and click Next, and at the end Submit, yourself. Voluntary Disclosures and Self Identify are always left to you." }));
    markButtons(p, data);
    const key = () => {
      const at = WD.where();
      const lists = [...document.querySelectorAll("button[aria-haspopup=listbox]")].filter(visible).map((b) => b.id).join(",");
      return `${at.kind}|${at.title}|${stepKey(document.body, "Workday")}|${lists}`;
    };
    let last = "";
    let busy = false;
    const step = async () => {
      busy = true;
      try {
        last = key();
        const r = await workdayStep(data);
        line.className = r.cls;
        line.textContent = r.text;
      } catch (err) {
        line.className = "m bad";
        line.textContent = `Couldn't fill this step: ${err.message}`;
      } finally {
        last = key(); // what filling opened or revealed doesn't count as a new step
        busy = false;
      }
    };
    step();
    watch(document.body, () => {
      if (!busy && key() !== last) step();
      return true;
    });
  }

  // --- results pages: send your search to Explore ------------------------------------------
  const SEARCHES = [
    { site: "LinkedIn", on: () => host.endsWith("linkedin.com") && /^\/jobs\/(search|collections)/.test(path),
      link: 'a[href*="/jobs/view/"]', card: "li, .job-card-container, [data-job-id], .base-card", query: "keywords",
      company: ".artdeco-entity-lockup__subtitle, .job-card-container__primary-description, .base-search-card__subtitle",
      location: ".artdeco-entity-lockup__caption, .job-card-container__metadata-item, .job-search-card__location",
      salary: ".job-card-container__metadata-item--salary, .job-search-card__salary-info" },
    { site: "Dice", on: () => host.endsWith("dice.com") && /^\/jobs/.test(path),
      link: 'a[href*="/job-detail/"]', card: "[data-testid*='card'], dhi-search-card, .card, article, li", query: "q",
      company: "[data-cy='search-result-company-name'], a[href*='/company-profile/'], [data-testid*='company']",
      location: "[data-cy='search-result-location'], [data-testid*='location']",
      salary: "[data-cy='search-result-salary'], [data-testid*='salary']" },
    { site: "Indeed", on: () => host.endsWith("indeed.com") && /^\/(jobs|q-)/.test(path),
      link: "a[data-jk], a[href*='jk=']", card: ".job_seen_beacon, .cardOutline, td.resultContent, li", query: "q",
      company: "[data-testid='company-name'], .companyName", location: "[data-testid='text-location'], .companyLocation",
      salary: "[data-testid='attribute_snippet_testid'], .salary-snippet-container" },
  ];
  const searchPage = () => SEARCHES.find((s) => s.on());

  function cardsOn(page) {
    const out = new Map();
    for (const a of document.querySelectorAll(page.link)) {
      const url = page.site === "Indeed" && a.dataset.jk ? `https://www.indeed.com/viewjob?jk=${a.dataset.jk}` : a.href;
      const card = a.closest(page.card) || a.parentElement;
      const pick = (sel) => textOf(card && card.querySelector(sel)).slice(0, 160);
      const title = (textOf(a.querySelector("[title], span[aria-hidden=true], strong")) || textOf(a) || a.getAttribute("aria-label") || "")
        .replace(/\s+with verification$/i, "").slice(0, 200);
      if (!title || out.has(url)) continue;
      out.set(url, { url, title, company: pick(page.company), location: pick(page.location), salary: pick(page.salary),
        card: (card ? card.innerText || "" : "").replace(/\s+/g, " ").slice(0, 800) });
    }
    return [...out.values()];
  }

  function searchPanel(page) {
    const p = panel();
    const items = cardsOn(page);
    const query = new URLSearchParams(location.search).get(page.query) || "";
    add(p, el("button", { className: "x", textContent: "×", onclick: () => p.getRootNode().host.remove() }),
      el("b", { className: "t", textContent: "Job Hunter" }),
      el("div", { className: "m", textContent: items.length
        ? `${items.length} job${items.length === 1 ? "" : "s"} on this ${page.site} results page${query ? ` (“${query}”)` : ""}.`
        : `No job cards found on this ${page.site} page yet. Scroll the list, then click the button again.` }));
    if (!items.length) return;
    const send = el("button", { className: "pri", textContent: "Send this search to Explore" });
    send.addEventListener("click", async () => {
      send.disabled = true;
      const res = await ask({ type: "explore", payload: { site: page.site, query, page_url: location.href, items } });
      send.replaceWith(el("div", { className: res && res.ok ? "m ok" : "m bad", textContent: res && res.ok
        ? `Sent to Explore: ${res.data.new} new, ${res.data.known} already there${res.data.hidden ? `, ${res.data.hidden} hidden by your rules` : ""}. Nothing is scored until you add it.`
        : `Couldn't send it: ${res ? res.error : "no answer"}` }));
    });
    add(p, send, el("div", { className: "m", textContent: "Only the jobs listed here are sent (title, company, place, pay, link). For more, go to the next page and click again. To apply with Easy Apply, open a job, click Easy Apply, then this button." }));
  }

  if (isTop && !window.__jobhuntListening) {
    window.__jobhuntListening = true;
    window.addEventListener("message", (e) => { if (e.data && e.data.jobhunt === "filled") window.__jobhuntFrameFilled = true; });
  }
  if (isTop) window.__jobhuntFrameFilled = false;
  // --- hiring posts: save the one post you pick (posts.js) ----------------------------------
  function postPanel() {
    const P = window.JobHuntPosts;
    const p = panel();
    const line = el("div", { className: "m" });
    let picked = null;
    let stopPicking = () => {};
    const close = el("button", { className: "x", textContent: "×", onclick: () => { stopPicking(); if (picked) picked.style.outline = ""; p.getRootNode().host.remove(); } });
    add(p, close, el("b", { className: "t", textContent: "Job Hunter: save a hiring post" }), line);

    async function save(post) {
      picked = post;
      post.style.outline = BLUE;
      const got = P.read(post, location);
      if (got.text.length < 20) {
        line.className = "m bad";
        line.textContent = "Couldn't find that post's text. Open the post on its own page and try again.";
        return;
      }
      line.className = "m";
      line.textContent = "Saving…";
      const res = await ask({ type: "post", payload: got });
      if (!res || !res.ok) {
        line.className = "m bad";
        line.textContent = `Couldn't save it: ${res ? res.error : "no answer"}`;
        return;
      }
      const r = res.data.post.read;
      const what = [r.roles.slice(0, 2).join(", "), r.company && `at ${r.company}`].filter(Boolean).join(" ");
      line.className = "m ok";
      line.textContent = `${res.data.new ? "Saved" : "Already saved (kept the longer text)"}${got.author ? `: ${got.author}'s post` : ""}${what ? ` (${what})` : ""}. It's on the board under Posts.`;
      if (got.cut) add(p, el("div", { className: "m warn", textContent: "The post shows “…more”, so its text may be cut short. Click “…more” on it, then save it again to keep the whole text." }));
    }

    if (P.singlePost(path)) {
      const post = document.querySelector(P.POST) || document.querySelector("main");
      line.textContent = "Saves this post's text, author and links to your board (only on this Mac).";
      add(p, el("button", { className: "pri", textContent: "Save this post", onclick: (e) => { e.target.disabled = true; save(post); } }));
      return;
    }
    line.textContent = "Click the post you want to save. Only that post is read; the click doesn't open, like or follow anything. Esc cancels.";
    let lit = null;
    const light = (c) => { if (lit && lit !== c) lit.style.outline = ""; lit = c; if (c) c.style.outline = "2px dashed #3b82f6"; };
    const over = (e) => light(P.container(e.target));
    const click = (e) => {
      const post = P.container(e.target);
      if (!post) return;
      e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
      stopPicking();
      save(post);
    };
    const key = (e) => { if (e.key === "Escape") { stopPicking(); line.textContent = "Cancelled."; } };
    stopPicking = () => {
      document.removeEventListener("mouseover", over, true);
      document.removeEventListener("click", click, true);
      document.removeEventListener("keydown", key, true);
      if (lit && lit !== picked) lit.style.outline = "";
      window.__jobhuntStop = null;
    };
    document.addEventListener("mouseover", over, true);
    document.addEventListener("click", click, true);
    document.addEventListener("keydown", key, true);
    window.__jobhuntStop = stopPicking;
  }

  const page = isTop && searchPage();
  const easyApplyOpen = [...document.querySelectorAll(EASY_APPLY)].some(visible);
  const onPosts = isTop && window.JobHuntPosts && window.JobHuntPosts.onLinkedIn(host) && !/^\/jobs\//.test(path);
  if (page && !easyApplyOpen) searchPanel(page);
  else if (onPosts && !easyApplyOpen) postPanel();
  else run(null);
})();
