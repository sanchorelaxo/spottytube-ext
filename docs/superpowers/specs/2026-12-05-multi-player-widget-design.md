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
works on the existing YouTube pages, on a video.js page, on Rumble, and on the
Vimeo, Facebook, Instagram, TikTok and X (Twitter) players -- all of which have
a yt-dlp extractor and resolve from the page URL through one generic default --
with no other non-YouTube source named anywhere in code or docs.

## Non-goals

- No change to the bridge, the downloader, or the audio pipeline. The bridge
  already accepts any yt-dlp URL, and yt-dlp's extractors (including a generic
  one for direct media URLs) resolve the rest. This is a widget-only change.
- No per-site registry of players. The only named branches are YouTube
  (existing) and a video.js media-URL read; everything else -- Rumble, Vimeo,
  Facebook, Instagram, TikTok and X included -- falls through one generic
  default (the page URL).
- No defeating login walls, age/geo gates, or DRM. A source behind one is a
  downloader concern (yt-dlp cookie support), out of scope here. In practice
  Facebook, Instagram and X frequently require the user's browser cookies and
  may be rate-limited by the site; the widget still hands them the page URL
  and the bridge's yt-dlp does the rest, but first-run success on those three
  is a downloader concern, not a widget-compatibility concern.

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

### Source identity (sourceKind)

- `sourceKind()` returns a coarse player key the gear panel keys off: `youtube`
  on YouTube, `vimeo` on Vimeo, `videojs` when a video.js player is detected,
  and `generic` otherwise. It is a small hostname map plus the video.js feature
  check; every non-named source -- TikTok, Instagram, X, Facebook, Rumble, and
  the other embed players -- lands on `generic`, so none of them is ever named
  in code.

### Per-player download-format settings

- The gear panel is rendered by `content.js` on the same video page, so it can
  read `sourceKind()` directly and filter the Download format choices to the
  current player. No IPC and no bridge change: the schema already flows from
  the bridge, and the panel drops the choices that do not apply to that player.
- `tools/settings.py` keeps the Download format field's `choices` as the
  canonical full list (YouTube, unchanged) and gains a per-player map of the
  subset to show. YouTube is the default list and the fallback whenever the
  player is unknown; muxed-only players show `bestaudio` alone.
- The filtering is a display concern, not a correctness one: `prefer
  m4a/bestaudio` simply falls back to `bestaudio` on a muxed-only source, so a
  value saved on one player can never fail to download on another.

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
- The exact per-player subset for Download format, driven by probing each named
  player with `yt-dlp -F` and recording which have separate audio streams (full
  list) versus muxed-only media (`bestaudio` only). The map is the probe's
  output, not a guess.
- Test layout mirroring the existing node widget harness: extract the shipped
  function text from content.js and run it through `new Function` against
  plain-object stubs.
