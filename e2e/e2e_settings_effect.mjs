// Drive the REAL SpottyTube settings page end to end: flip one setting to a
// value, Save, confirm the bridge persisted it, sample the same range twice
// (once per value), and assert the produced WAV actually changed -- which is
// the proof that the setting reaches the backend, not just the panel.
//
// This is the template for "did changing this setting change the sample?".
// To vary a different setting, change SETTING and the two VALUE_ knobs; the
// flow (open panel -> set -> save -> verify -> sample -> compare segments) is
// the same for any select / checkbox / number field.
//
// Reusable knobs from the environment (see e2e/README.md):
//   DEBUG     CDP endpoint of the test browser     (default http://127.0.0.1:9333)
//   VIDEO     YouTube watch URL to sample          (default Rick Astley dQw4w9WgXcQ)
//   START     in-point, seconds from video start   (default 3)
//   END       out-point, seconds from video start  (default 8)
//   BRIDGE    the bridge's http origin             (default http://127.0.0.1:8765)
//   SETTING   settings key to toggle               (default resampler)
//   VALUE_A   first value to sample with           (default swr)
//   VALUE_B   second value to sample with          (default soxr)
//
// Prints, in order: BROWSER:, A_HASH:, B_HASH:, EFFECT: changed|unchanged, and
// the two job ids. Exits 0 when the sample changed, 2 when it did not (or a
// step failed). A 48 kHz source makes the resampler a no-op by design -- that
// is a real result, and the "unchanged" branch says so rather than inventing
// a difference.

import { setTimeout as sleep } from "node:timers/promises";
import { readFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { targets, rpc, evalIn, detectBrowser } from "./cdp.mjs";

const DEBUG = process.env.DEBUG || "http://127.0.0.1:9333";
const VIDEO = process.env.VIDEO || "https://www.youtube.com/watch?v=dQw4w9WgXcQ";
const START = process.env.START || "3";
const END = process.env.END || "8";
const BRIDGE = process.env.BRIDGE || "http://127.0.0.1:8765";
const SETTING = process.env.SETTING || "resampler";
const VALUE_A = process.env.VALUE_A || "swr";
const VALUE_B = process.env.VALUE_B || "soxr";

// --- bridge (plain fetch, token-free for GET /settings and /jobs/<id>) ------

async function getSettings() {
  const r = await fetch(BRIDGE + "/settings");
  return r.json();
}
async function getJob(id) {
  const r = await fetch(BRIDGE + "/jobs/" + id);
  return r.json();
}
async function sha(path) {
  return createHash("sha256").update(await readFile(path)).digest("hex");
}

// --- page + worker prologue (identical shape to e2e_send.mjs) ---------------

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
await sleep(1000);

const worker = (await targets(DEBUG)).find((t) => t.type === "service_worker");
if (!worker) {
  console.log("NO WORKER after wake");
  ws.close();
  process.exit(3);
}
const sw = await rpc(worker.webSocketDebuggerUrl);
await sw.call("Network.enable");

// Shadow-root helper: run an expression inside the widget host's shadowRoot.
async function widget(expr) {
  return evalIn(
    ws,
    `(() => { const h = document.getElementById('spottytube-host'); if(!h) return {missing:true}; const s = h.shadowRoot; ${expr} })()`
  );
}
const fire = (elSel, type) =>
  `(() => { s.querySelector('${elSel}').dispatchEvent(new PointerEvent('${type}', {bubbles:true,cancelable:true,composed:true})); })()`;

// --- settings panel: open, set one field, save, verify persistence ---------

let original = null; // the value we must restore before we leave

async function openPanel() {
  await widget(`(() => { s.querySelector('.gear').click(); })()`);
  // Wait until the field is actually rendered (schema may still be loading).
  for (let i = 0; i < 40; i++) {
    const present = await widget(
      `return { has: !!s.querySelector('#spottytube-set-${SETTING}'), open: !s.querySelector('.panel.settings').hidden };`
    );
    if (present && present.has) return;
    await sleep(250);
  }
  throw new Error("settings field never rendered: #spottytube-set-" + SETTING);
}

// Describe the field from the schema so a checkbox is set via .checked and a
// select/number/text via .value -- the same way collectValues() reads it.
let control = "select";
{
  const info = await getSettings();
  const field = (info.schema || []).find((f) => f.key === SETTING);
  control = field ? field.control : "select";
  original = (info.settings && info.settings[SETTING]) ?? null;
}

async function setValue(value) {
  // A checkbox expects a truthy/falsy boolean; everything else a string.
  const setExpr =
    control === "checkbox"
      ? `s.querySelector('#spottytube-set-${SETTING}').checked = ${value === "true" || value === "1" || value === "on"};`
      : `s.querySelector('#spottytube-set-${SETTING}').value = ${JSON.stringify(String(value))};`;
  await widget(`(() => { ${setExpr} const i = s.querySelector('#spottytube-set-${SETTING}'); return i.checked !== undefined ? i.checked : i.value; })()`);
}

async function savePanel() {
  await widget(`(() => { s.querySelector('.s-save').click(); })()`);
  // Truth is the bridge's persisted value, not the panel's transient state --
  // the panel also closes on success, but a closed panel does not prove the
  // write landed, and soon this panel will have been closed by the *previous*
  // save anyway. Poll the persisted value until it matches, with a timeout.
  for (let i = 0; i < 40; i++) {
    const info = await getSettings();
    if (norm(info.settings[SETTING]) === norm(_pendingSave)) return;
    await sleep(250);
  }
  throw new Error("settings save did not persist " + SETTING + "=" + _pendingSave);
}

// Normalize a persisted value for comparison (checkbox comes back boolean).
function norm(v) {
  return control === "checkbox" ? (v ? "true" : "false") : String(v);
}

// The value the most recent savePanel() call is waiting to see persist.
let _pendingSave = null;

async function setAndVerify(value) {
  await openPanel();          // fresh render each time, so we edit a live input
  await setValue(value);
  _pendingSave = norm(value);
  await savePanel();
  // Restore/close is implicit: a successful save closes the panel.
}

// --- sample the range once (reuse the e2e_send seek + send flow) ------------

async function sampleOnce(label) {
  console.log(`SAMPLING with ${SETTING}=${label} ...`);
  await evalIn(ws, `(() => { const v=document.querySelector('video'); v.currentTime=${START}; return v.currentTime; })()`);
  await widget(fire(".set", "pointerdown"));
  await sleep(80);
  await widget(fire(".set", "pointerup"));
  await sleep(600);
  await evalIn(ws, `(() => { const v=document.querySelector('video'); v.currentTime=${END}; return v.currentTime; })()`);
  await widget(fire(".set", "pointerdown"));
  await sleep(80);
  await widget(fire(".set", "pointerup"));
  await sleep(600);

  const afterSet = await widget(
    `return { sendDisabled: s.querySelector('.send').disabled };`
  );
  if (afterSet.sendDisabled) throw new Error("Send still disabled after set");

  await widget(`(() => { s.querySelector('.send').click(); })()`);

  // Only look at /sample responses that arrived AFTER this click. A run does
  // two samples; `msgEvents` keeps both, so a fresh high-water mark is the
  // only way the second sample does not read the first job id again.
  const mark = sw.msgEvents.length;
  let jobId = null;
  for (let tries = 0; tries < 240 && !jobId; tries++) {
    for (let k = sw.msgEvents.length - 1; k >= mark; k--) {
      const e = sw.msgEvents[k];
      if (
        e.method === "Network.responseReceived" &&
        e.params &&
        e.params.response &&
        e.params.response.url.includes("/sample") &&
        e.params.response.status === 202
      ) {
        const body = await sw.call("Network.getResponseBody", { requestId: e.params.requestId });
        jobId = JSON.parse(body.body).job_id;
        break;
      }
    }
    if (!jobId) await sleep(250);
  }
  if (!jobId) throw new Error("no /sample 202 captured; job id never arrived");

  // Poll the bridge until the job is done and a segment path is reported.
  for (let i = 0; i < 600; i++) {
    const job = await getJob(jobId);
    if (job.status === "done" && job.result && job.result.segment) {
      return { jobId, segment: job.result.segment };
    }
    if (job.status === "error") throw new Error(`job ${jobId} errored: ${job.stderr}`);
    await sleep(500);
  }
  throw new Error(`job ${jobId} never finished`);
}

// --- the actual comparison --------------------------------------------------

try {
  await openPanel();
  await setAndVerify(VALUE_A);
  const a = await sampleOnce(VALUE_A);
  const aHash = await sha(a.segment);

  await setAndVerify(VALUE_B);
  const b = await sampleOnce(VALUE_B);
  const bHash = await sha(b.segment);

  // Restore the original value so the machine is left as we found it.
  if (original != null && norm(original) !== norm(VALUE_B) && norm(original) !== norm(VALUE_A)) {
    try { await setAndVerify(original); } catch { /* best effort */ }
  }

  console.log("A_JOB:", a.jobId);
  console.log("B_JOB:", b.jobId);
  console.log("A_HASH:", aHash);
  console.log("B_HASH:", bHash);
  const changed = aHash !== bHash;
  console.log("EFFECT:", changed ? "changed" : "unchanged");
  console.log(
    changed ? "CHANGED: the sample differs between the two values"
            : "UNCHANGED: the sample is identical (a 48 kHz source makes the resampler a no-op, or the setting is inert for this clip)"
  );
  ws.close();
  sw.close();
  process.exit(changed ? 0 : 2);
} catch (err) {
  console.log("FATAL:", err.message);
  ws.close();
  sw.close();
  process.exit(2);
}
