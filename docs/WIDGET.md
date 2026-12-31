# Using the widget

Everything the panel does: its controls, the per-site access grant, the toolbar
popup and long-source downloads. Install and settings live in
[README.md](../README.md).

## Panel controls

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
- **Start from the link's time** (Settings, Widget) makes that first click for
  you when the page you opened names a second in its own address: the player
  seeks there and the in-point is placed, so the countdown starts and the take
  ends itself while you play on. YouTube and Facebook write the time as `t=`,
  Rumble and YouTube embeds as `start=`, Vimeo as `#t=`, and Rumble also as a
  bare `#5m30s` fragment; `90`, `90s`, `1m30s` and `1:30` are all read. A value
  that is not a time is ignored rather than used as a position — X and TikTok
  reuse the same-looking parameter for a share token. It fires once, when the
  page loads, and only while nothing is picked, so it never overrides a
  selection you made yourself. The player's own late page updates (YouTube
  reports the page it has just loaded after the script has run) do not clear
  it; only a move to another video does.
- **Follow the player on load** (Settings, Widget) does the same first click for
  the speed: a page that starts at the site's own 1.0x is adopted and followed
  instead of being sampled at the rate left in the widget from the tab you were
  in before. It fires once, when the page loads, and a rate you set yourself in
  that first moment wins; un-snapping still stops the following.
- **A carried rate the page is not running** is replaced at load even with that
  box off. The slider records how fast the range was heard, so a 1.55x left over
  from another tab landing on a page that plays at 1.0x would cut a take heard
  at 1.0x as if it were heard at 1.55x, and it would land short. The page wins,
  the widget snaps to it, and the status says which rate came from where. A
  carried rate the page is already running is left alone.
- **Bump / Append** picks where on the tape chain the sample lands (see Slot
  order in [DEVELOPMENT.md](DEVELOPMENT.md)). The deck choice is gone: files
  live in the `B G P R T Y` directories, not on a deck. `--tape` picks the
  tape the chain starts at.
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

## Site access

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

## Long sources

A few seconds out of an hour-long film should not download the other hour. The
downloader is asked for just the section the range needs
(`--download-sections`), with one second of headroom on each side so a cut on a
frame boundary cannot land a fraction early, and the second you asked for is
measured from the section's own clock. The same seconds cut from a section and
cut from a whole file are byte-identical audio.

The flag is the downloader's to refuse: an older yt-dlp, or an extractor that
cannot cut, comes back with an error. It can also fail quietly: a replay of a
live broadcast has no content length, and yt-dlp exits 0 after writing a single
AAC packet (23 ms) for a requested range, which turns into a cut-time "source
is shorter than the requested range" error. So the section's length is measured
with ffprobe after it lands (and again before a cached section is reused), and
a section that came back short is deleted. A short section is then fetched
without yt-dlp's section flag: `yt-dlp -g` resolves the stream URL and ffmpeg
seeks straight to the second (`-ss`/`-t` with stream copy), so the CDN still
answers with just those seconds instead of the whole file.

A live broadcast is never sampled through either seek. When the downloader
reports the source as live, the tool fetches the media playlist itself with the
player's `_HLS_skip` hint dropped (that manifest begins at the live edge),
places every segment by its `#EXT-X-PROGRAM-DATE-TIME` rather than by summing
`#EXTINF` (which drifts from the broadcast clock), downloads only the segments
covering the range, and cuts the clip out of that local copy. A stamp is a wall
clock, while the range is a second on the broadcast the player counts from, so
the stamp is placed on the player's clock: when the downloader reports the
broadcast's start time (YouTube's `release_timestamp`) each stamp is its
wall-clock distance from that start; a manifest that opens at media sequence 0
or 1 (Rumble's whole-broadcast window) puts its first listed segment at second
0; only a manifest with neither falls back to media sequence times target
duration. A range whose end lies past the live edge fails at once with
"requested range not yet broadcast": the job ends in error with that message,
and the widget waits for its player's live edge to pass the range end before it
sends anything. A live player can report a finite duration (YouTube's and
Rumble's DVR players do, and it grows with the broadcast), so the player's own
live marker is what tells the widget it is live: `.ytp-live-badge` on YouTube,
`.video-header-live-info` on Rumble, or an open-ended duration everywhere else.
Waiting belongs to the page; the bridge never stalls a job until a broadcast
catches up, and there is no whole-file fallback for a live playlist. Only when
the URL cannot be resolved or a non-live cut also comes back short does the
tool fetch the whole file, and the job's message says "fetched the whole file",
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
