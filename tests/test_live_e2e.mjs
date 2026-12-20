// Live sampling end to end, against streams that are actually on the air.
//
// A live stream cannot be pinned in a fixture: URLs die, media URLs expire and
// the aired edge moves. So the test finds a stream the same way a person would
// — on YouTube's live tab and Rumble's live listing — then drives
// tools/sample_tool.py (through tests/live_probe.py, install off so no deck or
// card is touched) and checks the two halves of the live contract:
//
//   1. a range behind the edge samples into a non-silent WAV of the right
//      length;
//   2. a range past the edge is refused with RangeNotBroadcast.
//
// x.com has no public "currently live" listing, so it is not discovered here;
// its live path is covered by the offline tests plus manual probes.
//
// Opt-in, because it needs the network and whatever happens to be live:
//
//     LIVE_E2E=1 node --test tests/test_live_e2e.mjs

import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const probe = join(here, "live_probe.py");

const SKIP = process.env.LIVE_E2E === "1"
  ? false
  : "set LIVE_E2E=1 to sample currently-live streams";

const UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) " +
           "Chrome/120.0 Safari/537.36";
const YOUTUBE_LIVE_TAB =
  "https://www.youtube.com/channel/UC4R8DWoMoI7CAwX8_LjQHig/livetab";
const RUMBLE_LIVE = "https://rumble.com/browse/live";

// A stream needs at least this much aired audio behind its edge to pick a
// range that is safely in the past.
const MIN_EDGE = 40;
// Length of the range the test samples.
const SPAN = 10;
// How far past the edge the refused range sits, well beyond the few seconds
// the first sample takes to run.
const PAST_EDGE = 300;

function python() {
  return process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
}

// Run one live_probe.py verb and parse its single JSON line.
function runProbe(args, env, timeout) {
  const child = spawnSync(python(), [probe, ...args], {
    encoding: "utf8",
    env: { ...process.env, ...env },
    timeout,
    maxBuffer: 16 * 1024 * 1024,
  });
  const stdout = (child.stdout || "").trim();
  const line = stdout.split(/\r?\n/).filter((row) => row.startsWith("{")).pop();
  assert.ok(line, `live_probe ${args[0]} printed no JSON ` +
    `(exit ${child.status}, signal ${child.signal}): ${child.stderr || stdout}`);
  return JSON.parse(line);
}

async function fetchText(url) {
  const res = await fetch(url, {
    headers: { "User-Agent": UA, "Accept-Language": "en-US,en;q=0.9" },
  });
  assert.ok(res.ok, `${url} answered HTTP ${res.status}`);
  return res.text();
}

// Video ids YouTube marks as on the air in the live tab's own data blob.
function youtubeLiveIds(html) {
  const blob = html.match(/var ytInitialData = (\{[\s\S]*?\});<\/script>/);
  assert.ok(blob, "YouTube live tab served no ytInitialData (consent wall or markup change)");
  const found = [];
  const walk = (node) => {
    if (Array.isArray(node)) {
      node.forEach(walk);
      return;
    }
    if (!node || typeof node !== "object") return;
    const video = node.videoRenderer;
    if (video &&
        (video.thumbnailOverlays || []).some((overlay) =>
          overlay.thumbnailOverlayTimeStatusRenderer?.style === "LIVE")) {
      found.push(video.videoId);
    }
    Object.values(node).forEach(walk);
  };
  walk(JSON.parse(blob[1]));
  return [...new Set(found)];
}

// Rumble's live page lists live videos as /v<id>-<slug>.html links.
function rumbleLiveUrls(html) {
  const paths = [];
  for (const match of html.matchAll(/href="(\/v[a-z0-9][^"?#]*\.html)/g)) {
    if (!paths.includes(match[1])) paths.push(match[1]);
  }
  return paths.map((path) => `https://rumble.com${path}`);
}

// Pick the first candidate that is live with enough audio behind the edge,
// sample a past range, then send a range the stream has not aired yet.
function exerciseLiveStream(t, candidates, listing) {
  const work = mkdtempSync(join(tmpdir(), "spottytube-live-"));
  t.after(() => rmSync(work, { recursive: true, force: true }));
  const settings = join(work, "settings.json");
  // No beat cut: the stored length is the picked span, so the length check
  // means something.
  writeFileSync(settings, JSON.stringify({ slice_to_beat: false }));
  const env = { SPOTTYTUBE_SETTINGS: settings };

  let picked = null;
  for (const url of candidates.slice(0, 10)) {
    const state = runProbe(["live", url], env, 120000);
    if (state.live && state.edge !== null && state.edge >= MIN_EDGE) {
      picked = { url, edge: state.edge };
      break;
    }
  }
  assert.ok(picked, `no live stream with ${MIN_EDGE}s aired behind the edge ` +
    `among ${candidates.length} listed on ${listing}`);

  const start = Math.max(0, Math.floor(picked.edge) - 30);
  const end = start + SPAN;
  const cache = join(work, "cache");
  const sampled = runProbe(
    ["sample", picked.url, String(start), String(end), cache], env, 300000);
  assert.equal(sampled.ok, true,
    `live sample ${picked.url} ${start}-${end}s failed: ${sampled.error}`);
  assert.ok(existsSync(sampled.segment), `no WAV at ${sampled.segment}`);
  assert.ok(statSync(sampled.segment).size > 44, `WAV at ${sampled.segment} has no audio data`);
  assert.ok(sampled.seconds !== null && Math.abs(sampled.seconds - SPAN) <= 0.5,
    `asked for ${SPAN}s, got ${sampled.seconds}s`);
  assert.equal(sampled.silent, false, "sampled WAV is digital silence");

  const future = Math.floor(picked.edge) + PAST_EDGE;
  const refused = runProbe(
    ["sample", picked.url, String(future), String(future + SPAN), cache], env, 120000);
  assert.equal(refused.ok, false, "a range the stream has not aired was sampled");
  assert.equal(refused.not_broadcast, true,
    `expected RangeNotBroadcast, got: ${refused.error}`);
  assert.match(refused.error, /requested range not yet broadcast/);
}

test("a YouTube live-tab stream samples behind the edge and refuses past it",
  { skip: SKIP }, async (t) => {
    const html = await fetchText(YOUTUBE_LIVE_TAB);
    const urls = youtubeLiveIds(html).map((id) => `https://www.youtube.com/watch?v=${id}`);
    exerciseLiveStream(t, urls, YOUTUBE_LIVE_TAB);
  });

test("a Rumble live-listing stream samples behind the edge and refuses past it",
  { skip: SKIP }, async (t) => {
    const html = await fetchText(RUMBLE_LIVE);
    exerciseLiveStream(t, rumbleLiveUrls(html), RUMBLE_LIVE);
  });
