// Drive the REAL widget inside the browser you already use, with your own
// logged-in tabs, instead of the headless fixture browser.
//
// The headless harness loads pages it can reach without a session. Sites that
// want a login are exactly where the widget still has to be checked, so this
// script attaches to a normal, visible browser over CDP and looks at the tabs
// that are already open. Nothing is clicked except the panel's own gear
// button; nothing is typed; no credentials are read.
//
// The browser must have been started with a debug port. On Linux with Flatpak
// Brave, quit it completely first, then:
//
//   flatpak run --command=brave com.brave.Browser \
//     --remote-debugging-port=9222 \
//     --load-extension="$PWD/extension" \
//     --restore-last-session
//
// The helper e2e/brave_live.sh checks the port and, with --restart, does the
// quit and relaunch for you.
//
// Environment knobs:
//   DEBUG   CDP endpoint          (default http://127.0.0.1:9222)
//   RELOAD  1 reloads each tab    (default 0: a reload throws away whatever the
//                                  page had open, and some players live in a
//                                  modal you have to reopen by hand. Use 1 only
//                                  when a tab predates the extension and must be
//                                  injected from scratch)
//   GEAR    1 opens the settings  (default 1; reports every select row and its
//                                  option count, so the per-player Download
//                                  format list is visible without guessing)
//   URL     a page to open and probe instead of the tabs already open
//
// Exit codes: 0 at least one tab shows the panel, 3 no tab shows it, 4 the
// debug port is not reachable or no SpottyTube service worker was found.
//
// Prints EXT lines for every extension service worker (two copies of SpottyTube
// is a real, confusing state: two content scripts, two panels), then one JSON
// line per tab, then ROW lines for the first tab that has a panel. A tab with
// no panel means no playable video OR no site access; the popup says which.
// "hosts" above 1 means more than one panel is mounted on that page.

import { setTimeout as sleep } from "node:timers/promises";
import { targets, rpc, evalIn, detectBrowser } from "./cdp.mjs";

const DEBUG = process.env.DEBUG || "http://127.0.0.1:9222";
const RELOAD = process.env.RELOAD === "1";   // opt-in: a reload closes players opened by hand
const GEAR = process.env.GEAR !== "0";
const OPEN = process.env.URL || null;

const PROBE = `(() => {
  const hosts = document.querySelectorAll("#spottytube-host");
  const host = hosts[0];
  if (!host) return { present: false, hosts: 0 };
  const root = host.shadowRoot;
  const vid = root && root.querySelector(".vid");
  const bar = root && root.querySelector(".bar");
  return {
    present: true,
    hosts: hosts.length,
    hidden: host.style.display === "none",
    vid: vid ? vid.textContent.trim() : null,
    buttons: bar ? bar.querySelectorAll("button").length : 0,
  };
})()`;

const OPEN_GEAR = `(() => {
  const host = document.querySelector("#spottytube-host");
  const gear = host && host.shadowRoot && host.shadowRoot.querySelector(".gear");
  if (!gear) return false;
  gear.click();
  return true;
})()`;

const READ_ROWS = `(() => {
  const host = document.querySelector("#spottytube-host");
  const root = host && host.shadowRoot;
  if (!root) return null;
  return Array.from(root.querySelectorAll(".srow")).map((row) => {
    const label = row.querySelector("label");
    const sel = row.querySelector("select");
    return {
      label: label ? label.textContent.trim() : null,
      kind: sel ? "select" : (row.querySelector("input[type=checkbox]") ? "check" : "other"),
      options: sel ? sel.options.length : null,
      values: sel ? Array.from(sel.options).map((o) => o.value) : null,
    };
  });
})()`;

const IN_SW = (expr) => `(async () => { try { return await (${expr}); } catch (e) { return "ERR " + e.message; } })()`;

async function main() {
  let browser;
  try {
    browser = await detectBrowser(DEBUG);
  } catch (e) {
    console.log("NO_DEBUG_PORT:", DEBUG);
    process.exit(4);
  }
  console.log("BROWSER:", JSON.stringify({ brand: browser.brand, source: browser.source }));

  const list = await targets(DEBUG);
  const workers = list.filter(
    (t) => t.type === "service_worker" && /^chrome-extension:\/\//.test(t.url)
  );
  let pages = list.filter((t) => t.type === "page" && /^https?:/.test(t.url || ""));
  if (OPEN) {
    // One specific page, opened in the user's own window. Handy when the point
    // of the run is a page the headless harness cannot reach.
    const created = await fetch(DEBUG + "/json/new?" + encodeURIComponent(OPEN), {
      method: "PUT",
    })
      .then((r) => r.json())
      .catch(() => null);
    if (!created || !created.webSocketDebuggerUrl) {
      console.log("NO_NEW_TAB:", OPEN);
      process.exit(4);
    }
    pages = [created];
  }
  if (!pages.length) {
    console.log("NO_PAGES: no http(s) tab is open");
    process.exit(3);
  }

  // Which of the open sites does the extension actually hold? Asked of the
  // extension itself, so the answer is the browser's, not our guess. More than
  // one copy of SpottyTube can be loaded (an old unpacked folder and this
  // checkout have different ids), and each copy injects its own panel, so the
  // inventory is printed before anything is probed.
  const copies = [];
  for (const w of workers) {
    let h;
    try {
      h = await rpc(w.webSocketDebuggerUrl);
      const info = await evalIn(
        h,
        IN_SW(`Promise.all([
          chrome.runtime.getManifest().name,
          chrome.runtime.getManifest().version,
          chrome.permissions.getAll(),
        ]).then(([name, version, perms]) => ({ name, version, origins: perms.origins || [] }))`)
      );
      const id = w.url.split("/")[2];
      console.log("EXT:", JSON.stringify({ id, ...info }));
      if (/spottytube/i.test(info.name)) copies.push({ id, h, name: info.name });
      else h.close();
    } catch (e) {
      if (h) h.close();
    }
  }
  if (!copies.length) {
    // MV3 service workers sleep after ~30s idle, and a sleeping worker is not in
    // /json/list. That is normal, not a broken install: probe the pages anyway
    // and let the panel count answer the question.
    console.log("SW_ASLEEP: no SpottyTube service worker awake; probing pages only");
  }
  if (copies.length > 1) {
    // Two unpacked folders = two ids = two content scripts = two panels stacked
    // on the same page. Say so instead of blaming the widget.
    console.log(
      "DUPLICATE_EXTENSION:",
      copies.length,
      "copies are loaded (" + copies.map((c) => c.id).join(", ") + ");"
    );
    console.log("  each one mounts its own panel. Remove the stale copy in brave://extensions.");
  }

  let anyPanel = false;
  let rowsPrinted = false;

  for (const t of pages) {
    let h;
    try {
      h = await rpc(t.webSocketDebuggerUrl);
    } catch (e) {
      console.log("TAB:", JSON.stringify({ url: t.url, error: "no ws" }));
      continue;
    }
    if (RELOAD) {
      await h.call("Page.enable").catch(() => {});
      await h.call("Page.reload", { ignoreCache: false }).catch(() => {});
      for (let i = 0; i < 40; i++) {
        await sleep(250);
        const ready = await evalIn(h, "document.readyState").catch(() => null);
        if (ready === "complete") break;
      }
    }
    const probe = await evalIn(h, PROBE).catch(() => ({ present: false, error: "eval" }));
    console.log("TAB:", JSON.stringify({ url: t.url, ...probe }));
    if (probe.present) anyPanel = true;

    if (probe.present && GEAR && !rowsPrinted) {
      const opened = await evalIn(h, OPEN_GEAR).catch(() => false);
      if (opened) {
        await sleep(600);
        const rows = await evalIn(h, READ_ROWS).catch(() => null);
        if (rows) {
          rowsPrinted = true;
          for (const r of rows) console.log("ROW:", JSON.stringify(r));
        }
      }
    }
    h.close();
  }

  for (const c of copies) c.h.close();
  process.exit(anyPanel ? 0 : (copies.length ? 3 : 4));
}

main().catch((e) => {
  console.log("ERROR:", e.message);
  process.exit(4);
});
