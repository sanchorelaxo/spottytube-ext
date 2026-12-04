#!/usr/bin/env python3
"""The Windows supervisor: restart policy with fake children, then real ones.

Run: python -m unittest tests.test_supervisor -v
"""

import ctypes
import importlib.util
import itertools
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRIDGE_DIR = HERE.parent / "bridge"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


supervisor = _load("supervisor", BRIDGE_DIR / "supervisor.py")


class FakeChild:
    pids = itertools.count(1000)

    def __init__(self, code):
        self.code = code
        self.pid = next(self.pids)


class TestRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "bridge.log"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def drive(self, codes, clock_step=0.0):
        """Run the loop over children that exit with ``codes`` in turn."""
        codes = list(codes)
        started, slept, now = [], [], [0.0]

        def start():
            child = FakeChild(codes.pop(0))
            started.append(child)
            return child

        def clock():
            now[0] += clock_step
            return now[0]

        result = supervisor.run(start, lambda child: child.code, self.log,
                                sleep=slept.append, clock=clock)
        return result, started, slept

    def test_a_restart_request_starts_a_new_bridge(self):
        result, started, slept = self.drive([supervisor.EXIT_RESTART, 0])
        self.assertEqual(result, 0)
        self.assertEqual(len(started), 2)
        self.assertEqual(slept, [supervisor.RESTART_DELAY])
        self.assertIn("restart asked by the panel", self.log.read_text())

    def test_a_crash_is_restarted(self):
        result, started, _ = self.drive([1, 1, 0])
        self.assertEqual(result, 0)
        self.assertEqual(len(started), 3)

    def test_too_many_failures_in_the_window_give_up(self):
        result, started, _ = self.drive([1] * 20, clock_step=1.0)
        self.assertEqual(result, 1)
        self.assertEqual(len(started), supervisor.START_LIMIT)
        self.assertIn("giving up", self.log.read_text())

    def test_failures_spread_out_keep_it_going(self):
        codes = [1] * (supervisor.START_LIMIT + 2) + [0]
        result, started, _ = self.drive(codes, clock_step=supervisor.START_WINDOW)
        self.assertEqual(result, 0)
        self.assertEqual(len(started), len(codes))

    def test_restart_requests_never_count_as_failures(self):
        codes = [supervisor.EXIT_RESTART] * (supervisor.START_LIMIT + 3) + [0]
        result, started, _ = self.drive(codes)
        self.assertEqual(result, 0)
        self.assertEqual(len(started), len(codes))

    def test_a_stop_request_ends_the_loop(self):
        result, started, slept = self.drive([None])
        self.assertEqual(result, 0)
        self.assertEqual(len(started), 1)
        self.assertEqual(slept, [])

    def test_a_big_log_moves_aside(self):
        self.log.write_text("x" * 50)
        supervisor.roll_log(self.log, limit=10)
        self.assertFalse(self.log.exists())
        self.assertEqual((self.tmp / "bridge.log.1").read_text(), "x" * 50)

    def test_a_small_log_stays(self):
        self.log.write_text("x")
        supervisor.roll_log(self.log, limit=10)
        self.assertTrue(self.log.exists())

    def test_the_restart_code_matches_the_bridge(self):
        bridge = _load("spottytube_bridge", BRIDGE_DIR / "spottytube_bridge.py")
        self.assertEqual(supervisor.EXIT_RESTART, bridge.EXIT_RESTART)


class TestStateDir(unittest.TestCase):
    def test_override(self):
        self.assertEqual(supervisor.state_dir({"SPOTTYTUBE_STATE_DIR": "/x"}),
                         Path("/x"))

    @unittest.skipUnless(os.name == "nt", "LOCALAPPDATA is Windows")
    def test_windows_uses_local_appdata(self):
        self.assertEqual(supervisor.state_dir({"LOCALAPPDATA": r"C:\L"}),
                         Path(r"C:\L") / "spottytube")

    @unittest.skipIf(os.name == "nt", "XDG is the non-Windows fallback")
    def test_elsewhere_uses_xdg_state(self):
        self.assertEqual(supervisor.state_dir({"XDG_STATE_HOME": "/s"}),
                         Path("/s") / "spottytube")


STUB_BRIDGE = """\
import os, sys, time
from pathlib import Path
Path(os.environ["SPOTTYTUBE_STATE_DIR"], "child.pid").write_text(str(os.getpid()))
print("stub bridge up", flush=True)
time.sleep(120)
"""


def alive(pid):
    """True while process ``pid`` runs (os.kill would terminate it on Windows)."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k.OpenProcess(0x00100000, False, pid)        # SYNCHRONIZE
    if not handle:
        return False
    try:
        return k.WaitForSingleObject(handle, 0) == 0x102   # WAIT_TIMEOUT
    finally:
        k.CloseHandle(handle)


def wait_until(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


@unittest.skipUnless(os.name == "nt", "job objects and named events are Windows")
class TestWindowsSupervisor(unittest.TestCase):
    """Real processes: the stop event, the duplicate guard, the job object."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.name = f"Local\\spottytube-test-{os.getpid()}-{self._testMethodName}"
        stub = self.tmp / "stub_bridge.py"
        stub.write_text(STUB_BRIDGE)
        self.runner = (f"import sys; sys.path.insert(0, {str(BRIDGE_DIR)!r}); "
                       f"import supervisor; sys.exit(supervisor.main([], "
                       f"bridge={str(stub)!r}, name={self.name!r}))")
        self.env = dict(os.environ, SPOTTYTUBE_STATE_DIR=str(self.tmp))
        self.proc = subprocess.Popen([sys.executable, "-c", self.runner], env=self.env)
        pid_file = self.tmp / "child.pid"
        self.assertTrue(wait_until(lambda: pid_file.exists() and pid_file.read_text()),
                        "the supervisor did not start its bridge")
        self.child = int(pid_file.read_text())

    def tearDown(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        wait_until(lambda: not alive(self.child), timeout=5)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stop_ends_the_supervisor_and_its_bridge(self):
        self.assertTrue(supervisor.running(self.name))
        self.assertTrue(supervisor.stop(self.name))
        self.assertEqual(self.proc.wait(timeout=10), 0)
        self.assertTrue(wait_until(lambda: not alive(self.child)))
        self.assertFalse(supervisor.running(self.name))

    def test_a_second_supervisor_exits_at_once(self):
        second = subprocess.run([sys.executable, "-c", self.runner], env=self.env,
                                timeout=20)
        self.assertEqual(second.returncode, 0)
        self.assertIsNone(self.proc.poll(), "the first supervisor must keep running")

    def test_killing_the_supervisor_kills_its_bridge(self):
        self.proc.kill()
        self.proc.wait()
        self.assertTrue(wait_until(lambda: not alive(self.child)),
                        "the job object must take the bridge down with it")

    def test_the_bridge_writes_into_the_log(self):
        log = self.tmp / "bridge.log"
        self.assertTrue(wait_until(lambda: "stub bridge up" in log.read_text()))
        self.assertIn(f"bridge started (pid {self.child})", log.read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
