#!/usr/bin/env python3
"""Tests for the FAT volume scan and the free-space check (tools/volumes.py).

The mount-table parser runs everywhere on a fake /proc/mounts. The Windows
branch asks the real system, so it only proves that the drive-letter probe
runs and answers in the right shape; a card has to be in a reader to see one.

Run: python3 -m unittest tests.test_volumes -v
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import volumes  # noqa: E402


class TestMountTable(unittest.TestCase):
    def mounts(self, text):
        handle = tempfile.NamedTemporaryFile("w", suffix=".mounts", delete=False,
                                             encoding="utf-8")
        self.addCleanup(os.unlink, handle.name)
        with handle:
            handle.write(text)
        return handle.name

    def test_only_fat_mounts_count(self):
        table = self.mounts(
            "/dev/nvme0n1p2 / ext4 rw 0 0\n"
            "/dev/sda1 /media/me/SPOTYKACH vfat rw 0 0\n"
            "/dev/sdb1 /media/me/BIG exfat rw 0 0\n"
            "tmpfs /tmp tmpfs rw 0 0\n")
        self.assertEqual(volumes.fat_roots(table),
                         [Path("/media/me/SPOTYKACH"), Path("/media/me/BIG")])

    def test_an_escaped_space_in_a_mount_point_is_read_back(self):
        table = self.mounts("/dev/sda1 /media/me/MY\\040CARD vfat rw 0 0\n")
        self.assertEqual(volumes.fat_roots(table), [Path("/media/me/MY CARD")])

    def test_a_missing_table_is_no_volumes(self):
        self.assertEqual(volumes.fat_roots("/definitely/absent/mounts"), [])


class TestSpace(unittest.TestCase):
    def test_a_writable_folder_reports_room(self):
        with tempfile.TemporaryDirectory() as tmp:
            free, writable = volumes.space(tmp)
        self.assertGreater(free, 0)
        self.assertTrue(writable)

    def test_a_missing_folder_is_no_room_and_not_writable(self):
        self.assertEqual(volumes.space("/definitely/absent/card"), (0, False))


@unittest.skipUnless(os.name == "nt", "the drive-letter scan is Windows only")
class TestWindowsScan(unittest.TestCase):
    def test_the_scan_answers_drive_roots(self):
        for root in volumes.fat_roots():
            self.assertRegex(str(root), r"^[A-Z]:\\$")

    def test_the_system_drive_is_ntfs_and_not_listed(self):
        system = Path(os.environ.get("SystemDrive", "C:") + "\\")
        info = volumes._windows_volume(system)
        self.assertIsNotNone(info)
        self.assertNotIn(system, volumes.fat_roots())


if __name__ == "__main__":
    unittest.main()
