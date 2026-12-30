# SpottyTube end-to-end harness

Drives the real content widget through the Chromium DevTools Protocol (CDP) and
captures the bridge job id so a real send-to-deck can be verified against a live
instrument.

These scripts assume the same environment the flatpak-brave-mv3-verify skill
sets up: a Flatpak Brave running with a remote-debugging port, the unpacked
extension loaded, and the SpottyTube bridge serving on the port the extension
points at.

## Run standalone

Prerequisites, both platforms:

- Node 22 or newer (the scripts use the built-in `fetch` and `WebSocket`; there
  is no package.json and no `npm install`).
- A Chromium-family browser (Brave / Chrome / Chromium / Edge) running with a
  remote-debugging port, and the SpottyTube extension loaded in it from the
  `extension/` directory (see the installer's "Load the extension" steps).
- The SpottyTube bridge running and reachable at the port the loaded extension
  pins (127.0.0.1:8765 in a stock build).

Linux:

    # start a test browser with a debug port and the extension loaded
    flatpak run --command=brave com.brave.Browser \
      --remote-debugging-port=9333 --no-first-run \
      --user-data-dir="$XDG_RUNTIME_DIR/spottytube-e2e" \
      --load-extension="$PWD/extension"
    # (native chrome/chromium/brave work the same: just pass
    #  --remote-debugging-port=... to the binary)

    DEBUG=http://127.0.0.1:9333 node e2e/e2e_send.mjs

Windows (PowerShell):

    # start Chrome with a debug port; then load extension/ unpacked at
    # chrome://extensions -> Developer mode -> Load unpacked
    & "C:\Program Files\Google\Chrome\Application\chrome.exe" `
      --remote-debugging-port=9333 --user-data-dir="$env:TEMP\spottytube-e2e"

    # then drive it (point DEBUG at the debug port you opened)
    $env:DEBUG = "http://127.0.0.1:9333"
    node e2e\e2e_send.mjs

The `DEBUG` endpoint is the one knob that changes between hosts; VIDEO / START /
END default to safe values and only matter when you want a different source or
range. On success the last stdout line is `JOB_ID: <id>`.

## Scripts

- cdp.mjs — reusable CDP library (no npm install): target discovery, websocket
  rpc, `evalIn`, `attachExtensionWorker`, and `detectBrowser`.
- e2e_send.mjs — seek, SET START, seek, SET END, click Send to deck, print the
  bridge job id. Imports the primitives from cdp.mjs instead of inlining them.
- brave_live.mjs — attach to YOUR browser with YOUR logged-in tabs, over CDP on
  :9222. Prints an `EXT:` line per extension service worker, then probes every
  open http(s) tab for `#spottytube-host` (`hosts` above 1 means two panels are
  mounted, i.e. two copies of the extension), reads the panel's `.vid` label,
  and on the first tab that has a panel clicks the gear and prints every
  settings row (`ROW:` lines with a select's option count). Does not reload
  anything unless `RELOAD=1` is set: a reload throws away whatever the page had
  open, and some players (nfb.ca plays the film in a modal) have to be reopened
  by hand afterwards. `RELOAD=1` is for a tab that predates the extension and
  must be injected from scratch. `URL=<page>` opens that page first and probes
  only it.
  Exit 0 = a panel was found, 3 = none, 4 = no debug port / no SpottyTube
  service worker. Do not use `chrome.permissions.contains` here to explain a
  missing panel: Brave reports false for a site that visibly has one.
- brave_live.sh — the port check and the one-time relaunch line for
  `brave_live.mjs`. `./e2e/brave_live.sh --restart` quits Brave (SIGTERM, so
  the session is written), relaunches it with `--remote-debugging-port`,
  `--load-extension` and `--restore-last-session`, then runs the probe. A debug
  port cannot be switched on in a running browser; that relaunch is the cost of
  using the real profile instead of a fixture.
- e2e_settings_effect.mjs — the "did this setting change the sample?" template:
  open the real settings panel, write one value to one field, Save, confirm the
  bridge persisted it, sample the range, then repeat with a second value and
  assert the two produced WAVs differ (sha256). Defaults to `resampler` swr vs
  soxr; point it at any other select / checkbox / number field with the knobs
  below.
- test_live_e2e.mjs — live sampling on streams that are on the air right now:
  finds one on YouTube's live tab and one on Rumble's live listing, samples a
  range behind the aired edge (non-silent WAV, length matches the picked span),
  then asks for a range past the edge and expects RangeNotBroadcast. No
  browser or deck needed: it drives tools/sample_tool.py through
  live_probe.py with delivery off. Opt-in, since it needs the network and
  whatever happens to be live:

      LIVE_E2E=1 node --test e2e/test_live_e2e.mjs

  Without `LIVE_E2E=1` both cases skip. x.com has no public live listing, so it
  is not discovered here.
- test_widget_wiring.mjs — the widget's wiring contract, run as a plain node
  test (`node --test e2e/test_widget_wiring.mjs`): it reads
  `extension/content.js` and `extension/manifest.json`, extracts shipped
  function bodies and runs them through `new Function` against stubs, and
  checks the manifest's injection and permission shape. No browser, bridge or
  deck needed, so it runs in CI with the `tests/*.mjs` files.
- live_probe.py — the Python driver behind test_live_e2e.mjs: `live <url>`
  reports liveness and the aired edge using sample_tool's own playlist parser;
  `sample <url> <start> <end> <cache>` calls
  `sample_tool.build_sample(..., install=False)` and prints the result as JSON.

## e2e_settings_effect.mjs knobs (environment variables)

| var      | meaning                              | default   |
|----------|--------------------------------------|-----------|
| DEBUG    | CDP endpoint of the test browser     | http://127.0.0.1:9333 |
| VIDEO    | YouTube watch URL to sample          | https://www.youtube.com/watch?v=dQw4w9WgXcQ |
| START    | in-point, seconds from video start   | 3         |
| END      | out-point, seconds from video start  | 8         |
| BRIDGE   | the bridge's http origin             | http://127.0.0.1:8765 |
| SETTING  | settings key to toggle               | resampler |
| VALUE_A  | first value to sample with           | swr       |
| VALUE_B  | second value to sample with          | soxr      |

It samples the same range twice (once per value) and compares the sha256 of
each produced segment. Output lines: `BROWSER:`, `A_JOB:`/`B_JOB:`,
`A_HASH:`/`B_HASH:`, then `EFFECT: changed|unchanged`. Exit code 0 means the
sample changed, 2 means it did not.

Gotcha: the assertion is real, not cosmetic. A setting only changes bytes when
it feeds a code path the source actually exercises. In particular the
resampler (`swr` vs `soxr`) produces identical bytes on a 48 kHz source, because
the cut pass already pins `-ar 48000` and 48 kHz in needs no resampling. Choose a
video whose audio is 44.1 kHz (or another non-48 kHz source) so the resampler
actually runs; otherwise the run honestly reports `unchanged` and exits 2 rather
than inventing a difference.

## Browser detection

`detectBrowser(endpoint)` in cdp.mjs reports which browser owns the debug port:

    node --input-type=module -e 'import {detectBrowser} from "./e2e/cdp.mjs"; console.log(await detectBrowser("http://127.0.0.1:9333"))'

It returns `{ brand, source, pid, comm, engine }`. Detection is layered:

1. Process name (Linux, authoritative): it resolves the pid listening on the
   debug port (`ss -ltnp`) and reads `/proc/<pid>/comm`, then classifies
   brave / chromium / chrome / edge from the binary name. This is the reliable
   signal because every Chromium family reports `product: "Chrome/x"` over CDP,
   and the Flatpak/Snap builds strip their brand token from the User-Agent — for
   example Flatpak Brave on :9333 answers `/json/version` with a plain
   `Chrome/158` product and a bare Chrome UA, so only the process name says
   "brave".
2. CDP product string (`/json/version` `Browser` field), then User-Agent token
   as a last resort — the fallback when the process lookup is unavailable
   (non-Linux, a remote browser, or no access to `/proc`).

`e2e_send.mjs` prints a `BROWSER:` summary line first so a run is self-describing
about which engine and brand it drove.

## e2e_send.mjs knobs (environment variables)

| var    | meaning                                  | default                                  |
|--------|------------------------------------------|-------------------------------------------|
| DEBUG  | CDP endpoint of the test browser         | http://127.0.0.1:9333                     |
| VIDEO  | YouTube watch URL to sample              | https://www.youtube.com/watch?v=dQw4w9WgXcQ |
| START  | in-point, seconds from video start       | 3                                         |
| END    | out-point, seconds from video start      | 8                                         |

On success the last stdout line is `JOB_ID: <id>`. Exit codes: 0 job id
captured, 2 Send stayed disabled, 3 no page or no SpottyTube worker, 4 Send was
clicked but no job id came back. Poll the bridge for the result:

    # Linux
    curl -s http://127.0.0.1:8765/jobs/<id> | python3 -m json.tool

    # Windows (PowerShell)
    Invoke-RestMethod http://127.0.0.1:8765/jobs/<id> | ConvertTo-Json -Depth 5

The result's `installed` and `transport` fields are the write-path verdicts;
confirm physically on the instrument before trusting them alone.

## Sampling a page that is not YouTube

The widget mounts on any page with a playable `<video>`. It sends the page URL,
except under a video.js player, where it sends the resolved media URL. Both
paths are proven by `e2e_other_player.mjs` against local fixtures, so a run needs
no vendor account, no login and no working network:

    # 1. fixtures; media.mp4 is generated on first run by ffmpeg
    python3 e2e/fixtures/serve.py 8798

    # 2. the demo browser from "Run standalone", then
    node e2e/e2e_other_player.mjs                                    # video.js
    VIDEO=http://127.0.0.1:8798/plain.html node e2e/e2e_other_player.mjs

What the fixtures are for:

- `fixtures/videojs.html` loads the real video.js library from its CDN and lets
  it build the player DOM. The widget detects the `.vjs-tech` element that
  library creates, so this exercises the library's real output rather than a
  hand-written class name.
- `fixtures/plain.html` is a bare `<video src>` page: the generic branch, where
  the page URL goes to the bridge and yt-dlp finds the file itself (its `html5`
  extractor does).
- `fixtures/serve.py` answers Range requests with `206` and `Content-Range`. A
  stock `http.server` answers `200` with no `Accept-Ranges`, `video.seekable`
  stays empty, and a seek assertion would then pass for the wrong reason.

Output lines: `BROWSER:`, `PAGE:` (readyState, videos, tech, currentSrc,
seekable, duration), `HOST:`, `PANEL:`, `AFTER SET:`, `PAYLOAD:`, `RESPONSE:`.
`PAYLOAD` is the body the widget actually posted.

| var   | meaning                                   | default                        |
|-------|-------------------------------------------|--------------------------------|
| DEBUG | CDP endpoint of the test browser          | http://127.0.0.1:9333          |
| VIDEO | page to open                              | http://127.0.0.1:8798/videojs.html |
| START | in-point, seconds                         | 1                              |
| END   | out-point, seconds                        | 3                              |

Exit codes: 0 payload captured, 2 Send stayed disabled (bridge unreachable), 3
no widget on the page, 4 the page never loaded.

A muxed-only page is the case that used to fail: a direct media URL exposes one
combined stream, and an audio-only selector is refused there. Every configured
selector now ends in a `/best` fallback, so a saved
`bestaudio[ext=m4a]/bestaudio` still resolves instead of erroring out.

## Gotchas learned the hard way

- The first `service_worker` in `/json/list` is not always the extension's:
  YouTube registers one of its own. Use `attachExtensionWorker` from cdp.mjs,
  which checks the manifest name. Attached to the wrong worker, a run sees no
  `POST /sample` and the job id comes back null.
- The MV3 service worker goes idle and drops off `/json/list`. Load the page
  first (that re-wakes it), wait ~1s, then attach to the freshly-listed worker
  target before enabling Network capture. Attaching before the wake misses the
  `POST /sample` response and the job id comes back null even though the write
  fired — the bridge log (`process_manage` on the bridge session) still shows
  the real job id, so a null capture is a capture bug, not a failed send.
- SET uses `pointerdown` + `pointerup` (pointerdown arms a long-press timer);
  clicking with a plain `.click()` does not register an in/out-point.
- The widget sends only `{url, start, end, speed}`. Mode/tape/transport are
  resolved by `tools/sample_tool.py` from `~/.config/spottytube/settings.json`,
  not from the widget.
