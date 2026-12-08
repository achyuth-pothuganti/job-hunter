// Job Hunter: Fill application. Clicking the toolbar button fills the form on this page
// from your Job Hunter board. It never presses Submit: you check the form and do that.
importScripts("config.js"); // const JOBHUNT = { origin, key } (written by `jobhunt ui`)

async function board(path, body) {
  const res = await fetch(`${JOBHUNT.origin}/api/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Jobhunt-Key": JOBHUNT.key },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Job Hunter answered ${res.status}`);
  return data;
}

chrome.action.onClicked.addListener(async (tab) => {
  try {
    await chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, files: ["workday.js", "posts.js", "fill.js"] });
  } catch (err) {
    // Frames on other sites can't be reached; the main page usually can.
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["workday.js", "posts.js", "fill.js"] }).catch(() => {});
  }
});

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  const tabUrl = (sender.tab && sender.tab.url) || "";
  const work = msg.type === "data"
    ? board("fill", { url: tabUrl, frame_url: sender.url || "", job_id: msg.jobId || null })
    : msg.type === "applied"
      ? board(`jobs/${Number(msg.jobId)}/status`, { status: "applied" })
      : msg.type === "explore"
        ? board("explore/import", msg.payload || {})
        : msg.type === "post"
          ? board("posts", msg.payload || {})
          : Promise.reject(new Error("unknown request"));
  work.then((data) => reply({ ok: true, data }))
    .catch((err) => reply({ ok: false, error: err.message.includes("Failed to fetch")
      ? "Can't reach Job Hunter. Is the board running? (jobhunt ui)" : err.message }));
  return true; // reply comes later
});
