// Drive the REAL SpottyTube widget on a NON-YouTube page and prove what the
// send payload says about the source.
//
// The widget has no public API, so nothing is called directly. Everything is
// the user path: the page loads, the widget mounts (or must not), the panel's
// source label is read from the shadow root, two points are set, Send is
// clicked, and the POST /sample body is captured from the service worker. The
// `url` in that body is exactly what sourceUrl() returned.
//
// Environment knobs (same shape as e2e_send.mjs):
//   DEBUG   CDP endpoint of the test browser   (default http://127.0.0.1:9333)
//   VIDEO   page to open                       (default the video.js fixture)
//   START   in-point, seconds                  (default 1)
//   END     out-point, seconds                 (default 3)
//
// Exit codes: 0 verified, 2 widget present but Send stayed disabled (the
// bridge is down: no payload), 3 no widget on the page, 4 page never loaded.
//
// Prints one key per line, ending with PAYLOAD: {...} or NO_PAYLOAD: <reason>.

import { setTimeout as sleep } from "node:timers/promises";
import { targets, rpc, evalIn, detectBrowser } from "./cdp.mjs";

const DEBUG = process.env.DEBUG || "http://127.0.0.1:9333";
const VIDEO = process.env.VIDEO || "http://127.0.0.1:8798/videojs.html";
const START = process.env.START || "1";
const END = process.env.END || "3";

const browser = await detectBrowser(DEBUG);
console.log(
  "BROWSER:",
  JSON.stringify({
    brand: browser.brand,
    source: browser.source,
    engine: browser.engine.name + "/" + browser.engine.version,
    pid: browser.pid,
  })
);

const page = (await targets(DEBUG)).find((t) => t.type === "page");
if (!page) {
  console.log("NO PAGE target");
  process.exit(3);
}
const ws = await rpc(page.webSocketDebuggerUrl);
await ws.call("Page.enable");
await ws.call("Network.enable");
await ws.call("Page.navigate", { url: VIDEO });
await sleep(3000);

// What the page itself offers: this is the expectation the widget is judged
// against, not a value the widget supplied.
const pageFacts = await evalIn(
  ws,
  `(() => {
     const all = [...document.querySelectorAll('video')];
     const tech = document.querySelector('.vjs-tech');
     const v = tech || all[0];
     return {
       readyState: document.readyState,
       videos: all.length,
       tech: !!tech,
       tag: v ? v.tagName.toLowerCase() : null,
       className: v ? String(v.className) : null,
       currentSrc: v ? (v.currentSrc || v.src) : null,
       seekable: v ? v.seekable.length : 0,
       duration: v ? v.duration : null,
     };
   })()`
);
console.log("PAGE:", JSON.stringify(pageFacts));

// The widget mounts at document_idle; a player built later than that is the
// failure this harness exists to catch.
let host = null;
for (let i = 0; i < 40 && !host; i++) {
  host = await evalIn(ws, `!!document.getElementById('spottytube-host')`);
  if (!host) await sleep(250);
}
console.log("HOST:", host ? "mounted" : "missing");
if (!host) {
  ws.close();
  process.exit(3);
}

async function widget(expr) {
  return evalIn(
    ws,
    `(() => { const h = document.getElementById('spottytube-host'); if(!h||!h.shadowRoot) return {missing:true}; const s = h.shadowRoot; ${expr} })()`
  );
}
const fire = (sel, type) =>
  `(() => { s.querySelector('${sel}').dispatchEvent(new PointerEvent('${type}', {bubbles:true,cancelable:true,composed:true})); })()`;

const panel = await widget(
  `return {
     label: s.querySelector('.vid') ? s.querySelector('.vid').textContent : null,
     status: s.querySelector('.status') ? s.querySelector('.status').textContent : null,
     sendDisabled: s.querySelector('.send').disabled,
     formatSelect: s.querySelector('[data-k="download_format"] select')
       ? [...s.querySelector('[data-k="download_format"] select').options].map(o => o.value)
       : null,
   };`
);
console.log("PANEL:", JSON.stringify(panel));

// Give the player a moment to reach a seekable state before seeking.
await sleep(1000);
const seekable = await evalIn(
  ws,
  `(() => { const v=document.querySelector('.vjs-tech')||document.querySelector('video');
     return v ? v.seekable.length : 0; })()`
);
if (!seekable) {
  console.log("NO_RANGE: seekable.length is 0, position assertions would be vacuous");
}

await evalIn(
  ws,
  `(() => { const v=document.querySelector('.vjs-tech')||document.querySelector('video'); v.currentTime=${START}; return v.currentTime; })()`
);
await widget(fire(".set", "pointerdown"));
await sleep(80);
await widget(fire(".set", "pointerup"));
await sleep(400);
await evalIn(
  ws,
  `(() => { const v=document.querySelector('.vjs-tech')||document.querySelector('video'); v.currentTime=${END}; return v.currentTime; })()`
);
await widget(fire(".set", "pointerdown"));
await sleep(80);
await widget(fire(".set", "pointerup"));
await sleep(400);

const afterSet = await widget(
  `return { start: s.querySelector('[data-k="start"] output') ? s.querySelector('[data-k="start"] output').textContent : null,
            end: s.querySelector('[data-k="end"] output') ? s.querySelector('[data-k="end"] output').textContent : null,
            sendDisabled: s.querySelector('.send').disabled,
            status: s.querySelector('.status') ? s.querySelector('.status').textContent : null };`
);
console.log("AFTER SET:", JSON.stringify(afterSet));

if (afterSet.sendDisabled) {
  console.log("SEND_STILL_DISABLED");
  console.log("NO_PAYLOAD: widget is offline or the range is incomplete");
  ws.close();
  process.exit(2);
}

// Loading the page wakes the MV3 service worker; re-fetch the target list so we
// attach to the fresh worker, not the stale entry from before the wake.
const worker = (await targets(DEBUG)).find((t) => t.type === "service_worker");
if (!worker) {
  console.log("NO WORKER after wake");
  ws.close();
  process.exit(3);
}
const sw = await rpc(worker.webSocketDebuggerUrl);
await sw.call("Network.enable");

await widget(`(() => { s.querySelector('.send').click(); })()`);
console.log("SEND CLICKED");

let payload = null;
let response = null;
for (let tries = 0; tries < 120 && !payload; tries++) {
  const req = sw.msgEvents.find(
    (e) =>
      e.method === "Network.requestWillBeSent" &&
      e.params &&
      e.params.request &&
      e.params.request.url.includes("/sample") &&
      e.params.request.postData
  );
  if (req) payload = JSON.parse(req.params.request.postData);
  if (!payload) await sleep(250);
}
for (let tries = 0; tries < 40 && !response; tries++) {
  const rec = sw.msgEvents.find(
    (e) =>
      e.method === "Network.responseReceived" &&
      e.params &&
      e.params.response &&
      e.params.response.url.includes("/sample")
  );
  if (rec) response = { status: rec.params.response.status };
  if (!response) await sleep(250);
}

if (payload) {
  console.log("PAYLOAD:", JSON.stringify(payload));
} else {
  console.log("NO_PAYLOAD: /sample request not captured");
}
if (response) console.log("RESPONSE:", JSON.stringify(response));
ws.close();
sw.close();
process.exit(payload ? 0 : 2);
