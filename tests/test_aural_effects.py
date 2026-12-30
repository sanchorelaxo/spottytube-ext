#!/usr/bin/env python3
"""What each settings key actually does to the sound.

The unit tests prove the plumbing: that a filter was asked for, that a flag
reached the command line. They cannot tell you whether the sample that lands on
the tape lost its sub bass. This module closes that gap by falsifying the
pipeline against fixtures whose contents are known in advance: build a sample
from a source with a measured truth, measure the delivered WAV with ffmpeg, and
assert the audible consequence.

Two rules keep the assertions honest:

* Each setting is measured against a control built from the same range with the
  setting off. A level on its own says nothing; a level next to its control
  says what changed.
* No browser, no CDP. ``build_sample`` accepts a local file, so the real code
  path runs here -- real ffmpeg, real aubio, the same float WAV re-header that
  the deck receives.

A test that cannot fail is worse than no test, because it claims coverage. Every
class here was checked by breaking the line it covers and watching it go red:
dropping the resampler term, hardcoding the true-peak ceiling or the trim
threshold, forcing one loudnorm mode, letting arnndn fall back to afftdn,
shifting the accurate seek, and giving the dither term an integer output format.

The negative controls were falsified the other way round, by making the setting
do too much: trimming at -6 dB (which leaves a silent sample and is refused) and
at -30 dB (which shaves 0.10 s off a bed that never stops), giving afftdn a
highpass term (which then takes a stationary hum, and gains pink noise when the
term carries a volume), pointing the highpass at the top band, and raising
``beat_slice.MIN_BEATS`` above the grid aubio finds on a rubato solo.

Fixtures live in ``tests/fixtures/audio`` and are described by its manifest,
which ``tests/fixtures/audio/generate.py`` writes. Tests read the manifest and
never import the generator.

Run: python3 -m unittest tests.test_aural_effects -v
"""

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TOOLS = ROOT / "tools"
for entry in (str(TOOLS), str(ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from tests import audio_probe as probe  # noqa: E402

FIXTURES = HERE / "fixtures" / "audio"
MANIFEST = FIXTURES / "manifest.json"

# Nothing in this module is a beat-slicing test unless it says so, and an
# undeclared edge fade would measure its own fade instead of the setting under
# test. Both are on by default in the schema, so every build turns them off and
# the classes that want them turn them back on.
QUIET_BASE = {"slice_to_beat": False, "edge_fade": "off"}

# aubio is a separate download on Windows and the hosted runner does not carry
# it, so every assertion that reads the tracker skips rather than fails. The
# rest of the module still runs: the filters, the codec contract and the
# settings policy need ffmpeg only. A skip here means "unmeasured on this box",
# never "measured and fine".
NEEDS_AUBIO = unittest.skipUnless(
    shutil.which("aubio"),
    "aubio is not installed, so the beat tracker cannot be measured")


def _load(name, filename=None):
    """Load a tools/ module by path, the way the sibling test modules do."""
    spec = importlib.util.spec_from_file_location(
        name, TOOLS / (filename or f"{name}.py"))
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sample_tool = _load("sample_tool")
beat_slice = _load("beat_slice")


class AuralBase(unittest.TestCase):
    """Builds samples into a temp dir with one pinned settings file per build."""

    @classmethod
    def setUpClass(cls):
        if not MANIFEST.is_file():
            raise unittest.SkipTest(
                f"{MANIFEST} missing; run tests/fixtures/audio/generate.py")
        cls.fixtures = json.loads(MANIFEST.read_text(encoding="utf-8"))["fixtures"]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.writes = 0
        self.builds = 0
        patch = mock.patch.dict(os.environ, {"SPOTTYTUBE_SETTINGS": ""})
        patch.start()
        self.addCleanup(patch.stop)
        self.card = self._card()

    def _card(self):
        """A card tree, so the build never has to search for one."""
        root = self.tmp / "card"
        for letter in "BGPRTY":
            (root / "SK" / letter).mkdir(parents=True)
        probe.write_wav(root / "SK" / "B" / "1.WAV", [0.0] * 64, None, 48000)
        return root

    def settings(self, **overrides):
        """Write a fresh settings file and point the tool at it.

        A new file per build, not a rewrite: a loader that caches on mtime
        would otherwise hand the next build the previous build's answers.
        """
        cfg = dict(QUIET_BASE)
        cfg.update(overrides)
        self.writes += 1
        path = self.tmp / f"settings-{self.writes}.json"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        os.environ["SPOTTYTUBE_SETTINGS"] = str(path)
        return cfg

    def build(self, fixture, start="0", end=None, **overrides):
        entry = self.fixtures[fixture]
        if end is None:
            end = str(int(entry["duration"]))
        # Two of these are arguments to build_sample, not settings keys: speed
        # travel goes down the transport path, not through the settings file.
        transport = {key: overrides.pop(key) for key in ("speed", "speed_method")
                     if key in overrides}
        self.settings(**overrides)
        self.builds += 1
        return sample_tool.build_sample(
            str(FIXTURES / entry["file"]), start, end, card=self.card,
            cache_dir=self.tmp / f"cache-{self.builds}", install=False,
            **transport)

    def sample(self, fixture, start="0", end=None, **overrides):
        """The delivered WAV for one fixture under one set of settings."""
        return self.build(fixture, start, end, **overrides).segment_path


class ManifestIntegrity(AuralBase):
    """The library describes itself truthfully, or the assertions are fiction."""

    def test_every_fixture_file_matches_its_recorded_hash(self):
        for ident, entry in self.fixtures.items():
            path = FIXTURES / entry["file"]
            self.assertTrue(path.is_file(), f"{ident} is recorded but missing")
            digest = sample_tool.hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(digest, entry["sha256"], f"{ident} changed on disk")

    def test_the_manifest_covers_more_than_one_kind_of_source(self):
        kinds = {entry["kind"] for entry in self.fixtures.values()}
        self.assertLessEqual({"sfx", "synth", "derived"}, kinds)
        self.assertGreaterEqual(len(self.fixtures), 20)

    @NEEDS_AUBIO
    def test_pinned_beats_are_what_aubio_still_reports(self):
        """Anti-rot: the manifest records measured beats, not a nominal tempo.

        aubio's tracker is the thing under test, and its behaviour is not a
        promise from upstream. If an upgrade moves the beats, this fails here
        instead of quietly turning every slicing assertion into a coincidence.
        """
        for ident in ("click_120_exact", "drums_120_straight"):
            entry = self.fixtures[ident]
            measured = probe.beat_times(FIXTURES / entry["file"])
            pinned = entry["beats"]
            self.assertEqual(len(measured), len(pinned), ident)
            for got, want in zip(measured, pinned):
                self.assertAlmostEqual(got, want, delta=0.05, msg=ident)


class DeliveryContract(AuralBase):
    """The shape the deck reads: plain float, 48 kHz, stereo, exact span."""

    def test_the_delivered_wav_is_plain_float_48k_stereo(self):
        path = self.sample("tone_220_sustained", "1", "3")
        layout = probe.wav_layout(path)
        self.assertEqual(layout["format_tag"], probe.FLOAT_WAV_TAG)
        self.assertTrue(layout["is_float"])
        self.assertEqual(layout["sample_rate"], 48000)
        self.assertEqual(layout["channels"], 2)
        self.assertEqual(layout["bits"], 32)

    def test_a_44k_source_arrives_at_48k_without_changing_its_span(self):
        path = self.sample("tone_220_sustained", "1", "4")
        layout = probe.wav_layout(path)
        self.assertEqual(layout["sample_rate"], 48000)
        self.assertAlmostEqual(layout["seconds"], 3.0, delta=0.02)

    def test_the_requested_range_is_what_arrives(self):
        for start, end, expected in (("2", "5", 3.0), ("0:10", "0:12", 2.0)):
            path = self.sample("rain_long_60s", start, end)
            self.assertAlmostEqual(probe.wav_seconds(path), expected, delta=0.03,
                                   msg=f"{start}-{end}")


class CutCeiling(AuralBase):
    """84 s is the envelope: the longest range any speed fits on a 42 s deck.

    Nothing asked this question before, because every source in the library was
    shorter than the ceiling. ``bed_long_90s`` is long enough that a range can
    sit on 84 s, just inside, or step over it.
    """

    def test_eighty_four_seconds_fits_a_doubled_range(self):
        path = self.sample("bed_long_90s", "0", "84", speed=2.0,
                           speed_method="atempo")
        self.assertAlmostEqual(probe.wav_seconds(path), 42.0, delta=0.15)

    def test_eighty_four_seconds_does_not_fit_at_normal_speed(self):
        # The ceiling is an envelope, not a constant: 84 s is legal only
        # because 2x can squeeze it onto the deck.
        with self.assertRaises(ValueError) as caught:
            self.build("bed_long_90s", "0", "84", speed=1.0)
        self.assertIn("42s max", str(caught.exception))

    def test_eighty_five_seconds_is_refused_whatever_the_speed(self):
        with self.assertRaises(ValueError) as caught:
            self.build("bed_long_90s", "0", "85", speed=2.0,
                       speed_method="atempo")
        self.assertIn("85s at 2x", str(caught.exception))

    def test_the_library_refuses_a_range_past_the_raw_ceiling(self):
        # The transport is not the only door: extract_segment is reachable on
        # its own, and it has to refuse before ffmpeg is asked to decode a
        # range no speed can carry. The number is absolute on purpose: a test
        # written as RAW_CUT_CEILING + 1 would move with the constant and could
        # never fail.
        cfg = dict(sample_tool.st_settings.defaults())
        source = str(FIXTURES / self.fixtures["bed_long_90s"]["file"])
        with self.assertRaises(ValueError) as caught:
            sample_tool.extract_segment(source, str(self.tmp / "raw.wav"),
                                        0.0, 85.0, cfg=cfg)
        self.assertIn("84s is the longest range", str(caught.exception))


class Resampler(AuralBase):
    """The choice changes the samples, and only where a conversion happens.

    Every other fixture is 44.1 kHz, so the cut always converts. ``tone_48k_440``
    is already at the deck's rate, which makes the pair a no-op there -- and
    that no-op is what proves the difference above it is the resampler and not
    some other term in the chain.
    """

    def _pcm(self, path):
        return sample_tool.hashlib.sha256(probe.decode(path).tobytes()).hexdigest()

    def test_soxr_changes_the_delivered_samples(self):
        swr = self._pcm(self.sample("sine_220_continuous", "0", "3",
                                    resampler="swr"))
        soxr = self._pcm(self.sample("sine_220_continuous", "0", "3",
                                     resampler="soxr"))
        self.assertNotEqual(swr, soxr)

    def test_the_kernel_does_not_change_the_level(self):
        # A resampler that alters gain is a different bug from one that alters
        # ringing, so the peak is measured separately from the bytes.
        peaks = [probe.true_peak_dbtp(self.sample("sine_220_continuous", "0", "3",
                                                 resampler=choice))
                 for choice in ("swr", "soxr")]
        self.assertAlmostEqual(peaks[0], peaks[1], delta=0.5, msg=str(peaks))

    def test_a_48k_source_makes_the_choice_a_no_op(self):
        """The control for the test above, on the only source where it is one."""
        self.assertEqual(self.fixtures["tone_48k_440"]["sample_rate"], 48000)
        digests = {choice: self._pcm(self.sample("tone_48k_440", "0", "3",
                                                 resampler=choice))
                   for choice in ("swr", "soxr")}
        self.assertEqual(len(set(digests.values())), 1, digests)


class CutSeek(AuralBase):
    """A seek mode changes the decoder path, not the position or the length.

    Fast seeks on the container's index and accurate decodes from the file
    start, so the two are not byte-identical and must not be asserted as such:
    measured correlation 0.9976 on the m4a and 1.0000 on the wav. What has to
    hold is that the same range arrives at the same place.
    """

    CASES = (("train_pass", "4", "10"), ("drums_120_straight", "0", "6"))

    def test_both_modes_ship_the_same_position(self):
        for ident, start, end in self.CASES:
            fast = probe.decode(self.sample(ident, start, end, cut_seek="fast"))
            accurate = probe.decode(self.sample(ident, start, end,
                                                cut_seek="accurate"))
            offset, correlation = probe.best_offset(fast, accurate, 48000)
            self.assertAlmostEqual(offset, 0.0, delta=0.01, msg=ident)
            self.assertGreater(correlation, 0.95, f"{ident}: {correlation:.4f}")

    def test_both_modes_ship_the_same_length(self):
        for ident, start, end in self.CASES:
            fast = probe.wav_seconds(self.sample(ident, start, end,
                                                 cut_seek="fast"))
            accurate = probe.wav_seconds(self.sample(ident, start, end,
                                                     cut_seek="accurate"))
            self.assertAlmostEqual(fast, accurate, delta=0.03, msg=ident)


class Dither(AuralBase):
    """Dither is a no-op on the float path, and that is the promised behaviour.

    The term is real -- ``aresample=dither_method=...`` reaches the graph -- but
    this tool always ships float32 PCM, and dither only changes samples when the
    bit depth drops. Measured: none, triangular and triangular_hp deliver the
    same bytes. The pin is here so the day someone moves dither onto an integer
    delivery path, or applies the chain twice, it is caught rather than shipped
    as a silent level change.
    """

    def test_the_dither_term_reaches_the_graph(self):
        for choice in ("triangular", "triangular_hp"):
            term = sample_tool.ac.resample_filter({"resampler": "swr",
                                                   "dither": choice})
            self.assertIn(f"dither_method={choice}", term)

    def test_dither_does_not_touch_the_float_output(self):
        digests = {}
        for choice in ("none", "triangular", "triangular_hp"):
            path = self.sample("drums_120_straight", "0", "6", dither=choice)
            digests[choice] = sample_tool.hashlib.sha256(
                probe.decode(path).tobytes()).hexdigest()
        self.assertEqual(len(set(digests.values())), 1, digests)


class Filters(AuralBase):
    """highpass and lowpass, measured as band energy lost against a control."""

    def test_highpass_removes_the_sub_band(self):
        on = self.sample("drone_sub", "2", "6", highpass=True, highpass_hz=180)
        off = self.sample("drone_sub", "2", "6", highpass=False)
        below_on = probe.band_rms_db(on, lowpass=120)
        below_off = probe.band_rms_db(off, lowpass=120)
        self.assertLess(below_on, below_off - 10.0,
                        f"sub band only moved {below_off - below_on:.1f} dB")

    def test_highpass_leaves_the_mids_where_they_were(self):
        on = self.sample("drone_sub", "2", "6", highpass=True, highpass_hz=180)
        off = self.sample("drone_sub", "2", "6", highpass=False)
        mid_on = probe.band_rms_db(on, highpass=400, lowpass=2000)
        mid_off = probe.band_rms_db(off, highpass=400, lowpass=2000)
        self.assertAlmostEqual(mid_on, mid_off, delta=3.0)

    def test_lowpass_removes_the_top_band(self):
        """The sweep puts real energy above the cutoff; the cymbal did not.

        Measured: a cymbal shimmer only ever carried -48 dBFS between 3 and
        8 kHz in this window, so a 3 kHz lowpass had nothing to remove. The log
        sweep spends its last two seconds between 5 and 20 kHz, which is where
        a cutoff is falsifiable.
        """
        on = self.sample("sweep_20_20k", "8", "10", lowpass=True, lowpass_hz=3000)
        off = self.sample("sweep_20_20k", "8", "10", lowpass=False)
        high_on = probe.band_rms_db(on, highpass=6000)
        high_off = probe.band_rms_db(off, highpass=6000)
        self.assertLess(high_on, high_off - 15.0,
                        f"top band only moved {high_off - high_on:.1f} dB")

    def test_lowpass_leaves_the_body_intact(self):
        on = self.sample("drone_sub", "2", "6", lowpass=True, lowpass_hz=3000)
        off = self.sample("drone_sub", "2", "6", lowpass=False)
        body_on = probe.band_rms_db(on, lowpass=120)
        body_off = probe.band_rms_db(off, lowpass=120)
        self.assertAlmostEqual(body_on, body_off, delta=3.0)

    def test_a_highpass_does_not_cut_the_top_band(self):
        """Negative control: the highpass acts on the low end only.

        On the same sweep, 8-10 s sits at 6-16 kHz where the material really
        is. Measured: -9.99 dB there with the filter off and -9.99 dB with a
        120 Hz highpass, so the treble is untouched while the low end of other
        fixtures moves. Falsified by giving the highpass a lowpass term, which
        empties that band.

        The symmetric claim for the low octave was measured and thrown away:
        ``band_rms_db`` uses two-pole filters, so a 40-400 Hz reading on this
        sweep is dominated by leakage from the loud high frequencies, and a
        lowpass pushed down to 60 Hz moved it by 0.00 dB on 0-2 s and on 0-4 s.
        A bound that cannot move is not a control.
        """
        off = self.sample("sweep_20_20k", "8", "10", highpass=False)
        on = self.sample("sweep_20_20k", "8", "10", highpass=True,
                         highpass_hz=120)
        top_off = probe.band_rms_db(off, highpass=6000)
        top_on = probe.band_rms_db(on, highpass=6000)
        self.assertAlmostEqual(top_on, top_off, delta=0.5)
        self.assertLess(top_off, -6.0, "the fixture has no treble to protect")


class DcShift(AuralBase):
    """dc_shift subtracts the measured offset; without it the offset survives."""

    def test_dc_shift_removes_the_offset(self):
        path = self.sample("dc_offset_sine", "1", "5", dc_shift=True)
        offset = probe.dc_mean(probe.decode(path))
        self.assertLess(abs(offset), 0.01, f"residual offset {offset:.4f}")

    def test_without_dc_shift_the_offset_reaches_the_tape(self):
        path = self.sample("dc_offset_sine", "1", "5", dc_shift=False)
        offset = probe.dc_mean(probe.decode(path))
        self.assertAlmostEqual(offset, 0.2, delta=0.02)


class TrimSilence(AuralBase):
    """trim_silence moves the audible content to the head of the sample.

    Measured against the same cut with the trim off, because the fixture owns
    1.5 s of padding but the voice that follows carries its own lead-in as
    well: the control's first audible block lands at 2.115 s. The trimmed copy's
    lands at 0.52 s, so the trim moves the onset forward by 1.6 s and shortens
    the sample by the same 1.6 s. The half second it leaves is its own
    threshold at work: silenceremove stops on the first peak over -50 dBFS,
    which is a lone blip well before the run of sound an RMS envelope reports.
    A threshold greedy enough to swallow that would start eating quiet speech.
    """

    def test_trim_silence_removes_the_leading_padding(self):
        trimmed = self.sample("voice_silence_padded", "0", "12",
                              trim_silence=True, trim_threshold_db=-50)
        control = self.sample("voice_silence_padded", "0", "12",
                              trim_silence=False)
        ahead = (probe.first_nonsilent_s(probe.decode(control), 48000)
                 - probe.first_nonsilent_s(probe.decode(trimmed), 48000))
        self.assertGreater(ahead, 1.0, f"onset only moved {ahead:.2f}s")
        self.assertLess(probe.wav_seconds(trimmed) - 1.0,
                        probe.wav_seconds(control))

    def test_without_trim_silence_the_padding_stays(self):
        path = self.sample("voice_silence_padded", "0", "12", trim_silence=False)
        samples = probe.decode(path)
        self.assertGreater(probe.first_nonsilent_s(samples, 48000), 1.5)
        self.assertAlmostEqual(probe.wav_seconds(path), 12.0, delta=0.05)

    def test_a_higher_threshold_trims_more(self):
        """The number is read, not merely switched: -40 cuts deeper than -50.

        Measured 10.40 s at -50 and 9.88 s at -40. An implementation that
        ignored the setting and used a constant would pass both tests above.
        """
        lengths = {}
        for threshold in (-50, -40):
            path = self.sample("voice_silence_padded", "0", "12",
                               trim_silence=True, trim_threshold_db=threshold)
            lengths[threshold] = probe.wav_seconds(path)
        self.assertGreater(lengths[-50] - lengths[-40], 0.3, lengths)

    def test_a_continuous_bed_is_not_trimmed(self):
        """Negative control: a bed that never stops must come through whole.

        cafe_bed holds -36.85 LUFS with an LRA of 5.6, so it has no leading
        silence to find. Measured: 14.0 s both ways, -36.97 dBFS RMS both ways,
        -38.58 dB in the 300-3000 Hz band both ways. The same setting takes
        1.6 s off the padded voice, which is what makes this a control and not
        a no-op. Bytes do differ, because silenceremove still runs, so the
        assertions are on what the ear gets.
        """
        off = self.sample("cafe_bed", "0", "14", trim_silence=False)
        on = self.sample("cafe_bed", "0", "14", trim_silence=True)
        self.assertAlmostEqual(probe.wav_seconds(on),
                               probe.wav_seconds(off), delta=0.02)
        self.assertAlmostEqual(probe.rms_db(probe.decode(on)),
                               probe.rms_db(probe.decode(off)), delta=0.1)
        self.assertAlmostEqual(probe.band_rms_db(on, 300, 3000),
                               probe.band_rms_db(off, 300, 3000), delta=0.1)


class Denoise(AuralBase):
    """noise_reduction takes the hiss out of a noisy recording.

    Measured on the top band, where the noise lives and the voice does not. A
    pure 50 Hz hum was tried first and both afftdn and anlmdn left it exactly
    where it was (0.0 dB): they subtract a broadband noise floor, not a
    stationary tone. The noisy voice carries hiss up to 20 kHz that they do
    subtract, by about 6 dB, while the speech band stays put.
    """

    def _hiss(self, path):
        return probe.band_rms_db(path, highpass=12000)

    def test_noise_reduction_removes_the_hiss(self):
        on = self.sample("voice_noisy", "1", "9", noise_reduction=True,
                         nr_method="afftdn")
        off = self.sample("voice_noisy", "1", "9", noise_reduction=False)
        hiss_on, hiss_off = self._hiss(on), self._hiss(off)
        self.assertLess(hiss_on, hiss_off - 3.0,
                        f"hiss only moved {hiss_off - hiss_on:.1f} dB")

    def test_the_voice_survives_the_denoise(self):
        on = self.sample("voice_noisy", "1", "9", noise_reduction=True,
                         nr_method="afftdn")
        off = self.sample("voice_noisy", "1", "9", noise_reduction=False)
        vox_on = probe.band_rms_db(on, highpass=300, lowpass=3000)
        vox_off = probe.band_rms_db(off, highpass=300, lowpass=3000)
        self.assertAlmostEqual(vox_on, vox_off, delta=1.5)

    def test_the_highpass_takes_the_hum_and_the_denoiser_does_not(self):
        """Negative control: a stationary tone is the highpass's job.

        The docstring above claimed this; now it is measured and pinned. On
        hum_50hz_voice 2-10 s the 20-120 Hz band sits at -28.95 dB, the 120 Hz
        highpass takes it to -42.87 (13.9 dB down), and afftdn leaves it at
        -28.97. Both directions are asserted: the highpass has to work, and the
        denoiser has to decline. A denoiser that grew a rumble filter would
        pass the first half and fail the second.
        """
        def hum(path):
            return probe.band_rms_db(path, lowpass=120)

        base = self.sample("hum_50hz_voice", "2", "10", noise_reduction=False)
        high = self.sample("hum_50hz_voice", "2", "10", highpass=True,
                           highpass_hz=120)
        spectral = self.sample("hum_50hz_voice", "2", "10",
                               noise_reduction=True, nr_method="afftdn")
        self.assertLess(hum(high), hum(base) - 10.0,
                        f"highpass moved the hum {hum(base) - hum(high):.2f} dB")
        self.assertAlmostEqual(hum(spectral), hum(base), delta=1.0,
                               msg=f"denoiser moved the hum "
                                   f"{hum(base) - hum(spectral):.2f} dB")

    def test_denoise_leaves_noise_with_no_signal_where_it_was(self):
        """Negative control: on pure noise, the noise floor is the material.

        afftdn estimates a floor and subtracts it. On a file that is nothing
        but stationary pink noise the estimate is the material, so the output
        is the input: measured 0-5 s, -23.26 dBFS RMS to -23.29, peak -10.24 to
        -10.08, -22.19 to -22.20 LUFS. A denoiser that gained the material
        breaks this, and one that nulled it would be refused earlier as a
        silent sample.
        """
        off = self.sample("noise_bed_pink", "0", "5", noise_reduction=False)
        on = self.sample("noise_bed_pink", "0", "5", noise_reduction=True,
                         nr_method="afftdn")
        on_pcm, off_pcm = probe.decode(on), probe.decode(off)
        self.assertAlmostEqual(probe.rms_db(on_pcm), probe.rms_db(off_pcm),
                               delta=1.0)
        self.assertAlmostEqual(probe.peak_db(on_pcm), probe.peak_db(off_pcm),
                               delta=1.0)
        self.assertAlmostEqual(probe.loudness(on)["i"], probe.loudness(off)["i"],
                               delta=0.5)


class DenoiseModels(AuralBase):
    """The rnnoise model earns its place on hiss and is charged for the voice.

    ``nr_model`` had no measured proof: the spectral denoiser was covered, the
    three neural models were only proved as an argv string. On the same range
    the model takes the top band 18 dB down where afftdn manages 6, and it
    takes 13 dB of the speech band where afftdn takes none. Both halves are
    asserted so a silent fallback to afftdn fails the first one.
    """

    RANGE = ("voice_noisy", "1", "9")

    def _bands(self, **overrides):
        path = self.sample(*self.RANGE, **overrides)
        return (probe.band_rms_db(path, highpass=12000),
                probe.band_rms_db(path, highpass=300, lowpass=3000))

    def test_the_model_beats_the_spectral_denoiser(self):
        model_hiss, _ = self._bands(noise_reduction=True, nr_method="arnndn",
                                    nr_model="bd")
        spectral_hiss, _ = self._bands(noise_reduction=True, nr_method="afftdn")
        self.assertLess(model_hiss, spectral_hiss - 8.0,
                        f"model {model_hiss:.1f} vs spectral {spectral_hiss:.1f}")

    def test_the_model_takes_more_of_the_voice_than_afftdn_does(self):
        off_vox = self._bands(noise_reduction=False)[1]
        spectral_vox = self._bands(noise_reduction=True, nr_method="afftdn")[1]
        model_vox = self._bands(noise_reduction=True, nr_method="arnndn",
                                nr_model="bd")[1]
        self.assertAlmostEqual(spectral_vox, off_vox, delta=1.5)
        self.assertGreater(off_vox - model_vox, 8.0,
                           f"voice fell {off_vox - model_vox:.1f} dB")

    def test_a_model_less_arnndn_is_refused_by_name(self):
        # The half a user hits first, and the reason the model list exists.
        with self.assertRaises(ValueError) as caught:
            self.build(*self.RANGE, noise_reduction=True, nr_method="arnndn",
                       nr_model="")
        self.assertIn("rnnoise model", str(caught.exception))


class Loudness(AuralBase):
    """loudnorm reaches the target it was given, not merely some level."""

    def test_loudnorm_hits_the_target(self):
        """Single-pass loudnorm lands near the target, not on it.

        Measured on a 26 s swell: a -23 target delivers -21.1. The tolerance
        covers that; the two-target test below still proves the number is
        being read, not ignored.
        """
        path = self.sample("dynamics_swell", "0", "26", loudnorm=True,
                           loudnorm_i=-23.0)
        self.assertAlmostEqual(probe.loudness(path)["i"], -23.0, delta=2.5)

    def test_two_targets_produce_two_levels(self):
        quiet = self.sample("dynamics_swell", "0", "26", loudnorm=True,
                            loudnorm_i=-23.0)
        loud = self.sample("dynamics_swell", "0", "26", loudnorm=True,
                           loudnorm_i=-14.0)
        gain = probe.loudness(loud)["i"] - probe.loudness(quiet)["i"]
        self.assertGreater(gain, 6.0, f"targets differ by only {gain:.1f} LU")

    def test_without_loudnorm_the_source_level_is_kept(self):
        path = self.sample("dynamics_swell", "0", "26", loudnorm=False)
        source = probe.loudness(FIXTURES / self.fixtures["dynamics_swell"]["file"])
        self.assertAlmostEqual(probe.loudness(path)["i"], source["i"], delta=2.0)


class LoudnessMode(AuralBase):
    """Linear keeps the dynamics, dynamic flattens them, both hit the target.

    Linear is a two-pass promise: measure the range, then correct against the
    measurement. The level is not what separates the modes -- the loudness
    range is, and it is the half a silent fallback to one pass would break.
    """

    RANGE = ("dynamics_swell", "0", "26")
    TARGET = -23.0

    def _measured(self, mode):
        path = self.sample(*self.RANGE, loudnorm=True, loudnorm_i=self.TARGET,
                           loudnorm_mode=mode)
        return probe.loudness(path)

    def test_linear_keeps_the_dynamics(self):
        # Measured 24.5 LRA linear against 6.10 dynamic.
        self.assertGreater(self._measured("linear")["lra"], 15.0)

    def test_dynamic_flattens_the_dynamics(self):
        self.assertLess(self._measured("dynamic")["lra"], 10.0)

    def test_both_modes_reach_the_target(self):
        for mode in ("linear", "dynamic"):
            self.assertAlmostEqual(self._measured(mode)["i"], self.TARGET,
                                   delta=2.5, msg=mode)


class TruePeak(AuralBase):
    """true_peak is a ceiling on the inter-sample peak, not the sample peak."""

    def test_true_peak_holds_the_ceiling(self):
        path = self.sample("snare_hot_2x", "0", "12", true_peak=True,
                           true_peak_dbtp=-6.0)
        measured = probe.true_peak_dbtp(path)
        self.assertLess(measured, -5.0, f"delivered {measured:.2f} dBTP")

    def test_without_true_peak_the_hot_snare_stays_hot(self):
        path = self.sample("snare_hot_2x", "0", "12", true_peak=False)
        self.assertGreater(probe.true_peak_dbtp(path), -1.5)

    def test_the_ceiling_is_the_number_you_asked_for(self):
        """-6.0 is the schema minimum; a hardcoded ceiling would pass the pair above."""
        for wanted in (-1.0, -3.0, -6.0):
            path = self.sample("snare_hot_2x", "0", "12", true_peak=True,
                               true_peak_dbtp=wanted)
            self.assertAlmostEqual(probe.true_peak_dbtp(path), wanted,
                                   delta=0.5, msg=f"asked {wanted}")


class Speed(AuralBase):
    """atempo stretches time and leaves the pitch; varispeed moves both.

    Run on the continuous 220 Hz sine: a pure tone has one unambiguous
    autocorrelation peak, so a 2x varispeed must read 440 Hz and a 2x atempo
    must still read 220 Hz.
    """

    RANGE = ("0", "4")

    def _pitch(self, path):
        return probe.pitch_hz(probe.decode(path), 48000)

    def test_atempo_shortens_without_moving_the_pitch(self):
        one = self.sample("sine_220_continuous", *self.RANGE, speed=1.0,
                          speed_method="atempo")
        two = self.sample("sine_220_continuous", *self.RANGE, speed=2.0,
                          speed_method="atempo")
        self.assertAlmostEqual(probe.wav_seconds(two) / probe.wav_seconds(one),
                               0.5, delta=0.03)
        self.assertAlmostEqual(self._pitch(two) / self._pitch(one), 1.0, delta=0.04)

    def test_varispeed_carries_the_pitch_with_the_speed(self):
        one = self.sample("sine_220_continuous", *self.RANGE, speed=1.0,
                          speed_method="varispeed")
        two = self.sample("sine_220_continuous", *self.RANGE, speed=2.0,
                          speed_method="varispeed")
        self.assertAlmostEqual(probe.wav_seconds(two) / probe.wav_seconds(one),
                               0.5, delta=0.03)
        self.assertAlmostEqual(self._pitch(two) / self._pitch(one), 2.0, delta=0.15)

    def test_a_slow_speed_stretches_the_sample(self):
        one = self.sample("sine_220_continuous", *self.RANGE, speed=1.0,
                          speed_method="atempo")
        half = self.sample("sine_220_continuous", *self.RANGE, speed=0.5,
                           speed_method="atempo")
        self.assertAlmostEqual(probe.wav_seconds(half) / probe.wav_seconds(one),
                               2.0, delta=0.06)


class Edges(AuralBase):
    """edge_fade removes the step a mid-waveform cut would leave.

    On the continuous sine, not on an API fixture: an ElevenLabs effect can
    open with its own lead-in silence, and a head that is silent anyway cannot
    show whether a fade was applied. This tone is at full level from sample
    zero, so every cut lands mid-cycle.
    """

    RANGE = ("1", "3")

    def _head_relative_db(self, path):
        """Level of the first 20 ms, relative to the body of the sample."""
        return probe.window_rms_db(path, 0.0, 0.02) - probe.rms_db(
            probe.decode(path))

    def test_declick_fades_the_first_milliseconds(self):
        fade = self.sample("sine_220_continuous", *self.RANGE,
                           edge_fade="declick", edge_fade_ms=200)
        dry = self.sample("sine_220_continuous", *self.RANGE, edge_fade="off")
        self.assertLess(self._head_relative_db(fade),
                        self._head_relative_db(dry) - 12.0)

    def test_off_leaves_the_head_at_full_level(self):
        dry = self.sample("sine_220_continuous", *self.RANGE, edge_fade="off")
        self.assertGreater(self._head_relative_db(dry), -3.0)


class BeatSlice(AuralBase):
    """slice_to_beat cuts to the beats aubio found in the delivered segment.

    The span always comes from aubio run on the same cut with slicing off, not
    from the manifest: the manifest describes the whole file, and a shorter cut
    is different material with its own beats.
    """

    RANGE = ("0", "17")

    def _detected_span(self):
        plain = self.sample("click_120_exact", *self.RANGE, slice_to_beat=False)
        beats = probe.beat_times(plain)
        self.assertGreaterEqual(len(beats), beat_slice.MIN_BEATS)
        return beats[-1] - beats[0]

    def test_slicing_off_keeps_the_requested_range(self):
        path = self.sample("click_120_exact", *self.RANGE, slice_to_beat=False)
        self.assertAlmostEqual(probe.wav_seconds(path), 17.0, delta=0.05)

    @NEEDS_AUBIO
    def test_hard_slice_is_the_beat_span(self):
        span = self._detected_span()
        path = self.sample("click_120_exact", *self.RANGE, slice_to_beat=True,
                           slice_boundary="hard")
        self.assertAlmostEqual(probe.wav_seconds(path), span, delta=0.06)

    @NEEDS_AUBIO
    def test_padded_slice_keeps_the_lead_in_it_was_asked_for(self):
        """The lead-in applies in full; the tail is whatever the range leaves.

        A padded cut keeps pad_ms before the first beat and pad_ms after the
        last, clamped to the file. aubio's last beat here sits 15 ms short of
        the range end, so the tail has almost nothing to give back. The two pad
        values are therefore compared with each other: whatever the tail does,
        the difference between the samples is the difference between the pads.
        Both stay in range: the schema caps the pad at 200 ms and a larger value
        loads as the 5 ms default rather than being clamped.
        """
        hard = self.sample("click_120_exact", *self.RANGE, slice_to_beat=True,
                           slice_boundary="hard")
        small = self.sample("click_120_exact", *self.RANGE, slice_to_beat=True,
                            slice_boundary="padded", slice_pad_ms=20)
        large = self.sample("click_120_exact", *self.RANGE, slice_to_beat=True,
                            slice_boundary="padded", slice_pad_ms=150)
        small_s, large_s = probe.wav_seconds(small), probe.wav_seconds(large)
        self.assertAlmostEqual(large_s - small_s, 0.130, delta=0.03)
        self.assertGreater(small_s, probe.wav_seconds(hard))
        self.assertLess(large_s, 17.0)

    @NEEDS_AUBIO
    def test_slicing_a_long_take_shrinks_it_to_its_beats(self):
        """Forty seconds of unpulsed rain: aubio still lays a grid on it.

        Whatever it reports, the delivered sample must be the span between the
        first and last reported beat, not the requested range. Forty rather
        than the fixture's full minute because MAX_LOOP_SECONDS is 42.
        """
        plain = self.sample("rain_long_60s", "0", "40", slice_to_beat=False)
        beats = probe.beat_times(plain)
        self.assertGreaterEqual(len(beats), beat_slice.MIN_BEATS)
        span = beats[-1] - beats[0]
        sliced = self.sample("rain_long_60s", "0", "40", slice_to_beat=True,
                             slice_boundary="hard")
        self.assertAlmostEqual(probe.wav_seconds(sliced), span, delta=0.2)
        self.assertLess(probe.wav_seconds(sliced), 39.5)


@NEEDS_AUBIO   # with no tracker there is no beat count to come up short
class NoBpm(AuralBase):
    """A segment too short to yield four beats follows the no-BPM policy.

    The three policies are read from ``build_sample``'s result, so they need a
    real aubio that really finds too few beats. Without it the pipeline takes
    the aubio-missing branch instead, whose warning merely contains the word
    BPM: that branch is a different policy, and testing it here would report a
    green tick for a case that never ran.
    """

    RANGE = ("0", "4")

    def test_warn_keeps_the_range_and_reports(self):
        result = self.build("pattern_short_4s", *self.RANGE, slice_to_beat=True,
                            slice_no_bpm="warn")
        self.assertEqual(result.warning, beat_slice.NO_BPM_MESSAGE)
        self.assertAlmostEqual(probe.wav_seconds(result.segment_path), 4.0,
                               delta=0.05)

    def test_skip_is_silent(self):
        result = self.build("pattern_short_4s", *self.RANGE, slice_to_beat=True,
                            slice_no_bpm="skip")
        self.assertIsNone(result.warning)

    def test_block_refuses_the_build(self):
        with self.assertRaises(RuntimeError) as caught:
            self.build("pattern_short_4s", *self.RANGE, slice_to_beat=True,
                       slice_no_bpm="block")
        # Equality, not "BPM appears in the text": the aubio-missing message
        # mentions BPM as well, so a substring check goes green on the wrong
        # branch and reports a covered case that never ran.
        self.assertEqual(str(caught.exception), beat_slice.NO_BPM_MESSAGE)

    def test_a_spurious_grid_does_not_trip_the_policy(self):
        """Negative control: the policy counts beats, it does not judge music.

        drums_free has no steady pulse and aubio lays a grid on it anyway: 23
        beats over 17 s, well past MIN_BEATS. So the strictest policy must not
        fire. Measured: block builds, warns nothing, and delivers the 13.177 s
        span between the first and last detected beat rather than the 17 s
        asked for. Raising the floor to 24 turns this red while the three tests
        above stay red for their own reason, so the pair brackets the threshold
        from both sides.
        """
        plain = self.sample("drums_free", "0", "17", slice_to_beat=False)
        beats = probe.beat_times(plain)
        self.assertGreaterEqual(len(beats), beat_slice.MIN_BEATS)
        span = beats[-1] - beats[0]
        result = self.build("drums_free", "0", "17", slice_to_beat=True,
                            slice_no_bpm="block")
        self.assertIsNone(result.warning)
        self.assertAlmostEqual(probe.wav_seconds(result.segment_path), span,
                               delta=0.06)
        self.assertLess(probe.wav_seconds(result.segment_path), 16.9)


class Silence(AuralBase):
    """A digitally silent cut is refused instead of installed as a blank sample."""

    def test_digital_silence_is_refused(self):
        with self.assertRaises(RuntimeError) as caught:
            self.build("digital_silence_2s", "0", "2")
        self.assertIn("silent", str(caught.exception).lower())


class ProbeTools(unittest.TestCase):
    """The probe's own failure mode when a tool is not on the machine."""

    def test_a_missing_tool_is_named_in_the_error(self):
        """WinError 2 says only "cannot find the file", which reads like a bug.

        On the Windows runner this was the whole traceback for five tests: the
        name of the missing binary never appeared. The probe now says which
        tool it looked for, so a bare runner is diagnosable from its log.
        """
        with self.assertRaises(RuntimeError) as caught:
            probe._run(["spottytube-no-such-tool", "--version"])
        self.assertEqual(str(caught.exception),
                         "spottytube-no-such-tool is not installed or not on PATH")


if __name__ == "__main__":
    unittest.main()
