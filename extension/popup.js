// Toolbar popup: show or hide the panel, see whether the bridge runs,
// restart or stop it.
//
// The switch is one key in chrome.storage.local that every open panel listens
// to, so it applies at once on every tab. Stop asks the bridge to exit 0:
// systemd's Restart=on-failure and the Windows supervisor both leave a clean
// exit alone, so the bridge stays off until the user next signs in to the
// computer (not the browser) or presses Start. Restart is the gear panel's
// restart: exit 70, which systemd and the supervisor do restart.
//
// Start can't go through the bridge, which is off. An extension can't start a
// program either, but the browser runs one the installer registered for it
// (native messaging): bridge/start_host.py starts the supervisor or the systemd
// unit. Where that isn't registered (installed before Start existed, or a
// sandboxed Flatpak or snap browser), the popup says how to start it by hand.

const SHOW_KEY = "spottytubeShow";
const START_HOST = "com.spottytube.start";   // start_host.HOST_NAME
const STOP_WAIT_MS = 6000;
const STOP_POLL_MS = 300;
const RESTART_WAIT_MS = 15000;
const RESTART_POLL_MS = 700;

const $ = (selector) => document.querySelector(selector);
const el = {
  ver: $(".ver"),
  show: $(".show"),
  dot: $(".dot"),
  state: $(".state"),
  card: $(".card"),
  access: $(".access"),
  accessText: $(".access-text"),
  grant: $(".grant"),
  actions: $(".actions"),
  restart: $(".restart"),
  stop: $(".stop"),
  launch: $(".launch"),
  note: $(".note"),
  start: $(".start")
};

function ask(message) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage(message, (reply) => {
      if (chrome.runtime.lastError) {
        resolve({ ok: false, offline: true, error: chrome.runtime.lastError.message });
      } else {
        resolve(reply || { ok: false, error: "no reply from extension worker" });
      }
    });
  });
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function platform() {
  try {
    return (await chrome.runtime.getPlatformInfo()).os;
  } catch {
    return "linux";
  }
}

// The bridge starts with the computer account, not the browser: the Windows
// Run key or the systemd user service, both at sign-in.
async function signIn() {
  return await platform() === "win"
    ? "sign in to Windows"
    : "log in to your computer";
}

// Fixed text only: nothing from the bridge goes through innerHTML.
async function startHelp() {
  const again = `It also starts by itself the next time you ${await signIn()}.`;
  if (await platform() === "win") {
    return "To start it now, double-click <code>install-windows.cmd</code> in "
      + "the SpottyTube folder. " + again;
  }
  return "To start it now, run <code>./install-linux.sh</code> in the "
    + "SpottyTube folder, or <code>systemctl --user start spottytube-bridge</code>. "
    + again;
}

function setDetail(node, text, error = false) {
  node.textContent = text || "";
  node.hidden = !text;
  node.classList.toggle("err", error);
}

async function showStopped(state) {
  el.dot.className = "dot off";
  el.state.textContent = state;
  setDetail(el.card, "");
  el.actions.hidden = true;
  el.launch.hidden = false;
  el.launch.disabled = false;
  el.launch.textContent = "Start";
  setDetail(el.note, `It also starts by itself the next time you ${await signIn()}.`);
  el.start.hidden = true;
}

async function showRunning(health) {
  el.dot.className = "dot on";
  el.state.textContent = `Bridge running (${health.version || "unknown version"})`;
  el.start.hidden = true;
  el.launch.hidden = true;
  el.actions.hidden = false;
  el.restart.disabled = false;
  el.restart.textContent = "Restart";
  el.stop.disabled = false;
  el.stop.textContent = "Stop";
  setDetail(el.note, `Stop keeps it off until the next time you ${await signIn()}.`);
}

function showCard(status) {
  if (!status.ok) {
    setDetail(el.card, status.error || "the bridge could not check the card", true);
  } else if (status.ready && status.transport === "usb") {
    setDetail(el.card, "Ready: the Spotykach is connected over USB.");
  } else if (status.ready && status.card.folder) {
    setDetail(el.card, `Ready: samples go to the folder ${status.card.root}.`);
  } else if (status.ready) {
    setDetail(el.card, `Ready: samples go to the card in ${status.card.root}.`);
  } else {
    // The bridge writes its hints for the panel, where the card list sits
    // below the line; here the list is on the video page instead.
    const hint = (status.hint || "No card found: put the Spotykach's SD card in a card reader.")
      .replace(/ below$/, " in the panel on a video page");
    setDetail(el.card, hint, true);
  }
}

async function refresh() {
  const health = await ask({ type: "health" });
  if (health.offline) {
    await showStopped("Bridge not running");
    return;
  }
  if (!health.ok) {
    el.dot.className = "dot off";
    el.state.textContent = "Bridge answered with an error";
    setDetail(el.card, health.error, true);
    return;
  }
  await showRunning(health);
  showCard(await ask({ type: "status" }));
}

async function restartBridge() {
  el.restart.disabled = true;
  el.stop.disabled = true;
  el.restart.textContent = "Restarting…";
  const reply = await ask({ type: "restart" });
  if (!reply.ok) {
    el.restart.disabled = false;
    el.stop.disabled = false;
    el.restart.textContent = "Restart";
    setDetail(el.note, reply.error || "the bridge did not restart", true);
    return;
  }
  // Down for a moment while the supervisor or systemd starts it again.
  const end = Date.now() + RESTART_WAIT_MS;
  while (Date.now() < end) {
    await sleep(RESTART_POLL_MS);
    if ((await ask({ type: "health" })).ok) {
      await refresh();
      setDetail(el.note, "Restarted.");
      return;
    }
  }
  await refresh();
  setDetail(el.note, "The bridge did not come back within 15 s. Check: "
    + (reply.check || "systemctl --user status spottytube-bridge"), true);
}

// Any lastError means the browser could not reach the helper: not registered
// for this browser, registered for another extension ID, or sendNativeMessage
// missing altogether.
function startHost(message) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendNativeMessage(START_HOST, message, (reply) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, unreachable: true, error: chrome.runtime.lastError.message });
        } else {
          resolve(reply || { ok: false, error: "the start helper gave no answer" });
        }
      });
    } catch (error) {
      resolve({ ok: false, unreachable: true, error: String(error) });
    }
  });
}

async function startBridge() {
  el.launch.disabled = true;
  el.launch.textContent = "Starting…";
  el.start.hidden = true;
  const reply = await startHost({ action: "start" });
  if (!reply.ok) {
    el.launch.disabled = false;
    el.launch.textContent = "Start";
    setDetail(el.note, reply.unreachable
      ? "The Start button isn't set up in this browser yet. Running the installer once more sets it up."
      : `The bridge did not start: ${reply.error}`, true);
    el.start.innerHTML = await startHelp();
    el.start.hidden = false;
    return;
  }
  const end = Date.now() + RESTART_WAIT_MS;
  while (Date.now() < end) {
    await sleep(RESTART_POLL_MS);
    if ((await ask({ type: "health" })).ok) {
      await refresh();
      setDetail(el.note, "Started.");
      return;
    }
  }
  el.launch.disabled = false;
  el.launch.textContent = "Start";
  setDetail(el.note, "The bridge did not answer within 15 s. Check: "
    + (reply.check || "systemctl --user status spottytube-bridge"), true);
}

async function stopBridge() {
  el.stop.disabled = true;
  el.restart.disabled = true;
  el.stop.textContent = "Stopping…";
  const reply = await ask({ type: "stop" });
  if (!reply.ok) {
    el.stop.disabled = false;
    el.restart.disabled = false;
    el.stop.textContent = "Stop";
    setDetail(el.note, reply.error || "the bridge did not stop", true);
    return;
  }
  const end = Date.now() + STOP_WAIT_MS;
  while (Date.now() < end) {
    await sleep(STOP_POLL_MS);
    if ((await ask({ type: "health" })).offline) {
      await showStopped("Bridge stopped");
      return;
    }
  }
  await refresh();
  setDetail(el.note, "The bridge still answers: something started it again.", true);
}

el.ver.textContent = "v" + chrome.runtime.getManifest().version;

// --- site access -----------------------------------------------------------
// The panel only exists on a page the browser has given this extension access
// to, and an extension cannot ask from the page itself. The toolbar popup IS a
// user gesture on the active tab, so it is the place the question can be asked:
// one click turns the current site into a nameable origin pattern, grants just
// that origin, and reloads the tab so the content script is injected into it.

function siteOrigin(url) {
  let u;
  try {
    u = new URL(url);
  } catch (e) {
    return null;
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") return null;
  return u.protocol + "//" + u.host + "/*";
}

async function offerSiteAccess() {
  let tab;
  try {
    [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  } catch (e) {
    return;
  }
  const origin = tab && tab.url ? siteOrigin(tab.url) : null;
  if (!origin) {
    el.access.hidden = true;
    return;
  }
  let held = false;
  try {
    held = await chrome.permissions.contains({ origins: [origin] });
  } catch (e) {
    el.access.hidden = true;
    return;
  }
  if (held) {
    el.access.hidden = true;
    return;
  }
  el.accessText.textContent = "SpottyTube has no access to " + new URL(tab.url).host
    + ", so the panel cannot appear on this page.";
  el.access.hidden = false;
  el.grant.addEventListener("click", async () => {
    let granted = false;
    try {
      granted = await chrome.permissions.request({ origins: [origin] });
    } catch (e) {
      granted = false;
    }
    if (!granted) {
      el.accessText.textContent = "Access to " + new URL(tab.url).host + " was not granted.";
      return;
    }
    el.accessText.textContent = "Allowed. Reloading the page…";
    await chrome.tabs.reload(tab.id);
    window.close();
  });
}

chrome.storage.local.get([SHOW_KEY], (saved) => {
  el.show.checked = saved[SHOW_KEY] !== false;
});
el.show.addEventListener("change", () => {
  chrome.storage.local.set({ [SHOW_KEY]: el.show.checked }, () => {
    void chrome.runtime.lastError;
  });
});
el.stop.addEventListener("click", stopBridge);
el.restart.addEventListener("click", restartBridge);
el.launch.addEventListener("click", startBridge);

refresh();
offerSiteAccess();
