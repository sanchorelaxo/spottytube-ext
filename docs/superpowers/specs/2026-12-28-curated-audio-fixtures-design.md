# Curated audio fixtures for aural-effect tests

Status: accepted 2026-12-28. Author: Hermes Agent with rjodouin.

## Problem

The suite proves the pipeline's plumbing: a job runs, a WAV lands, the settings
round-trip. It cannot prove the pipeline is *faithful*. Every test synthesizes a
tone or reuses whatever video a dev machine happens to have, so a bug that
changes the sound in a way that is easy to hear is only caught if it also
changes a byte count.

The consequence we want to detect is audible, so the fixtures have to be
chosen for what they make audible, and the assertions have to measure the
delivered WAV against the source, not just compare two hashes.

## Goal

A committed library of purpose-built sources plus a stdlib-only test module
that, for each setting, builds the same range twice with one value changed and
asserts the measured aural consequence on the shipped file.

## Non-goals

- No browser, no CDP, no extension. This harness stops at
  `sample_tool.build_sample(..., install=False)`.
- Not a listening test. Every assertion is a number from ffmpeg, aubio, or PCM
  in `array`.
- Not a benchmark of ElevenLabs. The API is a means to get real, musically
  complex material that a synthetic tone cannot provide.

## Constraints

1. Sources stay at 44.1 kHz. `resampler` (swr vs soxr) and `dither` only differ
   on a non-48 kHz source; pre-resampling fixtures to 48 kHz would silently
   delete two tests. One deliberate 48 kHz exception exists, `tone_48k_440`,
   because a source that is already at the deck's rate is the only material on
   which the resampler pair is a no-op, and that no-op is the control that
   proves the pair's difference is real. Every other source stays at 44.1 kHz.
2. The pipeline's contract is a plain 48 kHz float WAV. Delivered files are
   checked for `WAVE_FORMAT_IEEE_FLOAT`, 48 kHz, two channels, and an exact
   frame count.
3. aubio measures beats, and aubio is imperfect. Measured beat times are pinned
   in the manifest and compared with a tolerance, never assumed.
4. Generated audio is not byte-reproducible, so it is committed. The generator
   is opt-in, costs credits, and is never imported by a test.

## Options considered

1. ElevenLabs only. Best texture, worst guarantees: no way to request an exact
   tempo, an exact DC offset, or digital silence. A test that needs 120.0 BPM
   would measure whatever came back and assert nothing stable.
2. Synthetic only. Perfectly deterministic, and useless for voice, dynamics and
   real drums. It also fails on its own terms: measured with aubio, a bare
   1.2 kHz click at 120 BPM yielded 11 detected beats in 20 s and a first beat
   at 1.508 s, because the tracker drops beats on thin transients.
3. Hybrid, which is what we chose. ElevenLabs for material that must be
   musically real (drums, voice, dynamics, texture, motion); local deterministic
   generation for the cases that need an exact ground truth (tempo, DC, silence,
   sweeps, known SNR, keyframe containers).

## Layout

    tests/audio_probe.py            measurement helpers, stdlib only
    tests/fixtures/audio/
      generate.py                   opt-in generator (needs credits)
      manifest.json                 id, prompt, sha256, format, measured facts
      sources/                      ElevenLabs SFX, mp3 44.1 kHz 128 kbps
      derived/                      synthetic and processed fixtures
    tests/test_aural_effects.py     the assertions

`tests/audio_probe.py` holds every measurement (probe, decode, band RMS,
peak, LUFS, LRA, pitch, beat times, frame RMS, DC, correlation) so the
generator and the tests measure the same way. It contains no `TestCase`, so
discovery imports it harmlessly.

## Fixtures

ElevenLabs SFX (model `eleven_text_to_sound_v3`, `loop=False`), chosen so that
each one makes a specific setting audible:

| id | prompt | proves |
| --- | --- | --- |
| drums_120_straight | tight acoustic drum loop, kick on every beat, snare on 2 and 4, steady 120 bpm, no fills | slice_to_beat, slice_boundary, slice_pad_ms |
| drums_90_swing | lazy brushed jazz drum loop, swing feel, 90 bpm | beat picks off a fixed grid |
| drums_140_break | fast syncopated breakbeat, 140 bpm | octave errors in the tracker |
| drums_free | free jazz drum solo, no steady pulse, rubato | slice_no_bpm, MIN_SPAN |
| kick_sparse | one kick hit every two seconds, sparse, roomy | MIN_BEATS |
| drone_sub | deep sub-bass drone, truck engine idling, heavy below 50 Hz | highpass, highpass_hz |
| cymbal_shimmer | bright shimmering ride cymbal wash, metallic percussion | lowpass, lowpass_hz |
| tone_220_sustained | continuous 220 Hz analog synth drone, steady | edge_fade, edge_fade_ms |
| dynamics_swell | music box melody, very quiet, swelling into a loud brass climax | loudnorm, loudnorm_i, loudnorm_lra, loudnorm_mode |
| snare_hot | close-miked snare hits, very loud punchy transients | true_peak, true_peak_dbtp |
| voice_quiet | a calm man says one short sentence in a quiet room | VOX band, arnndn model choice |
| voice_noisy | a woman speaking in a room with loud tape hiss and electrical hum | noise_reduction, nr_model |
| sustained_cello | one sustained cello note held, steady pitch, light vibrato | speed_method atempo vs varispeed |
| train_pass | a freight train passing left to right with doppler | stereo content, cut_seek |
| rain_tin | heavy rain on a tin roof, steady | long source, broadband dither/resampler |
| cafe_bed | busy cafe ambience, chatter and clinking cups | trim_silence never goes truly silent |

Deterministic fixtures under `derived/`:

| id | built from | proves |
| --- | --- | --- |
| click_120_exact | synth | known-truth tempo, tracker warmup |
| click_140_exact | synth | known-truth tempo at the fast end |
| click_ramp_100_160 | synth | tempo drift, hard slice shrink |
| click_first_beat_tiny | synth | first beat at 0.00005 s, the ffmpeg time format guard |
| digital_silence_5s | synth | the is_digital_silence refusal |
| dc_offset_sine | synth | dc_shift on and off |
| noise_bed_pink | synth | what denoise does with no signal |
| sweep_20_20k | synth | actual highpass and lowpass cutoff frequencies |
| voice_silence_padded | voice_quiet | trim_silence, trim_threshold_db |
| hum_50hz_voice | voice_quiet | noise_reduction at a known SNR |
| snare_hot_2x | snare_hot | true_peak at 2x speed |
| rain_long_60s | rain_tin | cut_seek fast vs accurate, 42 s ceiling, encoded m4a with a fixed GOP |

## Manifest

One entry per fixture: `id`, `file`, `kind` (`sfx`, `synth`, `derived`), the
`prompt` and `model` for API sources, `derived_from`, `sha256`, `sample_rate`,
`channels`, `duration`, and the measured facts `beats`, `bpm`, `peak_dbfs`,
`lufs`. Tests read it, never re-derive values that would cost credits.

## Test design

Every case follows the same shape:

1. Point `SPOTTYTUBE_SETTINGS` at a temp JSON holding only the keys under test.
   `settings.load` merges it over schema defaults.
2. Call `build_sample(url=fixture, start_s, end_s, install=False)` twice, with
   one value changed between the calls.
3. Measure the two delivered WAVs and assert the difference in decibels,
   seconds, hertz, or samples.

Fidelity cases assert the pipeline is transparent when it should be: correct
frame count, 48 kHz float, and normalized cross-correlation against the source
above 0.98 at zero lag, which catches a wrong offset, a broken resample, or a
dropped channel. Effect cases assert direction and size: the sub band drops by
at least X dB, the pause floor drops, the pitch ratio moves by 1.5 for
varispeed and stays put for atempo, the boundary step shrinks, the peak stays
under the ceiling.

A library case keeps the fixtures honest: every manifest file exists, its
sha256 matches, and its pinned beats still match a fresh aubio run within
20 ms.

## Anti-rot

The manifest pins beat times, so an aubio upgrade that changes detection, or a
hand-edited fixture, fails the library case with the id and the drift. The
generator is the only writer of the manifest, and it refuses to overwrite an
existing API source unless `--force`, so a normal test run can never spend
credits.

## What the builder must not do

- Never read the API key from anywhere but the environment or `.env`, and never
  print it.
- Never resample a source to 48 kHz.
- Never assert a nominal tempo; assert the beats aubio reports.
- Never commit a fixture without its manifest entry, or the reverse.
