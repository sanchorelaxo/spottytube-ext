# Multi-player widget Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generalize the injected widget from YouTube-only to any page with a playable video, so the one-click sample flow sends the right download URL and playback position for YouTube, a video.js page, and any other HTML5 embed player, with no non-YouTube source named in code or docs.

**Architecture:** The download side already accepts any yt-dlp URL; nothing changes in `bridge/` or `tools/`. The widget's page-fact layer in `extension/content.js` is replaced by three small functions (`findVideo`, `sourceUrl`, `sourceLabel`) that feature-detect a video.js player and a YouTube page and otherwise fall through a generic default. `manifest.json` widens the content-script match to `*://*/*`, and an activation gate in `content.js` stops the widget from mounting where there is no video. Tests extend the existing node harness (`tests/test_widget_wiring.mjs`, no jsdom: extract shipped function text, run through `new Function` against stubs).

**Tech Stack:** Chrome MV3 content scripts (plain JS), node `--test` for widget wiring, the existing `e2e/cdp.mjs` CDP harness for a live-browser drive, the Video.js agent skill (installed at `.agents/skills/videojs/`) for the video.js branch, yt-dlp (downloader, already generic).

**Spec:** `docs/superpowers/specs/2026-12-05-multi-player-widget-design.md`

## Global Constraints

- The bridge, `tools/`, the downloader and the audio pipeline are untouched. Widget-only (`extension/` plus `manifest.json`).
- No non-YouTube source is named in code, docs, or the manifest match list, except the ones the user named as test targets. "YouTube", "video.js", "Rumble", and "HTML5 embed player" are the only player identifiers that may appear; every other source is covered by the generic default and referenced only as "other HTML5 embed players".
- `findVideo()` is the single source of truth for video detection; `position()` reads from it unchanged.
- The activation gate must leave no DOM footprint on a page without a playable video.
- The node widget harness is `node --test tests/test_widget_wiring.mjs`; there is no jsdom and no package.json. New assertions extract shipped function text via `extract()` and execute through `new Function` (re-prepend `"async "` where the body awaits), never re-implement.
- New Python test modules (none expected here) are `unittest.TestCase` subclasses; the repo has no venv and `python3` from PATH is the interpreter.

## Review Focus

- **A page with a `<video>` but a non-downloadable page URL** (a hosted media player) — `sourceUrl()` must still yield the page URL so the bridge's yt-dlp can attempt it, not throw or send an empty string.
- **A page with no video at all** (broad injection means every page) — the widget must not mount and must not leave a shadow host in the DOM.
- **A video.js player whose `<video>` has no `src` yet** (lazy-loaded media) — `sourceUrl()` must fall back to `location.href` rather than send `undefined`/empty.
- **YouTube still canonicalises** — a `/watch` URL with extra params or a `/shorts/` path must still resolve to the canonical watch URL, so the existing behaviour is preserved and its test stays green.
- **The `.vid` label never shows a raw youtube "no video" on non-YouTube pages** — `sourceLabel()` must return the hostname (or "no video" only when there is genuinely none), so the panel does not mislabel a non-YouTube source.
- **A Rumble page whose playable video lives inside an iframe** — the top-level document may have no `<video>`, so `findVideo()` must not fail to mount the widget (leaving the user with a dead page) or read a stale element; the live drive proves which element provides playback.

---

### Task 1: Generalize the page-fact layer

**Files:**
- Modify: `extension/content.js:42-68` (the `video`, `videoId`, `pageUrl`, `position` block)
- Test: `tests/test_widget_wiring.mjs`

**Interfaces:**
- Produces: `findVideo() -> Element | null`, `sourceUrl() -> string`, `sourceLabel() -> string`. `position()` keeps its name and now reads `findVideo()`.
- Consumes: nothing new; these are the top-level functions the IIFE already calls at lines 426 and 1200.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_widget_wiring.mjs`, extracting each function with `extract()` and executing through `new Function` with stubs passed as parameters (the harness pattern already in the file):

```js
// findVideo() prefers video.js, then the youtube element, then any <video>,
// and returns null on a page with none.
test("findVideo prefers vjs-tech, then html5-main-video, then any video", () => { /* stubbed document.querySelector chain */ });
test("findVideo returns null when no video element exists", () => {});

// sourceUrl() prefers the player's resolved media URL over the page; a video
// with no src falls back to location.href; otherwise location.href.
test("sourceUrl falls back to location.href when the video has no src", () => {});

// sourceLabel() returns the youtube id on youtube, else the hostname, else no video.
test("sourceLabel returns the hostname outside youtube", () => {});
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd /home/rjodouin/Documents/git/spottytube-ext && node --test tests/test_widget_wiring.mjs`
Expected: FAIL with "could not extract findVideo() from content.js" (the `extract()` fail-closed guard) or "function not defined".

- [ ] **Step 3: Implement `findVideo`, `sourceUrl`, `sourceLabel` in `extension/content.js`**

Replace the `video`, `videoId`, `pageUrl` functions (lines 42-54) with the three functions described in the spec ("What was decided"), re-pointing `position()` (line 56) at `findVideo()`. `sourceUrl()` dispatches: video.js present -> `video.currentSrc || video.src || location.href`; youtube host -> canonical watch URL; else `location.href`. `sourceLabel()`: youtube -> id, else hostname, else "no video".

- [ ] **Step 4: Run to verify they pass**

Run: `node --test tests/test_widget_wiring.mjs`
Expected: PASS, and the pre-existing label test (`el.vid` consumed `videoId() || "no video"`) is updated to `sourceLabel()` in the same change.

- [ ] **Step 5: Commit**

```bash
git add extension/content.js tests/test_widget_wiring.mjs
git commit -m "feat(widget): generalize page-fact layer to findVideo/sourceUrl/sourceLabel"
```

---

### Task 2: Broaden injection and add the activation gate

**Files:**
- Modify: `extension/manifest.json:20-34` (content_scripts matches)
- Modify: `extension/content.js` (mount gate at the top of the IIFE, after the `__spottytubeLoaded` guard)
- Test: `tests/test_widget_wiring.mjs`

**Interfaces:**
- Consumes: `findVideo()` from Task 1.
- Produces: a mount gate that returns before creating the shadow host when there is no playable video and the page is not YouTube.

- [ ] **Step 1: Write the failing tests**

In `tests/test_widget_wiring.mjs`:

```js
test("the manifest injects on all URLs", () => {
  assert.ok(manifest.content_scripts[0].matches.includes("*://*/*"));
});
test("content.js gates mounting on findVideo before attaching the shadow host", () => {
  // assert the gate (an early return keyed on findVideo() and the youtube host)
  // appears before the host.attachShadow call, with a bounded-window absence
  // check like the harness already uses, and pin BOTH a video-present and a
  // video-absent path by executing the shipped gate body with stubs.
});
```

- [ ] **Step 2: Run to verify they fail**

Run: `node --test tests/test_widget_wiring.mjs`
Expected: FAIL (matches still youtube-only; no gate present).

- [ ] **Step 3: Implement the manifest match and the gate**

Set `"matches": ["*://*/*"]` in `manifest.json`. In `content.js`, immediately after the `window.__spottytubeLoaded` guard, return early when `!findVideo()` and the host is not YouTube, before `createPair()` or `host.attachShadow` run.

- [ ] **Step 4: Run to verify they pass**

Run: `node --test tests/test_widget_wiring.mjs`
Expected: PASS. Then mutation-test the gate: delete it and confirm the bounded-absence test is the one that fails, in a scratch clone (see the spottytube-ext skill's mutation-proofing recipe).

- [ ] **Step 5: Commit**

```bash
git add extension/manifest.json extension/content.js tests/test_widget_wiring.mjs
git commit -m "feat(widget): inject on all URLs and gate mounting on a playable video"
```

---

### Task 3: video.js media read and live verification

**Files:**
- Modify: `extension/content.js` (the video.js branch inside `findVideo`/`sourceUrl`, if Task 1's stub needs the real detection)
- Modify: `e2e/cdp.mjs` (only if a reusable primitive is missing)
- Create: `e2e/e2e_other_player.mjs` (copied from `e2e_send.mjs`, flow changed only)

**Interfaces:**
- Consumes: `findVideo()`/`sourceUrl()` from Task 1; the `cdp.mjs` primitives (`targets`, `rpc`, `evalIn`, `waitForTarget`, `detectBrowser`).
- Produces: a live drive proving the widget resolves a video.js page's media URL and playback position, reusing the DEBUG/VIDEO/BRIDGE env-knob pattern.

- [ ] **Step 1: Read the Video.js skill before writing detection code**

Read `.agents/skills/videojs/SKILL.md` (installed via `npx skills add https://github.com/videojs/skills`) for how a video.js 10 player exposes its media (the tech `<video>` element and its source). If the tree copy is absent, reinstall with that command in a fresh checkout.

- [ ] **Step 2: Write a live drive against the video.js test film and a Rumble page**

Copy `e2e/e2e_send.mjs` to `e2e/e2e_other_player.mjs`; change only the flow: for each target (the nfb film page, then a Rumble video page, selected via the existing VIDEO env knob), open the page, wait for the widget, and assert via `evalIn` that `findVideo()` resolves an element and `sourceUrl()` returns a non-empty URL. For the video.js target the media URL is preferred; for Rumble the page URL is the download URL. Do not re-inline the CDP plumbing.

- [ ] **Step 3: Run the drive and record what the downloader accepts**

Run the drive against the film page and the Rumble page, then confirm which URL actually downloads through the bridge for each (page URL via the dedicated extractor, or media URL via generic) and settle the candidate order in `sourceUrl()` to match. Drop the path that does not download. Note where Rumble's playable `<video>` sits (top-level vs iframe) and whether `findVideo()` needs an embed-aware selector.

- [ ] **Step 4: Commit**

```bash
git add e2e/e2e_other_player.mjs e2e/cdp.mjs
git commit -m "test(e2e): live drive for a video.js player page"
```

---

### Task 4: Docs and the naming constraint

**Files:**
- Modify: `README.md` (a short "Supported pages" paragraph)
- Modify: `INSTALL` (mirror the one-line claim)
- Modify: `.gitignore` (ignore the skill-install artifacts)

**Interfaces:**
- Consumes: nothing; this task documents Tasks 1-3.

- [ ] **Step 1: Document the supported-page scope without naming any source**

In `README.md` and `INSTALL`, state that the widget works on YouTube and on any page whose audio yt-dlp can download, naming only "YouTube" and "video.js"; refer to every other source as "other HTML5 embed players". Do not add a domain, a path, or a bare URL for any non-YouTube source.

- [ ] **Step 2: Ignore the skill-install artifacts**

Append to `.gitignore`:

```
.agents/
.claude/
skills-lock.json
```

- [ ] **Step 3: Recount the test numbers**

Run the node suite and `python3 -m unittest discover -s tests -t .` (the latter must stay green since the bridge/tool changed). If `README.md` documents test counts, recount per-file with dotted module names and update the totals from real runner output.

- [ ] **Step 4: Commit**

```bash
git add README.md INSTALL .gitignore
git commit -m "docs: multi-player widget scope, no named non-YouTube source"
```
