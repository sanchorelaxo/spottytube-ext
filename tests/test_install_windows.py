#!/usr/bin/env python3
"""The Windows installer: autostart entry, supervisor command, install record
and the aubio download.

The aubio tests unpack a zip built here; nothing is downloaded.

The registry tests write under HKCU\\Software\\SpottyTubeTest, never the real
Run key, and delete it afterwards.

Run: python -m unittest tests.test_install_windows -v
"""

import contextlib
import hashlib
import importlib.util
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

spec = importlib.util.spec_from_file_location("spottytube_windows_installer",
                                              ROOT / "installers" / "windows.py")
assert spec and spec.loader
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

TEST_PARENT = r"Software\SpottyTubeTest"
TEST_KEY = TEST_PARENT + r"\Run"


class TestSupervisorCommand(unittest.TestCase):
    def test_runs_the_supervisor_from_this_checkout(self):
        command = installer.supervisor_command()
        self.assertEqual(Path(command[1]), ROOT / "bridge" / "supervisor.py")
        self.assertEqual(len(command), 2, "the default port needs no argument")

    def test_another_port_is_passed_to_the_bridge(self):
        self.assertEqual(installer.supervisor_command(8766)[-2:], ["--port", "8766"])

    def test_pythonw_is_preferred_so_no_window_opens(self):
        with tempfile.TemporaryDirectory() as tmp:
            python = Path(tmp) / "python.exe"
            python.write_bytes(b"")
            self.assertEqual(installer.pythonw(python), python)
            (Path(tmp) / "pythonw.exe").write_bytes(b"")
            self.assertEqual(installer.pythonw(python), Path(tmp) / "pythonw.exe")


@unittest.skipUnless(os.name == "nt", "the Run key is Windows")
class TestAutostartEntry(unittest.TestCase):
    def tearDown(self):
        import winreg

        for key in (TEST_KEY, TEST_PARENT):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except OSError:
                pass

    def test_the_entry_quotes_paths_with_spaces(self):
        command = [r"C:\Program Files\Python\pythonw.exe", r"C:\my stuff\supervisor.py"]
        installer.set_autostart(command, key=TEST_KEY)
        self.assertEqual(installer.read_autostart(key=TEST_KEY),
                         r'"C:\Program Files\Python\pythonw.exe" "C:\my stuff\supervisor.py"')

    def test_rewriting_replaces_the_entry(self):
        installer.set_autostart(["a.exe"], key=TEST_KEY)
        installer.set_autostart(["b.exe"], key=TEST_KEY)
        self.assertEqual(installer.read_autostart(key=TEST_KEY), "b.exe")

    def test_remove_deletes_it_once(self):
        installer.set_autostart(["a.exe"], key=TEST_KEY)
        self.assertTrue(installer.remove_autostart(key=TEST_KEY))
        self.assertIsNone(installer.read_autostart(key=TEST_KEY))
        self.assertFalse(installer.remove_autostart(key=TEST_KEY))


class TestInstallRecord(unittest.TestCase):
    """What was there before, so the uninstaller removes only what it added."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "installed.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_found_and_installed_are_told_apart(self):
        record = installer.update_record(found=[("python", "P")],
                                         installed=[("ffmpeg", "F")], path=self.path)
        self.assertFalse(record["python"]["installed"])
        self.assertTrue(record["ffmpeg"]["installed"])
        self.assertEqual(installer.load_record(self.path), record)

    def test_a_program_we_added_stays_ours_when_found_later(self):
        installer.update_record([], [("yt-dlp", "Y")], path=self.path)
        record = installer.update_record([("yt-dlp", "Y")], [], path=self.path)
        self.assertTrue(record["yt-dlp"]["installed"])

    def test_no_record_reads_as_empty(self):
        self.assertEqual(installer.load_record(self.path), {})


class TestProgramRemoval(unittest.TestCase):
    RECORD = {"python": {"package": "Python.Python.3.13", "installed": True},
              "ffmpeg": {"package": "Gyan.FFmpeg", "installed": False},
              "yt-dlp": {"package": "yt-dlp.yt-dlp", "installed": True}}

    def run_offer(self, answer, interactive=True):
        out = io.StringIO()
        with mock.patch.object(installer.subprocess, "call", return_value=0) as call, \
             mock.patch.object(installer.shutil, "which", return_value="winget"), \
             contextlib.redirect_stdout(out):
            installer.offer_program_removal(self.RECORD, ask=lambda _: answer,
                                            interactive=interactive)
        return call, out.getvalue()

    def test_yes_removes_only_what_spottytube_added(self):
        call, out = self.run_offer("y")
        self.assertEqual(call.call_count, 1)
        self.assertIn("yt-dlp.yt-dlp", call.call_args[0][0])
        self.assertIn("ffmpeg: on this computer before SpottyTube", out)
        self.assertIn("Settings > Apps", out, "Python can't remove itself")

    def test_no_keeps_them_and_says_how(self):
        call, out = self.run_offer("")
        call.assert_not_called()
        self.assertIn("winget uninstall yt-dlp.yt-dlp", out)

    def test_without_a_window_nothing_is_asked(self):
        call, _ = self.run_offer("y", interactive=False)
        call.assert_not_called()


class TestDataFolders(unittest.TestCase):
    def test_default_cache_is_removed_a_chosen_one_is_kept(self):
        app = Path("C:/AppData/spottytube")
        with mock.patch.object(installer.settings, "config_path",
                               return_value=app / "settings.json"), \
             mock.patch.object(installer.supervisor, "state_dir",
                               return_value=Path("C:/Local/spottytube")):
            with mock.patch.object(installer.settings, "load",
                                   return_value={"cache_dir": ""}):
                folders, chosen = installer.data_folders()
            self.assertIn(Path(installer.sample_tool.DEFAULT_CACHE), folders)
            self.assertIsNone(chosen)
            with mock.patch.object(installer.settings, "load",
                                   return_value={"cache_dir": "D:/big"}):
                folders, chosen = installer.data_folders()
        self.assertEqual(folders, [app, Path("C:/Local/spottytube")])
        self.assertEqual(chosen, Path("D:/big"))

    def test_a_settings_folder_not_named_spottytube_is_left_alone(self):
        with mock.patch.object(installer.settings, "config_path",
                               return_value=Path("C:/odd/settings.json")), \
             mock.patch.object(installer.settings, "load", return_value={}):
            folders, _ = installer.data_folders()
        self.assertNotIn(Path("C:/odd"), folders)

    def test_empty_parents_go_up_to_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            leaf = home / ".hermes" / "cache" / "spotykach"
            leaf.mkdir(parents=True)
            leaf.rmdir()
            installer.remove_empty_parents(leaf, home)
            self.assertFalse((home / ".hermes").exists())

    def test_a_parent_with_other_files_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            leaf = home / ".hermes" / "cache" / "spotykach"
            leaf.mkdir(parents=True)
            (home / ".hermes" / "config.yaml").write_text("x")
            leaf.rmdir()
            installer.remove_empty_parents(leaf, home)
            self.assertFalse((home / ".hermes" / "cache").exists())
            self.assertTrue((home / ".hermes" / "config.yaml").exists())


def aubio_zip(members):
    """A zip shaped like aubio.org's, and its sha256."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    data = buffer.getvalue()
    return data, hashlib.sha256(data).hexdigest()


class TestUnpackAubio(unittest.TestCase):
    """The pinned checksum, and that only bin/'s programs land, flat."""

    MEMBERS = {
        "aubio-0.4.6-win64/bin/aubiotrack.exe": b"track",
        "aubio-0.4.6-win64/bin/libaubio-5.dll": b"lib",
        "aubio-0.4.6-win64/bin/libaubio-5.def": b"def",
        "aubio-0.4.6-win64/include/aubio/aubio.h": b"header",
        "aubio-0.4.6-win64/README.md": b"readme",
        "../bin/escape.txt": b"no",
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "spottytube" / "aubio"

    def test_keeps_only_the_programs_flat_in_the_folder(self):
        data, digest = aubio_zip(self.MEMBERS)
        installer.unpack_aubio(data, self.folder, sha256=digest)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                         ["aubiotrack.exe", "libaubio-5.dll"])
        self.assertEqual((self.folder / "aubiotrack.exe").read_bytes(), b"track")
        self.assertEqual(sorted(p.name for p in self.folder.parent.iterdir()),
                         ["aubio"], "no staging folder or stray file is left")

    def test_unpacking_again_replaces_the_old_copy(self):
        self.folder.mkdir(parents=True)
        (self.folder / "old.dll").write_bytes(b"old")
        data, digest = aubio_zip(self.MEMBERS)
        installer.unpack_aubio(data, self.folder, sha256=digest)
        self.assertFalse((self.folder / "old.dll").exists())

    def test_a_wrong_checksum_writes_nothing(self):
        data, _ = aubio_zip(self.MEMBERS)
        with self.assertRaises(ValueError):
            installer.unpack_aubio(data, self.folder)   # the real pinned sum
        self.assertFalse(self.folder.parent.exists())

    def test_a_zip_without_aubiotrack_is_refused(self):
        data, digest = aubio_zip({"x/bin/aubioonset.exe": b"onset"})
        with self.assertRaises(ValueError):
            installer.unpack_aubio(data, self.folder, sha256=digest)
        self.assertFalse(self.folder.exists())

    def test_the_pin_is_the_one_aubio_publishes(self):
        self.assertEqual(installer.AUBIO_SHA256,
                         "97d4fe0e49d66db12881b94c2d2dc1e5f7126ce8bbeac30b8664e9c641360106")
        self.assertTrue(installer.AUBIO_URL.startswith("https://aubio.org/"))


class TestInstallAubio(unittest.TestCase):
    def run_install(self, fetch, found=None):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(installer, "aubio_found", return_value=found), \
             mock.patch.dict(os.environ, {"SPOTTYTUBE_STATE_DIR": tmp}), \
             contextlib.redirect_stdout(out):
            result = installer.install_aubio(fetch=fetch)
            unpacked = (Path(tmp) / "aubio").exists()
        return result, unpacked, out.getvalue()

    def test_an_aubio_already_there_is_not_downloaded(self):
        def fetch(_):
            raise AssertionError("must not download")
        result, unpacked, out = self.run_install(fetch, found="C:/aubio/aubio.exe")
        self.assertTrue(result)
        self.assertFalse(unpacked)
        self.assertIn("found", out)

    def test_a_failed_download_warns_and_carries_on(self):
        def fetch(_):
            raise OSError("no network")
        result, unpacked, out = self.run_install(fetch)
        self.assertFalse(result)
        self.assertFalse(unpacked)
        self.assertIn("no network", out)
        self.assertIn("install-windows.cmd again", out)

    def test_a_download_that_is_not_the_pinned_zip_is_refused(self):
        result, unpacked, out = self.run_install(lambda _: b"<html>moved</html>")
        self.assertFalse(result)
        self.assertFalse(unpacked)
        self.assertIn("checksum", out)


@unittest.skipIf(os.name == "nt", "the refusal is for other systems")
class TestElsewhere(unittest.TestCase):
    def test_points_at_install_linux_sh(self):
        self.assertEqual(installer.main([]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
