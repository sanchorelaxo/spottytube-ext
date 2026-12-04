#!/usr/bin/env python3
"""Tests for beat-aware sample slicing (tools/beat_slice.py).

The parser and the aubio invocation are unit-tested against a fake aubio
script, so aubio's own detection algorithm (upstream's contract) is never
re-tested here -- only our parsing and error routing are.

Run: python3 -m unittest tests.test_beat_slice -v
"""

import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))  # beat_slice imports wav_builder flat


def _load(name, filename=None):
    """Load a tools/ module by path, the way the sibling test modules do."""
    spec = importlib.util.spec_from_file_location(
        name, TOOLS / (filename or f"{name}.py"))
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


from tests import fakebin  # noqa: E402
from tests.test_sample_tool import wav  # noqa: E402  (shared float-WAV fixture)


class TestParseBeats(unittest.TestCase):
    def test_parse_beats_sorts_dedupes_and_drops_junk(self):
        bs = _load("beat_slice")
        self.assertEqual(
            bs.parse_beats("0.5\n1.25\n0.5\n\nbpm: 120\nnot-a-number\n2.0\n"),
            [0.5, 1.25, 2.0])

    def test_parse_beats_empty_output(self):
        bs = _load("beat_slice")
        self.assertEqual(bs.parse_beats(""), [])


class TestDetectBeats(unittest.TestCase):
    """The subprocess + parse path, driven by a fake aubio script.

    aubio's own algorithm is upstream's contract; what is ours is the argv we
    pass, the parsing of its stdout, and how we fail when it is missing or
    exits nonzero.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bs = _load("beat_slice")
        # The fake ignores its args, so any existing path stands in for a WAV.
        self.src = self.root / "src.WAV"
        self.src.write_bytes(b"RIFF0000WAVEfmt ")

    def _fake(self, body):
        return fakebin.write(self.root, "fake_aubio", body)

    def test_detect_beats_runs_binary_and_parses_stdout(self):
        fake = self._fake("print('0.5\\n1.0\\n1.5\\n2.0')")
        self.assertEqual(
            self.bs.detect_beats(self.src, binary=str(fake)),
            [0.5, 1.0, 1.5, 2.0])

    def test_nonzero_exit_raises_naming_aubio_failure(self):
        fake = self._fake("import sys\nsys.stderr.write('boom\\n')\nsys.exit(1)")
        with self.assertRaises(RuntimeError) as ctx:
            self.bs.detect_beats(self.src, binary=str(fake))
        self.assertIn("boom", str(ctx.exception))
        # aubio ran and failed: a real error, not "the tool is not installed".
        self.assertNotIsInstance(ctx.exception, self.bs.AubioMissing)

    def test_missing_binary_raises_a_distinct_aubio_missing(self):
        # aubio is optional and the slice box ships on, so the caller has to
        # tell "not installed" (degrade through slice_no_bpm) apart from
        # "aubio failed" (an error). AubioMissing stays a RuntimeError: that is
        # the type the CLI and the bridge turn into one clean stderr line.
        with mock.patch.object(self.bs, "aubio_binary", return_value=None), \
                mock.patch.object(self.bs, "aubiotrack_binary", return_value=None):
            with self.assertRaises(self.bs.AubioMissing) as ctx:
                self.bs.detect_beats(self.src)
        self.assertTrue(issubclass(self.bs.AubioMissing, RuntimeError))
        self.assertIn("aubio", str(ctx.exception))
        self.assertEqual(str(ctx.exception), self.bs.AUBIO_MISSING_MESSAGE)
        if os.name != "nt":   # Windows has no aubio package to name
            self.assertIn("aubio-tools", str(ctx.exception))
        else:                 # the installer fetches it there
            self.assertIn("install-windows.cmd", str(ctx.exception))


class TestAubiotrackFallback(unittest.TestCase):
    """Without the ``aubio`` command, ``aubiotrack`` reads a 16-bit copy.

    aubio's Windows build refuses float WAV ("AudioFormat should be 1"), so
    the fake refuses it too: the test passes only if ffmpeg really made a PCM
    copy. Real ffmpeg, as in TestReslice.
    """

    FAKE = (
        "import sys\n"
        "path = sys.argv[sys.argv.index('-i') + 1]\n"
        "data = open(path, 'rb').read()\n"
        "if int.from_bytes(data[20:22], 'little') != 1:\n"
        "    sys.stderr.write('AudioFormat should be 1\\n')\n"
        "    sys.exit(1)\n"
        "print('0.5\\n1.0\\n1.5\\n2.0')\n")

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bs = _load("beat_slice")
        self.src = self.root / "src.WAV"
        self.src.write_bytes(wav(1, seconds=1.0))   # plain float, as shipped

    def detect(self, body):
        fake = fakebin.write(self.root, "fake_aubiotrack", body)
        with mock.patch.object(self.bs, "aubio_binary", return_value=None), \
                mock.patch.object(self.bs, "aubiotrack_binary",
                                  return_value=str(fake)):
            return self.bs.detect_beats(self.src)

    def test_fallback_hands_aubiotrack_a_pcm_copy_and_parses_its_beats(self):
        self.assertEqual(self.detect(self.FAKE), [0.5, 1.0, 1.5, 2.0])

    def test_fallback_leaves_no_copy_behind(self):
        self.detect(self.FAKE)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()
                                if p.suffix.lower() == ".wav"), ["src.WAV"])

    def test_aubiotrack_failure_is_an_error_not_missing(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.detect("import sys\nsys.stderr.write('boom\\n')\nsys.exit(1)")
        self.assertNotIsInstance(ctx.exception, self.bs.AubioMissing)
        self.assertIn("aubiotrack failed", str(ctx.exception))
        self.assertIn("boom", str(ctx.exception))

    def test_aubio_command_wins_over_aubiotrack(self):
        aubio = fakebin.write(self.root, "fake_aubio", "print('7.0')")
        with mock.patch.object(self.bs, "aubio_binary", return_value=str(aubio)), \
                mock.patch.object(self.bs, "aubiotrack_binary",
                                  side_effect=AssertionError("not asked")):
            self.assertEqual(self.bs.detect_beats(self.src), [7.0])


class TestInstalledAubio(unittest.TestCase):
    """Where install-windows.cmd unpacks aubio, and that the lookup finds it."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bs = _load("beat_slice")

    def test_folder_is_the_supervisor_state_folder_plus_aubio(self):
        # The uninstaller deletes the state folder, so the aubio copy goes too.
        spec = importlib.util.spec_from_file_location(
            "supervisor_for_beat_test", HERE.parent / "bridge" / "supervisor.py")
        supervisor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(supervisor)
        for environ in ({"SPOTTYTUBE_STATE_DIR": str(self.root)},
                        {"LOCALAPPDATA": str(self.root)},
                        {"XDG_STATE_HOME": str(self.root)},
                        {}):
            with self.subTest(environ=environ):
                self.assertEqual(self.bs.installed_aubio_dir(environ),
                                 supervisor.state_dir(environ) / "aubio")

    def test_finds_the_installed_copy_when_path_has_none(self):
        folder = self.root / "aubio"
        folder.mkdir()
        exe = folder / ("aubiotrack.exe" if os.name == "nt" else "aubiotrack")
        exe.write_bytes(b"")
        with mock.patch.dict(os.environ, {"SPOTTYTUBE_STATE_DIR": str(self.root)}), \
                mock.patch.object(self.bs.shutil, "which", return_value=None):
            self.assertEqual(self.bs.aubiotrack_binary(), str(exe))

    def test_none_when_nothing_is_installed(self):
        with mock.patch.dict(os.environ, {"SPOTTYTUBE_STATE_DIR": str(self.root)}), \
                mock.patch.object(self.bs.shutil, "which", return_value=None):
            self.assertIsNone(self.bs.aubiotrack_binary())


class TestChooseBounds(unittest.TestCase):
    """The pure bounds picker: floor checks, hard vs padded, clamped edges."""

    def setUp(self):
        self.bs = _load("beat_slice")

    def test_under_four_beats_returns_none(self):
        self.assertIsNone(self.bs.choose_bounds([0.0, 1.0, 2.0], "hard", 0, 10.0))

    def test_span_under_half_second_returns_none(self):
        # 4 beats but squashed into 0.4 s
        self.assertIsNone(
            self.bs.choose_bounds([0.0, 0.1, 0.2, 0.4], "hard", 0, 10.0))

    def test_hard_cut_is_first_to_last_beat(self):
        self.assertEqual(
            self.bs.choose_bounds([0.5, 1.0, 1.5, 2.0], "hard", 0, 10.0),
            (0.5, 2.0))

    def test_padded_keeps_lead_in_and_tail(self):
        self.assertEqual(
            self.bs.choose_bounds([0.5, 1.0, 1.5, 2.0], "padded", 25, 10.0),
            (0.475, 2.025))

    def test_padded_clamps_to_file_bounds(self):
        self.assertEqual(
            self.bs.choose_bounds([0.01, 0.5, 1.0, 1.5], "padded", 25, 10.0),
            (0.0, 1.525))


class TestReslice(unittest.TestCase):
    """re-slice lays the kept span down as a fresh plain-float WAV.

    Real ffmpeg and real wav_builder: the point is that the cut bytes are
    WAVE_FORMAT_IEEE_FLOAT at the builder's rate, not that a mock was called.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bs = _load("beat_slice")

    def test_reslice_writes_plain_float_wav_of_requested_span(self):
        src = self.root / "src.WAV"
        src.write_bytes(wav(1, seconds=1.0))
        out = src.with_suffix(".beat.WAV")
        self.bs.reslice(src, out, 0.25, 0.75)
        header = out.read_bytes()[:44]
        # fmt tag 3 = WAVE_FORMAT_IEEE_FLOAT, stereo 48k, from wav_builder.
        self.assertEqual(int.from_bytes(header[20:22], "little"), 3)
        self.assertEqual(int.from_bytes(header[24:28], "little"), 48000)
        pcm = out.read_bytes()[44:]
        self.assertEqual(len(pcm), round(0.5 * 48000) * 4 * 2)

    def test_reslice_handles_a_start_just_above_zero(self):
        # A padded first beat a hair above its pad lands the seek bound in
        # (0, 1e-4), where str(float) renders scientific notation ("5e-05")
        # and ffmpeg rejects the time value. The cut must still happen.
        src = self.root / "src.WAV"
        src.write_bytes(wav(1, seconds=1.0))
        out = src.with_suffix(".beat.WAV")
        self.bs.reslice(src, out, 0.00005, 0.5)
        header = out.read_bytes()[:44]
        self.assertEqual(int.from_bytes(header[20:22], "little"), 3)
        self.assertEqual(int.from_bytes(header[24:28], "little"), 48000)
        pcm = out.read_bytes()[44:]
        self.assertGreater(len(pcm), 0)
        self.assertEqual(len(pcm) % 8, 0)          # whole stereo f32 frames

    def test_reslice_failure_raises_runtime_error(self):
        # The CLI/bridge error contract is RuntimeError -> one clean line on
        # stderr; CalledProcessError would escape main's except clause and
        # surface a raw traceback instead.
        out = self.root / "out.WAV"
        with self.assertRaises(RuntimeError):
            self.bs.reslice(self.root / "missing.WAV", out, 0.0, 1.0)


if __name__ == "__main__":
    unittest.main()
