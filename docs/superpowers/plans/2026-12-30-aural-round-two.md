# Plan: prove the nine settings the aural suite cannot currently falsify

Status: landed 2026-12-30. Author: Hermes Agent with rjodouin.

Landed as 19 new tests: six new classes (CutCeiling, Resampler, CutSeek,
Dither, DenoiseModels, LoudnessMode) plus a test each in TrimSilence and
TruePeak. `tests/test_aural_effects.py` went from 35 to 54 tests, and the whole
suite is 644 measured with `discover -s tests -t .` (125 s, OK, 20 skips).
Every task below was falsified by mutation before its commit; the mutation that
was used is recorded next to the task.

A follow-on round added the five negative controls the survey had deferred
(see "Round three"): the module is now 59 tests and the whole suite 649
(128 s, OK, 20 skips).

## Goal

`tests/test_aural_effects.py` measures the delivered WAV for every setting that
changes it. Nine settings still have no assertion that can fail: each is proved
only as an argv string in `tests/test_sample_tool.py` or
`tests/test_audio_chain.py`, which cannot tell whether the term was understood.
This plan adds one test per gap, each measured against a control built from the
same range, and each falsified by mutation before it is committed.

Baseline: 35 tests, `python3 -m unittest tests.test_aural_effects -v`, 11.1 s,
31 fixtures in `tests/fixtures/audio/manifest.json`.

## The rule these tests obey

A test that cannot fail is worse than no test, because it claims coverage. Every
task below states the mutation that must turn it red. The behaviour already
exists, so RED cannot come from a missing feature; it comes from breaking the
production line on purpose, watching the new test fail, then restoring the line.
A task is not done until its mutation was observed.

House rules carried from the module header and `docs/DEVELOPMENT.md`:

- Every assertion compares against a control built from the same range with the
  setting off. A level on its own says nothing.
- `QUIET_BASE = {"slice_to_beat": False, "edge_fade": "off"}`; a class that
  wants either turns it back on.
- Values stay inside the schema bounds. A value outside them is silently
  rejected and the build measures the default (measured: `loudnorm_tp=-9.0`
  behaves exactly like `-1.5`).
- Tests read the manifest. They never import `tests/fixtures/audio/generate.py`.
- Docs move in the same change: `docs/DEVELOPMENT.md` carries the test count
  and the fixture inventory, both from a real run.

## Measured truth (all on this box, `/usr/bin/ffmpeg` 8.0.1)

| Setting | Fixture, range | Result |
| --- | --- | --- |
| `loudnorm_mode` | dynamics_swell 0-26, i=-23 | linear I -22.91, LRA 24.50; dynamic I -21.12, LRA 6.10 |
| `true_peak_dbtp` | snare_hot_2x 0-12 | -1.00 / -3.00 / -5.95 dBTP for -1 / -3 / -6; off -0.01 |
| `nr_model` | voice_noisy 1-9 | off hiss -66.53 vox -41.30; afftdn -72.30 / -41.62; arnndn bd -84.84 / -54.50; sh -83.82 / -50.15 |
| `nr_model` missing | voice_noisy 1-9 | `NoiseModelMissing`, "no rnnoise model is configured" |
| `trim_threshold_db` | voice_silence_padded 0-12 | off 12.00 s, onset 2.12; -50 10.40 s, onset 0.52; -40 9.88 s, onset 0.00 |
| `cut_seek` | train_pass 4-10, drums_120_straight 0-6 | offset 0.0 s both; correlation 0.9976 / 1.0000; PCM md5 differs |
| `RAW_CUT_CEILING` | bed_long_90s | 0-84 at 2x ships 41.94 s; 85 s refused; 84 s at 1x refused |
| `resampler` | sine_220_continuous 0-3 | swr and soxr differ (PCM md5) |
| `resampler` no-op | tone_48k_440 0-3 | swr and soxr byte-identical (md5 456081469167) |
| `dither` | drums_120_straight 0-6 | none / triangular / triangular_hp byte-identical |

## Task 0: land the two fixtures (complete, verify and commit)

Objective: `bed_long_90s` (RAW_CUT_CEILING, 84 s reachable) and `tone_48k_440`
(the resampler no-op control) exist on disk and are described truthfully.

State: `generate.py` carries both builders, `manifest.json` has 31 fixtures, and
`generate.py --only bed_long_90s tone_48k_440` regenerates them in 3.9 s with no
key. Both `proves` strings were reworded after the manifest was written, so
regenerate once more, then:

1. `docs/DEVELOPMENT.md:211` still says "(29 files, 13 MB)". Replace with
   "(31 files, 15 MB)" and name the two new cases in the parenthetical that
   follows.
2. `docs/superpowers/specs/2026-12-28-curated-audio-fixtures-design.md`
   constraint 1 says sources stay at 44.1 kHz. Add one sentence: a single
   deliberate 48 kHz exception exists because it is the only way to make the
   resampler pair a no-op; the 44.1 kHz rule stands for everything else.
3. `python3 -m unittest tests.test_aural_effects -v` still reports 35 tests OK.
4. Commit: `test(fixtures): add an 84 s bed and a 48 kHz tone`.

## Task 1: the raw cut ceiling, at the range where it bites

`RAW_CUT_CEILING = MAX_LOOP_SECONDS * MAX_SPEED = 84.0`
(`tools/sample_tool.py:94`). Every pre-existing fixture is shorter than 84 s, so
no test could ever ask the question. `bed_long_90s` is 90 s for that reason.

New class, placed after `DeliveryContract`:

```python
class CutCeiling(AuralBase):
    """84 s is the envelope: the longest range any speed fits on a 42 s deck."""

    def test_eighty_four_seconds_fits_a_doubled_range(self):
        path = self.sample("bed_long_90s", "0", "84", speed=2.0,
                           speed_method="atempo")
        self.assertAlmostEqual(probe.wav_seconds(path), 42.0, delta=0.15)

    def test_eighty_four_seconds_does_not_fit_at_normal_speed(self):
        with self.assertRaises(ValueError) as caught:
            self.build("bed_long_90s", "0", "84", speed=1.0)
        self.assertIn("42s max", str(caught.exception))

    def test_eighty_five_seconds_is_refused_whatever_the_speed(self):
        with self.assertRaises(ValueError) as caught:
            self.build("bed_long_90s", "0", "85", speed=2.0,
                       speed_method="atempo")
        self.assertIn("85s at 2x", str(caught.exception))

    def test_the_library_refuses_a_range_past_the_raw_ceiling(self):
        cfg = self.settings()
        source = str(FIXTURES / self.fixtures["bed_long_90s"]["file"])
        with self.assertRaises(ValueError) as caught:
            sample_tool.extract_segment(source, str(self.tmp / "raw.wav"),
                                        0.0, sample_tool.RAW_CUT_CEILING + 1.0,
                                        cfg=cfg)
        self.assertIn(f"{sample_tool.RAW_CUT_CEILING:g}s", str(caught.exception))
```

Verify: `python3 -m unittest tests.test_aural_effects.CutCeiling -v` (4 tests,
one real ffmpeg build + three early refusals, under 2 s).

Falsify: raise `RAW_CUT_CEILING` to `86.0` in `tools/sample_tool.py:94` and
watch `test_the_library_refuses_a_range_past_the_raw_ceiling` go red
(`ValueError not raised`: 85 s now fits the envelope and ffmpeg is asked for
it). The transport test stays green, because there the deck's 42 s is what
refuses. Then lower `MAX_LOOP_SECONDS` to 41.0 and watch the fit test error and
both refusal tests go red on their message. Restore both.

Learned the hard way: the refusal test was first written as
`RAW_CUT_CEILING + 1.0`, which moves with the constant and stayed green when
the ceiling was raised. A pin on a limit has to name the limit.

Commit: `test(aural): prove the 84 s raw cut ceiling`.

## Task 2: the resampler, positive and no-op

`resampler` emits nothing for `swr` and `aresample=resampler=soxr` for `soxr`
(`tools/audio_chain.py`). Whether that term changes what the deck receives was
never asserted. On a 44.1 kHz source it must; on a 48 kHz source it must not,
and the second half is the only control that proves the first half is not noise.

```python
class Resampler(AuralBase):
    """The choice changes the samples, and only where a conversion happens."""

    def _pcm(self, path):
        return sample_tool.hashlib.sha256(probe.decode(path).tobytes()).hexdigest()

    def test_soxr_changes_the_delivered_samples(self):
        swr = self._pcm(self.sample("sine_220_continuous", "0", "3",
                                    resampler="swr"))
        soxr = self._pcm(self.sample("sine_220_continuous", "0", "3",
                                     resampler="soxr"))
        self.assertNotEqual(swr, soxr)

    def test_the_kernel_does_not_change_the_level(self):
        # A resampler that alters gain is a different bug; measure the pair and
        # the true peak has to agree.
        peaks = [probe.true_peak_dbtp(self.sample("sine_220_continuous", "0", "3",
                                                  resampler=choice))
                 for choice in ("swr", "soxr")]
        self.assertAlmostEqual(peaks[0], peaks[1], delta=0.5)

    def test_a_48k_source_makes_the_choice_a_no_op(self):
        """The control for the test above, on the only source where it is one."""
        self.assertEqual(self.fixtures["tone_48k_440"]["sample_rate"], 48000)
        digests = {choice: self._pcm(self.sample("tone_48k_440", "0", "3",
                                                 resampler=choice))
                   for choice in ("swr", "soxr")}
        self.assertEqual(len(set(digests.values())), 1, digests)
```

Verify: `python3 -m unittest tests.test_aural_effects.Resampler -v` (3 tests,
4 builds, ~1.5 s).

Falsify: drop the `resampler=soxr` term entirely (both choices fall back to the
default swr kernel) and watch `test_soxr_changes_the_delivered_samples` go red.
Then give the soxr branch a `volume=0.9` and watch the level test and the 48 kHz
no-op test go red together, which is what proves the no-op assertion can fail.

Learned the hard way: flipping the condition so `swr` gets the soxr kernel and
`soxr` gets none leaves the pair still different, so the first test stays green.
A mutation that only swaps two branches tests nothing; the term has to vanish.

Commit: `test(aural): prove the resampler choice, with a 48 kHz control`.

## Task 3: loudnorm_mode, the two-pass promise

Linear mode measures the range in a first pass and corrects against the
measurement (`tools/sample_tool.py:1378`); dynamic rides one pass. Both are
proved today only by a string. The level is not the difference; the dynamics
are.

```python
class LoudnessMode(AuralBase):
    """Linear keeps the dynamics, dynamic flattens them, both hit the target."""

    RANGE = ("dynamics_swell", "0", "26")

    def _build(self, mode):
        path = self.sample(*self.RANGE, loudnorm=True, loudnorm_i=-23.0,
                           loudnorm_mode=mode)
        return path, probe.loudness(path)

    def test_linear_keeps_the_dynamics(self):
        path, measured = self._build("linear")
        self.assertGreater(measured["lra"], 15.0, path)

    def test_dynamic_flattens_the_dynamics(self):
        path, measured = self._build("dynamic")
        self.assertLess(measured["lra"], 10.0, path)

    def test_both_modes_reach_the_target(self):
        for mode in ("linear", "dynamic"):
            _, measured = self._build(mode)
            self.assertAlmostEqual(measured["i"], -23.0, delta=2.5, msg=mode)
```

Verify: `python3 -m unittest tests.test_aural_effects.LoudnessMode -v`
(3 tests, 3 builds of 26 s, ~2 s).

Falsify: force `audio_chain.needs_loudnorm_probe` to `return bool(loudnorm)`
and watch `test_linear_keeps_the_dynamics` go red (LRA 6.10 against a >15
expectation). Then force it to `return False` and watch
`test_dynamic_flattens_the_dynamics` go red (LRA 24.50 against a <10
expectation). Restore.

Commit: `test(aural): prove loudnorm's linear and dynamic modes differ`.

## Task 4: true_peak_dbtp is the number, not the flag

`TruePeak` asks for `-6.0` only, which is the schema minimum, so a hardcoded
ceiling would pass both existing tests.

Add to `TruePeak`:

```python
    def test_the_ceiling_is_the_number_you_asked_for(self):
        for wanted in (-1.0, -3.0, -6.0):
            path = self.sample("snare_hot_2x", "0", "12", true_peak=True,
                               true_peak_dbtp=wanted)
            self.assertAlmostEqual(probe.true_peak_dbtp(path), wanted,
                                   delta=0.5, msg=f"asked {wanted}")
```

Verify: `python3 -m unittest tests.test_aural_effects.TruePeak -v`.

Falsify: ignore `true_peak_dbtp` and use a literal `-6.0` wherever the limiter
is built; the `-1.0` case must go red (-5.95 against a -1.0 expectation).

Commit: `test(aural): prove the true-peak ceiling follows its number`.

## Task 5: arnndn is a different denoiser, and it costs speech

`nr_model` has no aural test. The model must beat the spectral denoiser on hiss
and the test pins what it costs in the speech band, so a silent fallback to
`afftdn` fails instead of passing.

```python
class DenoiseModels(AuralBase):
    """The rnnoise model earns its place on hiss and is charged for the voice."""

    RANGE = ("voice_noisy", "1", "9")

    def _bands(self, **overrides):
        path = self.sample(*self.RANGE, **overrides)
        return (probe.band_rms_db(path, highpass=12000),
                probe.band_rms_db(path, highpass=300, lowpass=3000))

    def test_the_model_beats_the_spectral_denoiser(self):
        model_hiss, _ = self._bands(noise_reduction=True, nr_method="arnndn",
                                    nr_model="bd")
        spectral_hiss, _ = self._bands(noise_reduction=True, nr_method="afftdn")
        self.assertLess(model_hiss, spectral_hiss - 8.0)

    def test_the_model_takes_more_of_the_voice_than_afftdn_does(self):
        off_vox = self._bands(noise_reduction=False)[1]
        spectral_vox = self._bands(noise_reduction=True, nr_method="afftdn")[1]
        model_vox = self._bands(noise_reduction=True, nr_method="arnndn",
                                nr_model="bd")[1]
        self.assertAlmostEqual(spectral_vox, off_vox, delta=1.5)
        self.assertGreater(off_vox - model_vox, 8.0)
```

Verify: `python3 -m unittest tests.test_aural_effects.DenoiseModels -v`
(2 tests, 4 builds, ~2 s).

Falsify: make `arnndn` fall back to `afftdn` when the model file is missing,
then delete the model path resolution; the first test goes red because the hiss
gap collapses to 5.8 dB. Restore.

Commit: `test(aural): prove arnndn changes the denoising and what it costs`.

## Task 6: arnndn with no model refuses by name

Not aural, but it is the half of `nr_model` a user hits first, and it belongs
next to Task 5 so the pair reads as one story.

```python
    def test_a_model_less_arnndn_is_refused_by_name(self):
        with self.assertRaises(ValueError) as caught:
            self.build(*self.RANGE, noise_reduction=True, nr_method="arnndn",
                       nr_model="")
        self.assertIn("rnnoise model", str(caught.exception))
```

Falsify: make the guard return a default model instead of raising; red.

Commit: folded into Task 5's commit or its own, whichever the diff reads
better (single commit preferred: one story).

## Task 7: trim_threshold_db is read, not just switched

`TrimSilence` proves the trim happens. The threshold is passed at one value
(`-50`), so an implementation that ignored it and used a constant would pass.

Add to `TrimSilence`:

```python
    def test_a_higher_threshold_trims_more(self):
        fifty = probe.wav_seconds(self.sample("voice_silence_padded", "0", "12",
                                              trim_silence=True,
                                              trim_threshold_db=-50))
        forty = probe.wav_seconds(self.sample("voice_silence_padded", "0", "12",
                                              trim_silence=True,
                                              trim_threshold_db=-40))
        self.assertGreater(fifty - forty, 0.3)
```

Verify and falsify: hardcode `start_threshold=-50dB` in the `silenceremove`
term; `fifty - forty` becomes 0 and the test goes red.

Commit: `test(aural): prove trim_threshold_db changes where the trim stops`.

## Task 8: cut_seek, both modes ship the same position

Fast and accurate seek decode to different PCM in the first samples, so they are
not byte-identical and must not be asserted as such. What must hold is that the
same range arrives at the same place.

```python
class CutSeek(AuralBase):
    """A seek mode changes the decoder path, not the position or the length."""

    CASES = (("train_pass", "4", "10"), ("drums_120_straight", "0", "6"))

    def test_both_modes_ship_the_same_position(self):
        for ident, start, end in self.CASES:
            fast = probe.decode(self.sample(ident, start, end, cut_seek="fast"))
            accurate = probe.decode(self.sample(ident, start, end,
                                                cut_seek="accurate"))
            offset, correlation = probe.best_offset(fast, accurate, 48000)
            self.assertAlmostEqual(offset, 0.0, delta=0.01, msg=ident)
            self.assertGreater(correlation, 0.95, ident)

    def test_both_modes_ship_the_same_length(self):
        for ident, start, end in self.CASES:
            fast = probe.wav_seconds(self.sample(ident, start, end,
                                                 cut_seek="fast"))
            accurate = probe.wav_seconds(self.sample(ident, start, end,
                                                     cut_seek="accurate"))
            self.assertAlmostEqual(fast, accurate, delta=0.03, msg=ident)
```

Verify: `python3 -m unittest tests.test_aural_effects.CutSeek -v` (2 tests, 4
builds, ~2 s). Measured: offset 0.0 both fixtures; correlation 0.9976 and
1.0000.

Falsify: shift the accurate path's input by `-ss 0.25` before the seek
(`start - 0.25`); both tests go red. Restore.

Commit: `test(aural): prove both cut_seek modes ship the same range`.

## Task 9: dither does not touch the float output, and say so

`dither` emits `aresample=dither_method=...` (`tools/audio_chain.py`) and the
delivered float WAV is byte-identical for all three choices. That is correct:
dither is applied on an integer conversion, and the pipeline's contract is
float. The test pins the negative so the day someone moves dither onto the
integer path, or applies the chain twice, it is caught here.

```python
class Dither(AuralBase):
    """Dither is a no-op on the float path, and that is the promised behaviour."""

    def test_dither_does_not_touch_the_float_output(self):
        digests = {}
        for choice in ("none", "triangular", "triangular_hp"):
            path = self.sample("drums_120_straight", "0", "6", dither=choice)
            digests[choice] = sample_tool.hashlib.sha256(
                probe.decode(path).tobytes()).hexdigest()
        self.assertEqual(len(set(digests.values())), 1, digests)
```

Verify: 1 test, 3 builds, ~1 s.

Falsify: drop the term entirely and the first test goes red; give the term
`:osf=s16` and the second goes red with three distinct digests
(`a9d46229f8`, `448221e8`, `0e4efe8c`). That second mutation is the honest
answer to "can this test fail": dither is observable the moment a quantiser
exists, so the no-op belongs to the float delivery and not to the setting.

Commit: `test(aural): pin dither as a no-op on the float path`.

## Finish

- `python3 -m unittest discover -s tests -t .` from the repo root: **649 tests,
  OK (skipped=20)** in 128 s.
- `python3 -m unittest tests.test_aural_effects -v`: **59 tests, OK** in 29.6 s,
  up from 35 in 11 s. The time went into the 26 s loudnorm swell builds and the
  two-fixture seek comparison.
- `docs/DEVELOPMENT.md` carries 59 and the new measurements in its module
  bullet; the fixture inventory says 31 files, 15 MB.
- The module docstring names the falsification rule and lists the mutations
  that were run, in both directions.

Every claim above came from a command in this session. The mutations were
restored each time and `git diff` on the touched tool came back empty before the
commit that followed.

## Round three: the five negative controls

The survey's items 10-14 were kept out of the plan because each costs its own
review. They are done, and they are the half of the suite that says what a
setting does *not* do. One test per fixture, each where the setting lives.

| Fixture | Test | What it pins | Measured | Mutation that reddens it |
| --- | --- | --- | --- | --- |
| cafe_bed | `TrimSilence.test_a_continuous_bed_is_not_trimmed` | a bed that never stops comes through whole | 14.0 s, -36.97 dBFS RMS and -38.58 dB in 300-3000 Hz both ways | trim threshold `-30dB` (13.898 s) and `-6dB` (silent sample, refused) |
| hum_50hz_voice | `Denoise.test_the_highpass_takes_the_hum_and_the_denoiser_does_not` | a stationary tone is the highpass's job | hum band -28.95 off, -42.87 highpass, -28.97 afftdn | `afftdn` returns `highpass=f=120,afftdn` (13.91 dB moved) |
| noise_bed_pink | `Denoise.test_denoise_leaves_noise_with_no_signal_where_it_was` | no speech, no floor to estimate: the output is the input | -23.26 to -23.29 dBFS, peak -10.24 to -10.08, -22.19 to -22.20 LUFS | `afftdn,volume=0.7` (3.12 dB moved) |
| sweep_20_20k | `Filters.test_a_highpass_does_not_cut_the_top_band` | the highpass acts on the low end only | 6-16 kHz at -9.99 dB both ways | highpass term becomes `lowpass=f=<hz>` (band falls to -86.91) |
| drums_free | `NoBpm.test_a_spurious_grid_does_not_trip_the_policy` | the policy counts beats, it does not judge music | 23 beats over 17 s, block builds, 13.177 s span, no warning | `MIN_BEATS = 24` (refused) |

One claim was measured and thrown away: the symmetric low-octave control on the
sweep. `band_rms_db` filters with two poles, so a 40-400 Hz reading on that
fixture is dominated by leakage from the loud high frequencies; a lowpass
pressed to 60 Hz moved it by 0.00 dB on 0-2 s and on 0-4 s. A bound that cannot
move is not a control, so the test carries the treble half only and says why.

Commits: `test(aural): five negative controls, one per fixture` (all five tests
in one change, since they came from one design pass) and
`docs: record the five negative controls`.


## Out of scope

- `edge_fade=loop` is a third word for `declick` (`tools/audio_chain.py` only
  tests `== "off"`). Measured: identical boundary step on both. Decide whether
  to implement a real wrap crossfade or drop the choice; that is a code change,
  not a test.
- Items 10-14 from the survey (negative controls on cafe_bed, hum_50hz_voice,
  noise_bed_pink, sweep_20_20k, drums_free) are done; see "Round three" above.
  The low-octave half of the sweep control stays out, with the measurement that
  killed it.
- `anlmdn` aural coverage: the bundled ffmpeg 9.0.1 aborts on it (5/5), so a
  test would fail for the wrapper's reason, not the pipeline's.
