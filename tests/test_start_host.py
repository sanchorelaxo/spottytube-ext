#!/usr/bin/env python3
"""The popup's Start button: the helper the browser runs, and its registration.

Nothing is started: the helper's start step runs against fakes, and the one
real run of the script sends it a request it refuses. Registration writes to
temporary folders and, on Windows, under HKCU\\Software\\SpottyTubeTest.

Run: python -m unittest tests.test_start_host -v
"""

import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for folder in ("bridge", "installers"):
    if str(ROOT / folder) not in sys.path:
        sys.path.insert(0, str(ROOT / folder))

import native_host   # noqa: E402
import start_host    # noqa: E402
import supervisor    # noqa: E402

TEST_PARENT = r"Software\SpottyTubeTest"


def framed(message):
    body = json.dumps(message).encode("utf-8")
    return struct.pack("=I", len(body)) + body


def unframe(data):
    (size,) = struct.unpack("=I", data[:4])
    return json.loads(data[4:4 + size])


class TestMessages(unittest.TestCase):
    def test_a_message_goes_out_and_comes_back(self):
        out = io.BytesIO()
        start_host.write_message(out, {"ok": True, "check": "C:\\log"})
        self.assertEqual(start_host.read_message(io.BytesIO(out.getvalue())),
                         {"ok": True, "check": "C:\\log"})

    def test_no_input_is_no_message(self):
        self.assertIsNone(start_host.read_message(io.BytesIO(b"")))

    def test_an_oversized_length_is_refused_unread(self):
        out = io.BytesIO()
        start_host.main([], io.BytesIO(struct.pack("=I", 1 << 30)), out,
                        starter=self.fail)
        self.assertEqual(unframe(out.getvalue())["ok"], False)

    def test_only_start_starts(self):
        for message in ({"action": "stop"}, ["start"], None):
            reply = start_host.answer(message, 8765, starter=self.fail)
            self.assertEqual(reply, {"ok": False, "error": "unknown request"})

    def test_start_answers_with_where_to_look(self):
        ports = []
        reply = start_host.answer({"action": "start"}, 8766,
                                  starter=lambda port: ports.append(port) or {"ok": True})
        self.assertEqual(ports, [8766])
        self.assertTrue(reply["ok"])
        self.assertIn("check", reply)

    def test_a_start_that_raises_is_an_answer_not_a_crash(self):
        def broken(port):
            raise FileNotFoundError("systemctl")
        reply = start_host.answer({"action": "start"}, 8765, starter=broken)
        self.assertFalse(reply["ok"])
        self.assertIn("systemctl", reply["error"])

    def test_the_port_comes_from_the_launcher_not_the_browser(self):
        # The browser adds the caller's origin and, on Windows, its window.
        browser = ["chrome-extension://abc/", "--parent-window=0"]
        self.assertEqual(start_host.port_from(browser), supervisor.DEFAULT_PORT)
        self.assertEqual(start_host.port_from(["--port", "8766"] + browser), 8766)

    def test_the_real_script_answers_over_stdio(self):
        # A refused request: the script runs end to end and starts nothing.
        done = subprocess.run([sys.executable, str(native_host.HOST_SCRIPT),
                               "chrome-extension://abc/"],
                              input=framed({"action": "status"}),
                              capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(unframe(done.stdout), {"ok": False, "error": "unknown request"})


class TestStart(unittest.TestCase):
    def test_windows_starts_the_supervisor_detached(self):
        started = []
        reply = start_host.start(8766, spawn=started.append, windows=True)
        self.assertEqual(reply, {"ok": True})
        self.assertEqual(started, [supervisor.supervisor_command(8766)])

    def test_linux_starts_the_user_service(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, "", "")
        self.assertEqual(start_host.start(8765, run=run, windows=False), {"ok": True})
        self.assertEqual(calls, [["systemctl", "--user", "start", start_host.SERVICE]])

    def test_a_service_that_fails_says_why(self):
        def run(command, **kwargs):
            return subprocess.CompletedProcess(command, 5, "", "Unit not found.\n")
        reply = start_host.start(8765, run=run, windows=False)
        self.assertEqual(reply, {"ok": False, "error": "Unit not found."})


class TestRegistration(unittest.TestCase):
    def test_an_id_is_32_letters_from_a_to_p(self):
        for windows in (True, False):
            self.assertRegex(native_host.extension_id(r"C:\x\extension", windows),
                             r"^[a-p]{32}$")

    def test_the_drive_letter_case_does_not_change_the_id(self):
        self.assertEqual(native_host.extension_id(r"c:\x\extension", True),
                         native_host.extension_id(r"C:\x\extension", True))

    def test_the_id_is_pinned(self):
        # Checked against the ID Chrome gave an unpacked load on Windows; these
        # pin the same arithmetic for a path any machine can have.
        self.assertEqual(native_host.extension_id(r"C:\spottytube-ext\extension", True),
                         "pjcjdeaimcblajlmlnolpfeanjhbnmgf")
        self.assertEqual(native_host.extension_id("/home/user/spottytube-ext/extension", False),
                         "aifipeignkjjahdifenoigecopedehak")

    def test_the_manifest_names_the_helper_for_this_extension_only(self):
        made = native_host.manifest("/x/start_host.py", ["abc"])
        self.assertEqual(made["name"], start_host.HOST_NAME)
        self.assertEqual(made["type"], "stdio")
        self.assertEqual(made["allowed_origins"], ["chrome-extension://abc/"])

    def test_the_popup_asks_for_the_same_helper(self):
        popup = (ROOT / "extension" / "popup.js").read_text(encoding="utf-8")
        self.assertIn(f'const START_HOST = "{start_host.HOST_NAME}"', popup)
        manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("nativeMessaging", manifest["permissions"])
        self.assertRegex(start_host.HOST_NAME, r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")

    def test_the_windows_launcher_quotes_paths_and_adds_another_port(self):
        text = native_host.launcher(r"C:\Program Files\Python\python.exe")
        self.assertTrue(text.startswith("@echo off\r\n"))
        self.assertIn(r'"C:\Program Files\Python\python.exe" "', text)
        self.assertNotIn("--port", text)
        self.assertIn(" --port 8766 %*", native_host.launcher("python.exe", 8766))

    def test_linux_writes_only_where_a_browser_lives(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "config"
            (home / "BraveSoftware" / "Brave-Browser").mkdir(parents=True)
            script = Path(tmp) / "start_host.py"
            script.write_text("")
            written = native_host.install_linux(home, Path("/x/extension"), script)
            expected = (home / "BraveSoftware" / "Brave-Browser" / "NativeMessagingHosts"
                        / f"{start_host.HOST_NAME}.json")
            self.assertEqual(written, [expected])
            made = json.loads(expected.read_text(encoding="utf-8"))
            self.assertEqual(made["path"], str(script))
            self.assertFalse((home / "google-chrome").exists())
            if os.name != "nt":
                self.assertTrue(os.access(script, os.X_OK), "the browser runs it directly")
            self.assertEqual(native_host.remove_linux(home), [expected])
            self.assertFalse(expected.exists())


@unittest.skipUnless(os.name == "nt", "the registry is Windows")
class TestWindowsRegistration(unittest.TestCase):
    KEYS = (TEST_PARENT + r"\Chrome", TEST_PARENT + r"\Brave")

    def tearDown(self):
        import winreg

        for key in self.KEYS:
            for sub in (rf"{key}\{start_host.HOST_NAME}", key):
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
                except OSError:
                    pass
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, TEST_PARENT)
        except OSError:
            pass

    def test_each_browser_key_points_at_the_manifest(self):
        import winreg

        with tempfile.TemporaryDirectory() as tmp:
            path = native_host.install_windows(8766, folder=tmp, keys=self.KEYS,
                                               extension=Path(r"C:\x\extension"))
            for key in self.KEYS:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    rf"{key}\{start_host.HOST_NAME}") as handle:
                    self.assertEqual(winreg.QueryValueEx(handle, "")[0], str(path))
            made = json.loads(path.read_text(encoding="utf-8"))
            launcher = Path(made["path"])
            self.assertEqual(launcher.suffix, ".cmd")
            self.assertIn("--port 8766", launcher.read_text(encoding="utf-8"))
            ext_id = native_host.extension_id(Path(r"C:\x\extension"), True)
            self.assertEqual(made["allowed_origins"], [f"chrome-extension://{ext_id}/"])
            self.assertEqual(native_host.remove_windows(self.KEYS), 2)
            self.assertEqual(native_host.remove_windows(self.KEYS), 0)

    def test_the_id_matches_a_chrome_that_loaded_this_checkout(self):
        # Where Chrome or Brave on this machine has loaded extension/ unpacked,
        # its own ID for it must be the one the installer registers.
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        folder = str(native_host.EXTENSION).lower()
        found = {}
        for prefs in list(local.glob("*/*/User Data/*/*Preferences")) + \
                list(local.glob("*/User Data/*/*Preferences")):
            try:
                data = json.loads(prefs.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            settings = (data.get("extensions") or {}).get("settings") or {}
            for ext_id, entry in settings.items():
                if str(entry.get("path", "")).lower() == folder:
                    found[ext_id] = prefs
        if not found:
            self.skipTest("no browser here has loaded this checkout's extension")
        for ext_id, prefs in found.items():
            self.assertEqual(ext_id, native_host.extension_id(native_host.EXTENSION, True),
                             f"from {prefs}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
