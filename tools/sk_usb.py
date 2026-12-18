#!/usr/bin/env python3
"""Spotykach USB transfer transport — host side, stdlib only.

The device speaks a framed request/reply protocol over its USB CDC serial port
(0483:5740). To get there it first has to be switched out of USB-MIDI mode with
a SysEx message; the firmware then re-enumerates as a serial port, which this
module opens directly.

    SYSEX_ENTER  F0 7D 53 4B 01 F7        (sent to the MIDI port)
    SYSEX_REPLY  F0 7D 53 4B 02 SS F7     (SS = 0 ok, 1 busy, 2 no card)

Frames:

    'S' 'K' type seq  len:u32le  crc:u32le  payload[len]
    crc = zlib.crc32(header[2:8] + payload)
    a reply is type|0x80, same seq, payload[0] = status

Audio goes in through UPLOAD_BEGIN / UPLOAD_DATA* / UPLOAD_COMMIT. The device
writes a temp file and only replaces the slot after the CRC and the header
check, so a failed upload keeps the previous sample.

No third-party modules. On Linux the serial port is a raw termios file and
MIDI is driven through alsa-utils' ``amidi``, which every ALSA install ships.
On Windows sk_usb_windows.py finds the COM port in the registry, opens it
through ctypes and sends the SysEx through winmm.

Linux and Windows for now. On other systems the module still imports, so the
SD card route works, and every way into the device raises
:class:`DeviceNotFound` with :data:`UNSUPPORTED`.
"""

from __future__ import annotations

import errno
import glob
import os
import re
import shutil
import select
import struct
import subprocess
import sys
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

import settings as st_settings

try:
    import termios
except ImportError:          # Windows has no termios
    termios = None

#: Linux reads /sys and runs amidi; Windows reads the registry and uses winmm.
SUPPORTED = sys.platform.startswith("linux") or os.name == "nt"
UNSUPPORTED = ("USB transfer only works on Linux and Windows for now; put the "
               "Spotykach's SD card in this computer instead")

#: How long to wait for the SysEx reply before sending it once more, as
#: usb-transfer's enterReplyMs: the device may first have to mount its card.
ENTER_REPLY_WAITS = (2.0, 3.0)

#: How long to wait for the MIDI port after the deck leaves transfer mode.
#: Observed: the USB device disconnects, then the MIDI function binds about a
#: second after that (kernel: disconnect at :53, MIDI at :54), so a job
#: queued behind the previous one starts with no port at all.
MIDI_WAIT = 5.0

#: Only a deck that was in transfer mode a moment ago can be in that gap, so
#: nothing else waits: a card-only send must not pay MIDI_WAIT for a deck that
#: is not there. Transfer mode ends on its own within a minute.
SESSION_RECENT = 60.0


def _session_mark():
    """The file whose time says when a deck was last in transfer mode."""
    return st_settings.config_path().parent / "usb-session"


def note_session():
    """Record a transfer-mode session for the next job, a separate process."""
    try:
        mark = _session_mark()
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
    except OSError:
        pass                    # only costs the next job its wait


def midi_wait():
    """Seconds to wait for the MIDI port: MIDI_WAIT after a recent session."""
    try:
        age = time.time() - _session_mark().stat().st_mtime
    except OSError:
        return 0.0
    # abs: a clock set back must not make the mark look recent for long.
    return MIDI_WAIT if abs(age) < SESSION_RECENT else 0.0


def _windows():
    """sk_usb_windows, imported on first use so other systems never load it."""
    import sk_usb_windows
    return sk_usb_windows

USB_VENDOR_ID = 0x0483
USB_PRODUCT_ID = 0x5740

PROTO_MAJOR = 1
PROTO_MINOR = 2

SYSEX_ENTER = bytes([0xF0, 0x7D, 0x53, 0x4B, 0x01, 0xF7])
SYSEX_REPLY_PREFIX = bytes([0xF0, 0x7D, 0x53, 0x4B, 0x02])

MAGIC = b"SK"
HEADER_SIZE = 12
MAX_PAYLOAD = 32768 + 16
RESPONSE_FLAG = 0x80

CMD = {
    "hello": 0x01,
    "ping": 0x02,
    "list": 0x03,
    "upload_begin": 0x10,
    "upload_data": 0x11,
    "upload_commit": 0x12,
    "upload_abort": 0x13,
    "download_open": 0x20,
    "download_read": 0x21,
    "download_close": 0x22,
    "remove": 0x30,
    "exit": 0x7F,
}

STATUS = {
    0: "OK",
    1: "transfer error (corrupted frame)",
    2: "unknown command, update the firmware",
    3: "device is busy with another operation",
    4: "invalid request",
    5: "SD card not available",
    6: "SD card read/write error",
    7: "slot is empty",
    8: "not enough free space on the SD card",
    9: "file is too large",
    10: "transfer out of sync",
    11: "upload corrupted (checksum mismatch)",
    12: "device rejected the file format",
}

# Upload retry policy, mirrors the firmware's tolerance for lost replies.
MAX_UPLOAD_RETRIES = 5
# Reads are addressed by offset, so a dropped reply can simply be asked again.
MAX_READ_RETRIES = 5
# An open whose reply was lost is retried after a close. Probed on firmware
# 1.4.1: a second open with no close answers status 3 (busy), download_close
# is OK even with nothing open, and an open right after that close is OK.
MAX_OPEN_RETRIES = 5
UPLOAD_DATA_TIMEOUT = 4.0
REQUEST_TIMEOUT = 5.0
DEVICE_QUIET = 0.25

# How long a write may make no progress before the port is called dead.
WRITE_STALL = 5.0

DEVICE_FORMAT = {"sample_rate": 48000, "channels": 2, "bits": 32, "format": 3}


class DeviceNotFound(RuntimeError):
    """No Spotykach serial port and no way to make one appear."""


class DeviceError(RuntimeError):
    """The device answered with a status other than OK."""

    def __init__(self, status, reply=None, message=None):
        super().__init__(message or STATUS.get(status, f"Spotykach error {status}"))
        self.status = status
        self.reply = reply


class TransferTimeout(RuntimeError):
    """No complete reply in time."""


class TransferDropped(DeviceError):
    """The device left transfer mode under an open port.

    The firmware goes back to its MIDI-only USB identity when nobody talks to
    it for a while, and the tty node leaves with it. The next write then lands
    on a device that is no longer there; from the host that is ``errno.EIO``.
    """


def _retriable(error, statuses):
    """A lost reply, or one of ``statuses``, may be asked again."""
    if isinstance(error, TransferTimeout):
        return True
    return isinstance(error, DeviceError) and error.status in statuses


# What a vanished tty looks like when you write to it anyway.
DROP_ERRNOS = (errno.EIO, errno.ENXIO, errno.ENODEV, errno.EBADF)


def _dropped(exc):
    detail = exc.strerror or str(exc)
    return TransferDropped(
        0, message=(f"Spotykach left transfer mode ({detail}) — it goes back on "
                    f"its own after a few seconds of silence; send again"))


# --- locating the device --------------------------------------------------


def _usb_ids(sys_path):
    """(idVendor, idProduct) of the USB device behind a /sys tty entry."""
    for candidate in (Path(sys_path) / "device" / "..", Path(sys_path) / "device"):
        try:
            vendor = int((candidate / "idVendor").read_text().strip(), 16)
            product = int((candidate / "idProduct").read_text().strip(), 16)
        except (OSError, ValueError):
            continue
        return vendor, product
    return None


def _node_ready(path, mode=os.R_OK | os.W_OK):
    """True once the node exists *and* our user may open it.

    The kernel publishes /dev/ttyACMn before udev has applied the mode bits, so
    a freshly enumerated port can be visible yet still 0600 for a few
    milliseconds. Opening in that window raises EACCES, so poll instead.
    """
    try:
        return os.access(path, mode)
    except OSError:
        return False


def find_serial_port(wait=0.0):
    """The device's serial port in transfer mode, or None.

    ``wait`` seconds allows for udev still running its rules on a fresh node.
    ``SPOTTY_USB_PORT`` wins, which is how the tests point this at a pty.
    """
    override = os.environ.get("SPOTTY_USB_PORT")
    if override:
        if os.name == "nt":          # a COM name such as COM5
            return override if override.upper() in _windows().active_com_ports() else None
        if not Path(override).exists():
            return None
        return override if _node_ready(override) else None

    deadline = time.monotonic() + max(wait, 0.0)
    while True:
        if os.name == "nt":
            ports = _windows().serial_ports(USB_VENDOR_ID, USB_PRODUCT_ID)
            if ports:
                return ports[0]
        for sys_path in sorted(glob.glob("/sys/class/tty/ttyACM*")):
            ids = _usb_ids(sys_path)
            if ids != (USB_VENDOR_ID, USB_PRODUCT_ID):
                continue
            node = "/dev/" + Path(sys_path).name
            if _node_ready(node):
                return node
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)


_AMIDI_LINE = re.compile(r"^(?:IO|I|O)\s+(\S+)\s+(.*)$")


def _find_midi_port_now():
    """One look for the MIDI port of a Spotykach in MIDI mode, or None.

    Linux: the ALSA rawmidi device (``hw:1,0,0``). Windows: the winmm name.
    """
    if os.name == "nt":
        try:
            found = _windows().find_named(_windows().midi_outputs(), "spotykach")
        except OSError:
            return None
        return found[1] if found else None
    amidi = shutil.which("amidi")
    if amidi is None:
        return None
    try:
        out = subprocess.run([amidi, "-l"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.stdout.splitlines()[1:]:
        match = _AMIDI_LINE.match(line.strip())
        if not match:
            continue
        device, name = match.groups()
        if "spotykach" in name.lower():
            return device
    return None


def find_midi_port(wait=0.0):
    """The MIDI port of a Spotykach in MIDI mode, or None.

    ``wait`` seconds allows for the deck re-enumerating after a transfer-mode
    session: the disconnect lands, the MIDI function binds about a second
    later, so a job queued behind the previous one can arrive in the gap with
    neither port present. A missing device still answers fast with no wait.
    """
    deadline = time.monotonic() + max(wait, 0.0)
    while True:
        port = _find_midi_port_now()
        if port is not None or time.monotonic() >= deadline:
            return port
        time.sleep(0.05)


def parse_sysex_reply(data):
    """Status byte from an ``F0 7D 53 4B 02 SS F7`` reply, or None."""
    index = data.find(SYSEX_REPLY_PREFIX)
    while index >= 0:
        if len(data) >= index + 7 and data[index + 6] == 0xF7:
            return data[index + 5]
        index = data.find(SYSEX_REPLY_PREFIX, index + 1)
    return None


def enter_transfer_mode(midi_port=None, timeout=4.0):
    """Send the SysEx that switches the device to serial transfer mode.

    Returns the reply status (0 = ok). Raises DeviceNotFound when there is no
    MIDI port to talk to, DeviceError when the device refuses.
    """
    if not SUPPORTED:
        raise DeviceNotFound(UNSUPPORTED)
    if os.name == "nt":
        return enter_transfer_mode_windows()
    amidi = shutil.which("amidi")
    if amidi is None:
        raise DeviceNotFound("alsa-utils is missing (needs amidi)")

    port = midi_port or find_midi_port(wait=midi_wait())
    if not port:
        raise DeviceNotFound(
            "no Spotykach USB MIDI port — connect it through the rear USB-C port"
        )

    reader = None
    try:
        reader = subprocess.Popen([amidi, "-p", port, "-d"], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        time.sleep(0.15)
        subprocess.run([amidi, "-p", port, "-S", SYSEX_ENTER.hex().upper()],
                       capture_output=True, timeout=5)
        deadline = time.monotonic() + timeout
        buffer = b""
        while time.monotonic() < deadline:
            if find_serial_port(wait=0.2):
                return 0
            chunk = _read_available(reader, 0.2)
            if chunk:
                buffer += chunk
                status = parse_sysex_reply(buffer)
                if status is not None:
                    if status != 0:
                        raise refusal(status)
                    return status
    finally:
        if reader is not None:
            reader.kill()
            reader.wait(timeout=5)

    if find_serial_port():
        return 0
    raise TransferTimeout("Spotykach didn't answer the transfer-mode request")


def refusal(status):
    """The DeviceError for a non-zero SysEx reply."""
    return DeviceError(status, message={
        1: "Spotykach is busy (loading, saving or recording)",
        2: "no SD card in Spotykach",
    }.get(status, f"Spotykach refused transfer mode ({status})"))


NO_MIDI_PORT = "no Spotykach USB MIDI port — connect it through the rear USB-C port"


def enter_transfer_mode_windows(open_session=None, waits=ENTER_REPLY_WAITS,
                                port_wait=None):
    """The Windows switch: SysEx through winmm, sent twice at most.

    Returns 0 once the device said OK, or once its MIDI port went away: the
    device switched and only its reply was lost. The MIDI ports are closed
    as soon as either happens (see sk_usb_windows.MidiSession).
    ``open_session`` stands in for MidiSession in the tests. A missing port is
    retried for ``port_wait`` seconds (default :func:`midi_wait`), because the
    deck re-enumerates after a transfer.
    """
    if port_wait is None:
        port_wait = midi_wait()
    if open_session is None:
        def open_session():
            return _windows().MidiSession("spotykach")
    deadline = time.monotonic() + max(port_wait, 0.0)
    while True:
        try:
            session = open_session()
            break
        except LookupError:
            if time.monotonic() >= deadline:
                raise DeviceNotFound(NO_MIDI_PORT) from None
            time.sleep(0.05)
        except OSError as error:
            if getattr(error, "in_use", False):
                raise DeviceNotFound(
                    "another program has the Spotykach's MIDI port open: close MIDI "
                    "apps (a DAW, a WAV Builder tab) and send again") from None
            raise DeviceNotFound(str(error)) from None
    try:
        for wait in waits:
            session.send(SYSEX_ENTER)
            buffer = b""
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                buffer += session.read(0.1)
                status = parse_sysex_reply(buffer)
                if status is not None:
                    session.close()
                    if status != 0:
                        raise refusal(status)
                    return 0
                if not session.present():
                    return 0
    finally:
        session.close()
    if find_serial_port():
        return 0
    raise TransferTimeout("Spotykach didn't answer the transfer-mode request")


def _read_available(process, seconds):
    if process.stdout is None:
        return b""
    ready, _, _ = select.select([process.stdout], [], [], seconds)
    if not ready:
        return b""
    return os.read(process.stdout.fileno(), 4096)


# --- serial port ----------------------------------------------------------


class SerialPort:
    """A raw termios serial port; CDC ACM ignores the baud rate."""

    def __init__(self, path, baud=None):
        if termios is None:
            raise DeviceNotFound(UNSUPPORTED)
        if baud is None:
            baud = termios.B115200
        self.path = str(path)
        self.fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            attrs = termios.tcgetattr(self.fd)
            attrs[0] = 0                      # iflag: no translation
            attrs[1] = 0                      # oflag: no post-processing
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0                      # lflag: raw
            attrs[4] = baud
            attrs[5] = baud
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
            termios.tcflush(self.fd, termios.TCIOFLUSH)
        except termios.error:
            os.close(self.fd)
            raise

    def write(self, data):
        view = memoryview(data)
        stalled = time.monotonic() + WRITE_STALL
        while view:
            try:
                written = os.write(self.fd, view)
            except BlockingIOError:
                if time.monotonic() > stalled:
                    raise TransferTimeout("spotykach stopped taking bytes")
                select.select([], [self.fd], [], 1.0)
                continue
            except OSError as exc:
                if exc.errno in DROP_ERRNOS:
                    raise _dropped(exc) from exc
                raise
            if written:
                stalled = time.monotonic() + WRITE_STALL
            view = view[written:]

    def read(self, seconds):
        ready, _, _ = select.select([self.fd], [], [], seconds)
        if not ready:
            return b""
        try:
            return os.read(self.fd, 65536)
        except BlockingIOError:
            return b""
        except OSError as exc:
            if exc.errno in DROP_ERRNOS:
                raise _dropped(exc) from exc
            raise

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


class WindowsSerialPort:
    """sk_usb_windows.WinSerial with this module's errors.

    A device that left transfer mode makes ReadFile and WriteFile fail with
    one of a handful of Windows errors; those become :class:`TransferDropped`,
    as EIO does on Linux.
    """

    def __init__(self, path):
        self.path = str(path)
        self._port = _windows().WinSerial(self.path, write_stall=WRITE_STALL)

    def write(self, data):
        try:
            self._port.write(data)
        except TimeoutError:
            raise TransferTimeout("spotykach stopped taking bytes") from None
        except OSError as exc:
            if getattr(exc, "dropped", False):
                raise _dropped(exc) from exc
            raise

    def read(self, seconds):
        try:
            return self._port.read(seconds)
        except OSError as exc:
            if getattr(exc, "dropped", False):
                raise _dropped(exc) from exc
            raise

    def close(self):
        self._port.close()


def open_serial(path):
    """The serial port at ``path`` (``/dev/ttyACM0``, ``COM5``)."""
    if os.name == "nt":
        return WindowsSerialPort(path)
    return SerialPort(path)


# --- protocol -------------------------------------------------------------


@dataclass
class DeviceInfo:
    proto_major: int
    proto_minor: int
    tapes: int
    slots: int
    tape_names: str
    max_chunk: int
    max_frames: int
    max_cues: int
    total_kib: int
    free_kib: int
    firmware: str

    @property
    def max_bytes(self):
        return self.max_frames * DEVICE_FORMAT["channels"] * (DEVICE_FORMAT["bits"] // 8)


@dataclass
class SlotInfo:
    tape: str
    slot: int
    flags: int
    file_size: int
    frames: int
    sample_rate: int
    cues: int
    channels: int
    bits: int
    name: str

    occupied = property(lambda self: bool(self.flags & 0x01))


def build_frame(seq, cmd, payload=b""):
    header = MAGIC + bytes([cmd, seq]) + struct.pack("<I", len(payload))
    return header + struct.pack("<I", zlib.crc32(header[2:] + payload)) + payload


def parse_frames(buffer):
    """Split a byte stream into complete, CRC-checked (type, seq, payload) frames."""
    frames = []
    while len(buffer) >= HEADER_SIZE:
        if buffer[:2] != MAGIC:
            buffer = buffer[1:]
            continue
        length = struct.unpack("<I", buffer[4:8])[0]
        if length > MAX_PAYLOAD:
            buffer = buffer[1:]
            continue
        end = HEADER_SIZE + length
        if len(buffer) < end:
            break
        raw = buffer[:end]
        buffer = buffer[end:]
        if struct.unpack("<I", raw[8:12])[0] != zlib.crc32(raw[2:8] + raw[HEADER_SIZE:]):
            continue
        frames.append((raw[2], raw[3], raw[HEADER_SIZE:]))
    return frames, buffer


class SkLink:
    """One open connection to a device in transfer mode."""

    def __init__(self, port, timeout=REQUEST_TIMEOUT):
        self.port = open_serial(port) if isinstance(port, (str, os.PathLike)) else port
        self.timeout = timeout
        self.seq = 0
        self.buffer = b""
        self.info = None

    @classmethod
    def open(cls, path=None, timeout=REQUEST_TIMEOUT):
        """Open the device, inventing a serial port by switching modes if needed."""
        port = path or find_serial_port(wait=0.0)
        if not port:
            try:
                enter_transfer_mode()
            except DeviceError:
                raise
            port = find_serial_port(wait=6.0)
        if not port:
            raise DeviceNotFound("Spotykach serial port did not appear")
        note_session()
        return cls(port, timeout=timeout)

    # -- framing --

    def _read_frames(self, deadline):
        frames = []
        while time.monotonic() < deadline:
            chunk = self.port.read(min(0.2, max(0.0, deadline - time.monotonic())))
            if not chunk:
                continue
            self.buffer += chunk
            parsed, self.buffer = parse_frames(self.buffer)
            frames.extend(parsed)
            if parsed:
                break
        return frames

    def request(self, cmd, payload=b"", timeout=None):
        """Send one request, return the reply payload (status byte first)."""
        self.seq = (self.seq + 1) & 0xFF
        self.port.write(build_frame(self.seq, cmd, payload))
        deadline = time.monotonic() + (timeout or self.timeout)
        while time.monotonic() < deadline:
            for frame_type, seq, payload_reply in self._read_frames(deadline):
                if frame_type == 0x80:  # frame error, never a real reply
                    raise DeviceError(payload_reply[0] if payload_reply else 1,
                                      reply=payload_reply,
                                      message="Spotykach rejected the request frame")
                if frame_type != (cmd | RESPONSE_FLAG) or seq != self.seq:
                    continue
                if not payload_reply or payload_reply[0] != 0:
                    status = payload_reply[0] if payload_reply else 1
                    raise DeviceError(status, reply=payload_reply)
                return payload_reply
        raise TransferTimeout(f"no reply to command 0x{cmd:02x}")

    # -- commands --

    def hello(self):
        payload = self.request(CMD["hello"], timeout=10)
        firmware_length = payload[34] if len(payload) > 34 else 0
        info = DeviceInfo(
            proto_major=payload[1], proto_minor=payload[2],
            tapes=payload[3], slots=payload[4],
            tape_names=payload[5:11].decode("ascii", "replace"),
            max_chunk=struct.unpack("<I", payload[14:18])[0],
            max_frames=struct.unpack("<I", payload[18:22])[0],
            max_cues=struct.unpack("<H", payload[22:24])[0],
            total_kib=struct.unpack("<I", payload[26:30])[0],
            free_kib=struct.unpack("<I", payload[30:34])[0],
            firmware=payload[35:35 + firmware_length].decode("ascii", "replace"),
        )
        if info.proto_major != PROTO_MAJOR:
            raise DeviceError(
                4, message=(f"Spotykach speaks transfer protocol "
                            f"{info.proto_major}.{info.proto_minor}; this tool "
                            f"supports {PROTO_MAJOR}.x"))
        self.info = info
        return info

    def list_slots(self):
        payload = self.request(CMD["list"], timeout=15)
        slots, offset = [], 2
        for _ in range(payload[1]):
            name_length = payload[offset + 3]
            slots.append(SlotInfo(
                tape=chr(payload[offset]),
                slot=payload[offset + 1],
                flags=payload[offset + 2],
                file_size=struct.unpack("<I", payload[offset + 4:offset + 8])[0],
                frames=struct.unpack("<I", payload[offset + 8:offset + 12])[0],
                sample_rate=struct.unpack("<I", payload[offset + 12:offset + 16])[0],
                cues=struct.unpack("<H", payload[offset + 16:offset + 18])[0],
                channels=payload[offset + 18],
                bits=payload[offset + 19],
                name=payload[offset + 20:offset + 20 + name_length].decode("ascii", "replace"),
            ))
            offset += 20 + name_length
        return slots

    def upload(self, tape, slot, data, progress=None):
        """Write WAV bytes into a slot; the old sample survives a failed upload."""
        if self.info is None:
            self.hello()
        problems = check_uploadable(data, self.info)
        if problems:
            raise ValueError("Spotykach can't load this file: " + " ".join(problems))

        begin = struct.pack("<BBHII", tape, slot, 0, len(data), zlib.crc32(data))
        self.request(CMD["upload_begin"], begin, timeout=10)
        try:
            for offset in range(0, len(data), self.info.max_chunk):
                chunk = data[offset:offset + self.info.max_chunk]
                self._send_chunk(offset, chunk)
                if progress:
                    progress(min(offset + len(chunk), len(data)) / len(data))
            self.request(CMD["upload_commit"], timeout=10)
        except Exception:
            try:
                self.request(CMD["upload_abort"])
            except Exception:
                pass
            raise
        return len(data)

    def _send_chunk(self, offset, chunk):
        payload = struct.pack("<I", offset) + chunk
        for attempt in range(1, MAX_UPLOAD_RETRIES + 1):
            try:
                self.request(CMD["upload_data"], payload, timeout=UPLOAD_DATA_TIMEOUT)
                return
            except (DeviceError, TransferTimeout) as error:
                device_offset = None
                if isinstance(error, DeviceError) and error.reply and len(error.reply) >= 8:
                    device_offset = struct.unpack("<I", error.reply[4:8])[0]
                if device_offset == offset + len(chunk):
                    return  # written; only the reply was lost
                retriable = (isinstance(error, TransferTimeout)
                             or (isinstance(error, DeviceError) and error.status in (1, 11)))
                if not retriable or attempt == MAX_UPLOAD_RETRIES:
                    raise
                time.sleep(DEVICE_QUIET)
                self.buffer = b""

    def _read_chunk(self, offset, wanted):
        """One read, asked again when the deck's reply was dropped.

        A read carries its own offset, so re-asking for the same bytes is
        safe. The deck drops a reply now and then on this link (the upload
        path retries them too), and without a retry here a single lost reply
        during the post-write read-back fails a job whose write committed.
        """
        args = struct.pack("<II", offset, wanted)
        for attempt in range(1, MAX_READ_RETRIES + 1):
            try:
                return self.request(CMD["download_read"], args,
                                    timeout=self.timeout)
            except (DeviceError, TransferTimeout) as error:
                if not _retriable(error, (1,)) or attempt == MAX_READ_RETRIES:
                    raise
                time.sleep(DEVICE_QUIET)
                self.buffer = b""

    def _close_quietly(self):
        try:
            self.request(CMD["download_close"])
        except Exception:
            pass

    def download(self, tape, slot):
        """The slot's bytes, byte-exact (reads are sector aligned)."""
        args = bytes([tape, slot, 0, 0])
        opened = None
        for attempt in range(1, MAX_OPEN_RETRIES + 1):
            try:
                opened = self.request(CMD["download_open"], args,
                                      timeout=self.timeout)
                break
            except (DeviceError, TransferTimeout) as error:
                # Status 3 means an earlier open's handle is still open (a
                # lost reply left it that way); status 1 is a corrupted frame.
                if not _retriable(error, (1, 3)) or attempt == MAX_OPEN_RETRIES:
                    raise
                self._close_quietly()
                time.sleep(DEVICE_QUIET)
                self.buffer = b""
        assert opened is not None
        size = struct.unpack("<I", opened[4:8])[0]
        out = bytearray()
        try:
            while len(out) < size:
                wanted = min(self.info.max_chunk if self.info else 4096,
                             size - len(out))
                reply = self._read_chunk(len(out), wanted)
                out += reply[4:4 + wanted]
        finally:
            self._close_quietly()
        return bytes(out)

    def remove(self, tape, slot):
        """Erase the sample in a slot."""
        self.request(CMD["remove"], bytes([tape, slot, 0, 0]), timeout=15)

    def close(self):
        try:
            self.request(CMD["exit"], timeout=1.0)
        except Exception:
            pass
        self.port.close()
        note_session()

    def __enter__(self):
        self.hello()
        return self

    def __exit__(self, *exc):
        self.close()
        return False


# --- WAV checks -----------------------------------------------------------


def inspect_wav(data):
    """Format fields of a RIFF/WAVE byte string, or None if it isn't one."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    info = {"format": 0, "channels": 0, "sample_rate": 0, "bits": 0,
            "data_offset": -1, "data_size": 0, "frames": 0}
    offset = 12
    while offset + 8 <= len(data):
        chunk_id = data[offset:offset + 4]
        chunk_size = struct.unpack("<I", data[offset + 4:offset + 8])[0]
        body = offset + 8
        if chunk_id == b"fmt " and chunk_size >= 16:
            (info["format"], info["channels"], info["sample_rate"]) = struct.unpack(
                "<HHI", data[body:body + 8])
            info["bits"] = struct.unpack("<H", data[body + 14:body + 16])[0]
            if info["format"] == 0xFFFE:  # WAVE_FORMAT_EXTENSIBLE: real tag at +24
                info["format"] = struct.unpack("<H", data[body + 24:body + 26])[0]
        elif chunk_id == b"data":
            info["data_offset"] = body
            info["data_size"] = min(chunk_size, len(data) - body)
        offset = body + chunk_size + (chunk_size & 1)
    block = max(info["channels"] * (info["bits"] // 8), 1)
    info["frames"] = info["data_size"] // block
    return info


def check_uploadable(data, info):
    """Why the device would refuse this file, as a list of sentences."""
    problems = []
    wav = inspect_wav(data)
    if wav is None:
        return ["it isn't a RIFF/WAVE file."]
    for key, wanted in (("sample_rate", DEVICE_FORMAT["sample_rate"]),
                        ("channels", DEVICE_FORMAT["channels"]),
                        ("bits", DEVICE_FORMAT["bits"]),
                        ("format", DEVICE_FORMAT["format"])):
        if wav[key] != wanted:
            problems.append(f"{key} is {wav[key]}, the device needs {wanted}.")
    if info and wav["frames"] > info.max_frames:
        problems.append(f"it holds {wav['frames']} frames, the deck takes "
                        f"{info.max_frames}.")
    return problems


__all__ = [
    "CMD", "DeviceError", "DeviceInfo", "DeviceNotFound", "SerialPort", "SkLink",
    "SlotInfo", "TransferDropped", "TransferTimeout", "WindowsSerialPort",
    "build_frame", "check_uploadable", "enter_transfer_mode",
    "enter_transfer_mode_windows", "find_midi_port", "find_serial_port",
    "inspect_wav", "open_serial", "parse_frames", "parse_sysex_reply",
]
