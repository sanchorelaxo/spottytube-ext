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
  rpc, `evalIn`, and `detectBrowser`.
- e2e_send.mjs — seek, SET START, seek, SET END, click Send to deck, print the
  bridge job id. Imports the primitives from cdp.mjs instead of inlining them.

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

On success the last stdout line is `JOB_ID: <id>`. Poll the bridge for the
result:

    curl -s http://127.0.0.1:8765/jobs/<id> | python3 -m json.tool

The result's `installed` and `transport` fields are the write-path verdicts;
confirm physically on the instrument before trusting them alone.

## Gotchas learned the hard way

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
