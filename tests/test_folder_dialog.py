#!/usr/bin/env python3
"""The folder dialog behind the panel's "Choose a folder" (tools/folder_dialog.py).

No dialog opens: the programs and tkinter are fakes. Which dialog a system
gets, what a cancel and a failure print, and the exit codes the bridge reads.

Run: python -m unittest tests.test_folder_dialog -v
"""

import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import folder_dialog   # noqa: E402


def program(code, stdout="", stderr=""):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, code, stdout, stderr)
    return run, calls


class TestChoose(unittest.TestCase):
    def test_windows_uses_the_system_dialog_through_tkinter(self):
        seen = []
        chosen = folder_dialog.choose(initial="C:/x", windows=True,
                                      which=lambda name: "/usr/bin/" + name,
                                      tk=lambda title, initial: seen.append(initial) or "D:/copy")
        self.assertEqual(chosen, "D:/copy")
        self.assertEqual(seen, ["C:/x"])

    def test_linux_prefers_zenity_and_reads_its_answer(self):
        run, calls = program(0, "/media/copy\n")
        chosen = folder_dialog.choose(initial="/home/u", windows=False,
                                      which=lambda name: "/usr/bin/" + name, run=run,
                                      tk=lambda *a: self.fail("tkinter is the last resort"))
        self.assertEqual(chosen, "/media/copy")
        self.assertEqual(calls[0][:3], ["zenity", "--file-selection", "--directory"])
        self.assertIn("--filename=/home/u/", calls[0])

    def test_kdialog_when_zenity_is_missing(self):
        run, calls = program(0, "/media/copy\n")
        folder_dialog.choose(initial="/home/u", windows=False,
                             which=lambda name: name == "kdialog" or None, run=run)
        self.assertEqual(calls[0][:3], ["kdialog", "--getexistingdirectory", "/home/u"])

    def test_cancel_is_no_folder(self):
        run, _ = program(1)
        self.assertIsNone(folder_dialog.choose(windows=False, which=lambda n: True, run=run))

    def test_a_failing_program_says_why(self):
        run, _ = program(255, stderr="cannot open display\n")
        with self.assertRaises(RuntimeError) as caught:
            folder_dialog.choose(windows=False, which=lambda n: True, run=run)
        self.assertEqual(str(caught.exception), "cannot open display")

    def test_without_a_program_linux_falls_back_to_tkinter(self):
        chosen = folder_dialog.choose(windows=False, which=lambda n: None,
                                      tk=lambda *a: "/home/u/copy")
        self.assertEqual(chosen, "/home/u/copy")


class TestMain(unittest.TestCase):
    def main(self, outcome):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(folder_dialog, "choose", side_effect=outcome), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = folder_dialog.main([])
        return code, out.getvalue(), err.getvalue()

    def test_a_pick_is_printed(self):
        self.assertEqual(self.main(lambda **k: "D:/copy"), (0, "D:/copy\n", ""))

    def test_a_cancel_prints_nothing(self):
        self.assertEqual(self.main(lambda **k: None), (0, "", ""))

    def test_no_dialog_is_exit_2_with_the_reason(self):
        def none(**kwargs):
            raise folder_dialog.NoDialog("tkinter is not installed")
        code, out, err = self.main(none)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("tkinter is not installed", err)

    def test_a_failure_is_exit_1(self):
        def broken(**kwargs):
            raise RuntimeError("cannot open display")
        self.assertEqual(self.main(broken)[0], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
