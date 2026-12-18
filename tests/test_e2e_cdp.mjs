// The e2e harness must attach to SpottyTube's own service worker, not to the
// first one the browser lists. No browser: fetch and WebSocket are stand-ins.
//
// Run: node --test tests/test_e2e_cdp.mjs

import test from "node:test";
import assert from "node:assert/strict";
import { attachExtensionWorker } from "../e2e/cdp.mjs";

const ONCE = { tries: 1, intervalMs: 0 };

const worker = (url, manifest) => ({
  type: "service_worker", url, manifest, webSocketDebuggerUrl: "ws://" + url
});
const YOUTUBE = worker("https://www.youtube.com/sw.js", null);
const OTHER = worker("chrome-extension://other/background.js", "Some Other Extension");
const OURS = worker("chrome-extension://ours/background.js", "SpottyTube");

function fakeBrowser(t, list) {
  const opened = [];
  const closed = [];
  const saved = { fetch: globalThis.fetch, WebSocket: globalThis.WebSocket };
  t.after(() => Object.assign(globalThis, saved));
  globalThis.fetch = async () => ({ json: async () => list });
  globalThis.WebSocket = class {
    constructor(url) {
      this.target = list.find((entry) => entry.webSocketDebuggerUrl === url);
      opened.push(this.target.url);
      queueMicrotask(() => this.onopen());
    }
    send(raw) {
      const { id } = JSON.parse(raw);
      const result = { result: { value: this.target.manifest } };
      queueMicrotask(() => this.onmessage({ data: JSON.stringify({ id, result }) }));
    }
    close() {
      closed.push(this.target.url);
    }
  };
  return { opened, closed };
}

test("the extension's worker is found behind a page's and another extension's", async (t) => {
  const { opened, closed } = fakeBrowser(t, [YOUTUBE, OTHER, OURS]);
  const handle = await attachExtensionWorker("http://debug", ONCE);
  assert.ok(handle);
  assert.deepEqual(opened, [OTHER.url, OURS.url]);
  assert.deepEqual(closed, [OTHER.url]);
});

test("a page's worker alone is no match", async (t) => {
  const { opened } = fakeBrowser(t, [YOUTUBE]);
  assert.equal(await attachExtensionWorker("http://debug", ONCE), null);
  assert.deepEqual(opened, []);
});
