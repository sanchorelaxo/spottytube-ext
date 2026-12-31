# SpottyTube - development notes

How a send moves through the system, how the tape chain is ordered, the bridge
HTTP API, and what each test module pins. Setup and everyday use live in
[README.md](../README.md) and [INSTALL.md](INSTALL.md).

## What a send actually does

One press of the send button is a download, a cut, a beat match and a device
write, in that order, spread across four processes. This is that path with beat
slicing on, which is its shipped default:

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant W as Widget panel
    participant SW as Extension worker
    participant B as Bridge 8765
    participant J as Job subprocess
    participant DL as yt-dlp
    participant FF as ffmpeg
    participant A as aubio
    participant U as Spotykach USB
    participant SD as SD card or folder

    User->>W: SET START, SET END, pick speed, click Send to deck
    W->>W: read page URL and range, re-check the 42 s stored cap
    W->>SW: message type sample with url, start, end, speed
    SW->>B: POST /sample
    B->>J: queue the job in the worker pool
    B-->>W: 202 with job_id
    Note over W,B: the widget polls the job every 1.2 s while it runs

    J->>J: presence probe under the device lock
    J->>DL: fetch the section, one second of headroom each side
    DL-->>J: audio file, or the whole file plus a warning
    J->>FF: cut the range through the filter chain
    opt speed is not 1x
        J->>FF: re-record at the chosen rate
    end
    J->>FF: final filters and the true-peak limiter
    J->>A: detect beats on the finished bytes
    alt usable BPM
        J->>FF: re-slice to the first and last beat
    else too few beats, no pulse, or no aubio
        J->>J: slice_no_bpm, so warn or skip ships it uncut and block stops here
    end

    J->>J: take the device lock
    alt the unit answers
        J->>U: open the CDC port, write the WAV to its tape slot
        U-->>J: file accepted
    else no unit, a card or chosen folder
        J->>SD: write into SK/tape/slot, bump or append
        SD-->>J: file written
    end
    J->>J: close the transport, release the device lock

    J-->>B: job done with the result block
    B-->>W: tape, slot, shipped seconds, transport
    W->>User: saved to G/2.WAV, 12.3 s from 15 s, via usb
```

Three things the picture is there to make plain. The aubio pass runs on the
finished bytes, after the cut, the re-time and the final filters, so a speed
change cannot move the beats out from under the cut; a sample it cannot measure
follows `slice_no_bpm` instead of failing. Only two steps in the whole job touch
the instrument, the presence probe and the write, and both sit inside the device
lock, so concurrent jobs never interleave slots on one tape. And USB and the
card are the same write path with a different transport underneath, which is why
the status line reports a tape and slot either way, plus `via folder` when a
chosen folder stood in for a card.

## Slot order

Tapes play in device order B G P R T Y, six slots each, files always named
`1.WAV` .. `6.WAV` — the whole device is one chain of 36 slots.

**Bump**: the new sample takes slot 1 of the target tape and
every occupied slot behind it moves one place down the chain — `1.WAV` bumps
into `2.WAV`, `B/6.WAV` bumps into `G/1.WAV`, and so on, each file renamed to
its new slot. A file can only fall off the chain when the very last slot,
`Y/6`, is full; otherwise it always lands in the next directory in order.

**Append** (the default): the new sample takes the first free slot on the
chain and nothing moves. A completely full chain is reported as an error
instead of bumping.

Nothing is deleted. The file pushed off `Y/6` is renamed with a timestamp and
saved to the card ROOT as `<tape>_6_<YYYYmmdd-HHMMSS>.WAV`; over USB, where
there is no filesystem to write to, a mounted card is still used for the
archive, and with no card at all it goes to
`~/.hermes/cache/spotykach/archive/`.

Moves run from the far end backwards and each write is read back and compared
before the next move, so an interruption leaves a duplicate rather than
silence.

## Bridge API

    GET  /health        {"ok":true,"version":"0.2.2","tool_present":true,"card":"/media/...","pending_jobs":0}
    GET  /status        {"ok":true,"ready":true,"transport":"usb","usb":{...},"card":{...}}
    GET  /card          runs `sample_tool.py --check-card`
    GET  /cards         {"ok":true,"cards":[{"root","label","size_bytes","free_bytes",
                        "sk","writable","in_use"}],"using":"E:\\","chosen":null,
                        "folder":{"root","found","in_use"}|null,
                        "browsing":false,"browse_error":null}
    POST /cards/use     {"root"} -> remembers that card (must be listed, with SK/)
    POST /cards/setup   {"root"} -> creates SK/ on a listed, writable card and uses it
    POST /cards/browse  opens the system's folder dialog and answers at once; the
                        folder picked gets SK/ and stands in for the card. Poll
                        /cards until "browsing" is false. A request can't name
                        the folder: only the dialog can
    POST /cards/forget  stops using that folder (nothing is deleted)
    GET  /settings      {"ok":true,"settings":{...},"schema":[...],"sections":[...]}
    POST /settings      partial or full values -> validated, stored, hot-applied
                        {"ok":true,"settings":{...},"card_config":...,"restart_needed":false}
    POST /restart       answers {"ok":true,"restarting":true}, then exits 70 so
                        systemd's Restart=on-failure reloads the code on disk;
                        409 when not running under systemd (manual run)
    POST /stop          answers {"ok":true,"stopping":true}, then exits 0, which
                        nothing restarts; 409 while a sample is being made
    POST /sample        {"url","media","start","end"} -> 202 {"job_id"}
                        media: optional, the playlist the page's player was fed;
                        used only if the page itself cannot be extracted
                        optional: "mode" ("bump"|"append"), "speed",
                        "source" ("generic"|"youtube"), "transport"
                        ("auto"|"usb"|"card"), "tape" ("B".."Y"),
                        "deck" ("a"|"b", legacy pass-through)
    GET  /jobs/<id>     {"status":"queued|running|done|error","result":{...},"stderr":"..."}

Jobs run up to `max_threads` at once: downloads and cuts overlap, and a
cross-process lock serialises every device write. A job lives as long as the
service.

The transport is opened after the slice exists, not before the download. A
Spotykach in transfer mode falls back to its MIDI-only USB identity after a few
seconds of silence, and the tty node leaves with it, so holding it open across a
download plus an ffmpeg pass ends in `Input/output error` on the next write.
A job queued behind another waits for the lock; when the previous job closes,
the deck disconnects and re-enumerates, so the MIDI port is absent for about a
second. Opening waits up to 5 s for the port to reappear, but only when the
time on the `usb-session` file beside `settings.json` says a USB session was
open within the last minute. If
the unit drops anyway, the job is retried once as long as nothing has reached
the tape yet; a drop after a write is reported instead, because the bump down
the chain is not idempotent.

Bound to 127.0.0.1 only. Cross-origin reads are allowed only from
`chrome-extension://` origins; JSON POSTs only. Set `SPOTTYTUBE_TOKEN` (with
`--token` in the unit) to also require `X-Spottytube-Token`.

## Tests

    python3 -m unittest discover -s tests -t . -v       # 654 python tests
    node --test tests/test_selection.mjs \
                tests/test_speed.mjs \
                tests/test_e2e_cdp.mjs \
                e2e/test_widget_wiring.mjs              # 161 node tests

`e2e/test_widget_wiring.mjs` sits with the rest of the node harness in `e2e/`,
beside `cdp.mjs` and the drivers; it reads `extension/content.js` and
`extension/manifest.json` through a path relative to its own file and needs no
browser, no bridge and no deck.

Live streams are transient, so the live end-to-end test is opt-in and finds
its own stream on YouTube's live tab and Rumble's live listing (`node --test`
without `LIVE_E2E=1` skips both cases):

    LIVE_E2E=1 node --test e2e/test_live_e2e.mjs        # 2 live e2e tests

`-t .` matters: without it the modules import top-level and `tests/__init__.py`
never runs, so the suite reads your real settings file instead of the pinned
temp path. Test modules import as `tests.test_x` on purpose.

On Windows the command is `python`, not `python3`, and 40 tests skip
themselves: the bash installer tests, the `chmod 000` tests (Windows cannot
lock a folder that way), the pty test, the Linux `amidi` transfer-mode path,
a few Linux-only checks, and the seven assertions in `test_aural_effects.py`
that read aubio's beat tracker, because the Windows runner installs ffmpeg
only. That is 33 skips from before the audio fixtures plus those seven. The
Windows job still runs the pipeline, the filters, the codec contract and the
settings policy; the beat numbers are pinned on Linux, where `aubio beat -T
seconds` is what the manifest was measured with. A skipped beat test means
unmeasured on that box, not passing. `.github/workflows/tests.yml` runs both
suites on Ubuntu and on Windows for every push and pull request.

- `tests/test_audio_chain.py` — 66 tests: the pure `-af` filter builder
  (`tools/audio_chain.py`) with no ffmpeg in sight, so a change to the chain
  order (highpass, lowpass, dc-shift, denoise, trim, fades, loudnorm,
  resample) or to a flag fails here instead of only showing up as a quietly
  different WAV.
  Pins the neutral build reproducing the legacy hardcode, the `anlmdn`
  method, the bundled-voice path resolution, the arnndn model refusal, the
  true-peak limiter staying out of the cut chain, and the de-click anchors
  following the filter graph's clock origin (a taper left on a 0-based clock
  under an accurate seek zeroes the whole cut). The real-ffmpeg behaviour of
  these filters lives in `tests/test_sample_tool.py`. One exception runs
  ffmpeg here: a model path with a drive colon, spaces, commas, brackets, a
  semicolon and a quote has to reach `arnndn` intact.
- `tests/test_aural_effects.py` — 59 tests: what each setting does to the
  sound, measured on the WAV that was actually delivered. Every assertion
  compares a sample built with the setting on against a control built from the
  same range with it off, because a level on its own says nothing: highpass
  leaves the mids where they were while dropping the sub band 23 dB, a 3 kHz
  lowpass cuts the sweep 19.6 dB above 6 kHz, afftdn takes 5 dB of hiss off a
  noisy voice and leaves the speech band within 0.32 dB, atempo halves the
  length and holds 220 Hz while varispeed doubles the pitch, a de-click taper
  drops the first 20 ms more than 12 dB below the body, a padded beat cut keeps
  the lead-in it was asked for, loudnorm lands within 2.5 LU of its target, and
  the true-peak ceiling holds the number it was given on a hot snare that
  otherwise peaks above it. The settings that only had an argv string to prove
  them now have a measurement each: loudnorm's linear pass keeps the swell's
  24.5 LU range while dynamic flattens it to 6.1, the rnnoise models take the
  top band 18 dB down where afftdn manages 6 and are charged 13 dB of the
  speech band for it, -40 on the trim threshold cuts 0.5 s deeper than -50,
  both cut_seek modes ship the same range at the same position, soxr changes
  the samples on a 44.1 kHz source and nothing on a 48 kHz one, dither is a
  deliberate no-op on the float path, and 84 s is the longest range any speed
  can carry onto the 42 s deck. Five negative controls keep the settings from
  being credited for work they do not do: the trim leaves a bed that never
  stops exactly as long as it was (14.0 s both ways), a 120 Hz highpass takes
  a stationary hum 13.9 dB down while afftdn leaves it within 0.02 dB, afftdn
  moves pink noise it cannot fix by 0.03 dB, a 120 Hz highpass leaves the
  sweep's 6-16 kHz band at -9.99 dB, and a fixtured drum solo with no steady
  pulse still carries 23 aubio beats, so the strictest no-BPM policy builds
  instead of refusing. No browser and no CDP: `build_sample` takes a
  local file, so the real cut chain, the real ffmpeg and the real aubio run,
  and only the card install is skipped. The material is a committed library
  under `tests/fixtures/audio/`
  (31 files, 15 MB): ElevenLabs effects for texture, voice and real drums, plus
  deterministic renders for the cases an API will not promise (exact 120 BPM,
  digital silence, a DC offset, a 20 Hz-to-20 kHz sweep, a continuous 220 Hz
  sine, a 90 s bed long enough to reach the 84 s cut ceiling, and a 48 kHz tone
  that makes the resampler choice a no-op).
  `tests/fixtures/audio/generate.py` rebuilds and re-measures them;
  the synthetic half needs no key, the SFX half reads `ELEVENLABS_API_KEY`.
  `tests/audio_probe.py` holds the measurements (band RMS, peak, DC, LUFS,
  true peak, autocorrelation pitch, onset, beat times) and is stdlib only, so
  it collects nothing on its own. Two of these tests are anti-rot: every
  fixture's recorded SHA-256 must still match, and aubio must still report the
  beats the manifest pins, so an upstream change fails there instead of quietly
  turning a slicing assertion into a coincidence.
- `tests/test_beat_slice.py` — 20 tests: the beat-slicing seam
  (`tools/beat_slice.py`). The parser and the bounds arithmetic are pure, so
  a stdout line read whole (never whitespace-split, or the `bpm: 120` line
  becomes a phantom beat), an under-4-beat or under-0.5 s span that must be
  refused, and the hard/padded padding arithmetic all fail here. Detection
  runs the shipped `detect_beats` against a fake `aubio` scripted on `PATH`,
  and two tests run the shipped `reslice` through real ffmpeg: the span cut
  asserting the plain float32 header and frame count, and a seek bound just
  above zero (where `str()` would emit scientific notation ffmpeg rejects).
  A third pins that a failed cut raises `RuntimeError`, not
  `CalledProcessError`, so the CLI shows one clean line, and that a missing
  aubio raises its own `AubioMissing` while a failing aubio does not, which is
  what lets the tool degrade one and report the other. The `aubiotrack`
  fallback runs against a fake that refuses float WAV the way aubio's Windows
  build does, so it passes only if real ffmpeg made the 16-bit copy; its
  failure is an error, not "missing", and its folder is pinned to the
  supervisor's state folder so the uninstaller removes it. `tools/` stays
  stdlib-only: aubio is shelled out, never imported.
- `tests/test_rnnoise_models.py` — 4 tests: the bundled rnnoise voices
  (`tools/rnnoise_models.py`). Each voice name resolves to a shipped `.rnnn`
  file under `tools/rnnoise_models/`, the picker offers the empty default
  first and every voice after it, a blank value stays blank, and a value that
  is not a bundled name is passed through untouched rather than rewritten.
- `tests/test_bridge.py` — 78 tests, real HTTP against `tests/stub_tool.py`, so
  nothing downloads or touches a card. The card endpoints run against
  folders standing in for drives: setup creates `SK` only on a listed,
  writable card, and `/stop` exits 0 but not while a sample is being made.
  `/cards/browse` runs against a fake dialog: its pick stands in for the
  card, a folder named in the request is ignored, a page's origin is refused,
  and a system with no dialog says so.
- `tests/test_cards.py` — 25 tests: which card a sample goes to
  (`tools/cards.py`). The only set-up card is used; with two and no choice
  none is, so nothing lands on the wrong card; a chosen card that is out
  falls back to the only one; and the panel's list leaves out a system FAT
  mount with nothing to offer. A chosen folder is used only while no set-up
  card is in and its drive is there, picking its `SK` folder means the
  folder around it, and forgetting it deletes nothing.
- `tests/test_folder_dialog.py` — 10 tests: the dialog behind **Choose a
  folder** (`tools/folder_dialog.py`) with fake programs: tkinter on Windows,
  zenity then kdialog then tkinter on Linux, a cancel printing nothing, and
  exit 2 with the reason when there is no dialog to show.
- `tests/test_settings.py` — 61 tests: every schema field carries hover help
  and its constraints, a missing/corrupt/partial file degrades to defaults per
  key, validation enforces select choices, number ranges and cross-field rules
  (speed envelope, MIDI channels differ, `tool_path` ends in `.py`), saves are
  atomic round-trips, and `SPOTTYTUBE_SETTINGS` overrides the path. The link
  autostart box is pinned as a widget-scope checkbox that ships off and
  round-trips through `validate`. Three of
  them read the README back: every schema key has exactly one bullet in
  `## Settings`, each key sits under its own schema section and default, so the
  prose and the panel cannot drift apart. The per-player Download format map is
  pinned both ways as well: every player key the widget can report has an entry,
  every listed selector is one of the field's real choices and survives
  `_coerce`, each list keeps the universal whole-file fallback, and
  `schema_json()` carries the map to the panel.
- `tests/test_stdlib_only.py` — 2 tests: an AST scan proving every `.py`
  under `tools/` and `bridge/` imports only the standard library (or a
  sibling first-party module by bare stem), with non-vacuity floors so a
  scan that walked nothing fails instead of passing forever, plus a tree
  walk that fails on `package.json`, `node_modules/` or a `jsdom` reference
  so the node harness stays plain `node --test`.
- `tests/test_sample_tool.py` — 189 tests: time parsing, generic source ids,
  transport choice, and placement on the tape chain against a real directory
  tree (bump cascades across tapes, append finds the first free slot, only a
  full Y/6 archives to the card root, read-back check, partial tapes), plus
  the speed cut, measured by decoding the WAVs ffmpeg actually produced. The
  cut pass is decoded and measured too: the de-click taper landing on the
  first and last samples, the default chain matching the legacy cut byte for
  byte, and an accurate seek over a real opus/webm source keeping its audio
  instead of producing digital silence (which the guard refuses). The
  beat-slice orchestration rides on the same card fixture: warn, skip and block
  for a sample with no pulse, one case per policy for a machine with no aubio
  at all, and a real hard cut that leaves the delivered sample 0.75 s of a 1 s
  input. The ranged download is driven through a fake `yt-dlp` first on `PATH`,
  so only the binary is scripted and the argument list under test is the one
  that ships: the section asked for, the second of headroom each side, the
  clamp at zero, the offset the cut is measured from, two ranges never sharing
  one cached file, and a downloader that refuses sections still building the
  sample with the whole-file warning on the result, alone and alongside a beat
  warning. The live-HLS path is driven against a local HTTP server serving a
  manifest whose `#EXT-X-PROGRAM-DATE-TIME` jumps in wall-clock time the
  `#EXTINF` durations do not explain, so a clip that counts segments instead
  of reading timestamps lands on the wrong audio; segment fetches fail and
  retry before succeeding, and a range past the live edge fails at once with
  "requested range not yet broadcast".
- `tests/test_sk_usb.py` — 19 tests: the USB transfer protocol on the host side
  against a fake serial port that speaks the deck's framed protocol and can
  drop a reply or answer with an error status. A read whose reply was lost,
  or came back as a corrupted-frame status, is asked again at the same offset
  and the download still returns byte-exact data; a read whose replies stay
  lost raises after the retry budget. An open whose reply was lost, or that
  came back busy (status 3), is cleared with a close first so a handle the
  lost reply left open cannot block the retry, and the download then returns
  the data; a permanently lost open raises after its own budget. Real device
  errors (SD read error, an empty slot on open) raise at once without a retry.
  The MIDI port lookup waits for a port that is not there yet (the deck
  re-enumerates after a transfer session), gives up after the wait, and with
  no wait looks exactly once; entering transfer mode waits for the port rather
  than failing on the first absent look (Linux only; the Windows wait is
  covered in `test_sk_usb_windows.py`). That wait applies only after a recent
  USB session: none yet, one older than a minute, a clock set back and a
  folder that cannot be written all mean no wait.
- `tests/test_sk_usb_windows.py` — 21 tests: the Windows USB transport with
  no Spotykach plugged in. The switch runs against a fake MIDI session: an ok
  reply closes the MIDI port at once, a port that disappears counts as
  switched (the reply is sometimes lost), no answer sends once more and then
  times out, a port that is missing for a moment is waited for after a
  recent session and fails at once without one, and a port held by another
  program says so. The COM port comes
  from a made-up registry (only ports present now, lowest first), and Windows
  error codes for a device that left map to a dropped transfer. On Windows a
  few read-only calls run against the real registry and winmm.
- `tests/test_install_browsers.py` — 20 tests: browser detection and filtering
  run under a throwaway PATH of stub executables, so no browser on the machine
  leaks into a result and no root is needed. Covers native, snap and Flatpak
  Chrome/Brave/Chromium, the `--browser` contract, and the exit code for a name
  that does not exist.
- `tests/test_install_deps.py` — 3 tests: what `install-linux.sh` says about aubio.
  The installer runs for real under a throwaway PATH holding the host's tools
  and no aubio, and under a temporary HOME, so a present aubio is reported with
  its path and a missing one warns with the apt line instead of leaving the
  first build to explain an uncut sample. A third reads the README and INSTALL.md
  and fails if either stops naming the package and its apt line.
- `tests/test_volumes.py` — 7 tests: the card scan's mount-table parser on a
  fake `/proc/mounts`, the free-space and read-only check, and on Windows the
  drive-letter probe against the real system (the 2 Windows tests skip
  elsewhere).
- `tests/test_supervisor.py` — 16 tests: the restart policy with fake
  children (exit 70 restarts, 5 failures within 60 s give up, a stop ends
  it), the log roll-over, and on Windows real processes: the stop event, a
  second supervisor exiting at once, and the job object taking the bridge
  down when the supervisor is killed.
- `tests/test_install_windows.py` — 25 tests: the supervisor command line,
  pythonw preferred so no window opens, the autostart entry written,
  replaced and removed under a throwaway `HKCU\Software\SpottyTubeTest` key,
  the install record (a program the installer added stays marked as added),
  the uninstaller removing only those programs and only after a yes, and the
  data folders: the default cache goes, a cache folder the user chose stays.
  The aubio download unpacks a zip built in the test: a wrong checksum or a
  zip without `aubiotrack.exe` writes nothing, only `bin/`'s programs land,
  and a failed download warns and lets the install carry on.
- `tests/test_start_host.py` — 20 tests: the popup's Start button helper.
  Messages are framed and unframed, only `start` starts anything, the start
  runs against fakes (the Windows supervisor detached, the systemd user
  service, a failing unit's reason passed on), and the real script answers a
  refused request over stdin and stdout. The extension ID is pinned and, on a
  Windows machine whose Chrome or Brave loaded this checkout, compared with
  the browser's own. Registration writes to temporary folders (Linux: only
  where a browser's settings folder exists) and under the throwaway
  `HKCU\Software\SpottyTubeTest` key.
- `tests/test_wav_builder.py` — 6 tests: the vendored module still has the API
  this project calls, its tape set and sample format agree with the rest of the
  pipeline, exactly one copy exists in the repo, and a real ffmpeg cut converts
  to a 48 kHz stereo float32 WAV.
- `tests/test_speed.mjs` — the speed model in a `vm` sandbox: clamping to
  0.25x-2x, the `1.00x` label, stored length, snap on/off, and restoring a
  saved slider. `tests/test_selection.mjs` covers the pair state machine and
  the countdown model (decrement, 5 s danger window, 500 ms flash phase,
  pause/resume freezing and continuing the remaining time).
  `tests/test_e2e_cdp.mjs` checks that the e2e harness attaches to the
  extension's own service worker and not to a page's or another extension's.
  `e2e/test_live_e2e.mjs` (opt-in, `LIVE_E2E=1`, via `e2e/live_probe.py`)
  samples real live streams: it picks one on YouTube's live tab and one on
  Rumble's live listing, asks `sample_tool.build_sample(..., install=False)`
  for a range behind the aired edge (non-silent WAV, length matches the span),
  then for a range past the edge and expects `RangeNotBroadcast`. x.com has
  no public live listing, so it is not discovered there.
  `e2e/test_widget_wiring.mjs` guards the contract between `content.js`
  and the files it loads: the page-fact layer (`findVideo` preferring the
  video.js tech, then YouTube's element, then any `<video>`; `sourceUrl`
  preferring a player's media URL and falling back to the page; `sourceLabel`
  and `sourceKind`), the activation gate that keeps a video-less page free of
  a shadow host, the widened `*://*/*` injection, `playerChoices` narrowing
  the Download format list per player, the slider
  range, the snap control, `speed` in the sample payload, `playbackRate`
  polling, persistence, the countdown wiring (arm on in-point, auto
  out-point on elapse, flash classes, teardown), the link seed
  (`linkStartSeconds` reads `t=` and `start=` from the query or the hash as
  `90`, `90s`, `1m30s` or `1:30`, and a share token as no time at all;
  `autostartFromLink` seeds an empty selection once, from a settings payload
  that came from the bridge, and never over a picked in-point; the
  navigation reset keys off `pageKey()`, so the player's own
  `yt-navigate-finish` and `yt-page-data-updated` for the page it has just
  loaded do not wipe the seeded in-point, while a real move to another video
  still clears the pair), the onload snap (`autosnapFromPlayer` adopts the
  page's own rate once, keeps a rate the user picked in that moment, and does
  not spend the one shot while the player is still missing), the carried-rate
  correction (`settleCarriedSpeed` runs once after the saved state is back,
  compares the slider with the rate the player reports, and adopts the page's
  rate when they disagree, whatever the box says, so a speed carried in from
  another tab cannot retime a take at a speed this page never ran at; a rate
  the page already runs at is left alone), the
  settings panel (row
  labels bound to controls, a select with no stored value falling back to the
  schema's `default`, collapsible sections, an expanded group scrolling
  with the scrollbar hidden, pinned footer, viewport clamp, hidden fields
  left out), the live-stream wait (`liveEdge` reads a live player's seekable
  edge, `awaitBroadcast` holds the send until that edge is a whole segment
  past the range end, and a range already aired is sent at once), the bar's
  layout (the hostname label gives way with an ellipsis while the gear and fold
  buttons are fixed, so a long label cannot clip the fold control off the panel
  and strand the widget collapsed), the restart
  flow (worker posts `/restart`, waits for health, re-syncs), the card list
  (the shipped `renderCards` offers Use or Set up per row, and `syncCards`
  offers a folder only when nothing else can take a sample) and the toolbar
  popup (one storage key for the show switch,
  `/stop`, Start through the registered helper or the steps by hand when it
  is missing, no bridge text through `innerHTML`, and the one-click site grant:
  the tab URL reduced to its origin pattern, granted only when the popup does
  not already hold it, then a reload of that tab).

A one-shot decision (the link seed and the onload snap) only takes an answer
that came from the bridge; the copy kept in `chrome.storage.local` is used when
the bridge does not answer, because a remembered `off` may have been switched on
since it was written, and a remembered `on` may have been switched off.

Nothing touches the network. The ffmpeg conversion tests skip themselves only
when ffmpeg is not on the machine; the rest always runs.

