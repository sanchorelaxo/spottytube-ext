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
     [INSTALL.md](docs/INSTALL.md) lists what to install first.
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
[INSTALL.md](docs/INSTALL.md).

## Install

Novices: read [INSTALL.md](docs/INSTALL.md), which walks through it step by step.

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

Windows 10 and 11 send samples over USB or to the SD card in a card reader.
Step by step, and what differs from Linux: the Windows section of
[INSTALL.md](docs/INSTALL.md).

    install-windows.cmd                  programs, autostart at logon, start, browser steps
    install-windows.cmd --no-autostart   start now, but not at logon
    uninstall-windows.cmd                stop the bridge, remove autostart and all data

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

SET START / SET END picks a range (hold the button to reset it), the speed
slider sets how fast it was heard, and **Send to deck** posts it; the status
line reports where the sample landed on the unit. A green dot means the bridge
is up and something can take a sample, red means neither USB nor a card is
available.

Every control, the auto-end countdown, the per-site access grant, the toolbar
popup and long-source downloads: [docs/WIDGET.md](docs/WIDGET.md).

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
  (see Slot order in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)). `append`: the first free slot, nothing moves. Suggested:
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
- `url_autostart` (`off`) — when a page opens from a link that names the second
  it starts at, seek there and place the in-point, exactly as if SET START had
  been clicked, so the countdown runs and the take ends itself. YouTube and
  Facebook write that time as `t=`, Rumble and YouTube embeds as `start=`,
  Vimeo as `#t=`, and Rumble also as a bare `#5m30s` fragment; `90`, `90s`,
  `1m30s` and `1:30` are all read. It runs once, when the page loads, and never
  touches a selection you made yourself: a link with no time, an unknown
  parameter such as the share token X and TikTok put in the same place, and an
  ordinary tab, all behave as before. Suggested: on when you spot the moment
  while watching and want to sample it without hunting for the second again.
- `snap_onload` (`off`) — on a fresh page, take the speed the player itself
  reports and keep following it, exactly as if SNAP TO PLAYER had been clicked.
  Off, the widget keeps the rate from whichever tab you were sampling in, unless
  this page is running at a different one: a carried rate the page is not
  playing is replaced at load, so 1.55x from a YouTube tab does not survive into
  a page that starts at 1.0x and retime the take at a speed you never heard. It
  runs once, when the page loads; a speed you pick yourself first wins, and
  turning snap off still stops the following. Suggested: on, so a new tab is
  always sampled at the speed that tab is actually playing.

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
    docs/INSTALL.md                step by step guide for a first install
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
    docs/WIDGET.md                 widget controls, site access, long sources
    docs/DEVELOPMENT.md            send pipeline, slot order, bridge API, tests
    extension/manifest.json        MV3 content script
    extension/background.js        all fetches to the bridge happen here
    extension/content.js           the widget (shadow DOM, no page CSS leaks)
    extension/popup.html, popup.js toolbar popup: show switch, bridge status, Start, Restart, Stop
    extension/selection.js         start/end state machine + countdown (tested in node)
    extension/speed.js             playback-rate model (tested in node)
    tests/                         bridge, tool, settings and node unit tests
    tests/fakebin.py               fake executables that also run on Windows
    e2e/                           node harness: widget wiring tests, CDP drivers, fixtures
    .github/workflows/tests.yml    both suites on Ubuntu and Windows

## Licence

Public domain, Unlicense. See [LICENCE](LICENCE). This covers the code in this
repository only; media you sample stays yours to account for.
