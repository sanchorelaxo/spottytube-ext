# Live HLS sampling: position, timing and content verification

Depth behind the rules "Never ffmpeg-seek a playlist URL" and "right length is
not proof of right audio" in SKILL.md. Use when a job on a live stream took
minutes, delivered a clip from the wrong position, or a duration check passed
but the audio is suspect.

## What a failed live seek looks like from the outside

- The job wall time is ~ the requested offset + the clip length (measured: 677 s
  offset + 41 s clip = 767 s wall, exit 0, empty stderr, `warning: null`).
- During the wait the ffmpeg child sits in `futex_do_wait` with a 0-byte
  `.part` file; it is not stalled on the network. The requested offset is being
  burned in real time.
- ffmpeg opened the live manifest at the live edge and discarded the requested
  seconds from there, then recorded the following window. So the delivered
  clip holds broadcast time `live_edge_pd_at_open + requested_offset`. Check
  with playlist arithmetic: first `#EXT-X-PROGRAM-DATE-TIME` + offset vs the
  content the clip actually has.
- No auth or browser session is implicated. Every probe (yt-dlp resolve / `-g`
  / `--download-sections`, anonymous curl of playlist and segments, ffmpeg cuts)
  works without one; the browser only discovers the URL.

## Building a reference without the tool under test

`--download-sections` through yt-dlp is accurate and fast on these streams
(41 s in 3-6 s), and repeatable (two runs byte-identical). It is the reference;
compare the suspect clip against it. To compare against what the CDN says, build
a window directly from the playlist:

1. Resolve the media URL with `yt-dlp -g -f <sel> <page>`, write it to a scratch
   file (never read a signed URL out of tool output), and strip any
   `_HLS_skip=YES` query part. The skip variant is a delta playlist
   (`#EXT-X-SKIP:SKIPPED-SEGMENTS=N`, only the last ~12 segments): ffmpeg `-ss`
   on it answers `could not seek to position ...` and then hangs. The full
   variant works.
2. Parse the playlist text: `#EXT-X-PROGRAM-DATE-TIME` marks the start of the
   segment that follows, `#EXTINF` its nominal length (2.000 s typical on these
   streams).
3. Fetch only the covering segments. Build each URL with
   `urllib.parse.urljoin(playlist_url, segment_line)`; hand-building the URL
   returns HTTP 400. Anonymous curl works when the browser UA is not enforced.
4. Concatenate and cut locally with ffmpeg `-ss ... -t ... -i <local>.ts`.
   A local seek is safe and instant.

## Map positions by PROGRAM-DATE-TIME, never by segment count

`sum(EXTINF)` drifts from `#EXT-X-PROGRAM-DATE-TIME` on a real live stream
(measured: +16.3 s by the end, with jumps inside the first few minutes; a 2 s
EXTINF list is not 2 s per index). Segment index = PD/2 is wrong by seconds to
tens of seconds. Always locate the requested window with PD-TIME, and check the
requested end exists before fetching; if it lies past the last PD-TIME, say
"range not yet broadcast" rather than waiting.

## Verify content by decoded-PCM cross-correlation

Chromaprint (`fpcalc`, package `libchromaprint-tools`) is a fine coarse check
but unreliable on short (40 s) transcoded clips: identical audio scored 1.0 in
some pairs and 0.07-0.28 in others where PCM correlation was 0.98+. Use
fingerprints as a cross-check only.

PCM NCC recipe (the one that settled it):

- Decode both files to 8 kHz mono s16le with ffmpeg to stdout, float32.
- Take a 2 s window of the reference at several times (1/10/20/30 s) and
  correlate each against the WHOLE suspect clip with an FFT (`1 << ceil(log2(len(c)+len(w)))`
  padded), normalize by a cumulative-sum energy denominator, and guard it:
  `den = sqrt(en * sum(w*w)); v = np.where(den > 1, cc / np.maximum(den, 1), 0)`
  -- an unguarded division underflows to ~1e16 on silence.
- A match shows as ~0.98-0.99 at the offset that aligns the two files; a
  different part of the broadcast gives <=0.3. Report the offset; it tells you
  where the clip really starts.

Two mistakes that produce a table of noise:

- Coarse lag steps (hundreds of samples). The peak is narrow; search every
  sample.
- Correlating a 2 s window against individual 2 s segments. Any timing offset
  inside the window kills the score. Concatenate the segments first, then
  correlate against the full window or the full clip.

## Content assertions belong in the regression test

A test for a live-range fix must assert POSITION, not length: compare the
produced WAV's audio against a known-offset fixture (or downsample and
correlate), so the "right length, wrong place" failure cannot pass. The
`_section_landed` duration check is a stub detector, not a position check.

## Where the waiting goes

The API never waits for a broadcast. A range whose end is past the last
segment returns failure at once with the message "requested range not yet
broadcast", and a live playlist (no `#EXT-X-ENDLIST`) never falls back to the
whole-file download. `extension/content.js` owns the wait: `liveEdge()` reads a
live player's last seekable range end, `awaitBroadcast(end)` holds the send
until `edge >= end + 4s` (one segment of encoder lag) and gives up with "the
live stream stopped advancing" after 90 s of no movement. While it waits it
posts nothing to the bridge.

## Cut the assembled segments by decoding

The local cut on the concatenated `.ts` must decode (`-c:a pcm_s16le`), not
stream-copy: `-ss` with `-c copy` only lands on the nearest keyframe, and on
2 s segments that can shift the clip up to a second off the picked second.
With a decoded cut the delivered file begins exactly at `section[0]`.
