# Multi-player widget for SpottyTube

Date: 2026-12-05
Status: awaiting approval
Topic: generalize the injected widget so the one-click sample flow works on any
page with a playable video, not only YouTube, without naming or hardcoding any
specific non-YouTube source.

## Goal

The widget reads the page URL and the player's current time and hands them to
the bridge, which downloads with yt-dlp. Today the widget is YouTube-only: the
manifest injects it only on youtube.com, and its page-fact layer parses a
YouTube id and rebuilds a canonical watch URL. This change makes the widget
site-agnostic: it injects broadly, activates only where a playable `<video>`
exists, and resolves a download URL generically (the page URL, or the player's
resolved media URL when one is available). Success is: the same one-click flow
works on the existing YouTube pages, on a test page backed by a video.js
player, and on a Rumble video page (whose playable video may sit inside an
iframe), with no other non-YouTube source named anywhere in code or docs.

## Non-goals

- No change to the bridge, the downloader, or the audio pipeline. The bridge
  already accepts any yt-dlp URL, and yt-dlp's extractors (including a generic
  one for direct media URLs) resolve the rest. This is a widget-only change.
- No per-site registry of players. The only named branches are YouTube
  (existing) and a video.js media-URL read; everything else -- Rumble included
  -- falls through one generic default (the page URL).
- No defeating login walls, age/geo gates, or DRM. A source behind one is a
  downloader concern (yt-dlp cookie support), out of scope here.

## Approaches

- A (rejected): add a per-site host match to the manifest plus a per-site URL
  adapter for each new source. Rejected: it lists every source inline, and it
  grows a registry that must be touched per site.
- B (picked): broaden injection to all URLs, gate activation at runtime on
  "is there a playable video", and resolve the download URL through a generic
  path plus two small feature branches (YouTube canonicalisation, a video.js
  direct-media read). Every other HTML5 embed player is served by the generic
  default with no site-specific code, so no new source is ever named. Cost:
  `<all_urls>` in the manifest (a permission expansion) plus a runtime gate so
  the widget stays dormant on pages without a video.

## What was decided

### Source URL resolution (replaces pageUrl() and videoId())

- `sourceUrl()`: on a video.js page, the player's resolved media URL
  (`video.currentSrc || video.src`, falling back to `location.href`); on a
  YouTube page, the canonical watch URL as today; otherwise `location.href`.
- `sourceLabel()` (replaces `videoId()` for the panel's id label): the YouTube
  id on YouTube, otherwise the hostname, otherwise "no video".

### Video detection

- `findVideo()`: try the video.js tech element (`.vjs-tech`), then YouTube's
  `.html5-main-video`, then any `<video>`. It is the single source of truth for
  both "is there a video" and "where is playback", and `position()` reads from
  it unchanged.

### Activation gate

- With broad injection, the widget mounts only when `findVideo()` returns an
  element (or the page is YouTube). On a page without a playable video the
  content script does nothing and leaves no DOM footprint.

### Manifest

- `content_scripts` matches widen from the youtube.com patterns to `*://*/*`.
  `permissions` are unchanged (`nativeMessaging`, `storage`).

## Left to the builder

- The exact video.js detection (the `window.videojs` API vs `.vjs-tech` vs the
  `.video-js` class) and the media-URL candidate order, verified against the
  test film during the e2e drive.
- Whether the video.js test page downloads best from its page URL (a dedicated
  extractor) or its resolved media URL (the generic extractor); the adapter
  prefers the media URL and falls back, but the executor confirms which path
  actually downloads and drops the one that does not.
- Where Rumble's playable video actually lives: if it is inside an iframe,
  `findVideo()` on the top-level document may still resolve the player's own
  `<video>` or may need the embed URL; the live drive settles it and its page
  URL downloads through yt-dlp's Rumble extractor either way.
- Test layout mirroring the existing node widget harness: extract the shipped
  function text from content.js and run it through `new Function` against
  plain-object stubs.
