#!/usr/bin/env python3
"""The USB transfer protocol on the host side: framing, reads, retries.

No Spotykach is needed. A fake serial port parses the request frames the link
writes and answers with reply frames built by the module itself; it can drop a
reply on purpose, which is what the deck does now and then on a real link.

Run: python3 -m unittest tests.test_sk_usb -v
"""

import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import sk_usb  # noqa: E402


class FakePort:
    """A serial port that speaks the deck's framed protocol.

    ``drop_replies`` maps a command number to how many of its replies to
    swallow, imitating a reply the host never sees. ``reply_status`` maps a
    command number to a non-zero status the deck would send back.
    """

    def __init__(self, data=b"", drop_replies=None, reply_status=None):
        self.data = bytes(data)
        self.drop_replies = dict(drop_replies or {})
        self.reply_status = dict(reply_status or {})
        self.requests = []          # (cmd, seq, payload) in order
        self.pending = b""          # bytes to hand back to the link
        self.incoming = bytearray()  # partial request frame from the link

    def write(self, raw):
        self.incoming += raw
        frames, rest = sk_usb.parse_frames(bytes(self.incoming))
        self.incoming = bytearray(rest)
        for frame_type, seq, payload in frames:
            self.requests.append((frame_type, seq, payload))
            reply = self._reply(frame_type, payload)
            if reply is not None:
                self.pending += reply

    def _reply(self, cmd, payload):
        if self.drop_replies.get(cmd, 0) > 0:
            self.drop_replies[cmd] -= 1
            return None
        value = self.reply_status.get(cmd, 0)
        if isinstance(value, list):
            status = value.pop(0) if value else 0
        else:
            status = value
        body = bytes([status, 0, 0, 0])
        if status:
            return sk_usb.build_frame(self._seq_for(cmd), cmd | 0x80, body)
        if cmd == sk_usb.CMD["download_open"]:
            body = bytes([0, 0, 0, 0]) + struct.pack("<I", len(self.data))
        elif cmd == sk_usb.CMD["download_read"]:
            offset, wanted = struct.unpack("<II", payload[:8])
            body = bytes([0, 0, 0, 0]) + self.data[offset:offset + wanted]
        return sk_usb.build_frame(self._seq_for(cmd), cmd | 0x80, body)

    def _seq_for(self, cmd):
        # The link's next seq is the one the request it just wrote carried.
        return self.requests[-1][1]

    def read(self, seconds):
        data, self.pending = self.pending, b""
        return data

    def close(self):
        pass


def payload_bytes():
    return bytes((i * 7 + 3) & 0xFF for i in range(4096 * 2 + 123))


class TestDownloadReadRetry(unittest.TestCase):
    """A lost read reply must not fail a read that is safe to ask again."""

    def setUp(self):
        self.link_timeout = 0.05
        self.data = payload_bytes()

    def link(self, port):
        return sk_usb.SkLink(port, timeout=self.link_timeout)

    def test_one_lost_read_reply_is_retried_at_the_same_offset(self):
        port = FakePort(self.data)
        # Drop the SECOND read attempt, not the first: a retry policy that only
        # helps the opening request would pass a first-reply drop and miss this.
        reads = {"seen": 0}
        original = port._reply

        def reply(cmd, payload):
            if cmd == sk_usb.CMD["download_read"]:
                reads["seen"] += 1
                if reads["seen"] == 2:
                    return None
            return original(cmd, payload)

        port._reply = reply
        with mock.patch("sk_usb.time.sleep"):
            back = self.link(port).download(0, 0)
        self.assertEqual(back, self.data)
        self.assertEqual(reads["seen"], 4)
        offsets = [struct.unpack("<II", p[:8])[0]
                   for cmd, _seq, p in port.requests
                   if cmd == sk_usb.CMD["download_read"]]
        self.assertEqual(offsets, [0, 4096, 4096, 8192])
        self.assertIn(sk_usb.CMD["download_close"], [r[0] for r in port.requests])

    def test_a_permanently_lost_read_reply_raises_after_the_retry_budget(self):
        port = FakePort(self.data, drop_replies={sk_usb.CMD["download_read"]: 99})
        with mock.patch("sk_usb.time.sleep"):
            with self.assertRaises(sk_usb.TransferTimeout) as caught:
                self.link(port).download(0, 0)
        self.assertIn("0x21", str(caught.exception))
        reads = [r for r in port.requests if r[0] == sk_usb.CMD["download_read"]]
        self.assertEqual(len(reads), sk_usb.MAX_READ_RETRIES)

    def test_a_reply_first_dropped_corrupted_frame_is_retried(self):
        port = FakePort(self.data)
        reads = {"seen": 0}
        original = port._reply

        def reply(cmd, payload):
            if cmd == sk_usb.CMD["download_read"]:
                reads["seen"] += 1
                if reads["seen"] == 1:
                    port.reply_status[cmd] = 1
                    try:
                        return original(cmd, payload)
                    finally:
                        port.reply_status.pop(cmd, None)
            return original(cmd, payload)

        port._reply = reply
        with mock.patch("sk_usb.time.sleep"):
            back = self.link(port).download(0, 0)
        self.assertEqual(back, self.data)
        self.assertEqual(reads["seen"], 4)

    def test_a_device_error_status_is_not_retried(self):
        port = FakePort(self.data,
                        reply_status={sk_usb.CMD["download_read"]: 6})
        with mock.patch("sk_usb.time.sleep") as slept:
            with self.assertRaises(sk_usb.DeviceError) as caught:
                self.link(port).download(0, 0)
        self.assertEqual(caught.exception.status, 6)
        reads = [r for r in port.requests if r[0] == sk_usb.CMD["download_read"]]
        self.assertEqual(len(reads), 1)
        slept.assert_not_called()


class TestDownloadOpenRetry(unittest.TestCase):
    """A lost or busy open reply is cleared with a close, then asked again.

    Probed on firmware 1.4.1: a second download_open without a close answers
    status 3 (busy), download_close is OK even with nothing open, and an open
    right after that close answers OK.
    """

    def setUp(self):
        self.link_timeout = 0.05
        self.data = payload_bytes()
        self.open = sk_usb.CMD["download_open"]
        self.close = sk_usb.CMD["download_close"]

    def link(self, port):
        return sk_usb.SkLink(port, timeout=self.link_timeout)

    def commands(self, port):
        return [r[0] for r in port.requests]

    def test_a_lost_open_reply_closes_then_retries_and_downloads(self):
        port = FakePort(self.data, drop_replies={self.open: 1})
        with mock.patch("sk_usb.time.sleep"):
            back = self.link(port).download(0, 0)
        self.assertEqual(back, self.data)
        cmds = self.commands(port)
        self.assertEqual(cmds[:3], [self.open, self.close, self.open])
        self.assertEqual(cmds.count(self.open), 2)
        self.assertEqual(cmds[-1], self.close)

    def test_a_busy_open_reply_is_cleared_by_close_and_retried(self):
        port = FakePort(self.data, reply_status={self.open: [3]})
        with mock.patch("sk_usb.time.sleep") as slept:
            back = self.link(port).download(0, 0)
        self.assertEqual(back, self.data)
        cmds = self.commands(port)
        self.assertEqual(cmds[:3], [self.open, self.close, self.open])
        self.assertTrue(slept.called)

    def test_a_permanently_lost_open_reply_raises_after_the_retry_budget(self):
        port = FakePort(self.data, drop_replies={self.open: 99})
        with mock.patch("sk_usb.time.sleep"):
            with self.assertRaises(sk_usb.TransferTimeout) as caught:
                self.link(port).download(0, 0)
        self.assertIn("0x20", str(caught.exception))
        cmds = self.commands(port)
        self.assertEqual(cmds.count(self.open), sk_usb.MAX_OPEN_RETRIES)
        self.assertEqual(cmds.count(self.close), sk_usb.MAX_OPEN_RETRIES - 1)
        self.assertEqual(cmds.count(sk_usb.CMD["download_read"]), 0)

    def test_an_empty_slot_is_not_retried(self):
        port = FakePort(self.data,
                        reply_status={sk_usb.CMD["download_open"]: 7})
        with mock.patch("sk_usb.time.sleep") as slept:
            with self.assertRaises(sk_usb.DeviceError) as caught:
                self.link(port).download(0, 0)
        self.assertEqual(caught.exception.status, 7)
        opens = [r for r in port.requests if r[0] == sk_usb.CMD["download_open"]]
        self.assertEqual(len(opens), 1)
        slept.assert_not_called()


class TestFraming(unittest.TestCase):
    def test_read_available_returns_a_complete_reply(self):
        port = FakePort(payload_bytes()[:32])
        port.pending = sk_usb.build_frame(7, sk_usb.CMD["download_read"] | 0x80,
                                          bytes([0, 0, 0, 0]) + b"abc")
        frames, rest = sk_usb.parse_frames(port.read(0.1))
        self.assertEqual(rest, b"")
        self.assertEqual(frames, [(sk_usb.CMD["download_read"] | 0x80, 7,
                                  bytes([0, 0, 0, 0]) + b"abc")])


class TestMidiPortReappears(unittest.TestCase):
    """The deck re-enumerates after leaving transfer mode.

    Kernel log during a three-job burst: the disconnect lands at :53.0, the
    MIDI function binds at :54, so for about a second neither the MIDI port
    nor the serial port exists. A queued job that took the lock right behind
    the previous one looked once and failed with "no Spotykach USB MIDI port".
    """

    def test_find_midi_port_waits_for_a_port_that_reappears(self):
        answers = [None, None, "hw:1,0,0"]
        with mock.patch.object(sk_usb, "_find_midi_port_now",
                               side_effect=lambda: answers.pop(0)), \
             mock.patch.object(sk_usb.time, "sleep") as sleep:
            port = sk_usb.find_midi_port(wait=1.0)
        self.assertEqual(port, "hw:1,0,0")
        self.assertEqual(sleep.call_count, 2)

    def test_find_midi_port_gives_up_after_the_wait(self):
        now = [0.0]
        with mock.patch.object(sk_usb, "_find_midi_port_now",
                               return_value=None) as now_look, \
             mock.patch.object(sk_usb.time, "monotonic",
                               side_effect=lambda: now[0]), \
             mock.patch.object(sk_usb.time, "sleep") as sleep:
            sleep.side_effect = lambda seconds: now.__setitem__(0, now[0] + seconds)
            self.assertIsNone(sk_usb.find_midi_port(wait=0.3))
        self.assertGreater(now_look.call_count, 1)

    def test_find_midi_port_with_no_wait_looks_exactly_once(self):
        with mock.patch.object(sk_usb, "_find_midi_port_now",
                               return_value=None) as now_look:
            self.assertIsNone(sk_usb.find_midi_port())
        self.assertEqual(now_look.call_count, 1)

    @unittest.skipIf(os.name == "nt", "the amidi path is Linux-only; "
                     "the Windows wait is covered in test_sk_usb_windows")
    def test_enter_transfer_mode_waits_for_the_port_instead_of_failing(self):
        answers = [None, None, "hw:1,0,0"]
        reader = mock.MagicMock()
        present = lambda: answers.pop(0) if answers else "hw:1,0,0"
        with mock.patch.object(sk_usb, "_find_midi_port_now", side_effect=present), \
             mock.patch.object(sk_usb.shutil, "which", return_value="/usr/bin/amidi"), \
             mock.patch.object(sk_usb.subprocess, "Popen", return_value=reader), \
             mock.patch.object(sk_usb.subprocess, "run"), \
             mock.patch.object(sk_usb, "find_serial_port",
                               return_value="/dev/ttyACM0"), \
             mock.patch.object(sk_usb, "midi_wait",
                               return_value=sk_usb.MIDI_WAIT), \
             mock.patch.object(sk_usb.time, "sleep"):
            status = sk_usb.enter_transfer_mode()
        self.assertEqual(status, 0)
        self.assertEqual(answers, [])


class TestMidiWaitNeedsARecentSession(unittest.TestCase):
    """Only a job behind a USB session waits for the port to come back.

    Without this every card-only send waited MIDI_WAIT for a deck that was
    never connected before it fell back to the card.
    """

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        # A folder that does not exist yet, as on a first run.
        self.home = Path(folder.name) / "spottytube"
        patch = mock.patch.dict(os.environ, {
            "SPOTTYTUBE_SETTINGS": str(self.home / "settings.json")})
        patch.start()
        self.addCleanup(patch.stop)

    def age(self, seconds):
        then = time.time() - seconds
        os.utime(self.home / "usb-session", (then, then))

    def test_no_session_yet_means_no_wait(self):
        self.assertEqual(sk_usb.midi_wait(), 0.0)

    def test_a_session_that_just_closed_means_the_full_wait(self):
        sk_usb.SkLink(FakePort(), timeout=0.05).close()
        self.assertEqual(sk_usb.midi_wait(), sk_usb.MIDI_WAIT)

    def test_opening_the_deck_counts_as_a_session(self):
        with mock.patch.object(sk_usb, "find_serial_port", return_value="COM9"), \
             mock.patch.object(sk_usb, "open_serial", return_value=FakePort()):
            sk_usb.SkLink.open()
        self.assertEqual(sk_usb.midi_wait(), sk_usb.MIDI_WAIT)

    def test_an_old_session_means_no_wait(self):
        sk_usb.note_session()
        self.age(sk_usb.SESSION_RECENT + 1)
        self.assertEqual(sk_usb.midi_wait(), 0.0)

    def test_a_clock_set_back_does_not_keep_the_wait_on(self):
        sk_usb.note_session()
        self.age(-3600)
        self.assertEqual(sk_usb.midi_wait(), 0.0)

    def test_a_folder_that_cannot_be_written_is_not_an_error(self):
        self.home.write_text("a file where the folder should be")
        sk_usb.note_session()
        self.assertEqual(sk_usb.midi_wait(), 0.0)


if __name__ == "__main__":
    unittest.main()
