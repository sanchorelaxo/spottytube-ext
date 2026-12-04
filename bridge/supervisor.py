#!/usr/bin/env python3
"""Keep the bridge running on Windows, where there is no systemd.

The autostart entry runs this under pythonw.exe at logon. It starts the bridge
as a child process and starts it again after it exits with a failure, as the
Linux unit's Restart=on-failure does. The panel's restart button relies on
that: the bridge answers, exits with EXIT_RESTART, and the next child runs the
code that is on disk now.

One supervisor runs per user session. A named event marks it, and the
installer sets that event to stop it. Each child sits in a job object that
Windows closes when the supervisor ends, however it ends, so a stopped
supervisor never leaves a bridge holding the port.

The bridge's output goes to bridge.log in %LOCALAPPDATA%\\spottytube, because
pythonw has no console. Arguments are passed to the bridge (``--port 8766``).

Stdlib only (tests/test_stdlib_only.py fences bridge/).
"""

import collections
import ctypes
import functools
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRIDGE = HERE / "spottytube_bridge.py"

EXIT_RESTART = 70        # spottytube_bridge.EXIT_RESTART; a test keeps them equal
RESTART_DELAY = 2.0      # seconds before each restart, as RestartSec=2 in the unit
START_LIMIT = 5          # failures within START_WINDOW seconds stop the loop, as
START_WINDOW = 60.0      # systemd's StartLimitBurst and StartLimitIntervalSec do
LOG_LIMIT = 1_000_000    # bytes; at the next start a bigger log moves to .log.1
STOP_EVENT = "Local\\spottytube-bridge-supervisor"
DEFAULT_PORT = 8765

ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
SYNCHRONIZE = 0x00100000
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0 = 0
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def state_dir(environ=None):
    """Where bridge.log lives. SPOTTYTUBE_STATE_DIR overrides it (tests)."""
    environ = os.environ if environ is None else environ
    if environ.get("SPOTTYTUBE_STATE_DIR"):
        return Path(environ["SPOTTYTUBE_STATE_DIR"])
    if os.name == "nt" and environ.get("LOCALAPPDATA"):
        return Path(environ["LOCALAPPDATA"]) / "spottytube"
    base = environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "spottytube"


def note(log_path, text):
    """Append one timestamped supervisor line to the log."""
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} supervisor: {text}\n")


def roll_log(log_path, limit=LOG_LIMIT):
    """Move a log over ``limit`` bytes to ``.log.1``, replacing the old one.

    Called between children, when nothing holds the file open: Windows
    refuses to rename an open file.
    """
    try:
        if log_path.stat().st_size > limit:
            os.replace(log_path, log_path.with_name(log_path.name + ".1"))
    except OSError:
        pass


def run(start, wait, log_path, sleep=time.sleep, clock=time.monotonic):
    """Start children until one exits 0, a stop is asked, or too many fail.

    ``start()`` launches a child; ``wait(child)`` returns its exit code, or
    ``None`` when a stop was asked. Returns the supervisor's exit code.
    """
    failures = collections.deque()
    while True:
        roll_log(log_path)
        child = start()
        note(log_path, f"bridge started (pid {child.pid})")
        code = wait(child)
        if code is None:
            note(log_path, "stop asked; bridge stopped")
            return 0
        if code == 0:
            note(log_path, "bridge exited normally")
            return 0
        if code == EXIT_RESTART:
            note(log_path, "restart asked by the panel")
        else:
            now = clock()
            failures.append(now)
            while failures and now - failures[0] > START_WINDOW:
                failures.popleft()
            if len(failures) >= START_LIMIT:
                note(log_path, f"bridge failed {len(failures)} times within "
                     f"{START_WINDOW:.0f} s (last exit code {code}); giving up "
                     "until the next logon. Is another bridge using the port?")
                return 1
            note(log_path, f"bridge exited with code {code}; restarting")
        sleep(RESTART_DELAY)


# -- Windows plumbing -----------------------------------------------------------

class _BasicLimit(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32)]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimit),
                ("IoInfo", ctypes.c_uint64 * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


@functools.lru_cache(maxsize=1)
def _kernel32():
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL,
                               wintypes.LPCWSTR]
    k.CreateEventW.restype = wintypes.HANDLE
    k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenEventW.restype = wintypes.HANDLE
    k.SetEvent.argtypes = [wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                          ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.WaitForMultipleObjects.argtypes = [wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE),
                                         wintypes.BOOL, wintypes.DWORD]
    k.WaitForMultipleObjects.restype = wintypes.DWORD
    return k


def claim(name=STOP_EVENT):
    """Create the stop event; ``None`` when another supervisor already has it."""
    k = _kernel32()
    ctypes.set_last_error(0)   # CreateEventW leaves it alone for a new event
    handle = k.CreateEventW(None, True, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        k.CloseHandle(handle)
        return None
    return handle


def running(name=STOP_EVENT):
    """True while a supervisor holds the stop event."""
    k = _kernel32()
    handle = k.OpenEventW(SYNCHRONIZE, False, name)
    if not handle:
        return False
    k.CloseHandle(handle)
    return True


def stop(name=STOP_EVENT, timeout=10.0):
    """Ask the running supervisor to stop; True once it is gone.

    The event outlives the call until the supervisor closes its handle, so
    this waits for that: a new supervisor started earlier would see the old
    event and exit as a duplicate.
    """
    k = _kernel32()
    handle = k.OpenEventW(EVENT_MODIFY_STATE, False, name)
    if not handle:
        return True
    k.SetEvent(handle)
    k.CloseHandle(handle)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not running(name):
            return True
        time.sleep(0.1)
    return False


def pythonw(python=None):
    """pythonw.exe next to ``python``, so the supervisor opens no window."""
    python = Path(python or sys.executable)
    windowless = python.with_name("pythonw.exe")
    return windowless if windowless.is_file() else python


def supervisor_command(port=DEFAULT_PORT, python=None):
    """How the autostart entry, the installer and the Start button run this."""
    command = [str(pythonw(python)), str(HERE / "supervisor.py")]
    if port != DEFAULT_PORT:
        command += ["--port", str(port)]
    return command


def start_detached(command):
    """Start ``command`` so it outlives its caller's console and job.

    The installer's console and the browser that runs the Start button's
    helper both close long before the bridge should stop. Breaking away from
    their job fails where the job forbids it; the start then goes ahead
    inside it.
    """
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


def kill_on_close_job():
    """A job object whose processes die when its last handle closes."""
    k = _kernel32()
    job = k.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    info = _ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                     ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def windows_start(command, log_path, job, environ=None):
    """A ``start()`` for :func:`run`: the bridge with its output in the log."""
    env = dict(os.environ if environ is None else environ,
               SPOTTYTUBE_SUPERVISED="1", PYTHONUTF8="1")

    def start():
        with open(log_path, "ab") as log:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=subprocess.STDOUT,
                                     env=env, creationflags=CREATE_NO_WINDOW)
        k = _kernel32()
        child.win_handle = k.OpenProcess(
            SYNCHRONIZE | PROCESS_TERMINATE | PROCESS_SET_QUOTA, False, child.pid)
        if child.win_handle:
            k.AssignProcessToJobObject(job, child.win_handle)
        return child

    return start


def windows_wait(stop_event):
    """A ``wait()`` for :func:`run`: the child's exit, or the stop event."""
    from ctypes import wintypes

    def wait(child):
        k = _kernel32()
        if not child.win_handle:
            return child.wait()
        handles = (wintypes.HANDLE * 2)(child.win_handle, stop_event)
        which = k.WaitForMultipleObjects(2, handles, False, INFINITE)
        if which == WAIT_OBJECT_0 + 1:
            child.kill()
            child.wait()
            k.CloseHandle(child.win_handle)
            return None
        k.CloseHandle(child.win_handle)
        return child.wait()

    return wait


def main(argv=None, bridge=BRIDGE, name=STOP_EVENT):
    argv = sys.argv[1:] if argv is None else argv
    if os.name != "nt":
        print("supervisor.py is for Windows; on Linux the systemd unit "
              "restarts the bridge", file=sys.stderr)
        return 2
    stop_event = claim(name)
    if stop_event is None:
        return 0                       # another supervisor is running
    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    log_path = folder / "bridge.log"
    job = kill_on_close_job()
    command = [sys.executable, str(bridge), *argv]
    return run(windows_start(command, log_path, job), windows_wait(stop_event),
               log_path)


if __name__ == "__main__":
    sys.exit(main())
