#!/usr/bin/env python3
"""Ask for a folder with the system's dialog and print it.

The bridge runs this as its own process when the panel's "Choose a folder"
is pressed: a dialog can take minutes, and a GUI toolkit has no place inside
the server's threads.

Prints the chosen folder and exits 0. Prints nothing and exits 0 when the
dialog is cancelled. Exits 2 when this system has no dialog to show, and 1
when the dialog failed; both explain on stderr.

Windows: tkinter's askdirectory, which opens the system's own folder dialog.
Linux: zenity or kdialog when installed, which match the desktop, else
tkinter. Stdlib only (tests/test_stdlib_only.py).
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

TITLE = "SpottyTube: choose the folder samples go to"


class NoDialog(Exception):
    """This system has no folder dialog to show."""


def with_tk(title, initial):
    try:
        import tkinter
        from tkinter import filedialog
    except ImportError:
        raise NoDialog("tkinter is not installed (on Debian and Ubuntu: "
                       "sudo apt install python3-tk)") from None
    try:
        root = tkinter.Tk()
    except tkinter.TclError as error:          # no display to open it on
        raise NoDialog(f"no screen for a folder dialog: {error}") from None
    root.withdraw()
    root.attributes("-topmost", True)          # above the browser that asked
    try:
        return filedialog.askdirectory(parent=root, title=title,
                                       initialdir=initial, mustexist=True) or None
    finally:
        root.destroy()


def with_program(argv, run=subprocess.run):
    done = run(argv, capture_output=True, text=True)
    if done.returncode == 0:
        return done.stdout.strip() or None
    if done.returncode == 1:                   # zenity and kdialog: cancelled
        return None
    raise RuntimeError(done.stderr.strip()
                       or f"{argv[0]} exited with {done.returncode}")


def linux_programs(title, initial):
    return [
        ["zenity", "--file-selection", "--directory", f"--title={title}",
         f"--filename={initial.rstrip('/')}/"],
        ["kdialog", "--getexistingdirectory", initial, "--title", title],
    ]


def choose(title=TITLE, initial=None, windows=None, which=shutil.which,
           run=subprocess.run, tk=with_tk):
    """The chosen folder as a string, or None when cancelled."""
    windows = os.name == "nt" if windows is None else windows
    initial = str(initial or Path.home())
    if not windows:
        for argv in linux_programs(title, initial):
            if which(argv[0]):
                return with_program(argv, run)
    return tk(title, initial)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="folder_dialog.py",
                                     description="Print a folder chosen in a dialog.")
    parser.add_argument("--initial", help="the folder the dialog opens in")
    args = parser.parse_args(argv)
    try:
        chosen = choose(initial=args.initial)
    except NoDialog as error:
        print(error, file=sys.stderr)
        return 2
    except (OSError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    if chosen:
        print(chosen)
    return 0


if __name__ == "__main__":
    sys.exit(main())
