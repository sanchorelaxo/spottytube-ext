# Live HLS segment sampling

Date: 2026-12-20
Status: approved

## Problem

A 39 s sample from a live x.com broadcast (requested 11:18 to 11:57) took
767 s and came back with audio from ~23:20 of the stream instead of 11:18.

The job handed the range to `yt-dlp --download-sections *677-718`. On a live
HLS manifest yt-dlp's ffmpeg cannot seek to 677 s. It opens the live edge and
discards 677 s of live audio in real time, then records 41 s at the live
edge. 677 s of waiting plus 41 s of recording is the 767 s wall clock, and
the delivered clip is the broadcast at live-started + 677 s (~1402 s).

A second defect surfaced while measuring: on this periscope/pscp manifest
the summed `#EXTINF` durations drift up to +16.3 s from the
`#EXT-X-PROGRAM-DATE-TIME` timestamps. Any position computed by counting
segments is wrong; the timestamps are the only reliable clock.

## Contract (owner decision)

- The API never waits for a live stream to reach a requested range. If the
  requested end is past the stream's live edge, it fails immediately with
  `requested range not yet broadcast`.
- Choosing a range that has already aired is the UI's job. Waiting happens on
  the front end, not in the bridge or the tool.
- A live stream is never downloaded whole and ffmpeg never seeks a live
  manifest.

## Approach

For a live source (resolved by `is_live` metadata):

1. Resolve the media playlist URL (`-g` on the page, then the caller's media
   URL). Drop `_HLS_skip` from the query so the manifest carries every
   segment; a skipped manifest advertises the live edge as the first segment
   and is not seekable.
2. Fetch the playlist, parse each segment with its EXTINF and its
   PROGRAM-DATE-TIME (carried forward by EXTINF when a segment omits one).
   Position is measured from the timestamps. The live edge is the last
   segment's start plus its duration.
3. If the requested range end is past the live edge, raise
   `RangeNotBroadcast` (`ValueError`) with `requested range not yet broadcast`.
   The bridge records the tool's stderr, so the message reaches the caller.
4. Otherwise select the segments that overlap the padded range, download them
   with the page's Referer (resolved URLs against the playlist base), retry
   transient failures, and concatenate them locally. Cut the exact section
   from the local file with ffmpeg, which is safe because the file is local.
5. Cache the section under the same `{source}_sec_{a}-{b}.ts` tag the yt-dlp
   path uses, with offset `a`.

Non-live sources keep the existing yt-dlp section path, unchanged. The
whole-file fallback stays for refused sections on non-live sources only.

Every subprocess and network step in the ranged path carries a timeout, so no
stage can sit for minutes again.

## Tests

- Headerless parser and locator units: PD-TIME wins over extinf drift;
  missing range raises `RangeNotBroadcast` with the required wording.
- Local HTTP server serving a real live-style EVENT playlist and real AAC .ts
  segments, each segment a distinct tone. Fake yt-dlp reports `is_live=True`.
  Build a sample and assert the produced audio holds the tone of the
  requested broadcast position and no `--download-sections` call was made.
- Range past the live edge raises before any segment is fetched.
- A live source whose playlist lists segments but the tool's timeouts are
  short does not hang.
