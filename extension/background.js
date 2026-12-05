// Service worker: the only place that talks to the local bridge.
//
// Content scripts inherit the page's origin, so a fetch from one to
// 127.0.0.1 would hit CORS and Chrome's Private Network Access rules. A
// request from the extension itself, covered by host_permissions, does not.

const BASE = "http://127.0.0.1:8765";
const TIMEOUT_MS = 15000;

// What to do when the bridge does not answer. No bridge means nobody to ask
// which system this is, so the browser says.
const platform = chrome.runtime.getPlatformInfo()
  .then((info) => info.os)
  .catch(() => "linux");

async function offlineHint() {
  return (await platform) === "win"
    ? ": start it with install-windows.cmd"
    : " — check: systemctl --user status spottytube-bridge";
}

async function call(path, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    const response = await fetch(BASE + path, {
      ...options,
      signal: controller.signal,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) }
    });
    let body = null;
    try {
      body = await response.json();
    } catch {
      body = { ok: false, error: `bridge returned ${response.status} with no JSON` };
    }
    if (!response.ok) {
      return { ok: false, error: body.error || `bridge returned ${response.status}`, status: response.status };
    }
    return body;
  } catch (error) {
    const offline = error.name === "AbortError"
      ? "bridge did not answer in time"
      : "bridge is not running";
    return {
      ok: false,
      offline: true,
      error: offline + await offlineHint()
    };
  } finally {
    clearTimeout(timer);
  }
}

const handlers = {
  health: () => call("/health"),
  status: () => call("/status"),
  card: () => call("/card"),
  cards: () => call("/cards"),
  cardUse: (msg) => call("/cards/use", { method: "POST", body: JSON.stringify({ root: msg.root }) }),
  cardSetup: (msg) => call("/cards/setup", { method: "POST", body: JSON.stringify({ root: msg.root }) }),
  cardBrowse: () => call("/cards/browse", { method: "POST", body: "{}" }),
  cardForget: () => call("/cards/forget", { method: "POST", body: "{}" }),
  stop: () => call("/stop", { method: "POST" }),
  settings: () => call("/settings"),
  settingsSave: (msg) => call("/settings", { method: "POST", body: JSON.stringify(msg.payload) }),
  restart: () => call("/restart", { method: "POST" }),
  sample: (msg) => call("/sample", { method: "POST", body: JSON.stringify(msg.payload) }),
  job: (msg) => call(`/jobs/${encodeURIComponent(msg.job_id)}`),
  videoAppeared: reinject
};

// The content script runs once, at document_idle. A page that builds its player
// later says so, and these files are injected again into that tab. The files are
// idempotent: content.js returns at once if it already mounted.
async function reinject(_msg, sender) {
  const tabId = sender && sender.tab && sender.tab.id;
  if (tabId === undefined) return { ok: false, error: "no tab to inject into" };
  await chrome.scripting.executeScript({
    target: { tabId },
    files: ["selection.js", "speed.js", "content.js"]
  });
  return { ok: true };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  const handler = handlers[msg && msg.type];
  if (!handler) {
    sendResponse({ ok: false, error: `unknown message ${msg && msg.type}` });
    return false;
  }
  handler(msg, sender)
    .then(sendResponse)
    .catch((error) => sendResponse({ ok: false, error: String(error) }));
  return true; // async response
});
