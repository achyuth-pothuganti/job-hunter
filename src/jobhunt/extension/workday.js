// Job Hunter: Workday applications (myworkdayjobs.com, myworkdaysite.com), step by step.
// Loaded before fill.js. Workday shows one step at a time (My Information, My Experience,
// Application Questions, Voluntary Disclosures, Self Identify, Review) and uses its own
// dropdowns (a button that opens a list) instead of <select>. This works out which step is
// on screen and fills those dropdowns. It never clicks Next, Save and Continue or Submit,
// never signs in or creates an account, and never fills Voluntary Disclosures or Self
// Identify (demographic and disability questions, and a signature): you do those.
(() => {
  const W = {};

  W.isWorkday = (host) => /(^|\.)(myworkdayjobs|myworkdaysite|myworkday)\.com$/.test(host || "");

  // Which step this is, from the step's title (the progress bar's active step or the heading).
  W.stepKind = (title) => {
    const t = String(title || "").toLowerCase();
    if (/voluntary|self.?identif|disclosure|disabilit|veteran|demographic/.test(t)) return "eeo";
    if (/\breview\b/.test(t)) return "review";
    if (/my information|contact information|personal information|about you/.test(t)) return "info";
    if (/experience|resume|\bcv\b|education/.test(t)) return "experience";
    if (/question|additional information|screening|application details/.test(t)) return "questions";
    return "other";
  };

  W.looksLikeEEO = (pageText) => /self-?identification|cc-305|disability status|protected veteran|race\/ethnicity|gender identity/i.test(pageText || "");

  const STATES = {
    AL: "Alabama", AK: "Alaska", AZ: "Arizona", AR: "Arkansas", CA: "California", CO: "Colorado",
    CT: "Connecticut", DE: "Delaware", DC: "District of Columbia", FL: "Florida", GA: "Georgia",
    HI: "Hawaii", ID: "Idaho", IL: "Illinois", IN: "Indiana", IA: "Iowa", KS: "Kansas",
    KY: "Kentucky", LA: "Louisiana", ME: "Maine", MD: "Maryland", MA: "Massachusetts",
    MI: "Michigan", MN: "Minnesota", MS: "Mississippi", MO: "Missouri", MT: "Montana",
    NE: "Nebraska", NV: "Nevada", NH: "New Hampshire", NJ: "New Jersey", NM: "New Mexico",
    NY: "New York", NC: "North Carolina", ND: "North Dakota", OH: "Ohio", OK: "Oklahoma",
    OR: "Oregon", PA: "Pennsylvania", RI: "Rhode Island", SC: "South Carolina",
    SD: "South Dakota", TN: "Tennessee", TX: "Texas", UT: "Utah", VT: "Vermont",
    VA: "Virginia", WA: "Washington", WV: "West Virginia", WI: "Wisconsin", WY: "Wyoming",
  };
  const COUNTRIES = { "us": "United States of America", "usa": "United States of America",
    "united states": "United States of America", "u.s.": "United States of America" };

  // The answer as Workday's lists spell it ("GA" -> "Georgia", "USA" -> "United States of America").
  W.spell = (key, answer) => {
    const a = String(answer || "").trim();
    if (key === "state" && STATES[a.toUpperCase()]) return STATES[a.toUpperCase()];
    if (key === "country" && COUNTRIES[a.toLowerCase()]) return COUNTRIES[a.toLowerCase()];
    return a;
  };

  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  // Which option to pick for an answer: the same text, else one starting with the answer as a
  // whole word ("No" picks "No, I will not need sponsorship" but never "Not applicable"),
  // else (for longer answers) one containing it. -1: none (left for you).
  W.matchOption = (texts, answer) => {
    const want = String(answer || "").trim().toLowerCase();
    if (!want) return -1;
    const opts = texts.map((t) => String(t || "").replace(/\s+/g, " ").trim().toLowerCase());
    let i = opts.indexOf(want);
    if (i >= 0) return i;
    const word = new RegExp(`^${esc(want)}(\\b|$)`);
    i = opts.findIndex((o) => word.test(o));
    if (i >= 0) return i;
    return want.length > 3 ? opts.findIndex((o) => o.includes(want)) : -1;
  };

  // The only things this file ever clicks: a Workday dropdown (to open it) and one of its
  // options. Anything that looks like Next, Save, Submit, Back, Sign in or a delete is refused.
  const NAV = /next|continue|submit|save|sign.?in|sign.?up|create.?account|back|delete|remove|cancel|apply|review|bottom-navigation|pagefooter|close/i;
  W.safeToClick = (el) => {
    if (!el || !el.getAttribute) return false;
    const role = el.getAttribute("role");
    const auto = el.getAttribute("data-automation-id") || "";
    const isDropdown = String(el.tagName).toUpperCase() === "BUTTON" && el.getAttribute("aria-haspopup") === "listbox";
    const isOption = role === "option";
    if (!isDropdown && !isOption) return false;
    if (NAV.test(auto)) return false;
    return true; // an option in a list, or the button that opens the list
  };
  function safeClick(el) {
    if (!W.safeToClick(el)) return false;
    el.click();
    return true;
  }

  // --- reading the page ----------------------------------------------------------------
  const text = (el) => (el ? (el.innerText || el.textContent || "") : "").replace(/\s+/g, " ").trim();
  const shown = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && (r.width > 0 || r.height > 0);
  };
  const any = (sel) => [...document.querySelectorAll(sel)].some(shown);

  W.stepTitle = () => {
    const active = document.querySelector("[data-automation-id='progressBarActiveStep']");
    const label = active && (active.querySelector("label, [data-automation-id='progressBarStepLabel']") || active);
    const title = text(label) || text(document.querySelector("[data-automation-id='pageHeader'] h2, h2[data-automation-id], main h2"));
    return title.replace(/^current step \d+ of \d+\s*/i, "").replace(/^step \d+ of \d+\s*/i, "").slice(0, 80);
  };

  // What's on screen: "start" (pick how to apply), "signin", a step, or "none".
  W.where = () => {
    if (any("input[type=password]") || any("[data-automation-id='signInContent'], [data-automation-id='createAccountContent']")) return { kind: "signin", title: "Sign in" };
    if (any("[data-automation-id='applyManually'], [data-automation-id='autofillWithResume'], [data-automation-id='useMyLastApplication']")) return { kind: "start", title: "Start your application" };
    const title = W.stepTitle();
    const hasForm = [...document.querySelectorAll("input:not([type=hidden]), textarea, button[aria-haspopup=listbox]")].some(shown);
    if (!title && !hasForm) return { kind: "none", title: "" };
    let kind = W.stepKind(title);
    // A step with an unfamiliar title (another language, a custom name) that holds the
    // self-identification forms is still left alone: they ask for a signature.
    if (kind === "other" && W.looksLikeEEO(text(document.querySelector("main") || document.body))) kind = "eeo";
    return { kind, title: title || "This step" };
  };

  W.resumeUploaded = () => any("[data-automation-id='file-upload-item'], [data-automation-id='file-upload-successful'], [data-automation-id='fileUploadSuccess']");

  // --- dropdowns -------------------------------------------------------------------------
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const EMPTY = /^(select one|select|choose one|--)?$/i;
  async function openOptions(button) {
    if (!safeClick(button)) return [];
    for (let i = 0; i < 15; i++) {
      await wait(100);
      const id = button.getAttribute("aria-controls");
      const list = (id && document.getElementById(id)) || [...document.querySelectorAll("[role=listbox]")].find(shown);
      const opts = list ? [...list.querySelectorAll("[role=option]")].filter(shown) : [];
      if (opts.length) return opts;
    }
    return [];
  }
  function closeList(button) {
    for (const type of ["keydown", "keyup"]) {
      button.dispatchEvent(new KeyboardEvent(type, { key: "Escape", code: "Escape", bubbles: true }));
    }
  }

  // Fill Workday's dropdown questions that are still "Select One", from the same rules
  // fill.js uses. ctx: { describe, rules, valueFor, skip, data, blue, orange }.
  W.fillDropdowns = async (root, ctx) => {
    const done = [];
    let open = 0;
    const buttons = [...root.querySelectorAll("button[aria-haspopup=listbox]")].filter(shown);
    for (const button of buttons) {
      if (!EMPTY.test(text(button))) continue; // already answered: leave it
      const box = button.closest("[data-automation-id^='formField'], fieldset, [role=group]");
      const question = (ctx.describe(button) + " | " + text(box && box.querySelector("label, legend"))).toLowerCase();
      const required = /\brequired\b|\*/.test(question) || button.getAttribute("aria-required") === "true";
      const rule = !ctx.skip.test(question) && ctx.rules.find(([, test]) => test(question, button));
      const answer = rule && W.spell(rule[0], ctx.valueFor(rule[0], ctx.data));
      if (!answer) { if (required) { button.style.outline = ctx.orange; open += 1; } continue; }
      const opts = await openOptions(button);
      const i = W.matchOption(opts.map(text), answer);
      if (i >= 0 && safeClick(opts[i])) {
        await wait(150);
        button.style.outline = ctx.blue;
        done.push(rule[0]);
      } else {
        if (opts.length) closeList(button);
        button.style.outline = ctx.orange;
        open += 1;
      }
    }
    return { done, open };
  };

  window.JobHuntWorkday = W;
})();
