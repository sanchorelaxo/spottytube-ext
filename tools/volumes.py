#!/usr/bin/env python3
"""Mounted FAT volumes, and the room left on them, on Linux and Windows.

The Spotykach card is FAT32 or exFAT. Linux lists mounts in /proc/mounts;
Windows mounts a card on insert and gives it a drive letter. Both the tool and
the bridge look for the card through here, so there is one scan to keep right.

Stdlib only (tests/test_stdlib_only.py): Windows is asked through ctypes.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path

#: How /proc/mounts spells a FAT file system.
FAT_TYPES = ("vfat", "exfat", "msdos", "fat")
#: How GetVolumeInformationW spells one.
WINDOWS_FAT_TYPES = ("FAT", "FAT32", "EXFAT")

_DRIVE_REMOVABLE = 2
_SEM_FAILCRITICALERRORS = 0x0001
_FILE_READ_ONLY_VOLUME = 0x00080000


def fat_roots(mounts_path=None):
    """Mount points of mounted FAT volumes, in mount-table or drive-letter order.

    ``mounts_path`` parses a /proc/mounts-style file on any system, which is
    how the tests feed in a mount table. Without it: /proc/mounts on Linux,
    the removable drive letters on Windows, and nothing on a system with
    neither.
    """
    if mounts_path is None:
        if os.name == "nt":
            return _windows_fat_roots()
        mounts_path = "/proc/mounts"
    try:
        lines = Path(mounts_path).read_text(encoding="utf-8",
                                            errors="replace").splitlines()
    except OSError:
        return []
    roots = []
    for line in lines:
        fields = line.split()
        if len(fields) >= 3 and fields[2] in FAT_TYPES:
            roots.append(Path(fields[1].replace("\\040", " ")))
    return roots


def space(root):
    """``(free bytes, writable)`` for the volume holding ``root``.

    ``(0, False)`` when the volume can't be read, for example a card pulled
    between the scan and this call.
    """
    if hasattr(os, "statvfs"):
        try:
            st = os.statvfs(root)
        except OSError:
            return 0, False
        writable = not (st.f_flag & os.ST_RDONLY) and os.access(root, os.W_OK)
        return st.f_bavail * st.f_frsize, writable

    import shutil
    try:
        free = shutil.disk_usage(root).free
    except OSError:
        return 0, False
    # os.access on Windows only reads the folder's read-only attribute, which
    # says nothing about an SD card with its lock switch on; the volume does.
    info = _windows_volume(root)
    read_only = bool(info and info[1])
    return free, not read_only and os.access(root, os.W_OK)


# --- Windows ---------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def _kernel32():
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetLogicalDrives.argtypes = []
    k.GetLogicalDrives.restype = wintypes.DWORD
    k.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    k.GetDriveTypeW.restype = wintypes.UINT
    k.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR,
                                     wintypes.DWORD]
    k.GetVolumePathNameW.restype = wintypes.BOOL
    k.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, wintypes.LPDWORD,
        wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPWSTR, wintypes.DWORD]
    k.GetVolumeInformationW.restype = wintypes.BOOL
    k.SetThreadErrorMode.argtypes = [wintypes.DWORD, wintypes.LPDWORD]
    k.SetThreadErrorMode.restype = wintypes.BOOL
    return k


def label(root):
    """The volume's name as File Explorer shows it, or ``""``.

    On Linux the mount point is named after the label (/media/you/SPOTYKACH),
    so its last part stands in.
    """
    if os.name == "nt":
        info = _windows_volume(root)
        return info[2] if info else ""
    return Path(root).name


def _windows_volume(path):
    """``(file system, read-only, label)`` of the volume holding ``path``, or None."""
    import ctypes
    from ctypes import wintypes

    k = _kernel32()
    mount = ctypes.create_unicode_buffer(261)
    name = ctypes.create_unicode_buffer(261)
    fs_name = ctypes.create_unicode_buffer(261)
    flags = wintypes.DWORD()
    previous = wintypes.DWORD()
    # An empty card reader would otherwise pop up "Insert a disk" and block
    # the bridge until someone clicks it away.
    k.SetThreadErrorMode(_SEM_FAILCRITICALERRORS, ctypes.byref(previous))
    try:
        if not k.GetVolumePathNameW(str(path), mount, len(mount)):
            return None
        if not k.GetVolumeInformationW(mount.value, name, len(name), None,
                                       None, ctypes.byref(flags), fs_name,
                                       len(fs_name)):
            return None
    finally:
        k.SetThreadErrorMode(previous.value, None)
    return (fs_name.value, bool(flags.value & _FILE_READ_ONLY_VOLUME),
            name.value)


def _windows_fat_roots():
    k = _kernel32()
    mask = k.GetLogicalDrives()
    roots = []
    for index in range(26):
        if not mask >> index & 1:
            continue
        root = f"{chr(ord('A') + index)}:\\"
        # SD cards are removable drives. Fixed drives are left out because
        # Google Drive for desktop mounts a fixed FAT32 drive, and network
        # drives because a share that dropped off stalls the probe for
        # seconds. --card still reaches a card in an unusual reader.
        if k.GetDriveTypeW(root) != _DRIVE_REMOVABLE:
            continue
        info = _windows_volume(root)
        if info and info[0].upper() in WINDOWS_FAT_TYPES:
            roots.append(Path(root))
    return roots
