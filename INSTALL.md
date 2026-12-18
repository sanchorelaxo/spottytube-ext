# SpottyTube - install guide

SpottyTube is two pieces that work together:

- the extension: the small panel on a video page in your browser
- the bridge: a small program that runs on your own computer

A browser can't start programs or write to an SD card, so the panel sends the
video address and your start and end times to the bridge. The bridge downloads
the audio with yt-dlp, cuts and converts it with ffmpeg, and puts it on a
Spotykach tape. The panel only works while the bridge is running.

Installing therefore takes three steps: install the programs the bridge uses,
start the bridge, and load the extension into your browser.

This walks through a first install on Linux. It assumes you can open a terminal
and paste a command. Nothing here needs root.

On Windows, skip to [Windows](#windows) near the end.

You need:

- Google Chrome, Brave, or Chromium (any of them, already working)
- Python 3.9 or newer, check with `python3 --version`
- ffmpeg, check with `ffmpeg -version`
- aubio, check with `which aubio` (for beat slicing)

If one of those is missing on Ubuntu or Debian:

```sh
sudo apt install python3 ffmpeg
```

aubio is the one optional item, and it comes from its own package. It measures
a sample's beats for the beat-slice setting, which ships on. Without aubio the
tool still works: every sample is delivered uncut, with a warning that names
the package. The installer prints whether it found aubio.

```sh
sudo apt install aubio-tools
```

## Step 1 - get the folder

Put this project anywhere in your home folder. The examples use:

```
~/Documents/git/spottytube-ext
```

If you downloaded a ZIP instead of cloning, unzip it and move the folder so the
path matches, or just remember your real path: everything below works with any
path, you only have to type yours instead.

## Step 2 - run the installer

```sh
cd ~/Documents/git/spottytube-ext
./install-linux.sh
```

If you get "Permission denied", the file lost its executable bit (this happens
after unzipping on some systems). Fix it once:

```sh
chmod +x install-linux.sh installers/install-chrome.sh
```

What the installer does, in plain words:

- links a small command called `spottytube-bridge` into `~/.local/bin`
- writes a user service so the bridge starts with your session
- starts it and checks that it answers

Nothing is downloaded: the checkout is complete as cloned (`tools/wav_builder.py`
is vendored in the repo).

You should end with three lines like:

```
wrote   ~/.config/systemd/user/spottytube-bridge.service
started spottytube-bridge on port 8765
health: bridge answering
```

Running `./install-linux.sh` again later is safe. It rewrites the same files.

## Step 3 - load the extension in your browser

The installer prints the exact lines for the browsers it found. In short:

Chrome or Chromium

1. type `chrome://extensions` in the address bar, press Enter
2. turn on "Developer mode" (top right)
3. click "Load unpacked"
4. choose the "extension" folder inside this project

Brave

1. type `brave://extensions` in the address bar, press Enter
2. turn on "Developer mode" (top right)
3. click "Load unpacked"
4. choose the "extension" folder inside this project

Choose the folder named `extension`, not the project folder above it. The
`extension` folder is the one that contains `manifest.json`.

## Step 4 - check that it works

Open a page that plays video: YouTube (a watch, `/shorts/` or `/live/` page), a page
whose player is video.js, or any other HTML5 embed player whose audio yt-dlp can
download. A small SpottyTube panel appears in the bottom right. A page with no
playable `<video>` gets no panel at all, not even a hidden one.

- green dot: the bridge is up and something can take a sample
- red dot: no bridge, or no instrument and no card to write to

If the panel does not appear, reload the page once. The widget is added when a
page loads, so it is not there on pages that were already open.

The SpottyTube button in the browser toolbar opens a small window with a
switch to hide the panel, and buttons to restart the bridge or stop it until
you next log in to your computer. Once it is stopped, Start starts it again.
If you don't see the button, click the puzzle piece in the toolbar and pin
SpottyTube.

If you are updating an extension you already loaded: open the extensions page
(`chrome://extensions` or `brave://extensions`), find SpottyTube and press the
reload arrow on its card. Then reload your video page. The panel title shows
the version it is running (0.2.0 is the one that runs the panel on any video
page and offers the per-site grant below), so you can tell an
old copy from a new one.

## Step 4b - if the panel does not appear on a site with video

The manifest already asks for access to all sites, so there is normally nothing
to grant: open a page with a video and the panel is there.

If a site still shows no panel, the browser is withholding it. Nothing inside
the page can fix that, so:

One click: open the page, click the SpottyTube button in the toolbar. When the
extension has no access, the popup says so and shows Allow this site. Press it.
The popup grants just that site's origin, reloads the tab and the panel
appears. One click per site, remembered from then on.

By hand: open `chrome://extensions` (or `brave://extensions`), find SpottyTube,
press Details, then Site access, then On specific sites, then Add, and type the
site name. Same grant, typed instead of clicked.

Either way, a page with no playable video still shows no panel. To try a site
that is not on your list, note that a match pattern's host can only be `*`,
`*.domain` (subdomains, not the bare domain), or one exact host; there is no
"any host ending in" form.

## Step 5 - pick your browser (optional)

Plain `./install-linux.sh` handles whichever browsers it finds. If you want to be
explicit:

```sh
./installers/install-chrome.sh   # same as: ./install-linux.sh --browser chrome
./install-linux.sh --browser brave
./install-linux.sh --browser chromium
./install-linux.sh --browser chrome,brave
```

If you ask for a browser that is not installed, the installer says so and still
sets up the bridge, because the bridge does not care which browser you use.

## Flatpak browsers (a normal install from Flathub, not a .deb)

A Flatpak browser runs in a sandbox and cannot see your home folder, so
"Load unpacked" silently does nothing. The installer grants read-only access to
this project folder for every Flatpak browser it detects. It prints:

```
flatpak: granted Google Chrome read-only access to /path/to/spottytube-ext
```

Close the browser completely and open it again after the first install. That is
the step people miss.

Snap browsers work as-is; nothing extra to do.

## Common problems

"`flatpak: command not found`" - harmless. It only means you have no Flatpak
browsers, and the installer skips that part.

"warning: no chrome browser on PATH" - Chrome is not installed, or it is
installed in a way that does not put `google-chrome` on your PATH. Install it
normally (deb/rpm from Google) or use a different browser. The bridge is set up
regardless.

The extension loads but the panel shows a red dot - the bridge or the instrument
is not reachable. Check the bridge:

```sh
systemctl --user status spottytube-bridge
curl http://127.0.0.1:8765/status
```

`/status` names what it is missing (`usb`, `card`). Plug the instrument in over USB,
or mount its card, and the panel turns green within 20 seconds.

## Changing the port

The extension expects port 8765. If you must change it:

```sh
./install-linux.sh --port 8766
```

then edit two places to match: `extension/manifest.json` (`host_permissions`) and
`BASE` in `extension/background.js`. Reload the extension afterwards.

## Removing everything

```sh
./install-linux.sh --uninstall
```

That stops and deletes the service and the command link. The extension stays in
your browser until you remove it yourself at `chrome://extensions` or
`brave://extensions`. The project folder is untouched; delete it whenever you
like.

## Windows

Windows 10 and 11 send samples to the Spotykach over USB, or to its SD card
in a card reader.

1. Get the project folder. Open
   https://github.com/sanchorelaxo/spottytube-ext/releases/latest and, under
   Assets, click "Source code (zip)". Right-click the ZIP and choose
   Extract All.

   The project folder is the one that holds the folders `bridge`, `extension` and
   `tools`. Extract All often adds an extra level (`spottytube-ext-0.1.6` inside
   `spottytube-ext-0.1.6`), so open folders until you see those three.

   Move the project folder somewhere it can stay, such as Documents, and
   rename it to `spottytube-ext`. The browser loads the extension from this
   folder, so the extension stops working if the folder moves or is deleted.

   If you use git, clone it instead:

   ```
   git clone https://github.com/sanchorelaxo/spottytube-ext.git
   ```

2. Run the installer. Double-click `install-windows.cmd` in the project folder
   (File Explorer may show it as just `install-windows`). It installs Python,
   ffmpeg and yt-dlp with winget when they are missing, starts the bridge,
   and starts it again each time you sign in to Windows. The bridge runs in
   the background, without a window.

   It downloads only what is missing: Python (about 30 MB), ffmpeg (about
   250 MB), yt-dlp (about 25 MB) and aubio (about 2 MB, from aubio.org; it
   finds the beats for beat slicing). With all of them missing, allow a few
   minutes. If aubio can't be downloaded, the install still finishes and
   samples go through uncut; run `install-windows.cmd` again later to retry.

   Windows may ask before it runs a downloaded file. Choose Run, or on a blue
   "Windows protected your PC" screen, More info and then Run anyway.

   The installer ends with "health: bridge answering" and the steps to load
   the extension. Press a key to close its window.

3. Connect the Spotykach, over USB or with its card.

   Over USB: plug a cable into the USB-C port on the back of the Spotykach
   (it needs firmware 1.4.0 or newer). There is no driver to install. Close
   programs that use the Spotykach as a MIDI device, such as a DAW or a WAV
   Builder tab, before you send a sample; the panel says so if one is in the
   way. The Spotykach goes back to normal when the sample is in.

   With the card: take the SD card out of the Spotykach and put it in a
   card reader. The bridge looks for a removable drive with a folder named `SK`
   at the top. A card the Spotykach has saved to already has one. A freshly
   formatted card has none yet: once the extension is loaded, the panel lists
   the card with a "Set up as Spotykach card" button that creates it.

   When you are done sampling, put the card back in before you power the
   Spotykach on: it only reads the card at power-up.

4. Load the extension. In Chrome, type `chrome://extensions` in the address bar
   and press Enter (in Brave: `brave://extensions`). Turn on "Developer mode" at
   the top right, click "Load unpacked" and choose the folder named `extension`
   inside the project folder.

5. Check that it works. Open any video page. A small SpottyTube panel appears
   at the bottom right:

   - green dot: the bridge is running and sees the card
   - red dot: the bridge is not running, or no card with an `SK` folder

   The dot updates within 20 seconds. If the panel does not appear, reload
   the page once.

   When the card needs you, a list of cards appears under the red line: "Set
   up as Spotykach card" on a card without an `SK` folder, or "Use this card"
   when two Spotykach cards are in and SpottyTube can't tell which one you
   mean. It remembers your choice.

   With no Spotykach on USB and no card found, the list offers "Choose a
   folder…". Pick any folder in the window that opens: samples go into an `SK`
   folder inside it, laid out as on the card, so you can copy them to the
   card later. "Forget this folder" stops that. A card with an `SK` folder in a
   reader is always used before the folder.

To stop the bridge without uninstalling, click the SpottyTube button in the
browser toolbar and choose Stop. It stays off until you choose Start in the
same window, or until you next sign in to Windows (signing in to Chrome
doesn't start it). Restart stops it and starts it again at once. If you
installed SpottyTube before the Start button existed, double-click
`install-windows.cmd` once more to set it up. The window also has a switch to
hide the panel on video pages. If you don't see the button, click the puzzle
piece in the toolbar and pin SpottyTube.

To update later, download the new release, copy the contents of its project
folder over yours and run `install-windows.cmd` again: it restarts the bridge on
the new files. Then open the extensions page and press the reload arrow on the
SpottyTube card.

To uninstall, double-click `uninstall-windows.cmd`. It stops the bridge, removes
it from the login and deletes SpottyTube's settings, log, download cache
and its copy of aubio.

The installer notes which programs it added. The uninstaller asks whether to
remove those too, and leaves alone any that were on the computer before, since
other programs may use them. Python can't remove itself while it runs the
uninstaller, so if SpottyTube installed it, remove it afterwards in
Settings > Apps.

Last, remove the extension at `chrome://extensions` and delete the project
folder.

The installer runs the bridge under `installers/windows.py`'s supervisor. That
supervisor plays the systemd unit's part: it restarts the bridge after a crash
or the panel's restart button (exit 70), gives up after 5 failures within 60 s,
and writes the bridge's output to `%LOCALAPPDATA%\spottytube\bridge.log`. A
named event stops it, and a job object takes the bridge down with it however
the supervisor ends.

Things that work differently on Windows:

- USB transfer needs no driver and no udev rule: Windows moves the Spotykach
  from its USB-MIDI driver to its built-in serial driver (`usbser`) when it
  switches. The Windows USB helper in `tools/` sends the SysEx through winmm,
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
- The panel's restart button works for the bridge the installer started. A
  bridge started by hand in a terminal can't be restarted from the panel:
  press Ctrl+C in its window and run the python line again.
- Settings live in `%APPDATA%\spottytube\settings.json`.

## Windows without the installer

You can also install the programs and start the bridge yourself. The bridge
then runs in a terminal window that has to stay open while you sample.

1. Open Terminal (Win+X, then Terminal) and paste one line at a time:

   ```
   winget install Python.Python.3.13
   winget install Gyan.FFmpeg
   winget install yt-dlp.yt-dlp
   ```

   Close the terminal afterwards. A new one is needed to find them.

2. In File Explorer, open the project folder, right-click an empty spot and
   choose "Open in Terminal". On Windows 10, hold Shift while you right-click
   and choose "Open PowerShell window here". Then type:

   ```
   python bridge\spottytube_bridge.py
   ```

   It prints "spottytube-bridge 0.2.0 on http://127.0.0.1:8765". Leave this
   window open. Ctrl+C stops the bridge.

   "can't open file" means the terminal is in another folder. The path before
   the > must be the project folder, the one that holds `bridge`.

3. For beat slicing (optional), download `aubio-0.4.6-win64.zip` from
   https://aubio.org/download, open it and copy everything in its `bin` folder
   to `%LOCALAPPDATA%\spottytube\aubio` (paste that path into File Explorer's
   address bar; create the folders if they are not there).

Then carry on with "Connect the Spotykach" in the Windows section above.

## Where things live

```
~/.config/systemd/user/spottytube-bridge.service   the service
~/.local/bin/spottytube-bridge                     the command
journalctl --user -u spottytube-bridge -f          live log
```

On Windows:

```
HKCU\Software\Microsoft\Windows\CurrentVersion\Run   the autostart entry
%LOCALAPPDATA%\spottytube\bridge.log                 the bridge's log
%LOCALAPPDATA%\spottytube\aubio                      aubio's beat tracker
%APPDATA%\spottytube\settings.json                   the settings
```

The longer story, including the widget controls and site access
([docs/WIDGET.md](docs/WIDGET.md)), the slot order and the bridge API
([docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)), is in [README.md](README.md).
