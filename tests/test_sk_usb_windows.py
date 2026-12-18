#!/usr/bin/env python3
"""The Windows USB transport: port lookup, the mode switch, error mapping.

No Spotykach is needed. The switch runs against a fake MIDI session, the COM
port choice against a made-up registry, and on Windows the real registry and
winmm are only read, never opened or sent to.

Run: python -m unittest tests.test_sk_usb_windows -v
"""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import sk_usb           # noqa: E402
import sk_usb_windows   # noqa: E402  (imports on any system; calls need Windows)


class FakeSession:
    """MidiSession's shape: a scripted reply, a port that may go away."""

    def __init__(self, replies=(), gone_after=None):
        self.replies = list(replies)
        self.sent = []
        self.closed = 0
        self.reads = 0
        self.gone_after = gone_after

    def send(self, data):
        self.sent.append(bytes(data))

    def read(self, seconds):
        self.reads += 1
        return self.replies.pop(0) if self.replies else b""

    def present(self):
        return self.gone_after is None or self.reads < self.gone_after

    def close(self):
        self.closed += 1


REPLY_OK = sk_usb.SYSEX_REPLY_PREFIX + bytes([0, 0xF7])


class TestWindowsSwitch(unittest.TestCase):
    def switch(self, session, waits=(0.3, 0.3)):
        with mock.patch.object(sk_usb, "find_serial_port", return_value=None):
            return sk_usb.enter_transfer_mode_windows(lambda: session, waits=waits)

    def test_an_ok_reply_switches_and_closes_the_midi_ports_at_once(self):
        session = FakeSession([b"", REPLY_OK])
        self.assertEqual(self.switch(session), 0)
        self.assertEqual(session.sent, [sk_usb.SYSEX_ENTER])
        self.assertGreaterEqual(session.closed, 1)

    def test_a_port_that_goes_counts_as_switched(self):
        # The reply is sometimes lost when the MIDI port leaves first.
        session = FakeSession(gone_after=2)
        self.assertEqual(self.switch(session), 0)
        self.assertEqual(len(session.sent), 1)

    def test_no_answer_sends_once_more_then_times_out(self):
        session = FakeSession()
        with self.assertRaises(sk_usb.TransferTimeout):
            self.switch(session, waits=(0.05, 0.05))
        self.assertEqual(session.sent, [sk_usb.SYSEX_ENTER] * 2)
        self.assertGreaterEqual(session.closed, 1)

    def test_a_refusal_names_the_reason(self):
        busy = sk_usb.SYSEX_REPLY_PREFIX + bytes([2, 0xF7])
        with self.assertRaises(sk_usb.DeviceError) as caught:
            self.switch(FakeSession([busy]))
        self.assertIn("no SD card", str(caught.exception))

    def test_no_midi_port_is_device_not_found(self):
        def missing():
            raise LookupError("spotykach")
        with self.assertRaises(sk_usb.DeviceNotFound) as caught:
            sk_usb.enter_transfer_mode_windows(missing, port_wait=0.0)
        self.assertIn("rear USB-C", str(caught.exception))

    def test_a_missing_port_is_waited_for(self):
        session = FakeSession([REPLY_OK])
        calls = []

        def appears():
            calls.append(1)
            if len(calls) < 3:
                raise LookupError("spotykach")
            return session

        with mock.patch.object(sk_usb, "find_serial_port", return_value=None), \
             mock.patch.object(sk_usb, "midi_wait",
                               return_value=sk_usb.MIDI_WAIT), \
             mock.patch.object(sk_usb.time, "sleep"):
            self.assertEqual(sk_usb.enter_transfer_mode_windows(appears), 0)
        self.assertEqual(len(calls), 3)
        self.assertEqual(session.sent, [sk_usb.SYSEX_ENTER])

    def test_a_missing_port_fails_at_once_without_a_recent_session(self):
        looks = []

        def missing():
            looks.append(1)
            raise LookupError("spotykach")

        with mock.patch.object(sk_usb, "midi_wait", return_value=0.0), \
             mock.patch.object(sk_usb.time, "sleep") as sleep:
            with self.assertRaises(sk_usb.DeviceNotFound):
                sk_usb.enter_transfer_mode_windows(missing)
        self.assertEqual(len(looks), 1)
        sleep.assert_not_called()

    def test_a_port_held_by_another_program_says_so(self):
        def held():
            raise sk_usb_windows.MidiError(sk_usb_windows.MMSYSERR_ALLOCATED,
                                           "open", "Spotykach")
        with self.assertRaises(sk_usb.DeviceNotFound) as caught:
            sk_usb.enter_transfer_mode_windows(held)
        self.assertIn("another program", str(caught.exception))

    def test_the_reply_waits_match_usb_transfer(self):
        self.assertEqual(sk_usb.ENTER_REPLY_WAITS, (2.0, 3.0))


class TestPortChoice(unittest.TestCase):
    NAMES = {r"VID_0483&PID_5740\A": "COM14",
             r"VID_0483&PID_5740\B": "COM5",
             r"VID_0483&PID_5740\C": "COM16"}

    def test_only_ports_that_exist_now_lowest_first(self):
        self.assertEqual(sk_usb_windows.present_ports(self.NAMES, {"COM14", "COM5"}),
                         ["COM5", "COM14"])

    def test_an_entry_in_midi_mode_is_not_a_port(self):
        self.assertEqual(sk_usb_windows.present_ports(self.NAMES, set()), [])

    def test_com10_and_up_open_by_device_path(self):
        self.assertEqual(sk_usb_windows.device_path("COM14"), "\\\\.\\COM14")
        self.assertEqual(sk_usb_windows.device_path("\\\\.\\COM3"), "\\\\.\\COM3")

    def test_find_named_matches_a_numbered_duplicate(self):
        ports = [(0, "loopMIDI Port"), (3, "2- Spotykach")]
        self.assertEqual(sk_usb_windows.find_named(ports, "spotykach"), (3, "2- Spotykach"))
        self.assertIsNone(sk_usb_windows.find_named(ports[:1], "spotykach"))


class FakeWinPort:
    def __init__(self, error):
        self.error = error

    def write(self, data):
        raise self.error

    def read(self, seconds):
        raise self.error

    def close(self):
        pass


class TestErrorMapping(unittest.TestCase):
    """A COM port whose device left reads as a drop, like EIO on Linux."""

    def port(self, error):
        port = sk_usb.WindowsSerialPort.__new__(sk_usb.WindowsSerialPort)
        port.path = "COM5"
        port._port = FakeWinPort(error)
        return port

    def windows_error(self, code):
        error = OSError(f"winerror {code}")
        error.dropped = code in sk_usb_windows.DROP_ERRORS
        return error

    def test_a_vanished_device_is_a_drop_on_read_and_write(self):
        for code in (sk_usb_windows.ERROR_GEN_FAILURE,
                     sk_usb_windows.ERROR_DEVICE_NOT_CONNECTED,
                     sk_usb_windows.ERROR_ACCESS_DENIED):
            port = self.port(self.windows_error(code))
            with self.subTest(code=code):
                with self.assertRaises(sk_usb.TransferDropped):
                    port.write(b"x")
                with self.assertRaises(sk_usb.TransferDropped):
                    port.read(0.1)

    def test_another_error_stays_itself(self):
        port = self.port(self.windows_error(87))
        with self.assertRaises(OSError) as caught:
            port.write(b"x")
        self.assertNotIsInstance(caught.exception, sk_usb.TransferDropped)

    def test_a_port_that_stops_taking_bytes_times_out(self):
        with self.assertRaises(sk_usb.TransferTimeout):
            self.port(TimeoutError("stalled")).write(b"x")

    def test_a_link_opens_a_name_and_keeps_a_port_object(self):
        fake = FakeWinPort(OSError("unused"))
        self.assertIs(sk_usb.SkLink(fake).port, fake)
        with mock.patch.object(sk_usb, "open_serial", return_value=fake) as opened:
            sk_usb.SkLink("COM5")
        opened.assert_called_once_with("COM5")


@unittest.skipUnless(os.name == "nt", "the registry and winmm are Windows")
class TestThisMachine(unittest.TestCase):
    """Read-only calls against the real system: they must answer, not raise."""

    def test_usb_is_supported_on_windows(self):
        self.assertTrue(sk_usb.SUPPORTED)

    def test_the_lookups_answer(self):
        started = time.monotonic()
        port = sk_usb.find_serial_port(wait=0.0)
        midi = sk_usb.find_midi_port()
        self.assertTrue(port is None or port.upper().startswith("COM"))
        self.assertTrue(midi is None or "spotykach" in midi.lower())
        # /status runs these every 20 s.
        self.assertLess(time.monotonic() - started, 2.0)

    def test_midi_listing_returns_names(self):
        for _, name in sk_usb_windows.midi_outputs() + sk_usb_windows.midi_inputs():
            self.assertIsInstance(name, str)

    def test_an_override_names_a_com_port(self):
        with mock.patch.dict(os.environ, {"SPOTTY_USB_PORT": "COM250"}):
            self.assertIsNone(sk_usb.find_serial_port())


if __name__ == "__main__":
    unittest.main(verbosity=2)
