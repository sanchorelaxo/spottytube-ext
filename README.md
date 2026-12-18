# SpottyTube

> Users are responsible for their content and for complying with platform
> terms and copyright law!

![SpottyTube panel on a YouTube video](spotty_screen.png)

A browser extension (Chrome / Brave / Chromium, Manifest V3) that puts a small
panel on a video page and hands the video URL plus a start/end range to
`tools/sample_tool.py`, which cuts the clip and puts it on a Spotykach tape.

The panel appears on any page with a playable `<video>`; a page without one gets
no panel and no DOM footprint at all. What it sends is the page URL, except when
a video.js player is in charge: there the resolved media URL is sent, because
the page URL alone would not name the file. Everything else is yt-dlp's job, and
it understands far more sites than this extension knows about.

A browser cannot start a process, so this is two pieces:

    extension/   the widget on the page (no host access beyond 127.0.0.1)
    bridge/      a 127.0.0.1 HTTP server that runs tools/sample_tool.py

The pipeline is site-agnostic. A URL is a string, and `--source` is an option
(default `generic`), not a hardcoded provider: `--source youtube` only means
"parse the video id out of this URL so the cache filename is recognisable".
Nothing else about the run depends on where the media came from.

Delivery prefers USB. If no Spotykach answers over USB, a mounted card is used
instead. The widget shows a red dot when neither is possible.

## Quick install

1. Download the latest version: on the
   [releases page](https://github.com/sanchorelaxo/spottytube-ext/releases/latest),
   click "Source code (zip)". Unzip it into a folder that can stay put, such as
   Documents.
2. Run the installer for your computer:
   - Windows: double-click `install-windows.cmd`. It downloads only what is
     missing: Python (about 30 MB), ffmpeg (about 250 MB), yt-dlp (about
     25 MB) and aubio (about 2 MB). The first time can take a few minutes.
     `uninstall-windows.cmd` removes it all again.
   - Linux: open a terminal in the folder and type `./install-linux.sh`.
     [INSTALL](INSTALL) lists what to install first.
3. Add the extension to Chrome or Brave: open `chrome://extensions`, turn on
   Developer mode, click Load unpacked and pick the `extension` folder.
4. Open a video. A small SpottyTube panel appears; a green dot means it is
   ready to sample.

Optional: [aubio](https://aubio.org/) finds a sample's beats, so the panel can
cut it on the beat. The Windows installer downloads it from aubio.org. On
Linux, install it yourself with `sudo apt install aubio-tools`. Without aubio,
samples go through uncut with a warning. Turning off "Slice to auto-detected
BPM" in the panel's settings hides it.

Every step explained, and what to do when something goes wrong:
[INSTALL](INSTALL).

## Install

Novices: read [INSTALL](INSTALL), which walks through it step by step.

    cd ~/Documents/git/spottytube-ext
    ./install-linux.sh                          every Chrome, Brave or Chromium found
    ./installers/install-chrome.sh              Chrome only (or --browser brave|chromium)

That links `~/.local/bin/spottytube-bridge`, writes
`~/.config/systemd/user/spottytube-bridge.service`, starts it and waits for
`/health`. Re-running is safe, and nothing is downloaded: the checkout is
complete as cloned.

Two external commands do the audio work and neither ships with the project.
`ffmpeg` is required for every build. `aubio` (`sudo apt install aubio-tools`)
is required for beat slicing: it measures a sample's beats. Beat slicing ships
on, and a machine without `aubio` still works, sending each sample through
uncut with a warning that names the package, so beat slicing is worth
installing for rather than a wall. The installer prints which of the two it
found on this machine.

`tools/wav_builder.py` is vendored. It is maintained in the Spotykach skill
repo, and the copy here is the one the tool and the bridge both import, so
there is exactly one file to keep correct and nothing to fetch at install
time. To pick up a newer upstream, copy it in and run the tests.

Browser detection lives in `installers/browsers.sh` and finds native packages,
snaps and Flatpaks by executable name; when the same name exists twice, PATH
order decides, exactly as it would if you typed the command. `--browser` takes
`chrome`, `brave`, `chromium`, `auto` (the default) or a comma separated list,
and an unknown name is an error rather than a silent no-op.

Then load the extension: `chrome://extensions` (Chrome, Chromium) or
`brave://extensions` (Brave) -> Developer mode -> Load unpacked ->
`~/Documents/git/spottytube-ext/extension`. The installer prints these lines for
the browsers it actually found.

If a browser came from Flatpak, `install-linux.sh` also runs
`flatpak override --user --filesystem=<this repo>:ro <app-id>` for each Flatpak
browser it found (`com.google.Chrome`, `com.brave.Browser`,
`org.chromium.Chromium`). Without it the sandbox cannot see `~/Documents` and
"Load unpacked" fails with no message at all. Restart that browser after the
first install for it to take effect.

The Flatpak build shares the network namespace, so it reaches
127.0.0.1:8765 normally.

    ./install-linux.sh --uninstall     stop and remove the service and the link
    ./install-linux.sh --port 8766     different port (also edit manifest.json
                                       host_permissions and extension/background.js BASE)

## Windows

Windows 10 and 11 send samples over USB, like Linux, or to the SD card in a
card reader.
Step by step: the Windows section of [INSTALL](INSTALL).

    install-windows.cmd                  programs, autostart at logon, start, browser steps
    install-windows.cmd --no-autostart   start now, but not at logon
    uninstall-windows.cmd                stop the bridge, remove autostart and all data

`install-windows.cmd` makes sure Python 3.9+ works (winget installs 3.13 if not), then
runs `installers/windows.py`. That installs ffmpeg and yt-dlp with winget when
they are missing, fetches aubio's beat tracker from aubio.org (see below) and
writes a per-user `HKCU\...\CurrentVersion\Run` entry that
starts `bridge/supervisor.py` under pythonw.exe, so no window opens. Nothing
needs administrator rights, and re-running restarts the bridge on the code on
disk. It also registers the popup's Start button helper with Chrome, Brave,
Chromium and Edge (see below).

The supervisor plays the systemd unit's part: it restarts the bridge after a
crash or the panel's restart button (exit 70), gives up after 5 failures within
60 s, and writes the bridge's output to `%LOCALAPPDATA%\spottytube\bridge.log`.
A named event stops it, and a job object takes the bridge down with it however
the supervisor ends.

Without the installer, run the bridge in a terminal you keep open:

    winget install Python.Python.3.13
    winget install Gyan.FFmpeg
    winget install yt-dlp.yt-dlp
    python bridge\spottytube_bridge.py      from this folder, in a new terminal

For beat slicing without the installer, unzip `bin\` of aubio.org's
`aubio-0.4.6-win64.zip` into `%LOCALAPPDATA%\spottytube\aubio`, or put that
`bin\` folder on PATH (`aubiotrack.exe` needs the `libaubio-5.dll` beside it).

Load the extension the same way as on Linux. The card is found on any
removable FAT32 or exFAT drive that holds an `SK` folder; `--card E:\` points
the command-line tool at one by hand.

What differs from Linux:

- USB transfer needs no driver and no udev rule: Windows moves the
  Spotykach from its USB-MIDI driver to its built-in serial driver (`usbser`)
  when it switches. `tools/sk_usb_windows.py` sends the SysEx through winmm,
  finds the COM port in the registry and opens it through ctypes. Close other
  programs that hold the Spotykach's MIDI or serial port (a DAW, a WAV Builder
  tab); the error names that case.
- Beat slicing: the `aubio` command comes with aubio's Python package, and PyPI
  has only its source for Windows, which needs a C compiler; winget has no
  aubio. The Windows build on aubio.org (0.4.6, 2017) carries the C tools,
  `aubiotrack` among them, so the installer downloads that zip (checksum
  pinned) into `%LOCALAPPDATA%\spottytube\aubio`. Without the `aubio`
  command, `tools/beat_slice.py` runs `aubiotrack` instead. That build reads
  only PCM WAV, so ffmpeg first makes a throwaway 16-bit copy of the sample.
  aubio is GPL; it is downloaded on the user's machine, not shipped here.
- The panel's restart button works under the supervisor. A bridge started by
  hand answers 409: stop it with Ctrl+C and start it again.
- Settings live in `%APPDATA%\spottytube\settings.json`.

## USB (preferred transport)

Needs firmware 1.4.0 or newer (`spotykach` skill, `references/firmware.md`),
connected through the rear USB-C port. On Windows nothing else is needed. On
Linux, a udev rule makes the CDC port usable without root:

    # /etc/udev/rules.d/99-spotykach-cdc.rules
    SUBSYSTEM=="tty", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5740", MODE="0666"

The tool nudges the unit into transfer mode with a SysEx message, opens the
serial port that appears (`/dev/ttyACM*`, or a COM port on Windows), and
writes the slot. Transfer mode times out
on its own within a minute; the tool re-enters it whenever a node is gone.
Leaving transfer mode makes the deck disconnect and re-enumerate, and its
MIDI function only binds about a second later, so for a minute after a USB
session opening waits up to 5 s for the MIDI port to reappear instead of
failing in that gap. With no recent USB session there is nothing to wait for,
and a send goes straight to the card.

## Using the widget

The panel appears on YouTube `watch`, `/shorts/` and `/live/` pages, on a page
driven by a video.js player, and on any other HTML5 embed player whose audio
yt-dlp can download; a page with no playable `<video>` gets no panel and no DOM
footprint at all. The injection match list is `*://*/*`, so a new site needs no
edit to `extension/manifest.json` and nothing changes in the bridge or the
pipeline. What it sends is the page URL, except where a video.js player is in
charge: there the resolved media URL is sent, because the page URL alone does
not name the file.

### Site access

The manifest ships with access to all sites (`*://*/*`), so the panel appears on
any page with a playable video and there is no grant to click. That also means
there is no allow-list to keep in sync when you want to try another site.

What has been driven for real so far: youtube.com, rumble.com, a plain page
whose player is video.js, and a generic HTML5 embed. Everything else rides the
same code path, but has not been run.

Two things can still get in the way.

- **A site withheld by you.** The extensions page can set SpottyTube back to
  "on click" or "on specific sites"; that site then gets no panel, and nothing
  inside the page can ask for it. Open the page, click the SpottyTube button in
  the toolbar, and press **Allow this site**: the popup grants just that origin
  (scheme, host and port), reloads the tab, and the panel appears. The button
  only shows when the origin is out of reach.
- **Changing the list rather than the grant.** The match list is one array in
  `extension/manifest.json` (`host_permissions` and `content_scripts.matches`).
  Narrowing it to named sites is one edit plus Reload on the extensions page; a
  pattern's host can only be `*`, `*.domain` (subdomains, not the bare domain),
  or one exact host.

Neither setting makes a panel appear on a page without a playable video.

- **SET START / SET END** button, one press per index: the first click stores
  the player's current position as the in-point, the second click stores the
  out-point (and stops there), a third click starts a new pair.
- **Hold the same button** (~0.5 s) to reset both indexes.
- Two half-height quick toggles sit to the right of the set button, which
  takes 75% of the row: **BPM** flips `slice_to_beat` (orange is off, green is
  on) and **VOX** flips the speech band (the same four keys the panel's
  **Isolate audio speech** tick uses). Each click saves its setting through
  the bridge and applies to the next send.
- If you click behind the in-point, the in-point moves rather than producing an
  impossible range.
- Once the in-point is picked, an **AUTO-END IN** countdown runs 42 s while the
  player is actually playing; the last 5 s flash red every half second. Pausing
  or ending the player freezes the countdown on its remaining time (a frozen
  danger warning holds solid instead of blinking), and resuming continues from
  where it stopped. If it reaches zero with no out-point clicked, the player's
  position at the elapse becomes the out-point
  automatically. Because the count is wall time while the deck cap is on
  stored seconds, a slow rate can leave the position a hair over the cap
  (32 s of source at 0.75x stores as 42.7 s); the auto out-point is then
  trimmed to the longest whole-second range that fits, and the status says
  so. A manual SET END is never trimmed: over the cap it is flagged instead.
  Picking an out-point, holding to reset, or moving to another video stops
  the count.
- **Bump / Append** picks where on the tape chain the sample lands (see Slot
  order below). The deck choice is gone: files live in the `B G P R T Y`
  directories, not on a deck. `--tape` picks the tape the chain starts at.
- **Playback speed** slider (0.25x-2x, in 0.05 steps) says how fast the range
  was heard. The slice is cut normally and then re-recorded in a second ffmpeg
  pass, so the deck still gets an ordinary normal-speed WAV — just a longer or
  shorter one: 4 s at 0.5x becomes 8 s, 6 s at 2x becomes 3 s. 1x skips the
  pass entirely.
- **SNAP TO PLAYER** keeps the slider on the rate the page's `<video>` element
  is actually running at (`playbackRate`, read every 0.5 s, no site API). Turn
  it off and the slider stays where the player left it. The button is
  `aria-pressed`; the readout shows the current rate.
- **Send to deck** posts the range. The button names where the sample goes:
  **Send to deck** over USB, **Save to card** or **Save to folder**, with the
  path on hover; the status line reports where the sample
  landed on the unit — its tape directory and slot, like `G/2.WAV` — not the
  generated segment file on this machine.
- Green dot: the bridge is up and something can take a sample. Red dot: the
  bridge is down, or neither USB nor a card is available (the Send button is
  disabled). It re-checks every 5 s while red, every 20 s while green, and
  at once when you come back to the tab, so a cable plugged in or a card
  inserted shows up without reloading the page.
- **Card list**, under the status line when the card needs you: the FAT
  drives the bridge can see, with size and state. A drive without an `SK`
  folder gets **Set up as Spotykach card**, which creates the empty folder and
  sends samples there. With two set-up cards in readers, nothing is written
  until you press **Use this card** on one; the choice is remembered
  (`card_root`). With no Spotykach on USB and no set-up card in a reader,
  **Choose a folder…** opens the system's folder dialog; the folder you pick
  gets an `SK` folder and stands in for the card (`card_folder`) until a
  set-up card is back in a reader or you press **Forget this folder**.
  Hidden while USB carries the samples.
- **Gear button** opens the settings panel: every setting from
  `tools/settings.py` rendered from the schema the bridge serves (labels,
  controls, ranges, hover help). Save validates, stores, applies without a
  restart and closes the panel like Cancel; **Settings** below writes the same
  list out in prose, with suggested
  uses. **Restart bridge service** at the bottom restarts the systemd unit
  so the bridge reloads the code on disk — use it after editing bridge or tool
  code, since a running service keeps the build it started with. The panel
  waits for the service to come back and re-syncs, showing the new version.
- Drag the title bar to move it; position, save mode, collapsed state, speed
  and snap persist.

The **toolbar button** opens a small popup. **Show the panel on video pages**
hides or shows the panel on every open tab at once; a hidden panel stops
asking the bridge. Below it the popup says whether the bridge runs and where
samples go. **Restart** is the gear panel's restart (exit 70, back within a
few seconds on the code on disk). **Stop** stops it until the next sign-in to
the computer (not the browser): it exits 0, which neither systemd's
`Restart=on-failure` nor the Windows supervisor restarts. **Start** starts
it again.

An extension can't start a program, so Start goes through a helper the
installer registers with the browser for this extension only (native
messaging): `bridge/start_host.py` starts the Windows supervisor or
`systemctl --user start spottytube-bridge`, and the popup waits for it to
answer. The registration names the extension's ID, which Chrome derives from
the folder it was loaded from, so load `extension/` from this checkout.
After an install from before Start existed, run the installer once more.
Where the helper can't be reached (not registered yet, or a Flatpak or snap
browser, whose sandbox doesn't run it), the popup says how to start the
bridge by hand.

Times are whole seconds; `sample_tool` parses `SS`, `MM:SS` or `HH:MM:SS`.
The 42 s ceiling applies to what gets STORED, not to the range you pick:
stored seconds are the range divided by the speed you heard it at. Slowing
down does not buy a longer selection — at 0.5x only 21 s of source fits in
42 s of tape. Speeding up lets a longer source range fit the same tape — at
1.5x, 63 s of source becomes a 42 s sample: the cut is taken at normal speed
and re-timed at 1.5x when it is built. The widget, the bridge and the tool all
refuse a range whose stored length is over 42 s.

### Long sources

A few seconds out of an hour-long film should not download the other hour. The
downloader is asked for just the section the range needs
(`--download-sections`), with one second of headroom on each side so a cut on a
frame boundary cannot land a fraction early, and the second you asked for is
measured from the section's own clock. The same seconds cut from a section and
cut from a whole file are byte-identical audio.

The flag is the downloader's to refuse: an older yt-dlp, or an extractor that
cannot cut, comes back with an error. The tool then fetches the whole file, so
the job still finishes, and the job's message says "fetched the whole file",
because otherwise the only symptom is a job that takes minutes instead of
seconds. Nothing to configure; this is how every download behaves.

A range is cut by ffmpeg, which fetches the media itself and so has none of the
headers the page's extractor would send. A CDN that checks where a request came
from answers 410 to every segment without them, which is why the cut carries
`--referer` with the page's origin.

For the same reason the widget sends the page it is on, not a URL lifted out of
the player: the extractor resolves the page, mints a fresh signed URL and sends
the headers the CDN wants. When the player was fed a playlist (a blob player
whose extractor is broken), that playlist rides along as `media` and is tried
only after the page fails; a signed playlist expires and is refused bare, so it
is never the first address. A plain whole-file download leaves the extractor's
own headers alone.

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

## Settings

One JSON file holds every user-adjustable value:
`~/.config/spottytube/settings.json` (`SPOTTYTUBE_SETTINGS` overrides the path).
The gear panel is a view of it. The bridge serves the schema from
`tools/settings.py` over `GET /settings` and validates whatever the panel posts
back against that same schema, so the panel, the tool and this list cannot
describe different things. Saving validates every value, stores the file
atomically and applies it with no restart.

Who reads a key, and when a change lands:

- **tool** — `sample_tool.py` reads the file on every build, so a change takes
  effect on the next Send to deck.
- **widget** — the browser widget reads it for the next save, countdown tick or
  fresh page: placement, transport, speed limits and countdown timing change
  live.
- **card** — written to `SK/config.txt` when a save changes a device value with
  the SD card mounted; the unit picks the values up at its next power-up with
  that card in.
- **bridge** — read by the running bridge process and applied to the next job.

Each key is listed with the value it ships, what it does, and when it is worth
changing; the same words are the hover help in the panel. An empty text value
means "use the built-in default".

### Audio pipeline

- `download_format` (`bestaudio/best`) — the yt-dlp format selector used when the
  source is downloaded. m4a/AAC is usually the highest-quality audio a video
  page offers, webm/Opus is the common alternative, and plain `bestaudio` lets
  the downloader pick. The default `bestaudio/best` reads "take audio-only when
  the page offers it, otherwise download the whole file", which is the only
  value that works on a page serving one combined file. The gear panel offers
  the selectors that fit the player in front of you. Applies to the next
  download. Suggested: leave it unless something downstream handles one of the
  containers badly.
- `loudnorm` (`off`) — runs ffmpeg `loudnorm` inside the cut chain, so every
  sample lands on the tape at the same perceived volume. One more stage in the
  chain, not an extra ffmpeg run, and the dynamics of quiet passages survive at
  the default target. Suggested: on when you tape sources of very different
  loudness together, off when you are sampling one record or one video.
- `loudnorm_i` (`-16.0`) — the integrated loudness target in LUFS, used when
  `loudnorm` is on. Lower is quieter, higher is louder. Suggested: -16 for
  music, -18 to -20 for speech you want to sit under other material.
- `speed_method` (`atempo`) — how a rate other than 1x is baked into the
  sample. `atempo` time-stretches and keeps the original pitch; `varispeed`
  shifts pitch with the rate, like slowing a tape. Both produce the same
  duration on the deck. Suggested: `atempo` for anything with a tune you want
  to keep, `varispeed` when the pitch shift is the effect itself.

### Save defaults

- `default_mode` (`append`) — where a new sample lands. `bump`: slot 1 of the
  tape, with every occupied slot behind it moving one place down the
  `B G P R T Y` chain and whatever falls off `Y/6` archived rather than deleted
  (see Slot order). `append`: the first free slot, nothing moves. Suggested:
  `append` while you are collecting samples, `bump` when you want the newest
  one always first.
- `default_tape` (`B`) — the tape the chain starts at. Tapes play in device
  order `B G P R T Y`, six slots each; in `append` mode the first free slot on
  any tape may take the sample, so this is a starting point rather than a hard
  target. Suggested: set the tape you are working on.
- `default_transport` (`auto`) — how samples reach the instrument. `auto` uses
  USB when the unit answers and falls back to a mounted card; `usb` and `card`
  force one path and fail instead of falling back. Suggested: leave `auto`;
  force a path when you would rather see a failure than a silent fallback.

### Widget

- `danger_seconds` (`5`) — how many seconds are left on the auto-end countdown
  when it turns red and starts blinking. The countdown itself always spans the
  deck's 42 s loop ceiling. Suggested: 5 is a fair warning; raise it if you
  usually need to hear the end twice before deciding.
- `flash_ms` (`500`) — the blink phase of the red countdown in milliseconds:
  on for this long, off for this long. Suggested: 500 is a calm pulse, lower is
  frantic.
- `speed_min` (`0.25`) — the lower bound of the speed slider. The toolchain
  accepts 0.25x-2x, so the slider can only be narrowed, never widened past that
  envelope. Suggested: raise it above 0.5 to keep half-speed saves off the
  tape.
- `speed_max` (`2.0`) — the upper bound of the speed slider (hardware ceiling
  2x). Suggested: lower it so an accidental fast save cannot land.
- `speed_step` (`0.05`) — how much one notch of the slider changes the rate.
  Suggested: 0.05 gives the whole 0.25x-2x range in the documented steps;
  coarser steps cross it faster, finer steps reach exact rates.
- `speed_default` (`1.0`) — the rate a fresh page settles on, inside the
  minimum and maximum above. Snapping to the player overrides it until snap is
  turned off. Suggested: 1.0 unless you almost always sample at one other rate.

### Device (config.txt)

- `mid_ch_a` (`1`) — the MIDI channel deck A listens on, 1-16; it must differ
  from deck B. Written to `SK/config.txt` only when a save changes it and the
  card is mounted; the unit picks it up at its next power-up. Suggested: leave
  both channels alone unless the unit shares a MIDI path with other gear.
- `mid_ch_b` (`2`) — the MIDI channel deck B listens on, 1-16; it must differ
  from deck A. Written the same way, picked up at the next power-up.
- `mid_ps_a` (`off`) — lets MIDI Start/Stop messages control deck A playback.
  Off means MIDI notes still trigger slices but transport messages are ignored.
  Suggested: on when a DAW or a sequencer is driving the set.
- `mid_ps_b` (`off`) — the same for deck B.
- `pre_load` (`on`) — pre-loads sample audio into RAM so slices trigger
  instantly. Suggested: leave it on unless a slow card makes loading click;
  after changing it, power-cycle with the card in and load each slot once.
- `slc_mn_a` (`off`) — deck A Slice mode: mono, no polyphony, so a newly
  triggered slice cuts the previous one instead of layering over it. Suggested:
  on when you want one-shots that do not smear into each other.
- `slc_mn_b` (`off`) — the same for deck B.

### Bridge and paths

- `tool_path` (`""`) — an override path to the sampling tool script (`.py`);
  empty uses the tool bundled with this install. Applied to the next job, and a
  path that does not exist is refused. Suggested: point it at a working copy
  only while iterating on the tool.
- `usb_port` (`""`) — forces the serial port used for USB transfers, for
  example `/dev/ttyACM1` or `COM5`; empty auto-detects the Spotykach. Applied to the next
  save without restarting the bridge. Suggested: set it when a second CDC
  device makes auto-detection pick the wrong node.
- `max_threads` (`4`) — how many sampling jobs run at once; further jobs queue. Downloads and cuts overlap; writing to the tape, SD card or USB stays one job at a time.
  More threads run more concurrent ffmpeg/aubio jobs, at the cost of CPU, cache
  and tape contention. Applied to the running bridge on save.
- `cache_dir` (`""`) — where downloads and cut segments are cached; empty uses
  `~/.hermes/cache/spotykach`. Suggested: point it at a bigger disk if you
  sample long sources; existing cache files are not moved.
- `card_root` (`""`) — the card samples go to when more than one card with an
  `SK` folder is in a reader. Not in the gear panel: it is set by choosing a
  card in the panel's card list. Empty, or naming a card that is not in, uses
  the only card with an `SK` folder.
- `card_folder` (`""`) — a folder that stands in for the SD card when no
  Spotykach is on USB and no card with an `SK` folder is in a reader: samples
  go to `SK/<tape>/<slot>.WAV` inside it, with the same slot chain. Not in the
  gear panel: it is set with **Choose a folder** in the panel, through the
  system's folder dialog. Suggested: a card reader Windows doesn't list as
  removable, or a copy of the card on disk to copy over later.

### Advanced

The panel keeps these under a collapsed **Advanced** heading, because they
change the audio and the panel is only so tall. All of them ship neutral, with
one deliberate carve-out: `edge_fade` ships as `declick`, which by design tapers
the first and last few milliseconds of every cut. So a default build adds **no
extra ffmpeg pass** and is byte-identical to the single-cut build this tool has
always made, apart from that edge taper.

- `edge_fade` (`declick`) — shapes the cut boundary. Slicing through a loud
  waveform leaves a step at each end that clicks on every trigger: `declick`
  fades the first and last few milliseconds to kill it, `loop` fades both ends
  so they match for a click-free wrap, and `off` leaves the cut raw, which is
  the old behaviour. Suggested: leave `declick`, and reach for `loop` when the
  sample is going to be looped rather than triggered once.
- `edge_fade_ms` (`5`) — the fade length in milliseconds, symmetric at both
  ends. 5 ms is inaudible on a transient and enough to remove the click; longer
  settings soften the attack noticeably. Suggested: leave it at 5, and use
  `trim_silence` instead when the problem is a noisy start.
- `true_peak` (`off`) — a final `alimiter` pass over the re-timed sample, so
  peaks pushed past full scale by the speed change cannot clip on the deck. It
  runs as its own pass **after** the re-time rather than inside the cut, so it
  protects the stored file at every rate, including 1x where the re-time is a
  plain copy and no ffmpeg runs at all. Suggested: on when you save at rates
  away from 1x and hear the deck distort.
- `true_peak_dbtp` (`-1.0`) — the limiter ceiling in dB below full scale. The
  filter's `limit` is the linear form (`10 ** (dbtp / 20)`), and it runs with
  `level=off`, so the result is only ever attenuated to the ceiling and never
  lifted back up. Suggested: set it to `loudnorm_tp` and leave it there.
- `cut_seek` (`fast`) — how ffmpeg seeks to the cut start. `fast` jumps to the
  nearest keyframe and decodes forward, which is quick on a long source;
  `accurate` decodes from the file start and lands frame-exact, at a cost
  proportional to where the range sits. Both are safe: the de-click tapers
  follow the clock the cut actually lands on. Suggested: leave `fast`, and use
  `accurate` only when a range has to land on an exact frame.
- `loudnorm_tp` (`-1.5`) — loudnorm's true-peak ceiling in dBTP, used when
  `loudnorm` is on. -1.5 leaves headroom for lossy playback; 0 allows full
  scale.
- `loudnorm_lra` (`11`) — loudnorm's loudness-range target in LU, used when
  `loudnorm` is on. 11 suits music and keeps its dynamics; smaller numbers
  flatten quiet passages. Suggested: lower it towards 8 when you want a quiet
  intro pulled up.
- `loudnorm_mode` (`dynamic`) — `dynamic` levels while it measures, in a single
  pass; `linear` measures the cut first and then applies a fixed gain, which is
  more predictable and costs the one extra ffmpeg run in this group. Used when
  `loudnorm` is on. Suggested: `dynamic` for one-offs, `linear` for a batch you
  want to match.
- `highpass` (`off`) — a high-pass before the re-time, dropping rumble and
  handling noise below the cutoff. The deck cannot reproduce deep sub-bass, so
  this frees headroom for what it can. Suggested: on for vinyl rips, phone
  recordings and anything with traffic or air-conditioning in the room.
- `highpass_hz` (`30`) — the cutoff in Hz. 30 removes rumble without touching
  musical bass; raise it for speech or a noisy recording. Suggested: 30 for
  music, 80 to 120 for voice.
- `lowpass` (`off`) — cut everything above the low-pass cutoff. With the
  high-pass this makes a band: 200 Hz and 3 kHz leaves the range a voice lives
  in. Suggested: on alongside the high-pass for speech, phone recordings and
  anything with a hiss above the voice.
- `lowpass_hz` (`3000`) — where the low-pass starts cutting, in Hz. 3000 keeps
  speech and drops the hiss above it, and is ignored while the low-pass is off.
  Suggested: leave 3000 for voice, and raise it when speech sounds muffled.

The **Isolate audio speech** tick in the panel is a shortcut, not a setting of
its own and never saved as one: it sets the high-pass to 200 Hz and the low-pass
to 3 kHz, the band a voice lives in. The **VOX** quick toggle beside the set
button shows the same state and posts the same four settings; **BPM** there is
a one-click `slice_to_beat`.

- `dc_shift` (`off`) — measures the cut's DC offset and shifts it out before
  the re-time. An offset eats headroom and shows up as a click at the
  cut edges; the measurement is one short `astats` probe. Suggested: on when a
  source clicks at both edges no matter how the fades are set.
- `resampler` (`swr`) — the resampler used when the sample rate has to change.
  `swr` is ffmpeg's own and is always there; `soxr` is higher quality when this
  ffmpeg was built with it, and is rejected loudly when it was not. The output
  is always 48 kHz stereo float32. Suggested: leave `swr`; `soxr` only matters
  when the source is not already 48 kHz.
- `dither` (`none`) — dither added while resampling. `triangular` is the usual
  choice when the bit depth drops and `triangular_hp` pushes that noise above
  the audible band, but the deck takes 32-bit float, so left at `none` the
  resample stays transparent in the ways that matter here. Suggested: leave it
  at `none`; it exists for completeness.
- `trim_silence` (`off`) — trims leading and trailing near-silence before the
  re-time, so the sample starts on its first sound. It uses a peak threshold
  rather than a gate, so quiet material can be trimmed when it sits below the
  threshold. Suggested: on when the range you picked opens with dead air.
- `trim_threshold_db` (`-50`) — what counts as silence for the edge trim, in
  dB. -50 ignores room tone; raise it towards -30 for hissier sources. Used
  when `trim_silence` is on. Suggested: leave -50 unless a hiss survives at the
  head of the trim.
- `noise_reduction` (`off`) — denoise before the re-time, for tape hiss, room
  noise or broadband hum. One more filter stage in the cut chain, and it can
  dull bright material. Suggested: on for a noisy source you cannot re-record,
  and listen to one sample before taping a batch.
- `nr_method` (`afftdn`) — which denoiser to use. `afftdn` is ffmpeg's spectral
  denoiser and needs no external files; `anlmdn` is the non-local-means
  denoiser, also self-contained; `arnndn` is rnnoise, better on speech, and
  runs one of five voices bundled with the tool. Used when `noise_reduction`
  is on. Suggested: `afftdn` for hiss and hum, `anlmdn` for a steady hiss,
  `arnndn` for voice.
- `nr_model` (``) — which rnnoise voice `arnndn` runs. The picker offers the
  five voices bundled with the tool, and each choice's label says what that
  voice was trained on. `arnndn` runs the voice you pick; `afftdn` and
  `anlmdn` ignore it. A value posted from the panel that is not a bundled
  name is refused when you save, and the field is named in the error; a value
  hand-edited into the file that is not a bundled name never reaches the
  panel, because the load falls back per key and drops it to the empty
  default.
- `slice_to_beat` (`on`) — trim the finished sample to its first and last
  detected beat so a loop lands on the grid. The tool runs aubio's beat
  tracker over the cut last, after the re-time and the final filters, so a
  speed change cannot move the beats. On by default: it costs one extra
  aubio pass per sample, and a sample with no clear pulse is sent uncut (see
  `slice_no_bpm`). Needs the `aubio` CLI on PATH (`sudo apt install
  aubio-tools`), or else `aubiotrack` (what install-windows.cmd fetches);
  without either nothing can be measured, which counts as no BPM and goes to
  `slice_no_bpm` like any other sample.
- `slice_no_bpm` (`warn`) — what happens when the beat tracker finds no
  usable BPM: fewer than four beats, or a first-to-last beat span under half
  a second. `skip` sends the sample uncut with no message; `warn` sends it
  uncut and shows "No BPM found, cannot reslice"; `block` refuses to send it.
  A machine with no `aubio` at all is the same case: nothing can be measured,
  so this policy decides and the message names the package instead.
  Used when `slice_to_beat` is on, and its row is greyed out until then.
- `slice_boundary` (`hard`) — how the beat-derived cut meets the sample's own
  edges. `hard` starts on the first beat and ends on the last; `padded` keeps
  the lead-in and tail set below so the loop breathes. Used when
  `slice_to_beat` is on, and its row is greyed out until then.
- `slice_pad_ms` (`5`) — milliseconds of lead-in and matching tail kept beyond
  the first and last beat for a `padded` cut, clamped to the file. Raise it
  for a looser loop, lower it for a tighter one. Used when `slice_to_beat` is
  on and `slice_boundary` is `padded`; the row stays greyed out until both
  hold.

**Match `loudnorm_tp` and `true_peak_dbtp`.** Loudnorm drives toward its own TP
(default `-1.5`) and the limiter caps at `true_peak_dbtp` (default `-1.0`). Two
ceilings both apply and the tighter one wins, so a limiter set *looser* than
`loudnorm_tp` cannot undo loudnorm, while one set *tighter* will re-limit
loudnorm's output. Set them to the same number and stop thinking about it;
nothing reconciles them for you.

The chain order is fixed: `highpass → lowpass → dcshift → <noise reduction> →
silenceremove → afade → loudnorm → aresample`, and the true-peak limiter runs
afterwards as its own final pass. Each setting that needs a pass costs wall time
proportional to the sample, so a default build stays the quick one.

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

    GET  /health        {"ok":true,"version":"0.2.1","tool_present":true,"card":"/media/...","pending_jobs":0}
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

    python3 -m unittest discover -s tests -t . -v       # 572 python tests
    node --test tests/test_selection.mjs \
                tests/test_speed.mjs \
                tests/test_widget_wiring.mjs \
                tests/test_e2e_cdp.mjs                  # 147 node tests

`-t .` matters: without it the modules import top-level and `tests/__init__.py`
never runs, so the suite reads your real settings file instead of the pinned
temp path. Test modules import as `tests.test_x` on purpose.

On Windows the command is `python`, not `python3`, and 33 tests skip
themselves: the bash installer tests, the `chmod 000` tests (Windows cannot
lock a folder that way), the pty test, the Linux `amidi` transfer-mode path
and a few Linux-only checks. `.github/workflows/tests.yml` runs
both suites on Ubuntu and on Windows for every push and pull request.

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
- `tests/test_settings.py` — 59 tests: every schema field carries hover help
  and its constraints, a missing/corrupt/partial file degrades to defaults per
  key, validation enforces select choices, number ranges and cross-field rules
  (speed envelope, MIDI channels differ, `tool_path` ends in `.py`), saves are
  atomic round-trips, and `SPOTTYTUBE_SETTINGS` overrides the path. Three of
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
- `tests/test_sample_tool.py` — 171 tests: time parsing, generic source ids,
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
  warning.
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
  first build to explain an uncut sample. A third reads the README and INSTALL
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
  `tests/test_widget_wiring.mjs` guards the contract between `content.js`
  and the files it loads: the page-fact layer (`findVideo` preferring the
  video.js tech, then YouTube's element, then any `<video>`; `sourceUrl`
  preferring a player's media URL and falling back to the page; `sourceLabel`
  and `sourceKind`), the activation gate that keeps a video-less page free of
  a shadow host, the widened `*://*/*` injection, `playerChoices` narrowing
  the Download format list per player, the slider
  range, the snap control, `speed` in the sample payload, `playbackRate`
  polling, persistence, the countdown wiring (arm on in-point, auto
  out-point on elapse, flash classes, teardown), the settings panel (row
  labels bound to controls, a select with no stored value falling back to the
  schema's `default`, collapsible sections, an expanded group scrolling
  with the scrollbar hidden, pinned footer, viewport clamp, hidden fields
  left out), the restart flow (worker posts `/restart`, waits for health,
  re-syncs), the card list (the shipped `renderCards` offers Use or Set up
  per row, and `syncCards` offers a folder only when nothing else can take a
  sample) and the toolbar popup (one storage key for the show switch,
  `/stop`, Start through the registered helper or the steps by hand when it
  is missing, no bridge text through `innerHTML`, and the one-click site grant:
  the tab URL reduced to its origin pattern, granted only when the popup does
  not already hold it, then a reload of that tab).

Nothing touches the network. The ffmpeg conversion tests skip themselves only
when ffmpeg is not on the machine; the rest always runs.

## Troubleshooting

Bridge down: `systemctl --user status spottytube-bridge` and
`journalctl --user -u spottytube-bridge -n 50`.

Red dot while the bridge answers: `GET /status` names what is missing. No USB
and no card means the sample has nowhere to go; plug the unit in (the widget
picks it up within 5 s) or mount the card.

"No provided transport is usable": `sample_tool --status` prints the USB probe
result and every card candidate it looked at. `--transport card` forces the
card and fails loudly instead of falling back.

Widget missing on a video: reload the page once after loading the extension;
content scripts are injected at page load, not retroactively.

"Load unpacked" shows nothing / extension never appears (Flatpak browser): the
sandbox cannot see `~/Documents`. Run `./install-linux.sh` again (it grants a
read-only override for this folder to every Flatpak browser it found) and
restart that browser completely.

`PermissionError` on `/recovery`: system vfat mounts that cannot be read are
skipped instead of aborting the card scan.

"is digital silence (every sample zero)": the cut came out the right length but
with no audio in it, so it is refused instead of travelling to the deck (a
silent sample looks like a build that worked). Check the source range first;
if the source is audible there, the fault is the cut filters. This is how the
`cut_seek: accurate` + edge-fade bug shows up in old logs.

## Layout

    bridge/spottytube_bridge.py    HTTP bridge, stdlib only
    bridge/supervisor.py           Windows: restarts the bridge, as the systemd unit does
    bridge/start_host.py           the popup's Start button: the browser runs it, it starts the bridge
    install-linux.sh               Linux installer: deps, link, service, browser setup
    installers/install-chrome.sh   Chrome entry point (install-linux.sh --browser chrome)
    installers/browsers.sh         native/snap/Flatpak detection, sourced by install-linux.sh
    install-windows.cmd            Windows installer: finds or installs Python, then:
    installers/windows.py          programs, autostart entry, start, browser steps
    installers/native_host.py      registers start_host.py with the browsers (both systems)
    uninstall-windows.cmd          Windows: stop the bridge, remove the autostart entry
    installers/find_python.cmd     finds Python 3.9+ for both Windows scripts
    INSTALL                        step by step guide for a first install
    tools/sample_tool.py           URL + range -> a slot on the instrument
    tools/beat_slice.py            aubio beat detection + ffmpeg beat re-slice (stdlib only)
    tools/settings.py              settings schema + store, read by bridge and tool
    tools/sk_usb.py                USB transport (raw termios + amidi on Linux, stdlib)
    tools/sk_usb_windows.py        Windows: COM port from the registry, ctypes serial, winmm SysEx
    tools/sk_install.py            transport contract + tape-chain placement
    tools/volumes.py               FAT volume scan + free space (/proc/mounts, Windows drive letters)
    tools/cards.py                 which card a sample goes to; the panel's card list
    tools/folder_dialog.py         the system's folder dialog, run by the bridge for "Choose a folder"
    tools/wav_builder.py           vendored float32 writer (Spotykach skill repo)
    extension/manifest.json        MV3 content script
    extension/background.js        all fetches to the bridge happen here
    extension/content.js           the widget (shadow DOM, no page CSS leaks)
    extension/popup.html, popup.js toolbar popup: show switch, bridge status, Start, Restart, Stop
    extension/selection.js         start/end state machine + countdown (tested in node)
    extension/speed.js             playback-rate model (tested in node)
    tests/                         bridge, tool, settings and widget tests
    tests/fakebin.py               fake executables that also run on Windows
    .github/workflows/tests.yml    both suites on Ubuntu and Windows

## Licence

Public domain, Unlicense. See [LICENCE](LICENCE). This covers the code in this
repository only; media you sample stays yours to account for.
