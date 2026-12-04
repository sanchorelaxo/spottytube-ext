#!/usr/bin/env python3
"""SpottyTube installer for Windows: programs, autostart, start the bridge.

install-windows.cmd runs this once Python works. It does what install-linux.sh does on Linux:

  - fetches aubio's beat tracker from aubio.org (checksum pinned) for beat
    slicing, into %LOCALAPPDATA%\\spottytube\\aubio
  - installs ffmpeg and yt-dlp with winget when they are missing, and notes
    in installed.json which programs it added, so the uninstaller offers to
    remove only those
  - adds a per-user autostart entry (HKCU ...\\CurrentVersion\\Run) that starts
    bridge\\supervisor.py under pythonw.exe at logon, without a window
  - stops a running supervisor, starts the new one and waits for /health
  - prints the browser steps

Nothing needs administrator rights. Re-running is safe: it rewrites the same
entry and restarts the bridge on the code now on disk.

Stdlib only, like the bridge.
"""

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "bridge")]

import beat_slice    # noqa: E402
import sample_tool   # noqa: E402
import settings      # noqa: E402
import supervisor    # noqa: E402

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "SpottyTube bridge"
DEFAULT_PORT = 8765
PROGRAMS = (              # (command, winget package id, download size in MB)
    ("ffmpeg", "Gyan.FFmpeg", 250),
    ("yt-dlp", "yt-dlp.yt-dlp", 25),
)
PYTHON_PACKAGE = "Python.Python.3.13"   # install-windows.cmd installs it
# aubio's own Windows build (no winget package exists). Pinned: the checksum
# is the one aubio.org publishes next to the zip.
AUBIO_URL = "https://aubio.org/bin/0.4.6/aubio-0.4.6-win64.zip"
AUBIO_SHA256 = "97d4fe0e49d66db12881b94c2d2dc1e5f7126ce8bbeac30b8664e9c641360106"
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def say(label, text):
    print(f"{label:<8}{text}")


def has_program(command):
    if command == "yt-dlp":
        try:
            sample_tool.resolve_downloader()
            return True
        except RuntimeError:
            return False
    return shutil.which(command) is not None


def install_programs():
    """Install what is missing with winget.

    Returns ``(still_missing, found, installed)``: command names, then
    ``(command, package)`` pairs for what was already there and what this run
    installed, for the install record.
    """
    sample_tool.refresh_windows_path()
    found, missing = [], []
    for cmd, pkg, _ in PROGRAMS:
        if has_program(cmd):
            say("found", cmd)
            found.append((cmd, pkg))
        else:
            missing.append((cmd, pkg))
    if not missing:
        return [], found, []

    winget = shutil.which("winget")
    sizes = {cmd: mb for cmd, _, mb in PROGRAMS}
    for cmd, pkg in missing:
        if winget is None:
            say("missing", f"{cmd}: install it with: winget install {pkg}")
            continue
        say("install", f"{cmd}, a download of about {sizes[cmd]} MB "
                       f"(winget install {pkg})")
        subprocess.call([winget, "install", "--id", pkg, "--exact",
                         "--source", "winget", "--accept-source-agreements",
                         "--accept-package-agreements",
                         "--disable-interactivity"])

    sample_tool.refresh_windows_path()       # winget changed PATH in the registry
    still, installed = [], []
    for cmd, pkg in missing:
        if has_program(cmd):
            say("found", cmd)
            installed.append((cmd, pkg))
        else:
            still.append(cmd)
    return still, found, installed


def record_path():
    return supervisor.state_dir() / "installed.json"


def load_record(path=None):
    """Per program: its winget package and whether this installer installed it."""
    try:
        return json.loads(Path(path or record_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def update_record(found, installed, path=None):
    """Note which programs were already there and which this installer added.

    A program this installer added stays marked so on later runs, where it is
    found only because of that first install.
    """
    path = Path(path or record_path())
    record = load_record(path)
    for name, package in found:
        record.setdefault(name, {"package": package, "installed": False})
    for name, package in installed:
        record[name] = {"package": package, "installed": True}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return record


def aubio_found():
    return beat_slice.aubio_binary() or beat_slice.aubiotrack_binary()


def download(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as reply:
        return reply.read()


def unpack_aubio(data, folder, sha256=AUBIO_SHA256):
    """Check the zip against its pinned checksum, then put its programs in ``folder``.

    Only the .exe and .dll files from the zip's bin folder are kept, by file
    name, so no path inside the zip decides where anything lands. A wrong
    checksum or a zip without aubiotrack.exe raises ValueError and leaves
    ``folder`` as it was.
    """
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        raise ValueError(f"the download is not aubio 0.4.6 (checksum {digest[:12]}...)")
    archive = zipfile.ZipFile(io.BytesIO(data))
    programs = {}
    for member in archive.infolist():
        parts = member.filename.replace("\\", "/").split("/")
        name = parts[-1]
        if len(parts) >= 2 and parts[-2] == "bin" and name.lower().endswith((".exe", ".dll")):
            programs[name] = archive.read(member)
    if "aubiotrack.exe" not in programs:
        raise ValueError("the aubio download holds no aubiotrack.exe")
    staging = folder.with_name(folder.name + ".new")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    for name, content in programs.items():
        (staging / name).write_bytes(content)
    shutil.rmtree(folder, ignore_errors=True)
    os.replace(staging, folder)


def install_aubio(fetch=download):
    """Fetch aubio's beat tracker from aubio.org unless one is already there.

    Optional: on failure the samples go through uncut, as before, so this
    warns and carries on. aubio is GPL; it is downloaded from aubio.org on
    this machine, not shipped with SpottyTube.
    """
    found = aubio_found()
    if found:
        say("found", f"aubio ({found})")
        return True
    say("install", "aubio's beat tracker, a download of about 2 MB (aubio.org)")
    try:
        unpack_aubio(fetch(AUBIO_URL), beat_slice.installed_aubio_dir())
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        say("warning", f"aubio: {error}")
        say("", "Samples go through uncut until it is there; run "
                "install-windows.cmd again to retry.")
        return False
    say("found", f"aubio ({beat_slice.aubiotrack_binary()})")
    return True


def report_aubio():
    found = aubio_found()
    if found:
        say("found", f"aubio ({found})")
    else:
        say("note", "aubio is not installed: samples go through uncut. Run")
        say("", "install-windows.cmd without --skip-programs to add it.")


def pythonw(python=None):
    """pythonw.exe next to ``python``, so the autostart opens no window."""
    python = Path(python or sys.executable)
    windowless = python.with_name("pythonw.exe")
    return windowless if windowless.is_file() else python


def supervisor_command(port=DEFAULT_PORT, python=None):
    command = [str(pythonw(python)), str(ROOT / "bridge" / "supervisor.py")]
    if port != DEFAULT_PORT:
        command += ["--port", str(port)]
    return command


def set_autostart(command, key=RUN_KEY, value=RUN_VALUE):
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
        winreg.SetValueEx(handle, value, 0, winreg.REG_SZ,
                          subprocess.list2cmdline(command))


def read_autostart(key=RUN_KEY, value=RUN_VALUE):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            return winreg.QueryValueEx(handle, value)[0]
    except OSError:
        return None


def remove_autostart(key=RUN_KEY, value=RUN_VALUE):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0,
                            winreg.KEY_SET_VALUE) as handle:
            winreg.DeleteValue(handle, value)
        return True
    except OSError:
        return False


def health(port, timeout=1.0):
    """The bridge's /health reply, or None when nothing answers."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health",
                                    timeout=timeout) as reply:
            return json.loads(reply.read())
    except (OSError, ValueError):
        return None


def start_detached(command):
    """Start ``command`` so it outlives this terminal and its job."""
    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    for extra in (CREATE_BREAKAWAY_FROM_JOB, 0):
        try:
            return subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    creationflags=flags | extra, close_fds=True)
        except OSError:
            if not extra:
                raise
    return None


def wait_for_bridge(port, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        reply = health(port)
        if reply:
            return reply
        time.sleep(0.5)
    return None


def print_browser_steps():
    folder = ROOT / "extension"
    print()
    print("Load the extension in Chrome or Brave:")
    print("  1. type chrome://extensions (Brave: brave://extensions) in the address bar")
    print("  2. turn on \"Developer mode\" (top right)")
    print("  3. click \"Load unpacked\" and choose this folder:")
    print(f"     {folder}")
    print("Already loaded? Press the reload arrow on the SpottyTube card instead.")


def data_folders():
    """``(folders to delete, a cache folder the user chose or None)``.

    Only folders SpottyTube made: the settings and state folders are deleted
    when they are named spottytube, the cache when it is the default one. A
    cache_dir the user pointed elsewhere may hold other files, so it is named
    instead of deleted.
    """
    folders = [settings.config_path().parent, supervisor.state_dir()]
    folders = [f for f in folders if f.name == "spottytube"]
    chosen = (settings.load().get("cache_dir") or "").strip()
    if chosen:
        return folders, Path(chosen)
    return folders + [Path(sample_tool.DEFAULT_CACHE)], None


def remove_folder(folder):
    if not folder.exists():
        return
    shutil.rmtree(folder, ignore_errors=True)
    if folder.exists():
        say("warning", f"could not delete all of {folder}")
        return
    say("removed", str(folder))


def remove_empty_parents(folder, stop_at):
    """rmdir upwards while empty: ~/.hermes/cache, then ~/.hermes."""
    for parent in folder.parents:
        if parent == stop_at:
            return
        try:
            parent.rmdir()
        except OSError:
            return


def offer_program_removal(record, ask=input, interactive=None):
    """Say which programs SpottyTube added, and offer to remove those."""
    interactive = sys.stdin.isatty() if interactive is None else interactive
    if not record:
        say("kept", "Python, ffmpeg and yt-dlp, if they are installed: other")
        say("", "programs may use them. Remove them in Settings > Apps.")
        return
    before = sorted(name for name, entry in record.items() if not entry.get("installed"))
    ours = sorted((name, entry["package"]) for name, entry in record.items()
                  if entry.get("installed") and name != "python")
    if before:
        say("kept", f"{', '.join(before)}: on this computer before SpottyTube")
    if ours:
        names = " and ".join(name for name, _ in ours)
        answer = ask(f"SpottyTube installed {names}. Remove "
                     f"{'it' if len(ours) == 1 else 'them'} too? [y/N] ") \
            if interactive else ""
        winget = shutil.which("winget")
        for name, package in ours:
            if answer.strip().lower() in ("y", "yes") and winget:
                code = subprocess.call([winget, "uninstall", "--id", package,
                                        "--exact", "--disable-interactivity"])
                say("removed" if code == 0 else "warning",
                    name if code == 0 else f"{name}: winget uninstall {package} failed")
            else:
                say("kept", f"{name}: remove it later with: winget uninstall {package}")
    if record.get("python", {}).get("installed"):
        say("kept", "Python, which SpottyTube installed. It is running this")
        say("", "uninstaller, so remove it afterwards in Settings > Apps.")


def uninstall(ask=input):
    code = 0
    record = load_record()                  # read before the folders go
    folders, chosen_cache = data_folders()
    if not supervisor.running():
        say("absent", "no bridge running from autostart")
    elif supervisor.stop():
        say("stopped", "the bridge")
    else:
        say("warning", "the bridge did not stop within 10 s; sign out, then "
                       "run uninstall-windows.cmd again")
        code = 1
    say("removed" if remove_autostart() else "absent", "autostart entry")
    for folder in folders:
        remove_folder(folder)
    remove_empty_parents(Path(sample_tool.DEFAULT_CACHE), Path.home())
    if chosen_cache:
        say("kept", f"the download cache in {chosen_cache}, a folder you chose")
    offer_program_removal(record, ask)
    print()
    print("Last steps: remove the extension at chrome://extensions or "
          "brave://extensions, then delete the project folder.")
    return code


def install(port, autostart=True, programs=True, installed_python=False):
    python = (("python", PYTHON_PACKAGE),)
    update_record(found=() if installed_python else python,
                  installed=python if installed_python else ())
    if programs:
        still, found, installed = install_programs()
        update_record(found, installed)
        if still:
            print(f"error: still missing: {', '.join(still)}. Close this window, "
                  "open a new terminal and run install-windows.cmd again.", file=sys.stderr)
            return 1
        install_aubio()
    else:
        report_aubio()

    if supervisor.running():
        if not supervisor.stop():
            print("error: the running bridge did not stop; sign out and in, "
                  "then run install-windows.cmd again", file=sys.stderr)
            return 1
        say("stopped", "the old bridge")
    elif health(port):
        print(f"error: a bridge started by hand is using port {port}. Press "
              "Ctrl+C in its window, then run install-windows.cmd again.", file=sys.stderr)
        return 1

    command = supervisor_command(port)
    if autostart:
        set_autostart(command)
        say("wrote", rf"autostart entry HKCU\{RUN_KEY}\{RUN_VALUE}")
    start_detached(command)
    reply = wait_for_bridge(port)
    if reply is None:
        log = supervisor.state_dir() / "bridge.log"
        print(f"error: the bridge did not answer on port {port}; see {log}",
              file=sys.stderr)
        return 1
    say("started", f"spottytube-bridge {reply.get('version', '')} on port {port}")
    say("health", "bridge answering")
    print_browser_steps()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="install-windows.cmd",
        description="SpottyTube for Windows: install the programs, start the "
                    "bridge at logon and now.")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("SPOTTYTUBE_PORT", DEFAULT_PORT)),
                        help="another port; edit the extension to match (see INSTALL)")
    parser.add_argument("--no-autostart", action="store_true",
                        help="start the bridge now, but not at logon")
    parser.add_argument("--skip-programs", action="store_true",
                        help="don't check or install ffmpeg and yt-dlp")
    parser.add_argument("--uninstall", action="store_true",
                        help="stop the bridge, remove the autostart entry and "
                             "all SpottyTube data")
    parser.add_argument("--installed-python", action="store_true",
                        help=argparse.SUPPRESS)   # install-windows.cmd just did
    args = parser.parse_args(argv)
    if os.name != "nt":
        print("installers/windows.py is for Windows; use ./install-linux.sh",
              file=sys.stderr)
        return 2
    if args.uninstall:
        return uninstall()
    return install(args.port, autostart=not args.no_autostart,
                   programs=not args.skip_programs,
                   installed_python=args.installed_python)


if __name__ == "__main__":
    sys.exit(main())
