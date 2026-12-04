"""Fake executables for tests, runnable on POSIX and on Windows.

POSIX runs a ``#!`` script straight from its executable bit. Windows can't, so
there the Python body goes into ``<name>.py`` next to a ``<name>.cmd`` that
runs it with this interpreter; ``shutil.which(name)`` finds the ``.cmd``
through PATHEXT, and ``subprocess`` runs it like any program.
"""

import os
import sys
from pathlib import Path


def write(directory, name, body):
    """Make ``name`` in ``directory`` run the Python ``body``; return its path."""
    directory = Path(directory)
    if os.name == "nt":
        (directory / f"{name}.py").write_text(body + "\n", encoding="utf-8")
        launcher = directory / f"{name}.cmd"
        launcher.write_text(
            f'@"{sys.executable}" "%~dp0{name}.py" %*\r\n'
            "@exit /b %errorlevel%\r\n", encoding="utf-8")
        return launcher
    path = directory / name
    path.write_text(f"#!/usr/bin/env python3\n{body}\n")
    path.chmod(0o755)
    return path
