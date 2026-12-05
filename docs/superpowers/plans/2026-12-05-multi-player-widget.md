# Multi-player widget Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generalize the injected widget from YouTube-only to any page with a playable video, so the one-click sample flow sends the right download URL and playback position for YouTube, a video.js page, and any other HTML5 embed player, with no non-YouTube source named in code or docs.

**Architecture:** The download side already accepts any yt-dlp URL; nothing changes in `bridge/` or `tools/`. The widget's page-fact layer in `extension/content.js` is replaced by three small functions (`findVideo`, `sourceUrl`, `sourceLabel`) that feature-detect a video.js player and a YouTube page and otherwise fall through a generic default. `manifest.json` widens the content-script match to `*://*/*`, and an activation gate in `content.js` stops the widget from mounting where there is no video. Tests extend the existing node harness (`tests/test_widget_wiring.mjs`, no jsdom: extract shipped function text, run through `new Function` against stubs).

**Tech Stack:** Chrome MV3 content scripts (plain JS), node `--test` for widget wiring, the existing `e2e/cdp.mjs` CDP harness for a live-browser drive, the Video.js agent skill (installed at `.agents/skills/videojs/`) for the video.js branch, yt-dlp (downloader, already generic).

**Spec:** `docs/superpowers/specs/2026-12-05-multi-player-widget-design.md`

## Global Constraints

- The bridge, the downloader and the audio pipeline are unchanged. The only edit under `tools/` is the settings schema in `tools/settings.py` (Task 5 adds a per-player Download-format map); it stays stdlib-only `unittest`-tested and changes no download behaviour. Everything else lives in `extension/` plus `manifest.json`.
- No non-YouTube source is named in code, docs, or the manifest match list, except the ones the user named as targets. "YouTube", "video.js", "Rumble", "Vimeo", "Facebook", "Instagram", "TikTok", "X", and "HTML5 embed player" are the only player identifiers that may appear; every other source is covered by the generic default and referenced only as "other HTML5 embed players".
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
- **A Download format value saved on YouTube still downloads on a muxed-only player** — the per-player filter must only hide choices, never change what is stored or how yt-dlp is told to fetch; a `prefer m4a` selector falls back to bestaudio on a source with no separate audio stream, so nothing should ever fail because a choice was made elsewhere.
- **An unknown or no-video page falls back to YouTube's full list** — `sourceKind()` returning `generic` (or an unrecognized host) must show the default full set, not an empty select, so the panel never renders a Download format control with zero options.

---

### Task 1: Generalize the page-fact layer

**Files:**
- Modify: `extension/content.js:42-68` (the `video`, `videoId`, `pageUrl`, `position` block)
- Test: `tests/test_widget_wiring.mjs`

**Interfaces:**
- Produces: `findVideo() -> Element | null`, `sourceUrl() -> string`, `sourceLabel() -> string`, `sourceKind() -> "youtube"|"vimeo"|"videojs"|"generic"` (a small hostname map plus the video.js feature check, generic fallback). `position()` keeps its name and now reads `findVideo()`.
- Consumes: nothing new; these are the top-level functions the IIFE already calls at lines 426 and 1200. `sourceKind()` is consumed later by Task 5 (the gear panel), not by the sample path.

- [x] **Step 1: Write the failing tests**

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

// sourceKind keys the per-player settings; youtube/vimeo are named, video.js
// is feature-detected, everything else is generic.
test("sourceKind is youtube on youtube, vimeo on vimeo, generic otherwise", () => {});
```

- [x] **Step 2: Run to verify they fail**

Run: `cd /home/rjodouin/Documents/git/spottytube-ext && node --test tests/test_widget_wiring.mjs`
Expected: FAIL with "could not extract findVideo() from content.js" (the `extract()` fail-closed guard) or "function not defined".

- [x] **Step 3: Implement `findVideo`, `sourceUrl`, `sourceLabel` in `extension/content.js`**

Replace the `video`, `videoId`, `pageUrl` functions (lines 42-54) with the three functions described in the spec ("What was decided"), re-pointing `position()` (line 56) at `findVideo()`. `sourceUrl()` dispatches: video.js present -> `video.currentSrc || video.src || location.href`; youtube host -> canonical watch URL; else `location.href`. `sourceLabel()`: youtube -> id, else hostname, else "no video".

- [x] **Step 4: Run to verify they pass**

Run: `node --test tests/test_widget_wiring.mjs`
Expected: PASS, and the pre-existing label test (`el.vid` consumed `videoId() || "no video"`) is updated to `sourceLabel()` in the same change.

- [x] **Step 5: Commit**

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

- [x] **Step 1: Write the failing tests**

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

- [x] **Step 2: Run to verify they fail**

Run: `node --test tests/test_widget_wiring.mjs`
Expected: FAIL (matches still youtube-only; no gate present).

- [x] **Step 3: Implement the manifest match and the gate**

Set `"matches": ["*://*/*"]` in `manifest.json`. In `content.js`, immediately after the `window.__spottytubeLoaded` guard, return early when `!findVideo()` and the host is not YouTube, before `createPair()` or `host.attachShadow` run.

- [x] **Step 4: Run to verify they pass**

Run: `node --test tests/test_widget_wiring.mjs`
Expected: PASS. Then mutation-test the gate: delete it and confirm the bounded-absence test is the one that fails, in a scratch clone (see the spottytube-ext skill's mutation-proofing recipe).

- [x] **Step 5: Commit**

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

- [x] **Step 1: Read the Video.js skill before writing detection code**

Read `.agents/skills/videojs/SKILL.md` (installed via `npx skills add https://github.com/videojs/skills`) for how a video.js 10 player exposes its media (the tech `<video>` element and its source). If the tree copy is absent, reinstall with that command in a fresh checkout.

- [x] **Step 2: Write a live drive against the video.js test film and a Rumble page**

Copy `e2e/e2e_send.mjs` to `e2e/e2e_other_player.mjs`; change only the flow: for each target (the nfb film page, then a Rumble video page, selected via the existing VIDEO env knob), open the page, wait for the widget, and assert via `evalIn` that `findVideo()` resolves an element and `sourceUrl()` returns a non-empty URL. For the video.js target the media URL is preferred; for Rumble the page URL is the download URL. Do not re-inline the CDP plumbing.

- [x] **Step 3: Run the drive and record what the downloader accepts**

Run the drive against the film page and the Rumble page, then confirm which URL actually downloads through the bridge for each (page URL via the dedicated extractor, or media URL via generic) and settle the candidate order in `sourceUrl()` to match. Drop the path that does not download. Note where Rumble's playable `<video>` sits (top-level vs iframe) and whether `findVideo()` needs an embed-aware selector.

- [x] **Step 4: Commit**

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

- [x] **Step 1: Document the supported-page scope without naming any source**

In `README.md` and `INSTALL`, state that the widget works on YouTube and on any page whose audio yt-dlp can download, naming only "YouTube" and "video.js"; refer to every other source as "other HTML5 embed players". Do not add a domain, a path, or a bare URL for any non-YouTube source.

- [x] **Step 2: Ignore the skill-install artifacts**

Append to `.gitignore`:

```
.agents/
.claude/
skills-lock.json
```

- [x] **Step 3: Recount the test numbers**

Run the node suite and `python3 -m unittest discover -s tests -t .` (the latter must stay green since the bridge/tool changed). If `README.md` documents test counts, recount per-file with dotted module names and update the totals from real runner output.

- [x] **Step 4: Commit**

```bash
git add README.md INSTALL .gitignore
git commit -m "docs: multi-player widget scope, no named non-YouTube source"
```

---

### Task 5: Per-player Download-format settings

**Files:**
- Modify: `tools/settings.py` (the `download_format` field gains a `choices_by_player` map)
- Modify: `extension/content.js` (add `playerChoices()`; wire the gear panel's select builder to it)
- Test: `tests/test_widget_wiring.mjs` (sourceKind already added in Task 1), a settings test module for the schema map

**Interfaces:**
- Produces (Python): `schema_json()` now carries `choices_by_player` on the `download_format` field; every mapped value is a subset of `choices` and every list contains `bestaudio`.
- Produces (JS): `playerChoices(field) -> [choice, ...]` returns the choices visible for the current player (`sourceKind()` + `field.choices_by_player`, falling back to `field.choices`).
- Consumes (JS): `sourceKind()` from Task 1.

- [x] **Step 1: Probe the downloaders before fixing the map**

Run `yt-dlp -F <url>` against one representative URL per named player (YouTube, Vimeo, and one muxed-only page -- TikTok/Instagram/X/Facebook/Rumble). Record which expose a separate audio-only stream (full three-choice list) and which only offer muxed media (`bestaudio` alone). The map is this probe's output, not a guess; a player with audio-only DASH streams may keep the full list.

- [x] **Step 2: Write the failing tests**

```python
# tests/test_settings.py (unittest.TestCase)
def test_download_format_has_per_player_choices(self):
    field = [f for f in schema_json() if f["key"] == "download_format"][0]
    by_player = field["choices_by_player"]
    allowed = {c["value"] for c in field["choices"]}
    self.assertIn("generic", by_player)          # every non-named player
    for player, values in by_player.items():
        self.assertLessEqual(set(values), allowed)   # never invent a selector
        self.assertIn("bestaudio", values)           # universal floor everywhere
```

```js
// tests/test_widget_wiring.mjs
test("playerChoices shows the full list on youtube, bestaudio-only elsewhere", () => { /* extract playerChoices, stub sourceKind and field */ });
test("playerChoices falls back to field.choices for an unknown player", () => {});
```

- [x] **Step 3: Run to verify they fail**

Run: `node --test tests/test_widget_wiring.mjs`, then `python3 -m unittest discover -s tests -t .`
Expected: FAIL (`choices_by_player` missing; `playerChoices` not extractable).

- [x] **Step 4: Implement the map and the filter**

In `tools/settings.py`, add `"choices_by_player"` to the `download_format` field, keyed by player key (from the probe) to a subset of the `choices` values; `choices` stays the canonical full list, so `_coerce`, `defaults()` and validation are untouched. In `extension/content.js`, add the top-level `playerChoices(field)` and make the gear panel's select builder (the download-format / select path around lines 700-780) call it instead of reading `field.choices` directly.

- [x] **Step 5: Run both suites to verify they pass**

Run the node suite and the Python suite. Expected: PASS, and the existing settings-validate/select tests stay green (the map rides in `schema_json()` without changing `_coerce`).

- [x] **Step 6: Drive the panel on two players (optional but cheap)**

Extend the Task 3 live drive (or a one-off CDP pass) to open the gear panel on a YouTube page and one generic page, and assert the Download format select renders three options versus one. Confirms the wiring end to end, not just the pure functions.

- [x] **Step 7: Commit**

```bash
git add tools/settings.py extension/content.js tests/test_widget_wiring.mjs tests/test_settings.py
git commit -m "feat(settings): per-player Download format choices driven by sourceKind"
```

### Task 6: One-click site access from the popup

- [x] **Step 1: Write the failing tests**

`tests/test_widget_wiring.mjs`: the manifest carries `activeTab` (the only way `tabs.query` returns the active tab's URL) and `*://*/*` in `host_permissions`; `siteOrigin()` reduces a page URL to `scheme://host/*` and returns `null` for `chrome:`, `about:` and unparseable text; the popup renders the grant section and calls `permissions.contains`, then `permissions.request` for that one origin, then `tabs.reload`.

- [x] **Step 2: Implement**

`extension/manifest.json`: `activeTab` in `permissions`, `*://*/*` in `host_permissions` (open to all sites, decision taken after the first draft), and the same pattern kept in `optional_host_permissions` so the popup can still re-request an origin the user withheld from the extensions page; a request for a permission that is not declared optional throws, which is why it is listed in both places. `extension/popup.js`: `siteOrigin(url)` and `offerSiteAccess()`, called at popup open; `extension/popup.html`: a hidden `.access` section with a `.grant` button. The grant is one origin, and the reload is what injects the content script into the tab that is already open.

- [x] **Step 3: Document the two paths**

README `### Site access` under "Using the widget", INSTALL `Step 4b`. Both state that the manifest ships `*://*/*` in `host_permissions`, so there is no grant to click; that the popup's Allow this site button only shows when a site was withheld; and that a video-less page still shows no panel. Neither names an unverified site as supported.

- [x] **Step 4: Commit**

```bash
git add extension/manifest.json extension/popup.js extension/popup.html tests/test_widget_wiring.mjs README.md INSTALL
git commit -m "feat(popup): grant site access for the current page in one click"
```
