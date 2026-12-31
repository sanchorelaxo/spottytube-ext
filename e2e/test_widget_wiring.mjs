// Wiring checks for the widget. The DOM is not simulated here; these guard the
// contract between content.js and the files it loads, which is where a rename
// or a dropped field would otherwise pass silently.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const ext = join(here, "..", "extension");
const content = readFileSync(join(ext, "content.js"), "utf8");
const manifest = JSON.parse(readFileSync(join(ext, "manifest.json"), "utf8"));

const scripts = manifest.content_scripts[0].js;

// Pull a top-level (two-space indented) function's source text out of
// content.js so a test can run the SHIPPED body, not a re-implementation.
// Fail-closed: if the pattern stops matching, the test must blow up rather
// than silently assert against an empty string.
function extract(name) {
  const src = content.match(new RegExp(`function ${name}\\([^)]*\\) \\{[\\s\\S]*?\\n  \\}`));
  assert.ok(src, `could not extract ${name}() from content.js`);
  return src[0];
}

test("video detection reaches into open shadow roots", () => {
  // nfb.ca keeps its <video> in a shadow root; a bare document.querySelector
  // finds nothing there and the page gets no panel.
  assert.match(content, /function deepQuery\(selector\) \{/);
  assert.match(content, /if \(el\.shadowRoot\) roots\.push\(el\.shadowRoot\)/);
  const find = extract("findVideo");
  assert.match(find, /deepQuery\("video\.vjs-tech"\)/);
  assert.match(find, /deepQuery\("video\.html5-main-video"\)/);
  assert.match(find, /deepQuery\("video"\)/);
  // The walk is cached on the function while the element stays connected: the
  // panel asks for the player on every poll, and a page can carry hundreds of
  // shadow roots.
  assert.match(find, /if \(findVideo\.el && findVideo\.el\.isConnected\) return findVideo\.el;/);
  // Nothing else may reach for a player on its own, or the two answers drift.
  assert.doesNotMatch(content, /document\.querySelector(?:All)?\("video/);
});

test("a page with no player yet is watched for, not given up on", () => {
  // The gate must return before building anything, but it must also leave a
  // watcher: nfb.ca and x.com create their player after document_idle, and the
  // manifest injects this file once.
  const gate = content.slice(content.indexOf("if (!findVideo() && !isYouTube())"),
                             content.indexOf("window.__spottytubeLoaded = true;"));
  assert.match(gate, /waitForVideo\(\);\s*\n\s*return;/);
  const wait = extract("waitForVideo");
  // Nothing may be created while waiting: no element, no host. A listener and
  // an observer are the whole footprint.
  assert.doesNotMatch(wait, /createElement|appendChild|attachShadow/);
  assert.match(wait, /new MutationObserver/);
  assert.match(wait, /observer\.observe\(document\.documentElement, \{ childList: true, subtree: true \}\)/);
  // findVideo still decides, and the observer stops once a player exists.
  assert.match(wait, /if \(!findVideo\(\)\) return;/);
  assert.match(wait, /observer\.disconnect\(\)/);
  // One watcher per page, so a reinjection cannot stack observers.
  assert.match(wait, /if \(window\.__spottytubeWaiting\) return;/);
});

test("the watcher asks the background to inject the widget again", () => {
  const wait = extract("waitForVideo");
  assert.match(wait, /chrome\.runtime\.sendMessage\(\{ type: "videoAppeared" \}/);
  const bg = readFileSync(join(ext, "background.js"), "utf8");
  assert.match(bg, /videoAppeared: reinject/);
  const reinject = bg.match(/async function reinject\([^)]*\) \{[\s\S]*?\n\}/);
  assert.ok(reinject, "could not extract reinject() from background.js");
  assert.match(reinject[0], /sender\.tab\.id/);
  assert.match(reinject[0], /chrome\.scripting\.executeScript\(\{[\s\S]*files: \["selection\.js", "speed\.js", "content\.js"\]/);
  // executeScript needs the permission, or the reinjection fails silently.
  assert.ok((manifest.permissions || []).includes("scripting"));
});

test("a reinjected widget does not mount twice", () => {
  // The same files are injected again, so the guard has to be the first thing
  // content.js does.
  const head = content.slice(0, content.indexOf("if (!findVideo()"));
  assert.match(head, /if \(window\.__spottytubeLoaded\) return;/);
});

test("the panel is mounted inside the layer that holds the player", () => {
  // A <dialog open> is in the top layer: a panel attached to <html> cannot paint
  // over it at any z-index, which is exactly what happened on nfb.ca. The host
  // follows the video instead.
  const src = extract("hostParent");
  assert.match(src, /node\.matches\("dialog\[open\], :popover-open"\)/);
  assert.match(src, /node\.getRootNode\(\)\.host/);
  assert.match(content, /hostParent\(\)\.appendChild\(host\)/);
  assert.doesNotMatch(content, /document\.documentElement\.appendChild\(host\)/);

  const run = (chain, documentElement) => new Function("document", "findVideo",
    src + "\nreturn hostParent;")(documentElement ? { documentElement } : {}, () => chain[0])();
  // video -> nfb-video -> dialog[open] -> body -> html
  const dialog = { nodeType: 1, matches: (s) => s === "dialog[open], :popover-open",
                   parentNode: null, getRootNode: () => ({}) };
  const shadowRoot = { host: dialog };
  const video = { nodeType: 1, matches: () => false, parentNode: null,
                  getRootNode: () => shadowRoot };
  assert.equal(run([video], { id: "html" }), dialog);
  // Nothing in the top layer: the document, as before.
  const plain = { nodeType: 1, matches: () => false, parentNode: null, getRootNode: () => ({}) };
  const html = { id: "html" };
  assert.equal(run([plain], html), html, "no layer in play: attach to the document as before");
});

test("speed.js is loaded before content.js uses it", () => {
  assert.ok(scripts.includes("speed.js"));
  assert.ok(scripts.indexOf("speed.js") < scripts.indexOf("content.js"));
});

test("the widget carries a slider over the player's range", () => {
  assert.match(content, /type="range"/);
  assert.match(content, /min="0\.25"/);
  assert.match(content, /max="2"/);
  assert.match(content, /step="0\.05"/);
});

test("the widget carries a snap-to-player control", () => {
  assert.match(content, /class="snap"/);
  assert.match(content, /SNAP TO PLAYER/);
});

test("the speed is sent with the sample request", () => {
  const payload = content.slice(content.indexOf("type: \"sample\""));
  assert.match(payload, /speed:\s*rate\.state\(\)\.speed/);
});

test("the page is the address, the player's media URL rides behind it", () => {
  const payload = content.slice(content.indexOf('type: "sample"'));
  const sent = payload.slice(0, payload.indexOf("});"));
  assert.match(sent, /url:\s*sourceUrl\(\)/);
  assert.match(sent, /media:\s*mediaUrl\(\)/);
});

test("the player's rate is read and followed", () => {
  assert.match(content, /playbackRate/);
  assert.match(content, /rate\.follow\(/);
  assert.match(content, /rate\.toggleSnap\(/);
  assert.match(content, /setInterval\(\(\) => \{ if \(alive\(\)\) watchRate\(\)/);
});

test("the 42s cap is on stored seconds, and every click carries the speed", () => {
  assert.doesNotMatch(content, /setLimit/);
  assert.match(content, /window\.SpottySpeed\.outputSeconds\(s\.duration, sp\.speed\)/);
  // The raw-range verdict must not veto a fast selection: 63s of source
  // heard at 1.5x is a 42s sample, and the deck limit judges stored seconds.
  assert.doesNotMatch(content, /Boolean\(s\.overLimit\)/);
  assert.match(content, /stored > MAX_LOOP \+ 1e-9/);
  // Every click into the pair passes the heard speed, so the state machine
  // judges the same seconds the deck will: the manual tap, the link's seed at
  // page load, and the auto-end click after clampOutPoint.
  assert.equal((content.match(/pair\.click\(at, rate\.state\(\)\.speed\)/g) || []).length, 2);
  assert.equal((content.match(/pair\.click\(at, sp\.speed\)/g) || []).length, 1);
  assert.doesNotMatch(content, /pair\.click\(at\)/);
  // The send gate re-checks the stored length, not the raw-range flag.
  assert.doesNotMatch(content, /!s\.complete \|\| s\.overLimit/);
});

test("a range that would overrun the deck once stored is flagged", () => {
  assert.match(content, /stored > MAX_LOOP/);
  assert.match(content, /overDeck/);
});

test("the bar names the version that is running", () => {
  assert.match(content, /chrome\.runtime\.getManifest\(\)\.version/);
  assert.match(content, /class="ver"/);
});

test("a widget outliving its extension shuts itself down", () => {
  assert.match(content, /function alive\(\)/);
  assert.match(content, /function teardown\(\)/);
  assert.match(content, /chrome\.runtime\.id/);
  // every poller checks before it calls chrome.*
  assert.equal((content.match(/alive\(\)/g) || []).length >= 5, true);
  assert.match(content, /clearInterval\(rateTimer\)/);
});

test("storage writes use the callback form, never a bare promise", () => {
  assert.match(content, /void chrome\.runtime\.lastError/);
});

test("speed and snap survive a reload", () => {
  assert.match(content, /speed: sp\.speed, snap: sp\.snap/);
  assert.match(content, /rate\.restore\(s\)/);
});

test("the widget offers neither a deck choice nor a save-mode row", () => {
  // Mode moved to the settings panel (B1) and decks are gone entirely.
  assert.doesNotMatch(content, /data-deck=/);
  assert.doesNotMatch(content, /data-mode=/);
  assert.match(content, /class="gear"/);
  assert.match(content, /panel settings/);
  const payload = content.slice(content.indexOf("type: \"sample\""));
  const sent = payload.slice(0, payload.indexOf("});"));
  assert.doesNotMatch(sent, /deck:/);
  assert.doesNotMatch(sent, /mode:/);
});

test("a done job reports the on-unit tape path, not a generated wav path", () => {
  assert.match(content, /\$\{r\.tape\}\/\$\{r\.slot\}\.WAV/);
  assert.doesNotMatch(content, /r\.card_path/);
  assert.doesNotMatch(content, /r\.track/);
});

test("cached settings survive a reload", () => {
  // The widget state no longer carries a mode; settings are cached under
  // their own key and re-applied (including the stored default mode) on load.
  assert.doesNotMatch(content, /mode: ui\.mode/);
  assert.match(content, /spottytubeSettings: cfg/);
  assert.match(content, /\["spottytube", "spottytubeSettings"[\],]/);
  assert.match(content, /applySettings\(/);
});

// --- countdown to the auto out-point ---------------------------------------

test("the widget shows a countdown row, hidden until the in-point is picked", () => {
  assert.match(content, /class="countdown" hidden/);
  assert.match(content, /AUTO-END IN/);
  assert.match(content, /renderCountdown\(/);
});

test("the countdown is armed by every action that selects an in-point", () => {
  assert.match(content, /countdown\.arm\(Date\.now\(\)\)/);
  const sync = content.slice(content.indexOf("function syncCountdown"));
  assert.match(sync, /action === "start"/);
  assert.match(sync, /action === "restart"/);
  assert.match(sync, /action === "start-moved"/);
  // a picked out-point or a reset stops the count
  assert.match(sync, /countdown\.disarm\(\)/);
});

test("elapse with no out-point auto-clicks the player position as the end", () => {
  assert.match(content, /function autoEnd\(/);
  assert.match(content, /st\.expired/);
  const fn = content.slice(content.indexOf("function autoEnd"), content.indexOf("function", content.indexOf("function autoEnd") + 10));
  assert.match(fn, /pair\.click\(at, sp\.speed\)/); // same state machine as a manual SET END, at the heard speed
  assert.match(fn, /clampOutPoint\(pair\.state\(\)\.start, raw, sp\.speed\)/); // trimmed so the stored length can never edge past the deck cap
  assert.match(fn, /syncCountdown\(result\.action\)/);
});

test("the flash is model-driven, red, and only in the danger window", () => {
  assert.match(content, /countdown\.tick\(Date\.now\(\)\)/);
  assert.match(content, /classList\.toggle\("danger", st\.danger\)/);
  assert.match(content, /classList\.toggle\("blink-off", st\.danger && !st\.flashOn\)/);
  assert.match(content, /\.countdown\.danger output \{ color: #ff5252/);
  assert.match(content, /\.countdown\.danger\.blink-off/);
});

test("the countdown ticker checks alive() and is cleared on teardown", () => {
  assert.match(content, /cdTimer = setInterval\(tickCountdown/);
  assert.match(content, /clearInterval\(cdTimer\)/);
  const tick = content.slice(content.indexOf("function tickCountdown"));
  assert.match(tick, /if \(!alive\(\)\)/);
});

function runTickCountdown({ playing = true, expired = false, alive = true } = {}) {
  const calls = { pause: [], resume: [], tick: [], render: [], autoEnd: 0, teardown: 0 };
  const cd = {
    running: () => true,
    pause: (n) => calls.pause.push(n),
    resume: (n) => calls.resume.push(n),
    tick: (n) => {
      calls.tick.push(n);
      return { running: true, remaining: 1, expired, danger: false, flashOn: false };
    }
  };
  const tick = new Function(
    "alive", "teardown", "countdown", "playerPlaying", "autoEnd",
    "renderCountdown", "Date", extract("tickCountdown") + "\nreturn tickCountdown;")(
    () => alive,
    () => { calls.teardown++; },
    cd,
    () => playing,
    () => { calls.autoEnd++; },
    (st) => calls.render.push(st),
    { now: () => 1234 });
  tick();
  return calls;
}

test("a playing player resumes the countdown and an expired tick auto-ends", () => {
  assert.match(content, /function playerPlaying\(\)/);
  const playing = extract("playerPlaying");
  assert.match(playing, /findVideo\(\)/);
  assert.match(playing, /!el\.paused/);
  assert.match(playing, /!el\.ended/);
  const fn = extract("tickCountdown");
  assert.match(fn, /playerPlaying\(\)/);
  assert.match(fn, /countdown\.resume\(now\)/);
  assert.match(fn, /countdown\.pause\(now\)/);

  const run = runTickCountdown({ playing: true });
  assert.deepEqual(run.resume, [1234]);
  assert.deepEqual(run.pause, []);
  assert.deepEqual(run.tick, [1234]);
  assert.equal(run.render.length, 1);
  assert.equal(run.autoEnd, 0);

  const done = runTickCountdown({ playing: true, expired: true });
  assert.equal(done.autoEnd, 1);
  assert.equal(done.render.length, 0);
});

test("a stopped player freezes the countdown and never auto-ends", () => {
  const paused = runTickCountdown({ playing: false });
  assert.deepEqual(paused.pause, [1234]);
  assert.deepEqual(paused.resume, []);
  assert.deepEqual(paused.tick, [1234]);
  assert.equal(paused.render.length, 1);
  assert.equal(paused.autoEnd, 0);
  // Even a tick that reads expired waits for playback to resume before it
  // picks the out-point.
  const edge = runTickCountdown({ playing: false, expired: true });
  assert.deepEqual(edge.resume, []);
  assert.equal(edge.autoEnd, 0);

  const dead = runTickCountdown({ playing: true, alive: false });
  assert.equal(dead.teardown, 1);
  assert.equal(dead.tick.length, 0);
});

// --- labels and the bridge restart button ----------------------------------

const background = readFileSync(join(ext, "background.js"), "utf8");

test("every settings row label points at its own control", () => {
  // Brave flags "<label> isn't associated with a form field": an unassociated
  // label is a dead click target and an a11y error on every rendered row.
  assert.match(content, /input\.id = `spottytube-set-\$\{field\.key\}`/);
  assert.match(content, /label\.htmlFor = input\.id/);
});

test("a select with no stored value falls back to the schema default", () => {
  // A <select> whose value matches no option silently shows the FIRST option,
  // so falling back to "" made the Placement mode row default to bump and then
  // persist bump on Save, never the schema's append. The select branch must
  // fall back to field.default instead.
  const fn = extract("fieldRow");
  const start = fn.indexOf('field.control === "select"');
  const end = fn.indexOf('field.control === "checkbox"');
  assert.ok(start > -1 && end > start, "the select branch must exist before we inspect it");
  const select = fn.slice(start, end);
  assert.match(select, /value == null \? String\(field\.default \?\? ""\)/);
  assert.doesNotMatch(select, /value == null \? ""/);
});

test("the readout cells pair label and output with for/id", () => {
  assert.match(content, /<label for="spottytube-out-start">START<\/label><output id="spottytube-out-start">/);
  assert.match(content, /<label for="spottytube-out-end">END<\/label><output id="spottytube-out-end">/);
  assert.match(content, /<label for="spottytube-out-len">LEN<\/label><output id="spottytube-out-len">/);
  assert.doesNotMatch(content, /<label>START<\/label>/);
});

test("the settings panel carries a restart-bridge button below the actions", () => {
  const actions = content.indexOf('class="sactions"');
  const restart = content.indexOf('class="s-restart"');
  assert.ok(actions > -1, "settings actions row missing");
  assert.ok(restart > actions, "restart row must sit under Save/Cancel");
  assert.match(content, /Restart bridge service</);
  assert.match(content, /srestart: root\.querySelector\("\.s-restart"\)/);
});

test("restarting asks the worker, waits for health, then re-syncs settings", () => {
  assert.match(content, /type: "restart"/);
  const fn = content.slice(content.indexOf("async function restartBridge"));
  assert.match(fn, /type: "health"/);
  assert.match(fn, /syncSettings\(\)/);
  assert.match(fn, /back\.version/);
});

test("the worker posts /restart to the bridge", () => {
  assert.match(background, /restart: \(\) => call\("\/restart", \{ method: "POST" \}\)/);
});

// --- the settings panel must fit the viewport: scroll body, pinned footer ---

test("the settings panel is a flex column: scrolling body, pinned footer", () => {
  // A max-height parent clips; only a flex column with min-height:0 on the
  // body makes overflow-y:auto actually scroll (and keeps the buttons reachable).
  assert.match(content, /\.panel\.settings\s*{[^}]*display:\s*flex;[^}]*flex-direction:\s*column/s);
  assert.match(content, /\.panel\.settings\[hidden\]\s*{\s*display:\s*none;\s*}/);
  assert.match(content, /\.sbody\s*{[^}]*overflow-y:\s*auto;[^}]*min-height:\s*0/s);
  assert.match(content, /\.sfoot\s*{[^}]*flex:\s*none/s);
  const iBody = content.indexOf('<div class="sbody">');
  const iFields = content.indexOf('<div class="sfields">');
  const iFoot = content.indexOf('<div class="sfoot">');
  const iSave = content.indexOf('class="s-save"');
  const iRestart = content.indexOf('class="s-restart"');
  assert.ok(iBody > -1, "sbody exists");
  assert.ok(iFields > iBody, "fields live inside the scrolling body");
  assert.ok(iFoot > iFields, "the footer comes after the scrolling body");
  assert.ok(iSave > iFoot && iRestart > iSave, "save and restart are pinned in the footer");
});

test("the scrolling body hides its scrollbar but still scrolls", () => {
  // Deliberate change: expanding Advanced outgrows the 78vh panel, so the
  // body scrolls the whole list and the scrollbar stays hidden. It was
  // "thin" before; a visible bar is not wanted here.
  assert.match(content, /\.sbody\s*{[^}]*overflow-y:\s*auto/s);
  assert.match(content, /\.sbody\s*{[^}]*scrollbar-width:\s*none/s);
  assert.match(content, /\.sbody::-webkit-scrollbar\s*{\s*width:\s*0;\s*height:\s*0;\s*}/);
  assert.doesNotMatch(content, /scrollbar-width:\s*thin/);
  assert.doesNotMatch(content, /::-webkit-scrollbar-thumb/);
  assert.doesNotMatch(content, /::-webkit-scrollbar-track/);
});

test("the advanced group is a collapsible section driven by the bridge", () => {
  assert.match(content, /section\.collapsible/);
  assert.match(content, /"ssec toggle"/);
  assert.match(content, /aria-expanded/);
  assert.match(content, /settingsState\.collapsed/);
  assert.match(content, /group\.hidden/);
});

test("a collapsed group hides its rows through the author rule", () => {
  // [hidden] alone loses to an author display rule, same trap as the panel.
  assert.match(content, /\.sgroup\[hidden\]\s*{\s*display:\s*none;\s*}/);
  assert.match(content, /collapsed:\s*new Map\(\)/);
});

test("neither the group nor the panel nests a second scroller", () => {
  const iGroup = content.indexOf(".sgroup");
  assert.ok(iGroup !== -1, "the .sgroup rule must exist before we inspect it");
  const afterGroup = content.slice(iGroup);
  const block = afterGroup.slice(0, afterGroup.indexOf("}") + 1);
  assert.doesNotMatch(block, /max-height|overflow/);
});

// The shipped function bodies run against plain-object stubs. The bridge sends
// objects now; a stale bridge may still send [key, label] pairs, and when it
// sends no sections at all the order is derived from the schema. All three
// paths are exercised through sectionOrder() itself, not a copy of its logic.
test("sectionOrder normalizes the new, stale and derived payload shapes", () => {
  const make = (sections) => new Function(
    "settingsState",
    extract("sectionOrder") + "\nreturn sectionOrder;"
  )({ sections });

  // 1. current bridge: object entries, with the collapsible hint preserved.
  const fixture = [
    { key: "audio", label: "Audio pipeline" },
    { key: "advanced", label: "Advanced", collapsible: true, collapsed: true }
  ];
  const ordered = make(fixture)([]);
  assert.deepEqual(ordered, [
    { key: "audio", label: "Audio pipeline", collapsible: false, collapsed: false },
    { key: "advanced", label: "Advanced", collapsible: true, collapsed: true }
  ]);

  // 2. stale bridge: legacy [key, label] pairs normalize to the object shape.
  const stale = make([["audio", "Audio pipeline"], ["advanced", "Advanced"]])("whatever"); 
  assert.deepEqual(stale, [
    { key: "audio", label: "Audio pipeline", collapsible: false, collapsed: false },
    { key: "advanced", label: "Advanced", collapsible: false, collapsed: false }
  ]);

  // 3. schema-derived fallback: one entry per distinct section, first-seen
  // order, and a repeated section key does not duplicate the entry.
  const derived = make([])([
    { key: "a1", section: "audio" },
    { key: "a2", section: "audio" },
    { key: "b1", section: "advanced" }
  ]);
  assert.deepEqual(derived, [
    { key: "audio", label: "audio", collapsible: false, collapsed: false },
    { key: "advanced", label: "advanced", collapsible: false, collapsed: false }
  ]);
});

// The collapse state is ephemeral (spec 71-74): closing the panel must forget
// which groups were opened, so the next open re-collapses Advanced. This runs
// the SHIPPED closeSettings() against plain stubs; delete the clear() and it
// fails.
test("closeSettings forgets the collapse state so the next open re-collapses", () => {
  const state = { open: true, collapsed: new Map() };
  const el = { settings: { hidden: false }, panel: { style: {} } };
  const closeSettings = new Function(
    "settingsState", "el",
    extract("closeSettings") + "\nreturn closeSettings;"
  )(state, el);

  state.collapsed.set("advanced", false);   // the user opened Advanced
  closeSettings();

  assert.equal(state.collapsed.size, 0, "the remembered collapse state must be dropped on close");
  assert.equal(state.open, false);
  assert.equal(el.settings.hidden, true);
});

// The collapsible head is a div with role="button", so it must answer the
// keyboard itself. Its keydown handler needs a real DOM to run, so this greps
// the shipped handler's slice (not the whole file) and fails if the listener,
// either key, preventDefault, or the toggle call goes missing.
test("the collapsible head toggles on both Enter and Space", () => {
  const fn = extract("renderFields");
  const i = fn.indexOf('addEventListener("keydown"');
  assert.ok(i !== -1, "the collapsible head must carry a keydown listener");
  const handler = fn.slice(i, fn.indexOf("});", i) + 3);
  assert.match(handler, /event\.key === "Enter"/);
  assert.match(handler, /event\.key === " "/);
  assert.match(handler, /event\.preventDefault\(\)/);
  assert.match(handler, /setOpen\(/);
});

test("opening settings clamps the tall panel back into the viewport", () => {
  // The copied drag anchor was clamped for the small widget, not the tall
  // panel: dragged low, Save/Cancel/Restart land under the viewport edge.
  assert.match(content, /function clampIntoView\(/);
  assert.match(content, /clampIntoView\(el\.settings\)/);
  const fn = content.slice(content.indexOf("function clampIntoView"), content.indexOf("function clampIntoView") + 900);
  assert.match(fn, /getBoundingClientRect/);
  assert.match(fn, /innerHeight/);
});

// rnnoise needs a voice and the other methods ignore one, so the voice row is
// live only while arnndn is selected. This greps the shipped body (not a
// re-implementation) and fails if it stops reading the method, stops touching
// the picker, drops the listener, or is never wired into renderFields.
test("the voice picker is live only while arnndn is selected", () => {
  const src = extract("syncModelPicker");
  assert.match(src, /nr_method/);
  assert.match(src, /nr_model/);
  assert.match(src, /\.disabled\s*=/);
  assert.match(src, /"arnndn"/);
  assert.match(src, /addEventListener\("change"/);
  assert.match(extract("renderFields"), /syncModelPicker\(\)/);
  assert.match(src, /model\.disabled\s*=\s*method\.value\s*!==\s*"arnndn"/);
  assert.match(src, /pick\(\)/);
});

// The two behaviour pickers only mean something while the slice box is ticked,
// so they are live only then. This runs the shipped body against stub inputs
// and asserts BOTH states: a token grep would pass with the comparison
// inverted, and the rows would then grey exactly when they do matter.
test("the slice pickers are live only while slice_to_beat is ticked", () => {
  const src = extract("syncSliceDeps");
  // Wired into the render, or the greying never runs at all.
  assert.match(extract("renderFields"), /syncSliceDeps\(\)/);
  // Both behaviour rows, by name: a rename in the schema must break this.
  assert.match(src, /"slice_no_bpm"/);
  assert.match(src, /"slice_boundary"/);
  // A disabled control must look disabled: the row's own background and colour
  // override Brave's default grey, so the state needs a rule of its own.
  assert.match(content, /\.srow (select|input):disabled/);

  const watch = (value) => ({
    value, checked: false, disabled: false, listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; }
  });
  const box = watch("");
  const noBpm = watch("warn");
  const boundary = watch("hard");
  const inputs = new Map([
    ["slice_to_beat", box],
    ["slice_no_bpm", noBpm],
    ["slice_boundary", boundary]
  ]);
  const sync = new Function(
    "settingsState",
    extract("syncSliceDeps") + "\nreturn syncSliceDeps;"
  )({ inputs });

  sync();                                    // unticked, as the panel first paints
  assert.equal(noBpm.disabled, true, "the no-BPM picker is dead while the slice box is off");
  assert.equal(boundary.disabled, true, "the boundary picker is dead while the slice box is off");

  box.checked = true;
  box.listeners.change();                    // the event the panel would fire
  assert.equal(noBpm.disabled, false, "ticking the slice box must wake the row up");
  assert.equal(boundary.disabled, false, "ticking the slice box must wake the row up");

  box.checked = false;
  box.listeners.change();
  assert.equal(noBpm.disabled, true, "unticking must grey the row again");
  assert.equal(boundary.disabled, true, "unticking must grey the row again");

  // A greyed row is not a reset one: the choice survives for when it is live.
  assert.equal(noBpm.value, "warn");
  assert.equal(boundary.value, "hard");

  // An older bridge sends no beat-slice rows at all: this must not throw.
  inputs.delete("slice_to_beat");
  assert.doesNotThrow(() => sync());
});

// The pad box is one step further in: it only describes a padded boundary, and
// the boundary row is itself dead while the slice box is unticked, so pad is
// live only when both hold. Asserting both directions here too, and both
// listeners: a boundary change while the panel is open must re-grey the pad
// box, not leave it stale until the panel is reopened.
test("the pad box is live only for a padded boundary under a ticked slice box", () => {
  const src = extract("syncSliceDeps");
  assert.match(src, /"slice_pad_ms"/);
  assert.match(src, /boundary\.addEventListener\("change"/);

  const watch = (value) => ({
    value, checked: true, disabled: false, listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; }
  });
  const box = watch("");
  const boundary = watch("hard");
  const pad = watch("5");
  const inputs = new Map([
    ["slice_to_beat", box],
    ["slice_boundary", boundary],
    ["slice_pad_ms", pad]
  ]);
  const sync = new Function(
    "settingsState",
    extract("syncSliceDeps") + "\nreturn syncSliceDeps;"
  )({ inputs });

  sync();
  assert.equal(pad.disabled, true, "a hard boundary takes no pad, so the box is dead");

  boundary.value = "padded";
  boundary.listeners.change();
  assert.equal(pad.disabled, false, "a padded boundary is exactly when the pad matters");

  boundary.value = "hard";
  boundary.listeners.change();
  assert.equal(pad.disabled, true, "back to hard, back to grey");

  // The parent is still the gate: unticking the slice box kills the whole
  // chain, even with the boundary stored as padded.
  boundary.value = "padded";
  box.checked = false;
  box.listeners.change();
  assert.equal(pad.disabled, true, "the slice box is off, so nothing downstream is live");

  box.checked = true;
  box.listeners.change();
  assert.equal(pad.disabled, false, "ticking the box back wakes the pad row up");
  assert.equal(pad.value, "5", "a greyed row keeps its value");

  // A bridge that sends no beat-slice rows beyond the box must not throw.
  inputs.delete("slice_boundary");
  inputs.delete("slice_pad_ms");
  assert.doesNotThrow(() => sync());
});

test("the speech shortcut sets the band, never posts itself", () => {
  const src = extract("installSpeechPreset");
  assert.match(src, /highpass_hz/);
  assert.match(src, /lowpass_hz/);
  assert.match(src, /Isolate audio speech/);
  assert.doesNotMatch(src, /settingsState\.inputs\.set/);
  assert.doesNotMatch(src, /collectValues/);
  // The call site: without it the shortcut never appears in the panel.
  assert.match(extract("renderFields"), /installSpeechPreset\(host\)/);
  // The band's values, not merely that some value is written.
  assert.match(content, /SPEECH_BAND = \{ highpass_hz: 200, lowpass_hz: 3000 \}/);
  // Both filters on and both cutoffs at the band: an AND, not an OR.
  assert.match(src, /matchesSpeechBand\(boxes\.highpass, true\)\s*&&/);
  // Each cutoff gets its own frequency, and the two are never swapped.
  assert.match(src, /setSpeechBandControl\(boxes\.highpass_hz, SPEECH_BAND\.highpass_hz\)/);
  assert.match(src, /setSpeechBandControl\(boxes\.lowpass_hz, SPEECH_BAND\.lowpass_hz\)/);
  // Ticking writes the cutoffs; unticking only clears the two boxes.
  assert.match(src, /if \(box\.checked\) \{/);
  // The shortcut's own listener. A bare /addEventListener\("change"/ would not
  // do: the sibling loop at :817 also matches it, so this names the box.
  assert.match(src, /box\.addEventListener\("change"/);
  // The checkbox branch compares, it does not merely read.
  assert.match(extract("matchesSpeechBand"), /input\.checked === want/);
  // The early return: an older bridge without the low-pass sends no row, so
  // the shortcut must bail rather than install a half-wired preset.
  assert.match(src, /if \(SPEECH_KEYS\.some\(\(key\) => !boxes\[key\]\)\) return;/);
  // The four fields re-derive the tick when one of them is edited by hand:
  // without this loop the box goes stale and claims a band that is not set.
  assert.match(src, /boxes\[key\]\.addEventListener\("change", sync\)/);
});

// --- quick toggles beside the set button -----------------------------------

// Pull the two quick-toggle helpers out of content.js with the same speech
// constants the widget uses, so the tests run the shipped bodies.
function quickFns() {
  const src = extract("quickOnValues") + "\n" + extract("quickPatch");
  return new Function("SPEECH_BAND", "SPEECH_KEYS",
    src + "\nreturn { quickOnValues, quickPatch };")(
    { highpass_hz: 200, lowpass_hz: 3000 },
    ["highpass", "highpass_hz", "lowpass", "lowpass_hz"]);
}

test("the set button shares its row with two stacked quick toggles", () => {
  assert.match(content, /<div class="setrow">/);
  assert.match(content, /<button class="quick qbpm"[^>]*>BPM<\/button>/);
  assert.match(content, /<button class="quick qvox"[^>]*>VOX<\/button>/);
  const start = content.indexOf(".setrow {");
  assert.ok(start !== -1, "the setrow styles must exist");
  const css = content.slice(start, content.indexOf(".hint {", start));
  // The set button takes 75% and the column of toggles the rest.
  assert.match(css, /grid-template-columns: 75% minmax\(0, 1fr\)/);
  assert.match(css, /\.quicks \{[^}]*grid-template-rows: 1fr 1fr/);
  // Orange while off, the armed set button's green while on.
  assert.match(css, /\.quick \{[^}]*background: #f08c2e/);
  assert.match(css, /\.quick\.on \{ background: #3ecf8e; \}/);
  // Both clicks wired, and render paints the on state from the values.
  assert.match(content, /el\.qbpm\.addEventListener\("click"/);
  assert.match(content, /el\.qvox\.addEventListener\("click"/);
  assert.match(extract("render"), /el\.qbpm\.classList\.toggle\("on", bpmOn\)/);
  assert.match(extract("render"), /el\.qvox\.classList\.toggle\("on", voxOn\)/);
});

test("a quick toggle patches the real settings, never a key of its own", () => {
  const { quickOnValues, quickPatch } = quickFns();
  const base = { slice_to_beat: true, highpass: false, highpass_hz: 80,
    lowpass: false, lowpass_hz: 16000 };
  assert.equal(quickOnValues(base, "slice_to_beat"), true);
  assert.equal(quickOnValues(base, "speech"), false);
  assert.deepEqual(quickPatch(base, "slice_to_beat"), { slice_to_beat: false });
  const vox = quickPatch(base, "speech");
  assert.deepEqual(vox, { highpass: true, highpass_hz: 200,
    lowpass: true, lowpass_hz: 3000 });
  assert.ok(!("isolate_speech" in vox));
  // Once on, VOX reads on and the next click clears only the two filters,
  // the same way the panel's speech checkbox does.
  const on = { ...base, ...vox };
  assert.equal(quickOnValues(on, "speech"), true);
  assert.deepEqual(quickPatch(on, "speech"), { highpass: false, lowpass: false });
  // Filters on a different band, or half the band, are not VOX.
  assert.equal(quickOnValues({ ...on, lowpass_hz: 12000 }, "speech"), false);
  assert.equal(quickOnValues({ ...on, highpass: false }, "speech"), false);
  // An older bridge missing the keys gets no patch and no crash; the click
  // turns into a message instead of a forced write.
  assert.equal(quickPatch({ slice_to_beat: true }, "speech"), null);
  assert.equal(quickPatch({}, "slice_to_beat"), null);
  assert.equal(quickPatch(null, "slice_to_beat"), null);
  assert.equal(quickPatch(base, "bogus"), null);
});

test("a quick toggle saves its patch and reverts when the bridge refuses", async () => {
  const { quickOnValues, quickPatch } = quickFns();
  const src = "let quickBusy = false;\nasync " + extract("toggleQuick")
    + "\nreturn toggleQuick;";
  const base = { slice_to_beat: false, highpass: false, highpass_hz: 80,
    lowpass: false, lowpass_hz: 16000 };
  const make = (reply) => {
    const posts = [];
    const cached = [];
    const applied = [];
    const statuses = [];
    const settingsState = { values: { ...base } };
    const toggleQuick = new Function(
      "settingsState", "ui", "quickPatch", "quickOnValues", "syncSettings",
      "cacheSettings", "applySettings", "render", "setStatus", "ask",
      "showOffline", src)(
      settingsState, { busy: false }, quickPatch, quickOnValues,
      async () => ({ ok: true }),
      (cfg) => cached.push(cfg),
      (cfg) => applied.push(cfg),
      () => {},
      (text, kind) => statuses.push({ text, kind }),
      async (message) => { posts.push(message); return reply(message); },
      (text) => statuses.push({ text, kind: "offline" }));
    return { toggleQuick, settingsState, posts, cached, applied, statuses };
  };

  // Success: one partial settingsSave, the full settings come back merged and
  // are cached, applied and re-rendered. No pseudo-key leaves the widget.
  const ok = make((message) => ({ ok: true,
    settings: { ...base, ...message.payload } }));
  await ok.toggleQuick("speech");
  assert.equal(ok.posts.length, 1);
  assert.equal(ok.posts[0].type, "settingsSave");
  assert.deepEqual(ok.posts[0].payload,
    { highpass: true, highpass_hz: 200, lowpass: true, lowpass_hz: 3000 });
  assert.equal(ok.settingsState.values.highpass, true);
  assert.equal(ok.cached.length, 1);
  assert.equal(ok.applied.length, 1);
  assert.equal(ok.statuses.length, 0);

  await ok.toggleQuick("slice_to_beat");
  assert.deepEqual(ok.posts[1].payload, { slice_to_beat: true });
  assert.equal(ok.settingsState.values.slice_to_beat, true);

  // Refusal: the optimistic flip is rolled back and the error is shown.
  const bad = make(() => ({ ok: false, error: "unknown setting 'highpass'" }));
  await bad.toggleQuick("speech");
  assert.equal(bad.settingsState.values.highpass, false);
  assert.equal(bad.settingsState.values.lowpass, false);
  assert.equal(bad.cached.length, 0);
  assert.equal(bad.applied.length, 0);
  assert.equal(bad.statuses.at(-1).kind, "err");
  assert.match(bad.statuses.at(-1).text, /unknown setting/);

  // Bridge down: the offline path, not a generic error.
  const off = make(() => ({ ok: false, offline: true, error: "bridge offline" }));
  await off.toggleQuick("slice_to_beat");
  assert.equal(off.settingsState.values.slice_to_beat, false);
  assert.equal(off.statuses.at(-1).kind, "offline");

  // A bridge that does not carry the key: nothing is posted at all.
  const old = make(() => ({ ok: true }));
  old.settingsState.values = { slice_to_beat: true };
  await old.toggleQuick("speech");
  assert.equal(old.posts.length, 0);
  assert.equal(old.statuses.at(-1).kind, "err");
});

// Save closes the panel on success, exactly like Cancel, and reports the card
// note on the main status line instead of inside the (now gone) panel. Greps
// the SHIPPED saveSettings body so dropping the close or the status line fails
// here rather than only in a browser.
test("a successful save leaves the panel like cancelling does", () => {
  const src = extract("saveSettings");
  // The panel closes on success...
  assert.match(src, /closeSettings\(\)/);
  // ...exactly once, and only after the failed-save branch has already
  // returned: a rejected save must keep the panel (with its error text) open.
  assert.equal((src.match(/closeSettings\(\)/g) || []).length, 1);
  const failReturn = src.indexOf("if (!reply.ok)");
  assert.ok(failReturn !== -1, "the failure branch must stay in saveSettings");
  assert.ok(src.indexOf("closeSettings()") > failReturn,
    "closeSettings() must sit after the failed-save return");
  // ...but both of those pins survive moving closeSettings() one line down,
  // INSIDE the failure branch: the count stays 1 and the index stays after the
  // opener, while the panel would silently shut on a rejected save and the
  // user would never read the error. So pin the branch itself -- the slice
  // from its `if (!reply.ok) {` opener to its own `return;` must not close the
  // panel.
  const failEnd = src.indexOf("return;", failReturn);
  assert.ok(failEnd !== -1, "the failed-save branch must still return");
  assert.doesNotMatch(src.slice(failReturn, failEnd), /closeSettings\(\)/,
    "the failed-save branch must keep the panel open");
  // ...and the close is not conditional on being idle. The guard below only
  // silences the status line while a send is in flight; folding the close into
  // it would leave the panel up on a successful save that happened mid-send.
  assert.doesNotMatch(src, /if \(!ui\.busy\) \{[\s\S]{0,60}?closeSettings\(\)/,
    "the panel must close on every successful save, not only when idle");
  // The card note no longer goes into the panel...
  assert.doesNotMatch(src, /setSMsg\(msg/);
  // ...it is the status line message, warn-styled when the card has a caveat.
  assert.match(src, /setStatus\(message, kind\)/);
  assert.match(src, /message = card\.error \|\| card\.warning/);
  assert.match(src, /kind = "warn"/);
  // An unchanged save carries no card_config at all, so the read must tolerate
  // its absence.
  assert.match(src, /reply\.card_config \|\| \{\}/);
  // A written card says so on the status line.
  assert.match(src, /config\.txt written/);
});

// A beat-slice that finds no BPM still ships. The tool exits zero and carries
// the wording back in job.result.warning, so the widget must say it under the
// success line. Both cases run the SHIPPED pollJob body against stub bridge
// replies; strip the warn branch and the warning test fails.
function runPollJob(result) {
  const calls = [];
  // pollJob is async; extract() drops the keyword, so put it back or the
  // Function body throws a SyntaxError on its first await.
  const pollJob = new Function(
    "ask", "sleep", "setStatus", "showOffline", "POLL_LIMIT_MS", "POLL_MS",
    "async " + extract("pollJob") + "\nreturn pollJob;"
  )(
    async () => ({ status: "done", result }),
    async () => {},
    (text, kind) => calls.push({ text, kind }),
    () => {},
    1000,
    0
  );
  return pollJob("job-1").then((done) => ({ done, calls }));
}

test("a done job with a warning surfaces it under the success line", async () => {
  const { done, calls } = await runPollJob({
    tape: "B", slot: 1, start: 0, end: 8, speed: 1, mode: "bump",
    transport: "card", warning: "No BPM found, cannot reslice"
  });
  assert.equal(done, true);
  assert.ok(calls.length > 0, "the done branch must write a status");
  const last = calls[calls.length - 1];
  assert.match(last.text, /saved \u2192 B\/1\.WAV/, "the success line must survive");
  assert.ok(last.text.includes("No BPM found, cannot reslice"),
    `the warning must be shown: ${JSON.stringify(last.text)}`);
  assert.equal(last.kind, "ok");
});

test("a done job with no warning walks the unchanged success path", async () => {
  const { done, calls } = await runPollJob({
    tape: "B", slot: 2, start: 0, end: 8, speed: 1, mode: "append",
    transport: "card"
  });
  assert.equal(done, true);
  const last = calls[calls.length - 1];
  assert.match(last.text, /saved \u2192 B\/2\.WAV/);
  assert.doesNotMatch(last.text, /No BPM/);
  assert.doesNotMatch(last.text, /warning/i);
  assert.equal(last.kind, "ok");
});

// The saved line leads with the length of the WAV on the deck. 19 s heard at
// 1.65x ships 11.5 s: the line must say 11.5s, with the picked range after.
test("the saved line shows the shipped length, then the picked range", async () => {
  const { calls } = await runPollJob({
    tape: "G", slot: 1, start: 28, end: 47, speed: 1.65, mode: "append",
    transport: "usb", seconds: 11.52
  });
  const last = calls[calls.length - 1];
  assert.match(last.text, /saved → G\/1\.WAV · 11\.5s \(from 19s @ 1\.65x\)/);
});

test("at 1x with nothing cut the saved line is just the length", async () => {
  const sameLength = await runPollJob({
    tape: "B", slot: 2, start: 0, end: 8, speed: 1, mode: "append",
    transport: "card", seconds: 8.0
  });
  assert.match(sameLength.calls.at(-1).text, /B\/2\.WAV · 8s\n/);
  // A beat cut at 1x shortens it, so the range comes back.
  const cut = await runPollJob({
    tape: "B", slot: 2, start: 0, end: 8, speed: 1, mode: "append",
    transport: "card", seconds: 6.04
  });
  assert.match(cut.calls.at(-1).text, /B\/2\.WAV · 6s \(from 8s\)\n/);
  // An older tool sends no seconds: the range alone, as before.
  const old = await runPollJob({
    tape: "B", slot: 2, start: 0, end: 8, speed: 1.5, mode: "append",
    transport: "card"
  });
  assert.match(old.calls.at(-1).text, /B\/2\.WAV · 8s @ 1\.50x\n/);
});

// --- toolbar popup: show switch, bridge status, stop ------------------------

const popupHtml = readFileSync(join(ext, "popup.html"), "utf8");
const popup = readFileSync(join(ext, "popup.js"), "utf8");

test("the toolbar button opens the popup, which loads its own script", () => {
  assert.equal(manifest.action.default_popup, "popup.html");
  assert.match(popupHtml, /<script src="popup\.js"><\/script>/);
  // MV3 refuses inline script in extension pages.
  assert.doesNotMatch(popupHtml, /<script>/);
  assert.match(popupHtml, /Show the panel on video pages/);
});

test("the popup switch and every panel share one storage key", () => {
  assert.match(popup, /const SHOW_KEY = "spottytubeShow"/);
  assert.match(content, /"spottytubeShow"\]/);
  assert.match(content, /changes\.spottytubeShow/);
  assert.match(content, /chrome\.storage\.onChanged\.addListener/);
});

test("a hidden panel stops asking the bridge until it is shown again", () => {
  const fn = extract("applyShown");
  assert.match(fn, /host\.style\.display = ui\.shown \? "" : "none"/);
  assert.match(fn, /if \(ui\.shown\) refreshStatus\(\)/);
  assert.match(content, /else if \(ui\.shown\) refreshStatus\(\)/);
  // A switch left off must not flash the panel on load.
  assert.match(content, /host\.style\.display = "none";[^\n]*\r?\n\s*hostParent\(\)\.appendChild\(host\)/);
});

test("stop posts /stop and the popup says how to start the bridge again", () => {
  assert.match(background, /stop: \(\) => call\("\/stop", \{ method: "POST" \}\)/);
  assert.match(popup, /type: "stop"/);
  assert.match(popup, /install-windows\.cmd/);
  assert.match(popup, /install-linux\.sh/);
  assert.match(popup, /systemctl --user start spottytube-bridge/);
});

test("the popup points a 'below' hint at the panel, where the card list is", () => {
  const setDetail = (node, text) => { node.text = text; };
  const node = () => ({});
  const el = { card: node() };
  const src = popup.match(/function showCard\([^)]*\) \{[\s\S]*?\r?\n\}/);
  assert.ok(src, "could not extract showCard() from popup.js");
  const showCard = new Function("el", "setDetail", src[0] + "\nreturn showCard;")(el, setDetail);
  showCard({ ok: true, ready: false, hint: "2 Spotykach cards are in: choose the one to use below" });
  assert.equal(el.card.text, "2 Spotykach cards are in: choose the one to use in the panel on a video page");
  showCard({ ok: true, ready: false, hint: "the card in D:\\ is read-only: check its lock switch" });
  assert.equal(el.card.text, "the card in D:\\ is read-only: check its lock switch");
});

test("the popup restarts the bridge and waits for it to answer again", () => {
  assert.match(popupHtml, /class="restart"/);
  assert.match(popup, /type: "restart"/);
  const fn = popup.slice(popup.indexOf("async function restartBridge"),
                         popup.indexOf("async function stopBridge"));
  assert.match(fn, /type: "health"/);
  assert.match(fn, /reply\.check/);
  assert.match(popup, /el\.restart\.addEventListener\("click", restartBridge\)/);
});

// Start runs the shipped startHost and startBridge against a fake browser: the
// helper the installer registered, or no helper at all.
function loadStart(native, healthy) {
  const notes = [];
  const sent = [];
  let refreshed = 0;
  const node = () => ({ hidden: true, disabled: false, textContent: "", innerHTML: "" });
  const el = { launch: node(), start: node(), note: node() };
  const chrome = {
    runtime: {
      lastError: undefined,
      sendNativeMessage(host, message, done) {
        sent.push([host, message]);
        if (native.error) chrome.runtime.lastError = { message: native.error };
        done(native.reply);
        chrome.runtime.lastError = undefined;
      }
    }
  };
  const src = popup.slice(popup.indexOf("function startHost"),
                          popup.indexOf("async function stopBridge"));
  const startBridge = new Function(
    "chrome", "el", "setDetail", "startHelp", "ask", "sleep", "refresh",
    "START_HOST", "RESTART_WAIT_MS", "RESTART_POLL_MS",
    src + "\nreturn startBridge;"
  )(chrome, el, (n, text, error) => notes.push({ text, error: Boolean(error) }),
    async () => "To start it now, double-click <code>install-windows.cmd</code>",
    async () => ({ ok: healthy }), async () => {}, async () => { refreshed += 1; },
    "com.spottytube.start", 50, 0);
  return { startBridge, el, notes, sent, refreshed: () => refreshed };
}

test("Start asks the registered helper, then waits for the bridge", async () => {
  assert.match(popupHtml, /class="launch"/);
  assert.match(popup, /el\.launch\.addEventListener\("click", startBridge\)/);
  assert.ok(manifest.permissions.includes("nativeMessaging"));
  const run = loadStart({ reply: { ok: true, check: "the log" } }, true);
  await run.startBridge();
  assert.deepEqual(run.sent, [["com.spottytube.start", { action: "start" }]]);
  assert.equal(run.refreshed(), 1);
  assert.equal(run.notes.at(-1).text, "Started.");
});

test("Start without the helper says how to set it up and start by hand", async () => {
  const run = loadStart({ error: "Specified native messaging host not found." }, false);
  await run.startBridge();
  assert.match(run.notes.at(-1).text, /isn't set up in this browser yet/);
  assert.equal(run.notes.at(-1).error, true);
  assert.equal(run.el.start.hidden, false);
  assert.match(run.el.start.innerHTML, /install-windows\.cmd/);
  assert.equal(run.el.launch.disabled, false, "Start can be tried again");
});

test("a helper that could not start the bridge passes its reason on", async () => {
  const run = loadStart({ reply: { ok: false, error: "Unit not found." } }, false);
  await run.startBridge();
  assert.equal(run.notes.at(-1).text, "The bridge did not start: Unit not found.");
  const slow = loadStart({ reply: { ok: true, check: "the log in C:\\x" } }, false);
  await slow.startBridge();
  assert.match(slow.notes.at(-1).text, /did not answer within 15 s\. Check: the log in C:\\x/);
});

test("the popup puts only its own fixed text through innerHTML", () => {
  const sets = popup.match(/\.innerHTML = [^;]+;/g) || [];
  assert.deepEqual(sets, [".innerHTML = await startHelp();"]);
});

// --- card list --------------------------------------------------------------

test("the worker posts the card choices to the bridge", () => {
  assert.match(background, /cards: \(\) => call\("\/cards"\)/);
  assert.match(background, /cardUse: \(msg\) => call\("\/cards\/use"/);
  assert.match(background, /cardSetup: \(msg\) => call\("\/cards\/setup"/);
});

test("a hidden schema field is left out of the settings panel", () => {
  assert.match(extract("renderFields"), /field\.section === section\.key && !field\.hidden/);
});

test("each card row offers the action that fits it", () => {
  // The shipped renderCards against a stub DOM.
  const node = () => ({
    children: [], className: "", textContent: "", title: "", listeners: {},
    append(...kids) { this.children.push(...kids); },
    addEventListener(type, fn) { this.listeners[type] = fn; }
  });
  const el = { cards: node() };
  const chosen = [];
  const render = new Function(
    "el", "document", "cardInfo", "chooseCard", "forgetFolder", "browseFolder",
    extract("cardButton") + "\n" + extract("renderCards") + "\nreturn renderCards;"
  )(el, { createElement: node }, () => "", (...args) => chosen.push(args),
    () => {}, () => {});
  render([
    { root: "E:\\", label: "SPOTY", sk: true, writable: true, in_use: true },
    { root: "F:\\", label: "", sk: true, writable: true, in_use: false },
    { root: "G:\\", label: "", sk: false, writable: true, in_use: false },
    { root: "H:\\", label: "", sk: false, writable: false, in_use: false }
  ]);
  const rows = el.cards.children;
  const button = (row) => row.children.find((kid) => kid.className === "cuse");
  assert.equal(rows.length, 4);
  assert.equal(button(rows[0]), undefined, "the card in use needs no button");
  assert.equal(button(rows[1]).textContent, "Use this card");
  assert.equal(button(rows[2]).textContent, "Set up as Spotykach card");
  assert.equal(button(rows[3]), undefined, "a locked card can't be set up");
  button(rows[2]).listeners.click();
  assert.deepEqual(chosen.map((args) => args.slice(0, 2)), [["cardSetup", "G:\\"]]);
  assert.equal(el.cards.hidden, false);
  render(null);
  assert.equal(el.cards.hidden, true);
});

// A folder stands in for the card when nothing else can take a sample. Runs
// the shipped syncCards and renderCards against a stub DOM and a stub bridge.
function loadFolderList(cardsReply) {
  const node = () => ({
    children: [], className: "", textContent: "", title: "", listeners: {},
    append(...kids) { this.children.push(...kids); },
    addEventListener(type, fn) { this.listeners[type] = fn; }
  });
  const el = { cards: node() };
  const clicks = [];
  const sync = new Function(
    "el", "document", "cardInfo", "chooseCard", "forgetFolder", "browseFolder", "ask",
    extract("cardButton") + "\n" + extract("renderCards") + "\n"
      + "async " + extract("syncCards") + "\nreturn syncCards;"
  )(el, { createElement: node }, () => "", () => {},
    () => clicks.push("forget"), () => clicks.push("browse"),
    async () => cardsReply);
  const buttons = () => el.cards.children.flatMap((kid) =>
    kid.className === "cuse" ? [kid] : kid.children.filter((c) => c.className === "cuse"));
  return { sync, el, clicks, buttons };
}

test("with nothing to take a sample the list offers a folder", async () => {
  const run = loadFolderList({ ok: true, cards: [], folder: null });
  await run.sync({ ok: true, ready: false, transport: null });
  assert.equal(run.el.cards.hidden, false);
  const [button] = run.buttons();
  assert.equal(button.textContent, "Choose a folder\u2026");
  button.listeners.click();
  assert.deepEqual(run.clicks, ["browse"]);
});

test("a folder in use shows its row with Forget, and USB hides it all", async () => {
  const folder = { root: "D:\\SK copy", found: true, in_use: true };
  const run = loadFolderList({ ok: true, cards: [], folder });
  await run.sync({ ok: true, ready: true, transport: "card", card: { folder: true } });
  const row = run.el.cards.children[0];
  assert.equal(row.children[0].textContent, "D:\\SK copy");
  assert.equal(row.children[1].textContent, "folder \u00b7 in use");
  assert.deepEqual(run.buttons().map((b) => b.textContent),
                   ["Forget this folder", "Choose another folder\u2026"]);
  run.buttons()[0].listeners.click();
  assert.deepEqual(run.clicks, ["forget"]);
  await run.sync({ ok: true, ready: true, transport: "usb" });
  assert.equal(run.el.cards.hidden, true);
});

test("a set-up card in a reader wins: no folder is offered", async () => {
  const card = { root: "E:\\", label: "", sk: true, writable: true, in_use: true };
  const folder = { root: "D:\\SK copy", found: true, in_use: false };
  const run = loadFolderList({ ok: true, cards: [card], folder });
  await run.sync({ ok: true, ready: true, transport: "card", card: {} });
  assert.equal(run.el.cards.hidden, true);
});

// The send button names where the sample goes, so a card taking over from the
// folder (or USB from both) shows on the button itself.
test("the send button names the deck, the card or the folder", () => {
  const label = new Function("ui",
    extract("destination") + "\n" + extract("sendLabel") + "\n" + extract("sendTitle")
      + "\nreturn () => [sendLabel(), sendTitle()];");
  const at = (ui) => label(ui)();
  assert.deepEqual(at({ ready: true, transport: "usb", card: null }),
                   ["Send to deck", "sends to the Spotykach over USB"]);
  assert.deepEqual(at({ ready: true, transport: "card", card: { root: "E:\\" } }),
                   ["Save to card", "saves to the card in E:\\"]);
  assert.deepEqual(at({ ready: true, transport: "card", card: { root: "D:\\copy", folder: true } }),
                   ["Save to folder", "saves to the folder D:\\copy"]);
  assert.deepEqual(at({ ready: false, transport: null, card: null }), ["Send to deck", ""]);
  assert.match(extract("render"), /el\.send\.textContent = ui\.busy \? "Working\\u2026" : sendLabel\(\)/);
  assert.match(content, /showOnline\(status\.transport, status\.card \|\| null\)/);
});

test("a sample saved to the folder says so on the saved line", async () => {
  const { calls } = await runPollJob({
    tape: "G", slot: 4, start: 0, end: 8, speed: 1, mode: "append",
    transport: "card", folder: true, seconds: 8
  });
  assert.match(calls.at(-1).text, /appended to the first free slot \u00b7 via folder/);
});

// A cable plugged in or a card inserted must turn the dot green without a page
// reload: a red panel asks often, and coming back to the tab asks at once.
test("a red panel re-checks often and on return to the tab", () => {
  assert.match(content, /const STATUS_WAIT_MS = 5000;/);
  assert.match(content, /const STATUS_READY_MS = 20000;/);
  assert.match(content, /ui\.ready \? STATUS_READY_MS : STATUS_WAIT_MS/);
  assert.match(extract("refreshStatus"), /lastCheck = Date\.now\(\)/);
  assert.match(content, /document\.addEventListener\("visibilitychange", onVisible\)/);
  assert.match(extract("teardown"), /removeEventListener\("visibilitychange", onVisible\)/);
  assert.match(extract("onVisible"), /refreshStatus\(\)/);
});

// A folder path is one long unbroken word. A grid column sized to its content
// would grow past the panel and push LEN and the speed readout off the edge.
test("a long folder path wraps inside the panel and the popup", () => {
  assert.match(content, /\.body \{[^}]*grid-template-columns: minmax\(0, 1fr\)/);
  assert.match(content, /\.cards \{[^}]*grid-template-columns: minmax\(0, 1fr\)/);
  assert.match(content, /\.cname \{[^}]*overflow-wrap: anywhere/);
  assert.match(content, /\.status \{[^}]*overflow-wrap: anywhere/);
  assert.match(popupHtml, /section \{[^}]*grid-template-columns: minmax\(0, 1fr\)/);
  assert.match(popupHtml, /\.detail \{[^}]*overflow-wrap: anywhere/);
});

// Off YouTube the bar's label is the page's hostname, and a hostname is not
// bounded: it is a flex item's min-content, so it used to push the two buttons
// out of the 268px panel, where .panel's overflow:hidden clipped them. Losing
// the fold button while collapsed leaves the widget with no way back -- which
// is the "unusable, it stays collapsed" report from a non-YouTube page.
// Measured in Chromium before the fix: "player.vimeo.com" put .fold at
// right=277 and "media.some-very-long-cdn-hostname.example.com" at right=304,
// both past the panel's right edge. The label must give way, the buttons must
// not: min-width:0 plus an ellipsis on the label, flex:none on both buttons.
test("a long hostname cannot push the fold button out of the bar", () => {
  const vid = content.match(/\.vid \{[^}]*\}/);
  assert.ok(vid, "the .vid label rule is gone");
  assert.match(vid[0], /min-width: 0/);
  assert.match(vid[0], /text-overflow: ellipsis/);
  assert.match(vid[0], /white-space: nowrap/);
  // all:unset resets flex, so each rule has to state it after that reset.
  assert.match(content, /\.gear \{[^}]*flex: none/);
  assert.match(content, /\.fold \{[^}]*flex: none/);
  // A label that had to be cut is still readable: the bar's whole text goes on
  // the element's title.
  assert.match(content, /const label = sourceLabel\(\);[\s\S]{0,80}?el\.vid\.textContent = label;/);
  assert.match(content, /el\.vid\.title = label;/);
});

test("the folder dialog is polled until it closes, then the status refreshes", () => {
  assert.match(background, /cardBrowse: \(\) => call\("\/cards\/browse", \{ method: "POST"/);
  assert.match(background, /cardForget: \(\) => call\("\/cards\/forget", \{ method: "POST"/);
  const fn = extract("browseFolder");
  assert.match(fn, /type: "cardBrowse"/);
  assert.match(fn, /state\.browsing/);
  assert.match(fn, /type: "cards"/);
  assert.match(fn, /browse_error/);
  assert.match(fn, /refreshStatus\(\)/);
  assert.match(popup, /samples go to the folder/);
});

test("the card list follows every status check and hides for USB", () => {
  const sync = extract("syncCards");
  assert.match(sync, /status\.transport === "usb"/);
  assert.match(sync, /type: "cards"/);
  assert.match(extract("refreshStatus"), /await syncCards\(status\)/);
});

// --- page facts: any page with a playable video -----------------------------
// The widget is no longer YouTube-only. The page-fact layer is built from the
// SHIPPED text and run against plain stubs, so a rename or a dropped branch
// fails here instead of passing against a re-implementation.

function loadPageFacts({ hostname = "example.com", href = "https://example.com/a",
                          search = "", pathname = "/a", found = {}, roots = [],
                          resources = [] } = {}) {
  // deepQuery checks the document, then every open shadow root it can reach.
  // The stub exposes just that shape: querySelector for the selectors under
  // test, querySelectorAll("*") for the elements carrying a shadow root.
  const document = {
    querySelector: (sel) => (sel in found ? found[sel] : null),
    querySelectorAll: (sel) => (sel === "*" ? roots.map((root) => ({ shadowRoot: root })) : []),
  };
  const location = { hostname, href, search, pathname };
  // Resource timings are how a page that streams HLS sees its own playlist URL.
  const performance = {
    getEntriesByType: (type) => (type === "resource"
      ? resources.map((name) => ({ name }))
      : []),
  };
  const names = ["isYouTube", "videoId", "deepQuery", "findVideo", "isVideoJs",
                 "streamUrl", "sourceUrl", "mediaUrl", "sourceLabel", "sourceKind"];
  const src = names.map((name) => extract(name)).join("\n");
  return new Function(
    "document", "location", "performance",
    src + "\nreturn { findVideo, streamUrl, sourceUrl, mediaUrl, sourceLabel, sourceKind, videoId };"
  )(document, location, performance);
}

test("findVideo prefers the video.js tech, then YouTube's element, then any video", () => {
  const vjs = { id: "vjs" }, yt = { id: "yt" }, any = { id: "any" };
  assert.equal(loadPageFacts({ found: {
    "video.vjs-tech": vjs, "video.html5-main-video": yt, video: any
  } }).findVideo().id, "vjs");
  assert.equal(loadPageFacts({ found: {
    "video.html5-main-video": yt, video: any
  } }).findVideo().id, "yt");
  assert.equal(loadPageFacts({ found: { video: any } }).findVideo().id, "any");
});

test("findVideo returns null when no video element exists", () => {
  assert.equal(loadPageFacts({}).findVideo(), null);
});

test("findVideo finds a player that lives in a shadow root", () => {
  // The nfb.ca case: document.querySelector sees nothing, one open shadow root
  // holds the <video>. Without the walk this page gets no panel.
  const video = { id: "shadow-video", currentTime: 3 };
  const root = { querySelector: (sel) => (sel === "video" ? video : null),
                 querySelectorAll: () => [] };
  const page = loadPageFacts({ hostname: "www.nfb.ca",
    href: "https://www.nfb.ca/film/x/", roots: [root] });
  assert.equal(page.findVideo().id, "shadow-video");
  // And the panel's other page facts follow it, rather than reporting no video.
  assert.equal(page.sourceLabel(), "www.nfb.ca");
});

test("findVideo keeps the element it resolved while it stays connected", () => {
  // A shadow-root walk per poll would be wasteful, so the answer is cached; a
  // player that gets replaced must not stay cached.
  const first = { id: "first", isConnected: true };
  const second = { id: "second", isConnected: true };
  let calls = 0;
  const document = {
    querySelector: (sel) => (sel === "video" ? (calls++ === 0 ? first : second) : null),
    querySelectorAll: () => [],
  };
  const findVideo = new Function("document", extract("deepQuery") + "\n" + extract("findVideo") + "\nreturn findVideo;")(document);
  assert.equal(findVideo().id, "first");
  assert.equal(findVideo().id, "first");   // cached, querySelector not asked again
  first.isConnected = false;               // player replaced by the page
  assert.equal(findVideo().id, "second");
});

test("position reads the element findVideo resolved", () => {
  const vjs = { id: "vjs", currentTime: 42.5 };
  const any = { id: "any", currentTime: 7 };
  const position = new Function(
    "document", "location",
    extract("deepQuery") + "\n" + extract("findVideo") + "\n" + extract("position") + "\nreturn position;"
  )({ querySelector: (sel) => (sel in { "video.vjs-tech": vjs, video: any } ? { "video.vjs-tech": vjs, video: any }[sel] : null),
      querySelectorAll: () => [] },
    { hostname: "example.com", href: "https://example.com/a", search: "", pathname: "/a" });
  assert.equal(position(), 42.5);
  const none = new Function(
    "document", "location",
    extract("deepQuery") + "\n" + extract("findVideo") + "\n" + extract("position") + "\nreturn position;"
  )({ querySelector: () => null, querySelectorAll: () => [] }, { hostname: "example.com" });
  assert.equal(none(), null);
});

test("a video.js player's media URL rides along, and the page stays the address", () => {
  // The page URL is what a downloader's own extractor wants: it mints a fresh
  // signed URL and knows the headers the CDN demands. The media URL the player
  // was fed is kept as the fallback for a player that has no working extractor.
  const tech = { currentSrc: "https://cdn.example.com/film.mp4", src: "https://cdn.example.com/film.webm" };
  const page = loadPageFacts({ hostname: "player.example.com",
    href: "https://player.example.com/page",
    found: { "video.vjs-tech": tech, ".video-js": {} } });
  assert.equal(page.sourceUrl(), "https://player.example.com/page");
  assert.equal(page.mediaUrl(), "https://cdn.example.com/film.mp4");
});

test("a video with no src sends no media URL at all", () => {
  // Lazy-loaded media: sending an empty second address would be a guess, so the
  // page URL stands alone and the tool never learns about a field it cannot use.
  const tech = { currentSrc: "", src: "" };
  const page = loadPageFacts({ hostname: "player.example.com",
    href: "https://player.example.com/page",
    found: { "video.vjs-tech": tech } });
  assert.equal(page.sourceUrl(), "https://player.example.com/page");
  assert.equal(page.mediaUrl(), "");
});

test("a blob player's playlist rides along behind the page", () => {
  // The blob address exists only inside the page: the bridge rejects it
  // ("url must be an http(s) URL") and no downloader could open it. The playlist
  // the stream was built from is the only useful second address, and it is a
  // short-lived signed one, so it must never be the first.
  const media = { currentSrc: "blob:https://player.example.com/e4d270ef-0d49-4952" };
  const master = "https://cdn.example.net/hls/534670/534670.m3u8?Signature=abc&Key-Pair-Id=K1";
  const page = loadPageFacts({ hostname: "player.example.com",
    href: "https://player.example.com/film/rip_a_remix_manifesto/",
    found: { "video.vjs-tech": media }, resources: [
      "https://player.example.com/main.js",
      master + "#expires=1796552413",
      // a variant playlist: the master already lists it, so it is not the answer
      "https://cdn.example.net/hls/534670/1080p/index.m3u8?Signature=abc",
      "https://cdn.example.net/hls/534670/5Mbps_00013.ts?Signature=abc",
    ] });
  assert.equal(page.sourceUrl(), "https://player.example.com/film/rip_a_remix_manifesto/");
  assert.equal(page.mediaUrl(), master);

  // Whatever the page does, no blob: may reach the bridge.
  assert.match(extract("mediaUrl"), /if \(\/\^https\?:\/i\.test\(media\)\) return media;/);
  const blob = loadPageFacts({ hostname: "player.example.org",
    href: "https://player.example.org/embed/7",
    found: { video: { currentSrc: "blob:https://player.example.org/5f2" } } });
  assert.equal(blob.mediaUrl(), "");
  assert.equal(blob.sourceUrl(), "https://player.example.org/embed/7");

  // A player that is not video.js: the page URL is the address, the playlist
  // the fallback.
  const other = loadPageFacts({ hostname: "player.example.org",
    href: "https://player.example.org/embed/7",
    found: { video: { currentSrc: "blob:https://player.example.org/5f2" } },
    resources: ["https://cdn.example.net/live/index.m3u8?t=9"] });
  assert.equal(other.sourceUrl(), "https://player.example.org/embed/7");
  assert.equal(other.mediaUrl(), "https://cdn.example.net/live/index.m3u8?t=9");
});

test("streamUrl takes the first playlist and skips segments", () => {
  // The master is requested before its variants, so the first playlist entry is
  // the one that lists every quality.
  const page = loadPageFacts({ resources: [
    "blob:https://www.nfb.ca/x",
    "https://cdn.example.net/a/master.m3u8?Signature=abc#expires=1",
    "https://cdn.example.net/a/1080p/index.m3u8?Signature=abc",
    "https://cdn.example.net/a/seg_00001.ts",
  ] });
  assert.equal(page.streamUrl(), "https://cdn.example.net/a/master.m3u8?Signature=abc");
  assert.equal(loadPageFacts({ resources: ["https://cdn.example.net/a/seg_1.ts"] }).streamUrl(), "");
  const dash = loadPageFacts({ resources: ["https://cdn.example.net/d/manifest.mpd?tok=1#frag"] });
  assert.equal(dash.streamUrl(), "https://cdn.example.net/d/manifest.mpd?tok=1");
});

test("sourceUrl keeps YouTube's canonical watch URL", () => {
  const yt = { currentTime: 0 };
  const watch = loadPageFacts({ hostname: "www.youtube.com",
    href: "https://www.youtube.com/watch?v=abc12345678&t=30s",
    search: "?v=abc12345678&t=30s", pathname: "/watch",
    found: { "video.html5-main-video": yt } });
  assert.equal(watch.sourceUrl(), "https://www.youtube.com/watch?v=abc12345678");
  assert.equal(watch.mediaUrl(), "");
  const shorts = loadPageFacts({ hostname: "m.youtube.com",
    href: "https://m.youtube.com/shorts/abc12345678",
    search: "", pathname: "/shorts/abc12345678" });
  assert.equal(shorts.sourceUrl(), "https://www.youtube.com/watch?v=abc12345678");
});

test("sourceUrl sends the page URL on any other player", () => {
  const page = loadPageFacts({ hostname: "video.example.org",
    href: "https://video.example.org/clip/9", found: { video: {} } });
  assert.equal(page.sourceUrl(), "https://video.example.org/clip/9");
  assert.equal(page.mediaUrl(), "");
});

test("sourceLabel returns the hostname outside YouTube and the id on it", () => {
  const yt = loadPageFacts({ hostname: "www.youtube.com",
    href: "https://www.youtube.com/watch?v=abc12345678",
    search: "?v=abc12345678", pathname: "/watch",
    found: { "video.html5-main-video": {} } });
  assert.equal(yt.sourceLabel(), "abc12345678");
  const other = loadPageFacts({ hostname: "video.example.org", found: { video: {} } });
  assert.equal(other.sourceLabel(), "video.example.org");
});

test("sourceLabel says 'no video' only when there is genuinely none", () => {
  assert.equal(loadPageFacts({ hostname: "example.com" }).sourceLabel(), "no video");
});

test("sourceKind is youtube on youtube, vimeo on vimeo, videojs, generic otherwise", () => {
  assert.equal(loadPageFacts({ hostname: "www.youtube.com" }).sourceKind(), "youtube");
  assert.equal(loadPageFacts({ hostname: "vimeo.com" }).sourceKind(), "vimeo");
  assert.equal(loadPageFacts({ hostname: "player.vimeo.com" }).sourceKind(), "vimeo");
  assert.equal(loadPageFacts({ hostname: "film.example.com",
    found: { ".video-js": {} } }).sourceKind(), "videojs");
  assert.equal(loadPageFacts({ hostname: "video.example.org", found: { video: {} } }).sourceKind(), "generic");
  assert.equal(loadPageFacts({ hostname: "example.com" }).sourceKind(), "generic");
});

// --- broad injection + the activation gate ----------------------------------

test("the manifest injects the widget on all URLs", () => {
  assert.ok(manifest.content_scripts[0].matches.includes("*://*/*"),
    "broad injection is what lets a non-YouTube player mount at all");
});

test("content.js gates mounting on findVideo before attaching the shadow host", () => {
  const gate = content.indexOf("if (!findVideo() && !isYouTube()) {");
  assert.ok(gate > -1, "the mount gate must exist");
  assert.ok(gate < content.indexOf("host.attachShadow"),
    "the gate must run before the shadow host is attached");
  assert.ok(gate < content.indexOf("createPair()"),
    "the gate must run before the pair is built");

  // Run the SHIPPED preamble against stubs: an early return mounts nothing, a
  // fall-through reaches the marker.
  const start = content.indexOf("if (window.__spottytubeLoaded) return;");
  const end = content.indexOf("const pair = window.SpottySelection.createPair();");
  assert.ok(start > -1 && end > start, "the mount preamble must exist");
  const body = content.slice(start, end);
  const run = (found, youtube) => {
    let waits = 0;
    const out = new Function("window", "findVideo", "isYouTube", "waitForVideo",
      body + "\nreturn \"mounted\";")({}, () => found, () => youtube, () => { waits += 1; });
    return { out, waits };
  };

  const none = run(null, false);
  assert.equal(none.out, undefined,
    "a page with no playable video must leave no DOM footprint");
  assert.equal(none.waits, 1,
    "a page with no player YET must be watched for, not abandoned");
  assert.equal(run(null, true).out, "mounted",
    "YouTube mounts even before its player element exists");
  assert.equal(run({}, false).out, "mounted", "a page with a video mounts");
});

// --- per-player download-format choices --------------------------------------
// The bridge ships choices_by_player; the panel must not offer a selector the
// current player cannot satisfy (a muxed-only page has no audio-only stream, so
// plain bestaudio ERRORS there -- probed with yt-dlp -F on a direct media URL).

const FORMAT_FIELD = {
  key: "download_format",
  choices: [
    { value: "bestaudio/best", label: "robust" },
    { value: "bestaudio", label: "plain" },
    { value: "bestaudio[ext=m4a]/bestaudio", label: "m4a" },
    { value: "bestaudio[ext=webm]/bestaudio", label: "webm" }
  ],
  choices_by_player: {
    youtube: ["bestaudio/best", "bestaudio", "bestaudio[ext=m4a]/bestaudio",
              "bestaudio[ext=webm]/bestaudio"],
    vimeo: ["bestaudio/best", "bestaudio", "bestaudio[ext=m4a]/bestaudio",
            "bestaudio[ext=webm]/bestaudio"],
    videojs: ["bestaudio/best"],
    generic: ["bestaudio/best", "bestaudio", "bestaudio[ext=m4a]/bestaudio",
              "bestaudio[ext=webm]/bestaudio"]
  }
};

function playerChoicesFor(kind) {
  return new Function("sourceKind", extract("playerChoices") + "\nreturn playerChoices;")(
    () => kind);
}

test("playerChoices narrows to the player's list without reordering", () => {
  const values = (kind) => playerChoicesFor(kind)(FORMAT_FIELD).map((c) => c.value);
  assert.deepEqual(values("videojs"), ["bestaudio/best"]);
  assert.deepEqual(values("youtube"),
    ["bestaudio/best", "bestaudio", "bestaudio[ext=m4a]/bestaudio",
     "bestaudio[ext=webm]/bestaudio"]);
});

test("playerChoices falls back to the full list for a player with no map", () => {
  // A stale bridge, or a kind the schema has never heard of, must still render
  // a usable select instead of an empty one.
  const all = FORMAT_FIELD.choices.map((c) => c.value);
  const field = { ...FORMAT_FIELD, choices_by_player: { videojs: ["bestaudio/best"] } };
  assert.deepEqual(playerChoicesFor("generic")(field).map((c) => c.value), all);
  const bare = { ...FORMAT_FIELD, choices_by_player: undefined };
  assert.deepEqual(playerChoicesFor("videojs")(bare).map((c) => c.value), all);
});

test("playerChoices keeps a stored value the current player does not offer", () => {
  // Hiding it would make the <select> render the FIRST option and Save would
  // silently rewrite the stored choice (the Placement-mode/bump bug again).
  assert.deepEqual(
    playerChoicesFor("videojs")(FORMAT_FIELD, "bestaudio").map((c) => c.value),
    ["bestaudio/best", "bestaudio"]);
});

test("the settings panel builds its select from playerChoices", () => {
  assert.match(content, /playerChoices\(field, value\)/,
    "the select branch must use the per-player list, not field.choices directly");
});

// --- site access: the popup's one-click grant ------------------------------
// A page the browser has not granted the content script gets no panel, and an
// extension cannot ask from the page itself. The toolbar popup is a user
// gesture on the active tab, so it is the one place that can ask.

test("the manifest lets the popup read the tab URL and ask for host access", () => {
  assert.ok((manifest.permissions || []).includes("activeTab"),
    "tabs.query only returns the active tab's URL under activeTab");
  // Open to all sites by decision: no grant to click on a fresh install.
  assert.ok((manifest.host_permissions || []).includes("*://*/*"));
  // No optional entry may duplicate a required one: Chrome drops it with the
  // manifest warning "redundant with the required permissions", and it adds
  // nothing -- permissions.request() accepts required host permissions the
  // user withheld (site access "on click"), which is the only case the popup
  // grant ever runs.
  for (const p of manifest.optional_host_permissions || []) {
    assert.ok(!(manifest.host_permissions || []).includes(p),
      `optional ${p} duplicates a required permission and gets dropped with a warning`);
  }
  assert.ok(!(manifest.optional_host_permissions || []).includes("*://*/*"),
    "a broad optional entry duplicates host_permissions and makes Brave warn on load");
});

test("siteOrigin turns a page URL into the pattern a grant needs", () => {
  const src = popup.match(/function siteOrigin\([^)]*\) \{[\s\S]*?\r?\n\}/);
  assert.ok(src, "could not extract siteOrigin() from popup.js");
  const siteOrigin = new Function(src[0] + "\nreturn siteOrigin;")();
  // Each page must reduce to its own host, not to the registrable domain, so a
  // grant for www.one does not hand over the whole site.
  assert.equal(siteOrigin("https://www.nfb.ca/film/x/"), "https://www.nfb.ca/*");
  assert.equal(siteOrigin("https://rumble.com/v123-title.html"), "https://rumble.com/*");
  assert.equal(siteOrigin("https://player.example.net/video1/x"), "https://player.example.net/*");
  assert.equal(siteOrigin("http://127.0.0.1:8798/plain.html"), "http://127.0.0.1:8798/*");
  // Nothing a grant can name.
  assert.equal(siteOrigin("chrome://extensions"), null);
  assert.equal(siteOrigin("about:blank"), null);
  assert.equal(siteOrigin("not a url"), null);
  assert.equal(siteOrigin(undefined), null);
});

test("the popup offers the grant only when the page is out of reach", () => {
  assert.match(popupHtml, /class="grant"/);
  assert.match(popupHtml, /class="access"/);
  assert.match(popup, /chrome\.tabs\.query\(\{ active: true, currentWindow: true \}\)/);
  assert.match(popup, /chrome\.permissions\.contains\(\{ origins: \[origin\] \}\)/);
  assert.match(popup, /chrome\.permissions\.request\(\{ origins: \[origin\] \}\)/);
  // A grant adds host access for one origin only; the reload is what injects
  // the content script into the tab that is already open.
  assert.match(popup, /chrome\.tabs\.reload\(tab\.id\)/);
  assert.match(popup, /^\s*offerSiteAccess\(\);$/m);
});

// A live broadcast has no out-point to pick against: a player whose duration
// is open-ended sits at its seekable edge, and that edge is the broadcast
// clock. The panel must wait for a picked range to air before asking the
// bridge, because the bridge refuses a range that is not broadcast yet.
function runLiveEdge(el, doc = undefined) {
  return new Function("findVideo", "document",
    extract("liveBadgeShown") + "\n" + extract("liveEdge") + "\nreturn liveEdge;")(() => el, doc);
}

test("a live player is placed by its seekable edge", () => {
  assert.equal(runLiveEdge({
    duration: Infinity,
    seekable: { length: 1, end: () => 732.5, start: () => 0 }
  })(), 732.5);
  // An ordinary video and a finished broadcast both have a finite duration.
  assert.equal(runLiveEdge({ duration: 3600, seekable: { length: 1, end: () => 3600 } })(), null);
  // A live player that has not loaded a range yet cannot be placed.
  assert.equal(runLiveEdge({ duration: Infinity, seekable: { length: 0 } })(), null);
  // YouTube's DVR player reports a finite, growing duration, so its own Live
  // badge is what says it is live; without the badge the same player is a
  // finished video. Rumble's player is the same shape and carries its own
  // live marker on the page header.
  const ytLive = { duration: 9173.77, seekable: { length: 1, end: () => 9173.77, start: () => 0 } };
  const withBadge = { querySelector: (sel) => sel === ".ytp-live-badge" ? {} : null };
  assert.equal(runLiveEdge(ytLive, withBadge)(), 9173.77);
  assert.equal(runLiveEdge(ytLive, { querySelector: () => null })(), null);
  const rumbleLive = { duration: 5951.16, seekable: { length: 1, end: () => 5951.16, start: () => 0 } };
  const withRumbleBadge = { querySelector: (sel) => sel === ".video-header-live-info" ? {} : null };
  assert.equal(runLiveEdge(rumbleLive, withRumbleBadge)(), 5951.16);
  assert.equal(runLiveEdge(rumbleLive, { querySelector: () => null })(), null);
});

function runAwaitBroadcast(edges, startClock = 0) {
  let clock = startClock;
  const calls = [];
  const queue = edges.slice();
  const sleep = async (ms) => { clock += ms; };
  const fn = new Function(
    "alive", "liveEdge", "setStatus", "fmt", "sleep",
    "LIVE_MARGIN_SECONDS", "LIVE_STALL_MS", "Date",
    "async " + extract("awaitBroadcast") + "\nreturn awaitBroadcast;"
  )(
    () => true,
    () => (queue.length > 1 ? queue.shift() : queue[0]),
    (text, kind) => calls.push({ text, kind }),
    (s) => String(s),
    sleep,
    4,
    90000,
    { now: () => clock }
  );
  return { fn, calls, clock: () => clock };
}

test("a range still airing is waited for on the page", async () => {
  // The edge trails the range end, then catches up a whole margin past it.
  const { fn, calls } = runAwaitBroadcast([100, 100, 101, 105]);
  assert.equal(await fn(100), true);
  assert.equal(calls.length, 3, "one wait per second until the edge clears the margin");
  assert.match(calls[0].text, /waiting for the broadcast/);
  assert.equal(calls[0].kind, "busy");
});

test("a range already aired is sent at once", async () => {
  const { fn, calls } = runAwaitBroadcast([200]);
  assert.equal(await fn(100), true);
  assert.equal(calls.length, 0, "no wait and no status churn when the edge is ahead");
});

test("a finished broadcast is not held back", async () => {
  const { fn, calls } = runAwaitBroadcast([null]);
  assert.equal(await fn(100), true);
  assert.equal(calls.length, 0);
});

test("a stalled live stream stops the wait with an error", async () => {
  const { fn, calls } = runAwaitBroadcast([50]);
  assert.equal(await fn(100), false);
  const last = calls[calls.length - 1];
  assert.match(last.text, /stopped advancing/);
  assert.equal(last.kind, "err");
});

test("the panel waits for the broadcast before asking the bridge", () => {
  const send = content.slice(content.indexOf('el.send.addEventListener("click"'));
  const asked = send.indexOf('type: "sample"');
  const wait = send.indexOf("awaitBroadcast(s.end)");
  assert.ok(wait !== -1, "the send handler must call awaitBroadcast");
  assert.ok(wait < asked, "the wait must happen before the sample request");
});

// A shared link can name the second to start sampling from. YouTube and
// Facebook write it as t= (seconds, 1m30s or 1:30), Rumble and YouTube embeds
// as start=, Vimeo in the hash as #t=. x.com hands out an opaque share token in
// t= and TikTok the same in _t=, so a value that is not a time must read as no
// time at all -- otherwise a share link would land the in-point at nonsense.
test("a link time is read from t= and start=, never from a share token", () => {
  const read = new Function(
    extract("parseLinkTime") + "\n" + extract("linkStartSeconds") + "\nreturn linkStartSeconds;"
  )();
  assert.equal(read("https://www.youtube.com/watch?v=abc&t=90"), 90);
  assert.equal(read("https://youtu.be/abc?t=1m30s"), 90);
  assert.equal(read("https://www.youtube.com/watch?v=abc#t=1m30s"), 90);
  assert.equal(read("https://www.youtube.com/embed/abc?start=90"), 90);
  assert.equal(read("https://rumble.com/v1abc-title.html?start=38"), 38);
  assert.equal(read("https://vimeo.com/81400335#t=1m2s"), 62);
  assert.equal(read("https://www.facebook.com/someone/videos/123/?t=22"), 22);
  assert.equal(read("https://www.youtube.com/watch?v=abc&t=1%3A30"), 90);
  assert.equal(read("https://www.youtube.com/watch?v=abc&t=1h2m3s"), 3723);
  // Rumble and Twitch also take a bare fragment or an h/m form.
  assert.equal(read("https://rumble.com/v1abc-title.html#5m30s"), 330);
  assert.equal(read("https://www.twitch.tv/videos/123?t=01h00m"), 3600);
  // Nothing to start from: a plain link, a zero and the share tokens.
  assert.equal(read("https://www.youtube.com/watch?v=abc"), null);
  assert.equal(read("https://example.com/post#12345"), null);
  assert.equal(read("https://example.com/post#comments"), null);
  assert.equal(read("https://www.youtube.com/watch?v=abc&t=0"), null);
  assert.equal(read("https://x.com/someone/status/123?s=46&t=AbCdEf-12345_xyz"), null);
  assert.equal(read("https://www.tiktok.com/@a/video/7300?_r=1&_t=8hXyZabc123"), null);
  assert.equal(read("https://vimeo.com/81400335#t=banana"), null);
  assert.equal(read(""), null);
});

test("a YouTube data update on the same page keeps the link's in-point", () => {
  const build = (key) => {
    const ui = { shown: true, pairKey: null };
    const log = { resets: 0, disarms: 0, renders: 0, status: [], refreshes: 0 };
    const fn = new Function(
      "ui", "pair", "countdown", "render", "setStatus", "refreshStatus", "pageKey",
      extract("onNavigate") + "\nreturn onNavigate;"
    )(
      ui,
      { reset: () => { log.resets++; } },
      { disarm: () => { log.disarms++; } },
      () => { log.renders++; },
      (text) => { log.status.push(text); },
      () => { log.refreshes++; },
      () => key
    );
    return { fn, ui, log };
  };

  // The script seeds the link's time at load; YouTube then reports its own
  // player data for the page it just finished loading. The reset has to key off
  // the page identity changing, not off the event arriving, or the in-point is
  // wiped a split-second after it appears.
  const seeded = build("dqXPT7TqaYw");
  seeded.ui.pairKey = "dqXPT7TqaYw";
  seeded.fn();
  assert.equal(seeded.log.resets, 0, "same page: the seeded in-point survives");
  assert.equal(seeded.log.disarms, 0);
  assert.equal(seeded.log.renders, 0, "same page: nothing to redraw");
  assert.equal(seeded.log.refreshes, 1, "the status is still refreshed");

  // A real navigation still clears the pair and remembers the new page.
  const moved = build("brandNewVideo");
  moved.ui.pairKey = "dqXPT7TqaYw";
  moved.fn();
  assert.equal(moved.log.resets, 1);
  assert.equal(moved.log.disarms, 1);
  assert.equal(moved.log.renders, 1);
  assert.deepEqual(moved.log.status, [""]);
  assert.equal(moved.ui.pairKey, "brandNewVideo");

  // The first report after a load that seeded nothing still takes the page over.
  const fresh = build("dqXPT7TqaYw");
  fresh.fn();
  assert.equal(fresh.log.resets, 1);
  assert.equal(fresh.ui.pairKey, "dqXPT7TqaYw");
});

test("the link's time starts the selection once, and never over a picked in-point", () => {
  const build = ({ href, picked = null, duration = 300, linkTime = 90 }) => {
    const ui = { urlStartDone: false };
    const log = { clicks: [], armed: null, renders: 0, status: [] };
    const video = { duration, currentTime: 0 };
    const pair = {
      state: () => ({ start: picked }),
      click(at) { log.clicks.push(at); return { action: "start", start: at }; }
    };
    const fn = new Function(
      "cfg", "ui", "location", "findVideo", "pair", "rate",
      "syncCountdown", "render", "setStatus", "fmt", "linkStartSeconds", "pageKey",
      extract("autostartFromLink") + "\nreturn autostartFromLink;"
    )(
      undefined, ui, { href }, () => video, pair,
      { state: () => ({ speed: 1 }) },
      (action) => { log.armed = action; },
      () => { log.renders++; },
      (text) => { log.status.push(text); },
      (s) => `${s}s`,
      () => linkTime,
      () => "dqXPT7TqaYw"
    );
    return { fn, ui, log, video };
  };

  const off = build({ href: "https://www.youtube.com/watch?v=abc&t=90" });
  assert.equal(off.fn({ url_autostart: false }), false);
  assert.equal(off.log.clicks.length, 0, "the box ships off and off must stay silent");
  assert.equal(off.ui.urlStartDone, false,
               "a remembered off settles nothing: the box may have been ticked since");
  assert.equal(off.fn({ url_autostart: false }, true), false);
  assert.equal(off.ui.urlStartDone, true, "the bridge's own answer decides");

  // A remembered on does not seed by itself either: it may have been switched
  // off since, and a rate/selection is only moved once the answer is current.
  const remembered = build({ href: "https://www.youtube.com/watch?v=abc&t=90" });
  assert.equal(remembered.fn({ url_autostart: true }), false);
  assert.equal(remembered.ui.urlStartDone, false, "the cache waits for the bridge");
  assert.equal(remembered.log.clicks.length, 0);
  assert.equal(remembered.video.currentTime, 0);

  // An install cached before this key existed leaves the decision to the fresh
  // schema the bridge sends next; the feature must not be dead for that session.
  const upgraded = build({ href: "https://www.youtube.com/watch?v=abc&t=90" });
  assert.equal(upgraded.fn({}), false);
  assert.equal(upgraded.ui.urlStartDone, false);
  assert.equal(upgraded.fn({ url_autostart: true }, true), true);
  assert.deepEqual(upgraded.log.clicks, [90]);
  assert.equal(upgraded.video.currentTime, 90, "the player follows the link too");
  assert.equal(upgraded.log.armed, "start", "the countdown runs as after SET START");
  assert.equal(upgraded.log.renders, 1);
  assert.match(upgraded.log.status.join(" "), /in-point 90s from the link/);
  assert.equal(upgraded.ui.pairKey, "dqXPT7TqaYw",
               "the seed claims the page it landed on");
  assert.equal(upgraded.fn({ url_autostart: true }, true), false, "once per page load");
  assert.deepEqual(upgraded.log.clicks, [90]);

  const picked = build({ href: "https://www.youtube.com/watch?v=abc&t=90", picked: 12 });
  assert.equal(picked.fn({ url_autostart: true }, true), false);
  assert.equal(picked.log.clicks.length, 0, "a user's in-point is never overridden");

  const noTime = build({ href: "https://www.youtube.com/watch?v=abc", linkTime: null });
  assert.equal(noTime.fn({ url_autostart: true }, true), false);
  assert.equal(noTime.log.clicks.length, 0);

  const past = build({ href: "https://www.youtube.com/watch?v=abc&t=90", duration: 60 });
  assert.equal(past.fn({ url_autostart: true }, true), false);
  assert.equal(past.log.clicks.length, 0, "a time past the end names no frame");
});

test("the link is read at page load, not on in-page navigation", () => {
  assert.ok(content.includes("autostartFromLink(cached)"),
            "the cached settings are offered at startup");
  assert.match(content, /autostartFromLink\(reply\.settings, true\)/,
               "the fresh schema must reach it when the cache predates the key, and may settle it");
  const at = content.indexOf("function onNavigate");
  const nav = content.slice(at, at + 600);
  assert.ok(at !== -1);
  assert.doesNotMatch(nav, /autostartFromLink/,
                      "a YouTube SPA navigation is not a page load");
});

test("the player's own rate is adopted once at load, as if snap was clicked", () => {
  const build = ({ cfg, player = 1, snap = false, speed = 1.5, done = false, fresh }) => {
    const ui = { snapDone: done };
    const log = { renders: 0, persists: 0, status: [], calls: [] };
    const state = { snap, speed, player: null };
    const rate = {
      state: () => ({ snap: state.snap, speed: state.speed, player: state.player,
                      label: `${state.speed.toFixed(2)}x` }),
      follow: (r) => {
        log.calls.push(`follow:${r}`);
        state.player = r;
        if (!state.snap) return false;
        state.speed = r;
        return true;
      },
      toggleSnap: (r) => {
        log.calls.push(`toggle:${r}`);
        if (state.snap) { state.snap = false; return false; }
        state.snap = true;
        if (r != null) state.speed = r;
        return true;
      },
    };
    const impl = new Function(
      "cfg", "ui", "playerRate", "rate", "render", "persist", "setStatus",
      extract("autosnapFromPlayer") + "\nreturn autosnapFromPlayer;"
    )(cfg, ui, () => player, rate, () => { log.renders++; }, () => { log.persists++; },
      (text) => { log.status.push(text); });
    return { fn: () => impl(cfg, fresh), ui, log, state };
  };

  // The case the box exists for: last tab left the widget at 1.5x, this page
  // starts at 1.0x, so the leftover must not survive into the sample.
  const fresh = build({ cfg: { snap_onload: true }, player: 1, speed: 1.5, fresh: true });
  assert.equal(fresh.fn(), true);
  assert.equal(fresh.state.snap, true, "snap goes on");
  assert.equal(fresh.state.speed, 1, "the page's rate wins over the leftover");
  assert.equal(fresh.log.renders, 1);
  assert.equal(fresh.log.persists, 1);
  assert.match(fresh.log.status.join(" "), /1\.00x/);
  assert.equal(fresh.ui.snapDone, true, "it never runs twice");

  // Second call on the same load, after the user moved the slider: hands off.
  const again = build({ cfg: { snap_onload: true }, player: 1, speed: 1.5, done: true, fresh: true });
  assert.equal(again.fn(), false);
  assert.equal(again.log.renders, 0);
  assert.equal(again.state.speed, 1.5, "a rate picked after the load is kept");

  // No player yet: nothing happens and the attempt is not spent, so the rate
  // poll can try again once the element shows up.
  const late = build({ cfg: { snap_onload: true }, player: null, speed: 1.5, fresh: true });
  assert.equal(late.fn(), false);
  assert.equal(late.ui.snapDone, false, "a player-less moment is not the load");
  assert.equal(late.state.speed, 1.5);

  // Box off: the persisted rate and snap state stand, exactly as today.
  const cachedOff = build({ cfg: { snap_onload: false }, player: 1, speed: 1.5 });
  assert.equal(cachedOff.fn(), false);
  assert.equal(cachedOff.ui.snapDone, false,
               "a remembered off may be stale, so it settles nothing");
  const off = build({ cfg: { snap_onload: false }, player: 1, speed: 1.5, fresh: true });
  assert.equal(off.fn(), false);
  assert.equal(off.ui.snapDone, true, "the bridge's own off is answered once");
  assert.equal(off.state.snap, false);

  // A remembered on waits for the bridge too: it may have been switched off
  // since, and showing the page's rate would be a change nobody asked for.
  const cachedOn = build({ cfg: { snap_onload: true }, player: 1, speed: 1.5 });
  assert.equal(cachedOn.fn(), false);
  assert.equal(cachedOn.ui.snapDone, false, "the cache waits for the bridge");
  assert.equal(cachedOn.state.snap, false);
  assert.equal(cachedOn.state.speed, 1.5);
  assert.equal(off.state.speed, 1.5);

  // A cache written before the key existed must not spend the one shot.
  const stale = build({ cfg: { speed_default: 1 }, player: 1, speed: 1.5 });
  assert.equal(stale.fn(), false);
  assert.equal(stale.ui.snapDone, false, "the fresh payload still gets its turn");

  // Already snapped but holding a stale rate: adopted, not toggled off.
  const on = build({ cfg: { snap_onload: true }, player: 1, snap: true, speed: 1.5, fresh: true });
  assert.equal(on.fn(), true);
  assert.equal(on.state.snap, true);
  assert.equal(on.state.speed, 1);
});

test("a rate carried from another tab gives way to the rate this page runs at", () => {
  const build = ({ offered = 1, speed = 1.55, snap = false, done = false, restored = true }) => {
    const ui = { carriedDone: done, restored };
    const log = { renders: 0, persists: 0, status: [], calls: [] };
    const state = { snap, speed, player: null };
    const rate = {
      state: () => ({ snap: state.snap, speed: state.speed, player: state.player,
                      label: state.speed.toFixed(2) + "x" }),
      follow: (r) => {
        log.calls.push("follow:" + r);
        state.player = r;
        if (!state.snap) return false;
        state.speed = r;
        return true;
      },
      toggleSnap: (r) => {
        log.calls.push("toggle:" + r);
        if (state.snap) { state.snap = false; return false; }
        state.snap = true;
        if (r != null) state.speed = r;
        return true;
      },
    };
    const impl = new Function(
      "ui", "rate", "render", "persist", "setStatus",
      extract("settleCarriedSpeed") + "\nreturn settleCarriedSpeed;"
    )(ui, rate, () => { log.renders++; }, () => { log.persists++; },
      (text) => { log.status.push(text); });
    return { fn: () => impl(offered), ui, log, state };
  };

  // The reported edge case: YouTube left the widget at 1.55x while this page
  // runs at 1.0x. Sampling at 1.55x would retime a take heard at 1.0x, so the
  // page wins even with the box off.
  const carried = build({ offered: 1, speed: 1.55 });
  assert.equal(carried.fn(), true);
  assert.equal(carried.state.snap, true, "it snaps, like the button");
  assert.equal(carried.state.speed, 1, "the rate this page runs at");
  assert.equal(carried.log.renders, 1);
  assert.equal(carried.log.persists, 1);
  assert.match(carried.log.status.join(" "), /1\.55x/);
  assert.match(carried.log.status.join(" "), /1\.00x/);
  assert.equal(carried.ui.carriedDone, true, "one page load, one correction");

  // A rate the page already runs at is not a leftover to correct.
  const matches = build({ offered: 1, speed: 1 });
  assert.equal(matches.fn(), false);
  assert.equal(matches.state.snap, false, "nothing is turned on for a no-op");
  assert.equal(matches.log.renders, 0);
  assert.equal(matches.log.persists, 0);
  assert.equal(matches.ui.carriedDone, true, "there is nothing left to watch for");

  // A slider move in the load moment answers it, the same as the snap click.
  const picked = build({ offered: 1, speed: 1.55, done: true });
  assert.equal(picked.fn(), false);
  assert.equal(picked.state.speed, 1.55, "a rate picked here is kept");

  // Nothing to do while following the player: the rate poll already copies it.
  const following = build({ offered: 1, speed: 1.55, snap: true });
  assert.equal(following.fn(), false);
  assert.equal(following.log.calls.length, 0);

  // The poll can call this while the player is still missing; that moment is
  // not an answer and must not burn the correction.
  const noPlayer = build({ offered: null, speed: 1.55 });
  assert.equal(noPlayer.fn(), false);
  assert.equal(noPlayer.ui.carriedDone, false);

  // The rate poll can beat the saved state out of chrome.storage. Reading the
  // slider then compares the default 1.00x against the player, sees a match and
  // spends the correction before the carried 1.55x has even loaded.
  const early = build({ offered: 1, speed: 1, restored: false });
  assert.equal(early.fn(), false);
  assert.equal(early.ui.carriedDone, false, "the default is not the saved rate");
});


test("the snap toggle and the slider end the one shot at load", () => {
  // A user who unsnaps or moves the slider in the first second must not have
  // the load's own answer land on top of that choice.
  const snapAt = content.indexOf('el.snap.addEventListener');
  const snapBody = content.slice(snapAt, snapAt + 400);
  assert.match(snapBody, /snapDone = true/, "a snap click answers the load");
  const sliderAt = content.indexOf('el.speed.addEventListener');
  const sliderBody = content.slice(sliderAt, sliderAt + 400);
  assert.match(sliderBody, /snapDone = true/, "a slider move answers the load");
  assert.match(content, /autosnapFromPlayer\(ui\.cfg, ui\.cfgLive\)/,
               "the rate poll retries while the player is still missing, and only a live answer may act");
});
