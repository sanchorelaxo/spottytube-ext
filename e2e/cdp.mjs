// Reusable Chromium DevTools Protocol (CDP) helpers for the SpottyTube e2e
// harness. Node 22+ only: it uses the global `fetch` and `WebSocket`, so there
// is no npm install step.
//
// Browser detection is layered. On Linux the most reliable signal is the
// process that owns the debug port (`/proc/<pid>/comm`), because every
// Chromium family reports `product: "Chrome/x"` over CDP and the Flatpak/Snap
// builds strip their brand token from the User-Agent (e.g. Flatpak Brave on
// :9333 answers `/json/version` with a plain "Chrome/158" product and a bare
// Chrome UA). Detection falls back to the `/json/version` product + User-Agent
// when the port-owner lookup is unavailable (non-Linux, remote, or no access).

import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { readFile } from "node:fs/promises";

const execFileP = promisify(execFile);

// --- CDP HTTP surface ----------------------------------------------------

export function targets(debugEndpoint) {
  return fetch(debugEndpoint + "/json/list").then((r) => r.json());
}

export function version(debugEndpoint) {
  return fetch(debugEndpoint + "/json/version").then((r) => r.json());
}

export function findTarget(list, pred) {
  return list.find(pred);
}

// Repeatedly poll /json/list until a target matching `pred` appears, or
// `tries` * `intervalMs` elapses. Returns the target or null.
export async function waitForTarget(debugEndpoint, pred, { tries = 40, intervalMs = 250 } = {}) {
  for (let i = 0; i < tries; i++) {
    const t = findTarget(await targets(debugEndpoint), pred);
    if (t) return t;
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  return null;
}

// --- CDP websocket -------------------------------------------------------

// Open a websocket to a target's `webSocketDebuggerUrl`. Resolves to a handle
// with `call(method, params)`, a running `msgEvents` array of unhandled CDP
// events, and `close()`.
export function rpc(wsUrl) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    let id = 0;
    const pending = new Map();
    const msgEvents = [];
    ws.onopen = () =>
      resolve({
        call(m, p = {}) {
          return new Promise((res, rej) => {
            const i = ++id;
            pending.set(i, { res, rej });
            ws.send(JSON.stringify({ id: i, method: m, params: p }));
          });
        },
        msgEvents,
        close() {
          ws.close();
        },
      });
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && pending.has(m.id)) {
        const { res, rej } = pending.get(m.id);
        pending.delete(m.id);
        m.error ? rej(new Error(m.error.message)) : res(m.result);
      } else if (m.method) {
        msgEvents.push(m);
      }
    };
    ws.onerror = () => reject(new Error("ws error"));
  });
}

// Evaluate `expr` in the page and return its resolved value (not a
// RemoteObject). Throws on an exception so a silent `undefined` is a loud
// failure, not a quiet misread.
export async function evalIn(handle, expr, awaitPromise = true) {
  const r = await handle.call("Runtime.evaluate", {
    expression: expr,
    returnByValue: true,
    awaitPromise,
    userGesture: true,
  });
  if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails));
  return r.result.value;
}

// Attach to the SpottyTube extension's own service worker. Returns an rpc()
// handle, or null when none shows up.
//
// Pages bring service workers too (YouTube has one) and so do other
// extensions, so the first worker in the list is not always ours. The manifest
// name decides.
export async function attachExtensionWorker(debugEndpoint, { tries = 20, intervalMs = 250 } = {}) {
  for (let i = 0; i < tries; i++) {
    for (const t of await targets(debugEndpoint)) {
      if (t.type !== "service_worker" || !t.url.startsWith("chrome-extension://")) continue;
      let handle = null;
      try {
        handle = await rpc(t.webSocketDebuggerUrl);
        const name = await evalIn(handle, "chrome.runtime.getManifest().name");
        if (/spottytube/i.test(name)) return handle;
      } catch {
        // The worker went to sleep between the list and the attach.
      }
      if (handle) handle.close();
    }
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  return null;
}

// --- Browser detection ---------------------------------------------------

// Classify a process comm/exe basename into a brand. Order matters:
// "brave" contains "brave", "chromium" contains "chromium" but "chrome"
// does not contain "chromium".
export function brandFromName(name = "") {
  const s = name.toLowerCase();
  if (s.includes("brave")) return "brave";
  if (s.includes("msedge") || s.includes("microsoft-edge") || s === "edge") return "edge";
  if (s.includes("chromium")) return "chromium";
  if (s.includes("chrome")) return "chrome";
  return "unknown";
}

// Find the pid listening on a TCP port using `ss`. Returns null when the
// lookup is unavailable. Linux only.
async function pidForPort(port) {
  try {
    const { stdout } = await execFileP("ss", ["-ltnp", `sport = :${port}`]);
    const m = stdout.match(/pid=(\d+)/);
    return m ? Number(m[1]) : null;
  } catch {
    return null;
  }
}

// Detect the browser behind a debug endpoint. Returns:
//   { brand, source, pid, comm, engine: { name, version, userAgent } }
// where `source` is "process" (authoritative, Linux) or "cdp" (fallback).
export async function detectBrowser(debugEndpoint) {
  const url = new URL(debugEndpoint);
  const port = url.port;

  let pid = null;
  let comm = "";
  if (port && process.platform === "linux") {
    pid = await pidForPort(port);
    if (pid) {
      try {
        comm = (await readFile(`/proc/${pid}/comm`, "utf8")).trim();
      } catch {
        // pid vanished between ss and read; fall through to CDP
      }
    }
  }

  const v = await version(debugEndpoint);
  const product = v.Browser || "";
  const userAgent = v["User-Agent"] || "";
  const engineVersion = (product.match(/\/([\d.]+)/) || [])[1] || "";

  const nameFromProduct = (product.split("/")[0] || "").toLowerCase();
  let brand = comm ? brandFromName(comm) : brandFromName(nameFromProduct);
  if (brand === "unknown") {
    // Last resort: UA token (many non-Flatpak builds keep "Chromium" or a
    // browser token here; Chrome/Brave keep "Chrome").
    brand = brandFromName(userAgent.replace(/^.*?\s([A-Za-z]+\/\d)/, "$1"));
  }

  return {
    brand,
    source: pid ? "process" : "cdp",
    pid,
    comm,
    engine: { name: nameFromProduct, version: engineVersion, userAgent },
  };
}
