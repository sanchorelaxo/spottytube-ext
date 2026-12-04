#!/usr/bin/env python3
"""Register the popup's Start button helper (bridge/start_host.py) with the
browsers, or remove it.

A browser runs a native messaging host only for the extension IDs its
manifest lists. An unpacked extension's ID comes from its folder: the SHA-256
of the absolute path (UTF-16 on Windows, with the drive letter in capitals;
the bytes as they are elsewhere), first 32 hex digits, each written as a
letter from a to p. The installer can therefore register the helper before
the extension is loaded, as long as it is loaded from this checkout's
extension folder.

Windows: a manifest and a small .cmd launcher go in the state folder, which
the uninstaller removes, and a registry key per browser points at the
manifest. Linux: the manifest goes in each browser's config folder that
exists; it points at bridge/start_host.py directly.

  python3 installers/native_host.py install    (install-linux.sh runs this)
  python3 installers/native_host.py remove

Stdlib only, like the bridge.
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "bridge")]

import start_host   # noqa: E402
import supervisor   # noqa: E402

HOST_NAME = start_host.HOST_NAME
HOST_SCRIPT = ROOT / "bridge" / "start_host.py"
EXTENSION = ROOT / "extension"
WINDOWS_KEYS = (                 # HKCU; each browser reads its own
    r"Software\Google\Chrome\NativeMessagingHosts",
    r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts",
    r"Software\Chromium\NativeMessagingHosts",
    r"Software\Microsoft\Edge\NativeMessagingHosts",
)
LINUX_BROWSERS = ("google-chrome", "chromium", "BraveSoftware/Brave-Browser")


def extension_id(folder, windows=None):
    """The ID Chrome gives an extension loaded unpacked from ``folder``."""
    windows = os.name == "nt" if windows is None else windows
    path = str(folder)
    if windows:
        if len(path) > 1 and path[1] == ":":
            path = path[0].upper() + path[1:]
        data = path.encode("utf-16-le")
    else:
        data = os.fsencode(path)
    digest = hashlib.sha256(data).hexdigest()[:32]
    return "".join("abcdefghijklmnop"[int(digit, 16)] for digit in digest)


def manifest(path, ids):
    return {
        "name": HOST_NAME,
        "description": "Starts the SpottyTube bridge for the popup's Start button",
        "path": str(path),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{i}/" for i in ids],
    }


def launcher(python, port=supervisor.DEFAULT_PORT):
    """The .cmd the Windows manifest names: a manifest can't pass arguments.
    python.exe, not pythonw: the browser talks to it over stdin and stdout."""
    extra = "" if port == supervisor.DEFAULT_PORT else f" --port {port}"
    return f'@echo off\r\n"{python}" "{HOST_SCRIPT}"{extra} %*\r\n'


def console_python(python=None):
    python = Path(python or sys.executable)
    console = python.with_name("python.exe")
    return console if console.is_file() else python


def install_windows(port=supervisor.DEFAULT_PORT, folder=None, keys=WINDOWS_KEYS,
                    extension=EXTENSION, python=None):
    import winreg

    folder = Path(folder or supervisor.state_dir() / "start-host")
    folder.mkdir(parents=True, exist_ok=True)
    cmd = folder / "start_host.cmd"
    cmd.write_text(launcher(console_python(python), port), encoding="utf-8",
                   newline="")
    path = folder / f"{HOST_NAME}.json"
    path.write_text(json.dumps(manifest(cmd, [extension_id(extension, True)]),
                               indent=2), encoding="utf-8")
    for key in keys:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{key}\{HOST_NAME}") as handle:
            winreg.SetValueEx(handle, "", 0, winreg.REG_SZ, str(path))
    return path


def remove_windows(keys=WINDOWS_KEYS):
    """Delete the registry entries; the files go with the state folder."""
    import winreg

    removed = 0
    for key in keys:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, rf"{key}\{HOST_NAME}")
            removed += 1
        except OSError:
            pass
    return removed


def config_home(environ=None):
    environ = os.environ if environ is None else environ
    return Path(environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def install_linux(home=None, extension=EXTENSION, script=HOST_SCRIPT):
    """Write the manifest for each browser whose config folder exists."""
    home = Path(home or config_home())
    script = Path(script)
    script.chmod(script.stat().st_mode | 0o111)
    text = json.dumps(manifest(script, [extension_id(extension, False)]), indent=2)
    written = []
    for browser in LINUX_BROWSERS:
        if not (home / browser).is_dir():
            continue
        folder = home / browser / "NativeMessagingHosts"
        folder.mkdir(exist_ok=True)
        path = folder / f"{HOST_NAME}.json"
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written


def remove_linux(home=None):
    home = Path(home or config_home())
    removed = []
    for browser in LINUX_BROWSERS:
        path = home / browser / "NativeMessagingHosts" / f"{HOST_NAME}.json"
        if path.is_file():
            path.unlink()
            removed.append(path)
    return removed


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="native_host.py",
        description="Register or remove the popup's Start button helper.")
    parser.add_argument("action", choices=("install", "remove"))
    args = parser.parse_args(argv)
    if os.name == "nt":
        print("on Windows, install-windows.cmd registers the helper", file=sys.stderr)
        return 2
    if args.action == "install":
        written = install_linux()
        for path in written:
            print(f"wrote   {path}")
        if not written:
            print("note: no Chrome, Chromium or Brave settings folder yet; run "
                  "./install-linux.sh again after starting the browser once "
                  "for the popup's Start button")
    else:
        for path in remove_linux():
            print(f"removed {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
