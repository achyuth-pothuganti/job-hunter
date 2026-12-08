// Job Hunter: save a hiring post you are looking at (LinkedIn feed, a post's own page).
// Loaded before fill.js. It reads only the one post you picked from what is already on your
// screen: who posted it, their headline, its text, its links and its age. It never scrolls,
// searches, expands "…more", reacts, comments or clicks anything on LinkedIn.
(() => {
  const P = {};
  const clean = (s) => String(s || "").replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
  const textOf = (el) => (el ? (el.innerText || el.textContent || "") : "");
  const first = (root, sel) => sel.split("|").map((s) => root.querySelector(s.trim())).find(Boolean) || null;

  // The post an element belongs to.
  P.POST = "[data-urn*='urn:li:activity'], [data-id*='urn:li:activity'], [data-urn*='urn:li:ugcPost'], .feed-shared-update-v2, article";
  P.container = (el) => (el && el.closest ? el.closest(P.POST) : null);

  P.onLinkedIn = (host) => /(^|\.)linkedin\.com$/.test(host || "");
  // A page that is one post (its own link), not the feed.
  P.singlePost = (path) => /^\/(posts|feed\/update)\//.test(path || "");

  // The post's own link: from its activity id, else this page when it is the post's page.
  P.link = (post, loc) => {
    const urn = (post.getAttribute("data-urn") || post.getAttribute("data-id") || "").match(/urn:li:(activity|ugcPost):\d+/);
    if (urn) return `https://www.linkedin.com/feed/update/${urn[0]}/`;
    if (loc && P.singlePost(loc.pathname)) return `${loc.origin}${loc.pathname}`;
    return "";
  };

  // What the post says. Selectors change often, so each falls back to something plainer.
  P.read = (post, loc) => {
    const actor = first(post, ".update-components-actor | .feed-shared-actor | header") || post;
    const nameEl = first(actor, ".update-components-actor__title span[aria-hidden=true] | .update-components-actor__name span[aria-hidden=true] | .update-components-actor__title | .feed-shared-actor__name | a[href*='/in/'] span[dir=ltr]");
    const headEl = first(actor, ".update-components-actor__description span[aria-hidden=true] | .update-components-actor__description | .feed-shared-actor__description");
    const ageEl = first(actor, ".update-components-actor__sub-description span[aria-hidden=true] | .update-components-actor__sub-description | .feed-shared-actor__sub-description | time");
    const who = actor.querySelector("a[href*='/in/'], a[href*='/company/']");
    const body = first(post, ".update-components-text | .feed-shared-update-v2__description | .feed-shared-inline-show-more-text | .feed-shared-text | [data-test-id='main-feed-activity-card__commentary']");
    const text = clean(textOf(body || post));
    const links = [...(body || post).querySelectorAll("a[href]")].map((a) => a.href)
      .filter((h) => /^https?:/.test(h) && !/linkedin\.com\/(in|company|feed\/hashtag|search|school)\//.test(h));
    const more = [...post.querySelectorAll("button, [role=button]")].some((b) => /^\s*(…|\.\.\.)?\s*(see )?more\s*$/i.test(textOf(b)));
    return {
      url: P.link(post, loc),
      author: clean(textOf(nameEl)).split("\n")[0].slice(0, 120),
      headline: clean(textOf(headEl)).split("\n")[0].slice(0, 300),
      author_url: who ? who.href.split("?")[0] : "",
      posted: clean(textOf(ageEl)).split(/[•·]/)[0].trim().slice(0, 40),
      text,
      links: [...new Set(links)].slice(0, 30),
      cut: more, // "…more" still on screen: the text may be cut short
    };
  };

  window.JobHuntPosts = P;
})();
