// Drive the REAL SpottyTube widget end-to-end: seek, SET START, seek, SET END,
// click Send to deck, and capture the resulting job id from the worker's
// POST /sample 202 response so the caller can poll /jobs/<id> on the bridge.
//
// Reusable knobs come from the environment (see e2e/README.md):
//   DEBUG   CDP endpoint of the test browser        (default http://127.0.0.1:9333)
//   VIDEO   YouTube watch URL to sample             (default Rick Astley dQw4w9WgXcQ)
//   START   in-point, seconds from video start      (default 3)
//   END     out-point, seconds from video start     (default 8)
//
// Prints the detected browser first (BROWSER: ...), then the captured job id
// on stdout as the last line (JOB_ID: <id>).
//
// Exit codes: 0 job id captured, 2 Send stayed disabled, 3 no page or no
// SpottyTube worker, 4 Send was clicked but no job id came back.

import { setTimeout as sleep } from "node:timers/promises";
import { targets, rpc, evalIn, detectBrowser, attachExtensionWorker } from "./cdp.mjs";

const DEBUG = process.env.DEBUG || "http://127.0.0.1:9333";
const VIDEO = process.env.VIDEO || "https://www.youtube.com/watch?v=dQw4w9WgXcQ";
const START = process.env.START || "3";
const END = process.env.END || "8";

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
await ws.call("Page.navigate", { url: VIDEO });
await sleep(7000);

// Loading the page wakes the MV3 service worker; attach for network capture now.
await sleep(1000);
const sw = await attachExtensionWorker(DEBUG);
if (!sw) {
  console.log("NO WORKER: the SpottyTube extension is not loaded or not awake");
  ws.close();
  process.exit(3);
}
await sw.call("Network.enable");

async function widget(expr) {
  return evalIn(
    ws,
    `(() => { const h = document.getElementById('spottytube-host'); if(!h) return {missing:true}; const s = h.shadowRoot; ${expr} })()`
  );
}
const fire = (elSel, type) =>
  `(() => { s.querySelector('${elSel}').dispatchEvent(new PointerEvent('${type}', {bubbles:true,cancelable:true,composed:true})); })()`;

console.log("BEFORE:", JSON.stringify(await widget(`return { sendDisabled: s.querySelector('.send').disabled };`)));

await evalIn(ws, `(() => { const v=document.querySelector('video'); v.currentTime=${START}; return v.currentTime; })()`);
await widget(fire('.set', 'pointerdown'));
await sleep(80);
await widget(fire('.set', 'pointerup'));
await sleep(600);
await evalIn(ws, `(() => { const v=document.querySelector('video'); v.currentTime=${END}; return v.currentTime; })()`);
await widget(fire('.set', 'pointerdown'));
await sleep(80);
await widget(fire('.set', 'pointerup'));
await sleep(600);

const afterSet = await widget(
  `return { start: s.querySelector('[data-k="start"] output').textContent, end: s.querySelector('[data-k="end"] output').textContent, sendDisabled: s.querySelector('.send').disabled, status: s.querySelector('.status').textContent };`
);
console.log("AFTER SET:", JSON.stringify(afterSet));

if (afterSet.sendDisabled) {
  console.log("SEND_STILL_DISABLED, aborting");
  ws.close();
  sw.close();
  process.exit(2);
}

await widget(`(() => { s.querySelector('.send').click(); })()`);
console.log("SEND CLICKED, waiting for job id...");

let jobId = null;
for (let tries = 0; tries < 240 && !jobId; tries++) {
  const rec = sw.msgEvents.find(
    (e) =>
      e.method === "Network.responseReceived" &&
      e.params &&
      e.params.response &&
      e.params.response.url.includes("/sample") &&
      e.params.response.status === 202
  );
  if (rec) {
    const body = await sw.call("Network.getResponseBody", { requestId: rec.params.requestId });
    jobId = JSON.parse(body.body).job_id;
  }
  if (!jobId) await sleep(250);
}
ws.close();
sw.close();
if (!jobId) {
  console.log("NO_JOB_ID: no 202 from POST /sample was seen");
  process.exit(4);
}
console.log("JOB_ID:", jobId);
