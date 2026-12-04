#!/usr/bin/env python3
"""The popup's Start button: the browser runs this, and it starts the bridge.

An extension cannot start a program, but the browser can run one registered
for it (native messaging). installers/native_host.py registers this file for
the SpottyTube extension only, under HOST_NAME. When the bridge is off, the
popup sends {"action": "start"}; this starts the Windows supervisor (which
exits at once if one is already running) or the systemd user service, answers
and exits. The popup then waits for /health.

The browser talks to it over stdin and stdout: each message is a 4-byte
length in native byte order, then that much UTF-8 JSON.

Stdlib only (tests/test_stdlib_only.py fences bridge/).
"""

import json
import os
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import supervisor   # noqa: E402

HOST_NAME = "com.spottytube.start"
SERVICE = "spottytube-bridge.service"
MAX_MESSAGE = 64 * 1024   # the popup sends a few bytes


def read_message(stream):
    """The next message, or None at end of input."""
    head = stream.read(4)
    if len(head) < 4:
        return None
    (size,) = struct.unpack("=I", head)
    if size > MAX_MESSAGE:
        raise ValueError(f"message of {size} bytes is too long")
    return json.loads(stream.read(size).decode("utf-8"))


def write_message(stream, message):
    body = json.dumps(message).encode("utf-8")
    stream.write(struct.pack("=I", len(body)) + body)
    stream.flush()


def port_from(argv):
    """The --port the Windows launcher adds. The browser also passes the
    caller's origin (and on Windows --parent-window=N), which are ignored."""
    for flag, value in zip(argv, argv[1:]):
        if flag == "--port":
            return int(value)
    return supervisor.DEFAULT_PORT


def where_to_look():
    if os.name == "nt":
        return f"the log in {supervisor.state_dir() / 'bridge.log'}"
    return "systemctl --user status spottytube-bridge"


def start(port, run=subprocess.run, spawn=supervisor.start_detached, windows=None):
    if os.name == "nt" if windows is None else windows:
        spawn(supervisor.supervisor_command(port))
        return {"ok": True}
    done = run(["systemctl", "--user", "start", SERVICE],
               capture_output=True, text=True, timeout=20)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        return {"ok": False,
                "error": detail or f"systemctl exited with {done.returncode}"}
    return {"ok": True}


def answer(message, port, starter=start):
    if not isinstance(message, dict) or message.get("action") != "start":
        return {"ok": False, "error": "unknown request"}
    try:
        reply = starter(port)
    except (OSError, subprocess.SubprocessError) as error:
        reply = {"ok": False, "error": str(error)}
    reply["check"] = where_to_look()
    return reply


def main(argv=None, stdin=None, stdout=None, starter=start):
    argv = sys.argv[1:] if argv is None else argv
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    try:
        message = read_message(stdin)
    except ValueError:
        message = None
    write_message(stdout, answer(message, port_from(argv), starter))
    return 0


if __name__ == "__main__":
    sys.exit(main())
