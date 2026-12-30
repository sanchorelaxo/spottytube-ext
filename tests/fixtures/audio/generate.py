#!/usr/bin/env python3
"""Build the curated fixture library under tests/fixtures/audio/.

Two kinds of fixture, on purpose:

* ``sources/``  ElevenLabs sound effects. Real drums, real voice, real
  dynamics: material a synthetic tone cannot stand in for. Costs credits, so
  every existing source is skipped unless ``--force``.
* ``derived/``  Deterministic audio built here with Python and ffmpeg. Exact
  tempo, exact DC offset, digital silence, a known SNR, a known sweep, and an
  AAC file with a fixed GOP. These are the cases where a ground truth has to be
  exact, which is precisely what an SFX model cannot promise.

Then it measures everything and writes ``manifest.json``. Tests read the
manifest and never call this module.

Usage, from the repo root:

    uv run --with elevenlabs python tests/fixtures/audio/generate.py
    uv run --with elevenlabs python tests/fixtures/audio/generate.py --force drums_120_straight
    python3 tests/fixtures/audio/generate.py --measure-only

The API key comes from ``ELEVENLABS_API_KEY`` or a ``.env`` beside the repo. It
is never printed, echoed, or written anywhere.
"""

import argparse
import hashlib
import json
import math
import os
import random
import shutil
import subprocess
import sys
import wave
from array import array
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))

from tests import audio_probe as probe  # noqa: E402

SOURCES = HERE / "sources"
DERIVED = HERE / "derived"
MANIFEST = HERE / "manifest.json"
RATE = 44100
SFX_MODEL = "eleven_text_to_sound_v3"

# id, prompt, seconds, prompt_influence, what it exists to expose
SFX = [
    ("drums_120_straight",
     "A tight acoustic drum loop, kick drum on every beat and snare on beats "
     "two and four, steady 120 bpm, dry close-miked kit, no fills, no cymbal "
     "wash, perfectly even timing",
     18.0, 0.45, "slice_to_beat, slice_boundary, slice_pad_ms"),
    ("drums_90_swing",
     "A lazy jazz drum loop played with brushes, swung eighth notes, 90 bpm, "
     "ride cymbal pattern, small warm room, no melody",
     18.0, 0.45, "beat picks off a fixed grid"),
    ("drums_140_break",
     "A fast syncopated breakbeat drum loop at 140 bpm, punchy kick and snare, "
     "tight hi-hats, no melody, no bass",
     18.0, 0.45, "tracker octave errors on syncopation"),
    ("drums_free",
     "A free jazz drum solo with no steady pulse, rubato timing, scattered "
     "cymbal and snare hits, spacious room",
     20.0, 0.5, "slice_no_bpm, MIN_SPAN, MIN_BEATS"),
    ("kick_sparse",
     "A single deep kick drum hit every two seconds, sparse, big room reverb "
     "tail, silence between the hits",
     18.0, 0.5, "MIN_BEATS on a sparse grid"),
    ("drone_sub",
     "A deep continuous sub-bass drone like a truck engine idling, heavy "
     "energy below fifty hertz, slight mechanical wobble, no rhythm",
     20.0, 0.55, "highpass, highpass_hz"),
    ("cymbal_shimmer",
     "Bright shimmering ride cymbal wash with metallic percussion, dense high "
     "frequency content, almost no low end",
     15.0, 0.5, "lowpass, lowpass_hz"),
    ("tone_220_sustained",
     "A continuous steady analog synthesizer drone at a low pitch, constant "
     "tone, no rhythm, no modulation",
     15.0, 0.6, "edge_fade, edge_fade_ms"),
    ("dynamics_swell",
     "A tiny music box melody playing very quietly, then swelling into a loud "
     "full brass section climax, very wide dynamic range",
     26.0, 0.55, "loudnorm, loudnorm_i, loudnorm_lra, loudnorm_mode"),
    ("snare_hot",
     "Close-miked snare drum hits, very loud and punchy with sharp transients, "
     "isolated hits with room ambience",
     12.0, 0.55, "true_peak, true_peak_dbtp"),
    ("voice_quiet",
     "A calm adult man speaking one short sentence slowly in a quiet recording "
     "studio, close microphone, no music, no room noise",
     12.0, 0.4, "VOX band, arnndn model choice, trim_silence"),
    ("voice_noisy",
     "A woman speaking a sentence in a room with loud tape hiss and a low "
     "electrical hum, noisy field recording, voice still intelligible",
     14.0, 0.45, "noise_reduction, nr_model"),
    ("sustained_cello",
     "One sustained cello note held for ten seconds, steady pitch, light "
     "vibrato, solo, no accompaniment",
     15.0, 0.5, "speed_method atempo vs varispeed"),
    ("train_pass",
     "A freight train passing from the left to the right with doppler shift, "
     "distant horn, steel rails, movement across the stereo field",
     20.0, 0.5, "stereo content, cut_seek"),
    ("rain_tin",
     "Heavy rain falling steadily on a tin roof, continuous, no thunder, close "
     "perspective, even density",
     20.0, 0.4, "long source, dither and resampler"),
    ("cafe_bed",
     "Busy cafe ambience with indistinct chatter, cups clinking and a coffee "
     "grinder, continuous background, never silent",
     18.0, 0.4, "trim_silence on a bed that never stops"),
]

# Derived fixtures: (id, source id or None, what it exists to expose)
DERIVED_FROM = [
    ("voice_silence_padded", "voice_quiet", "trim_silence, trim_threshold_db"),
    ("hum_50hz_voice", "voice_quiet", "a stationary hum, which afftdn ignores"),
    ("snare_hot_2x", "snare_hot", "true_peak ceiling on a 0 dBFS stereo hit"),
    ("rain_long_60s", "rain_tin", "cut_seek fast vs accurate, 42 s ceiling"),
    ("bed_long_90s", "rain_tin", "RAW_CUT_CEILING: 84s of range fits, 85s is refused"),
]

SYNTH = [
    ("click_120_exact", "known-truth tempo, tracker warmup"),
    ("click_140_exact", "known-truth tempo at the fast end"),
    ("click_ramp_100_160", "tempo drift, hard slice shrink"),
    ("pattern_short_4s", "MIN_BEATS and the no-BPM policy, 3 beats"),
    ("digital_silence_2s", "is_digital_silence refusal"),
    ("dc_offset_sine", "dc_shift on and off"),
    ("noise_bed_pink", "denoise with no signal"),
    ("sweep_20_20k", "actual highpass and lowpass cutoff"),
    ("sine_220_continuous", "edge_fade at a mid-cycle cut, speed pitch"),
    ("tone_48k_440", "resampler's no-op control: swr and soxr ship the same bytes"),
]

# Synthesised at a rate other than the 44.1 kHz library default. A 48 kHz
# source is the only way to give the resampler setting a control that must do
# nothing: the cut already pins -ar 48000, so resampling 48 kHz to 48 kHz has
# no rate to change and both choices have to deliver identical samples.
SYNTH_RATE = {"tone_48k_440": 48000}


# Encoded to mono mp3 to keep the library under a dozen megabytes. Timing and
# tempo survive the codec, and the manifest pins the beats measured *after*
# encoding, so the encoder's own delay can never silently move an assertion.
# The precision fixtures stay uncompressed on purpose: mp3 destroys a DC
# offset, cannot represent digital silence, attenuates a 20 kHz sweep tail,
# and would bury a -60 dBFS floor under its own noise.
SYNTH_MP3 = {"click_120_exact", "click_140_exact", "click_ramp_100_160",
             "pattern_short_4s", "noise_bed_pink"}


# --------------------------------------------------------------------------
# key handling: env first, then a .env beside the repo. Never printed.
# --------------------------------------------------------------------------

def api_key():
    key = os.environ.get("ELEVENLABS_API_KEY")
    if key:
        return key.strip()
    for candidate in (REPO / ".env", Path.home() / ".hermes" / ".env"):
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:].strip()
            if line.startswith("ELEVENLABS_API_KEY="):
                value = line.split("=", 1)[1].strip().strip("'\"")
                if value:
                    return value
    raise SystemExit("no ELEVENLABS_API_KEY in the environment or in a .env "
                     "beside the repo (never pass it on the command line)")


# --------------------------------------------------------------------------
# ElevenLabs
# --------------------------------------------------------------------------

def generate_sfx(entry, force=False):
    ident, prompt, seconds, influence, _ = entry
    target = SOURCES / f"{ident}.mp3"
    if target.exists() and not force:
        print(f"  skip   {ident} (already generated)")
        return target
    from elevenlabs import ElevenLabs

    client = ElevenLabs(api_key=api_key())
    print(f"  sfx    {ident} ({seconds:g}s)")
    chunks = client.text_to_sound_effects.convert(
        text=prompt,
        model_id=SFX_MODEL,
        duration_seconds=seconds,
        prompt_influence=influence,
        output_format="mp3_44100_128",
        loop=False,
    )
    with open(target, "wb") as handle:
        for chunk in chunks:
            handle.write(chunk)
    if target.stat().st_size < 1024:
        target.unlink()
        raise SystemExit(f"{ident}: response was empty")
    return target


# --------------------------------------------------------------------------
# deterministic synthesis
# --------------------------------------------------------------------------

def _beat_grid(bpm_start, bpm_end, seconds):
    """Beat times for a possibly ramping tempo, integrated beat by beat."""
    times = []
    t = 0.0
    step = 0.0
    span = max(1e-9, seconds)
    while t < seconds:
        times.append(t)
        bpm = bpm_start + (bpm_end - bpm_start) * min(1.0, t / span)
        step = 60.0 / bpm
        t += step
    return times


def _hit(buffer, start, layers, rate=RATE):
    """Add a transient at ``start`` seconds. Layers are (seconds, function)."""
    first = int(start * rate)
    for length, shape in layers:
        count = int(length * rate)
        for i in range(count):
            index = first + i
            if 0 <= index < len(buffer):
                buffer[index] += shape(i / rate)


def _kick(dt):
    if dt > 0.18:
        return 0.0
    freq = 48.0 + 62.0 * math.exp(-dt * 45.0)
    return 0.85 * math.exp(-dt * 16.0) * math.sin(2 * math.pi * freq * dt)


def _noise_hit(buffer, start, length, amplitude, decay, rng, rate=RATE):
    """A broadband transient: real snares and hats are noise, not tones."""
    first = int(start * rate)
    count = int(length * rate)
    for i in range(count):
        index = first + i
        if 0 <= index < len(buffer):
            buffer[index] += (amplitude * math.exp(-(i / rate) * decay)
                              * rng.uniform(-1.0, 1.0))


def _room_bed(buffer, amplitude, rng):
    """A low broadband floor under the whole file.

    This is not decoration, it is the reason the tracker works. Measured with
    aubio at 44.1 kHz: the same 120 BPM pattern on a digital-silence bed came
    back as 9 beats reading 79.7 BPM; add a -34 dBFS noise floor, as any real
    recording has, and it comes back as 35 beats reading 121.4 BPM. aubio's
    spectral flux needs something to stand on.
    """
    for i in range(len(buffer)):
        buffer[i] += amplitude * rng.uniform(-1.0, 1.0)


def _pattern(seconds, bpm_start, bpm_end=None, first_beat=0.0,
             bed=0.02, seed=11, sparse_every=None):
    """Kick on the beat, noise snare on two and four, noise hats on eighths.

    A bare click track is not a usable fixture: aubio dropped runs of four on
    it even with a room floor. The full pattern is what makes the measured
    beats stable enough to pin in the manifest.
    """
    rng = random.Random(seed)
    frames = int(seconds * RATE)
    buffer = array("f", [0.0]) * frames
    if bed:
        _room_bed(buffer, bed, rng)
    end = bpm_end if bpm_end else bpm_start
    for index, when in enumerate(_beat_grid(bpm_start, end, seconds)):
        if sparse_every and index % sparse_every:
            continue
        at = when + first_beat
        _hit(buffer, at, [(0.22, _kick)])
        if sparse_every is None and index % 4 in (1, 3):
            _noise_hit(buffer, at, 0.16, 0.55, 32, rng)
        if sparse_every is None:
            for half in range(2):
                _noise_hit(buffer, at + half * (60.0 / bpm_start) / 2.0,
                           0.05, 0.30, 120, rng)
    _normalize(buffer, 0.89)
    return buffer, array("f", buffer)


def _normalize(buffer, ceiling=0.89):
    """Scale in place so the loudest sample sits just under full scale.

    Summing a kick, a snare and two hats per beat lands around 1.5 full scale.
    Writing that unclamped would pin a flat-topped waveform at the DAC and the
    fixture would no longer be a known truth: the onsets aubio sees would be
    the clipper's, not the pattern's.
    """
    peak = max((abs(value) for value in buffer), default=0.0)
    if peak <= 0.0:
        return buffer
    gain = ceiling / peak
    for index in range(len(buffer)):
        buffer[index] *= gain
    return buffer



def _voss_pink(seconds, seed=12345, amplitude=0.25):
    """1/f noise from summed octave bands: deterministic, no numpy."""
    rng = random.Random(seed)
    rows = 8
    values = [rng.uniform(-1.0, 1.0) for _ in range(rows)]
    frames = int(seconds * RATE)
    out = array("f")
    scale = amplitude / rows
    for index in range(frames):
        # one row updates per frame, at its own rate: the classic Voss cascade
        for row in range(rows):
            if index % (1 << row) == 0:
                values[row] = rng.uniform(-1.0, 1.0)
        out.append(sum(values) * scale * 2.0)
    return out


def _log_sweep(seconds, f0=20.0, f1=20000.0, amplitude=0.5):
    out = array("f")
    frames = int(seconds * RATE)
    phase = 0.0
    ratio = f1 / f0
    for index in range(frames):
        t = index / frames
        freq = f0 * (ratio ** t)
        phase += 2.0 * math.pi * freq / RATE
        # fade the last 50 ms so the file does not end on a step
        fade = 1.0 if t < 0.995 else max(0.0, (1.0 - t) / 0.005)
        out.append(amplitude * fade * math.sin(phase))
    return out


def build_synth(ident):
    """Return (left, right) at 44.1 kHz for one synthetic fixture."""
    if ident == "click_120_exact":
        return _pattern(20.0, 120.0)
    if ident == "click_140_exact":
        return _pattern(20.0, 140.0)
    if ident == "click_ramp_100_160":
        return _pattern(20.0, 100.0, bpm_end=160.0)
    if ident == "pattern_short_4s":
        # aubio's tracker needs exactly 3.0 s of audio before its first beat
        # (measured), so a 4.0 s file yields 3 beats: under MIN_BEATS, over
        # MIN_SPAN. The no-BPM policy therefore has to answer, deterministically.
        return _pattern(4.0, 120.0)
    if ident == "digital_silence_2s":
        frames = int(2.0 * RATE)
        zeros = array("f", [0.0]) * frames
        return zeros, array("f", zeros)
    if ident == "dc_offset_sine":
        out = array("f")
        for index in range(int(6.0 * RATE)):
            out.append(0.2 + 0.4 * math.sin(2.0 * math.pi * 440.0 * index / RATE))
        return out, array("f", out)
    if ident == "noise_bed_pink":
        left = _voss_pink(6.0)
        right = _voss_pink(6.0, seed=999)
        return left, right
    if ident == "sweep_20_20k":
        left = _log_sweep(10.0)
        return left, array("f", left)
    if ident == "sine_220_continuous":
        # Constant amplitude, no fade, no bed. A cut anywhere inside it lands
        # mid-cycle, which is the only way an edge fade has a step to remove.
        out = array("f")
        for index in range(int(4.0 * RATE)):
            out.append(0.5 * math.sin(2.0 * math.pi * 220.0 * index / RATE))
        return out, array("f", out)
    if ident == "tone_48k_440":
        # The one fixture not at 44.1 kHz. Same tone-in, nothing-to-convert
        # shape as the sine above, rendered at the rate the pipeline delivers:
        # a cut of this file needs no rate conversion, so the resampler
        # setting has nothing to change and both choices must ship the same
        # bytes. Kept mono to hold the file under a megabyte; the upmix to
        # stereo is not a resample and applies equally to both builds.
        rate = SYNTH_RATE[ident]
        out = array("f")
        for index in range(int(4.0 * rate)):
            out.append(0.5 * math.sin(2.0 * math.pi * 440.0 * index / rate))
        return out, None
    raise SystemExit(f"unknown synthetic fixture {ident!r}")


def _stereo(path, rate=RATE):
    """Decode to two float channels, whatever the source container holds."""
    interleaved = probe.decode(path, rate=rate, channels=2)
    left = interleaved[0::2]
    right = interleaved[1::2]
    return left, right


def _fit(channel, frames):
    """Pad with silence or trim to an exact frame count."""
    if len(channel) >= frames:
        return array("f", channel[:frames])
    return array("f", channel) + array("f", [0.0]) * (frames - len(channel))


def _scale(channel, factor):
    return array("f", (v * factor for v in channel))


def build_derived(ident):
    """Return a path written into derived/, built from a committed source."""
    if ident == "voice_silence_padded":
        left, right = _stereo(SOURCES / "voice_quiet.mp3")
        mono = array("f", ((l + r) / 2.0 for l, r in zip(left, right)))
        head = int(1.5 * RATE)
        tail = int(1.0 * RATE)
        floor = _voss_pink(tail / RATE, seed=7, amplitude=10 ** (-60 / 20.0))
        out = array("f", [0.0]) * head + mono + floor
        probe.write_wav(DERIVED / f"{ident}.wav", out, None, RATE)
        return DERIVED / f"{ident}.wav"

    if ident == "hum_50hz_voice":
        left, right = _stereo(SOURCES / "voice_quiet.mp3")
        hum = 10 ** (-26 / 20.0)
        hiss = 10 ** (-52 / 20.0)
        rng = random.Random(4242)
        out = array("f")
        for index, (l, r) in enumerate(zip(left, right)):
            tone = hum * math.sin(2.0 * math.pi * 50.0 * index / RATE)
            out.append((l + r) / 2.0 + tone + hiss * rng.uniform(-1.0, 1.0))
        probe.write_wav(DERIVED / f"{ident}.wav", out, None, RATE)
        return DERIVED / f"{ident}.wav"

    if ident == "snare_hot_2x":
        # Two channels, one sample apart, both scaled to full scale. Kept
        # bar-stereo on purpose: the pipeline upmixes mono to stereo at 1/sqrt2
        # per channel (-3 dB), which would hide half of a true-peak ceiling
        # measured on the delivered file.
        left, right = _stereo(SOURCES / "snare_hot.mp3")
        shifted = array("f", right[1:] + right[:1])
        both = list(left) + list(shifted)
        peak = max((abs(v) for v in both), default=0.0)
        if peak <= 0:
            raise SystemExit("snare_hot decoded to silence")
        gain = 0.999 / peak
        probe.write_wav(DERIVED / f"{ident}.wav",
                        _scale(left, gain), _scale(shifted, gain), RATE)
        return DERIVED / f"{ident}.wav"

    if ident == "rain_long_60s":
        # AAC in m4a with a fixed GOP: the fast cut path seeks to the nearest
        # keyframe while the accurate path re-encodes from the start, and a WAV
        # has no keyframes to seek to, so this one has to be a real container.
        target = DERIVED / f"{ident}.m4a"
        probe._run([probe.FFMPEG, "-v", "error", "-y", "-stream_loop", "4",
                    "-i", str(SOURCES / "rain_tin.mp3"), "-t", "60",
                    "-c:a", "aac", "-b:a", "128k", "-g", "50",
                    "-movflags", "+faststart", str(target)])
        return target

    if ident == "bed_long_90s":
        # Ninety seconds so RAW_CUT_CEILING (MAX_LOOP_SECONDS 42 at MAX_SPEED
        # 2x = 84 s of range) can be reached and stepped over: 0-84 has to be
        # accepted, 0-85 has to be refused before ffmpeg runs. Every other
        # source is shorter than 84 s, so no cut can even ask the question.
        # Same container and GOP as the 60 s bed, for the same seek reason.
        target = DERIVED / f"{ident}.m4a"
        probe._run([probe.FFMPEG, "-v", "error", "-y", "-stream_loop", "5",
                    "-i", str(SOURCES / "rain_tin.mp3"), "-t", "90",
                    "-c:a", "aac", "-b:a", "128k", "-g", "50",
                    "-movflags", "+faststart", str(target)])
        return target

    raise SystemExit(f"unknown derived fixture {ident!r}")


# --------------------------------------------------------------------------
# manifest
# --------------------------------------------------------------------------

def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def describe(ident, path, kind, extra):
    facts = probe.probe(path)
    beats = probe.beat_times(path)
    entry = {
        "id": ident,
        "file": str(Path(path).relative_to(HERE)),
        "kind": kind,
        "sha256": sha256(path),
        "sample_rate": facts["sample_rate"],
        "channels": facts["channels"],
        "duration": round(facts["duration"], 3),
        "codec": facts["codec"],
        "beats": beats,
        "bpm": probe.bpm_from_beats(beats),
    }
    if path.suffix.lower() == ".wav":
        layout = probe.wav_layout(path)
        entry["frames"] = layout["frames"]
    try:
        entry["peak_dbfs"] = round(probe.peak_db(probe.decode(path)), 2)
    except Exception as error:  # a measurement must not lose the fixture
        entry["peak_error"] = str(error)
    try:
        loud = probe.loudness(path)
        entry["lufs"] = None if math.isnan(loud["i"]) else round(loud["i"], 2)
        entry["lra"] = None if math.isnan(loud["lra"]) else round(loud["lra"], 2)
    except Exception as error:
        entry["loud_error"] = str(error)
    entry.update(extra)
    print(f"  meas   {ident}: {entry['duration']}s, "
          f"{len(beats)} beats, {entry['bpm']} bpm")
    return entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", nargs="*", metavar="ID",
                        help="regenerate these sources (all of them if bare)")
    parser.add_argument("--only", nargs="*", metavar="ID",
                        help="limit the run to these ids")
    parser.add_argument("--measure-only", action="store_true",
                        help="refresh manifest.json from the files on disk")
    parser.add_argument("--manifest-only", action="store_true",
                        help="alias for --measure-only")
    args = parser.parse_args()

    SOURCES.mkdir(parents=True, exist_ok=True)
    DERIVED.mkdir(parents=True, exist_ok=True)
    wanted = set(args.only or [])
    force = set(args.force or [])
    measure_only = args.measure_only or args.manifest_only

    entries = []
    if not measure_only:
        print("sources (ElevenLabs)")
        for item in SFX:
            if wanted and item[0] not in wanted:
                continue
            path = generate_sfx(item, force=(not force and args.force is not None)
                                or item[0] in force)
            entries.append((item[0], path, "sfx", {
                "prompt": item[1],
                "model": SFX_MODEL,
                "requested_seconds": item[2],
                "prompt_influence": item[3],
                "proves": item[4],
            }))

        print("derived (deterministic)")
        for ident, source, proves in DERIVED_FROM:
            if wanted and ident not in wanted:
                continue
            path = build_derived(ident)
            entries.append((ident, path, "derived", {
                "derived_from": source,
                "proves": proves,
            }))
        for ident, proves in SYNTH:
            if wanted and ident not in wanted:
                continue
            left, right = build_synth(ident)
            if ident in SYNTH_MP3:
                path = DERIVED / f"{ident}.mp3"
                scratch = DERIVED / f"{ident}.tmp.wav"
                probe.write_wav(scratch, left, right, RATE)
                probe._run([probe.FFMPEG, "-v", "error", "-y", "-i", str(scratch),
                            "-c:a", "libmp3lame", "-b:a", "128k", "-ar", str(RATE),
                            "-ac", "1", str(path)])
                scratch.unlink(missing_ok=True)
            else:
                path = DERIVED / f"{ident}.wav"
                probe.write_wav(path, left, None, SYNTH_RATE.get(ident, RATE))
            entries.append((ident, path, "synth", {"proves": proves}))

    if not entries:
        # measurement pass over everything already on disk
        for item in SFX:
            path = SOURCES / f"{item[0]}.mp3"
            if path.exists():
                entries.append((item[0], path, "sfx", {
                    "prompt": item[1], "model": SFX_MODEL,
                    "requested_seconds": item[2],
                    "prompt_influence": item[3], "proves": item[4],
                }))
        for ident, source, proves in DERIVED_FROM:
            for suffix in (".wav", ".m4a"):
                path = DERIVED / f"{ident}{suffix}"
                if path.exists():
                    entries.append((ident, path, "derived", {
                        "derived_from": source, "proves": proves,
                    }))
                    break
        for ident, proves in SYNTH:
            for suffix in (".mp3", ".wav"):
                path = DERIVED / f"{ident}{suffix}"
                if path.exists():
                    entries.append((ident, path, "synth", {"proves": proves}))
                    break

    print("measuring")
    manifest = {"generated_by": "tests/fixtures/audio/generate.py",
                "fixtures": {}}
    for ident, path, kind, extra in entries:
        manifest["fixtures"][ident] = describe(ident, path, kind, extra)
    # A partial run must not delete the measurements of fixtures it skipped;
    # an entry whose file is gone must not survive, though, or the manifest
    # starts describing audio nobody has.
    if args.only or measure_only:
        if MANIFEST.exists():
            try:
                previous = json.loads(MANIFEST.read_text(encoding="utf-8"))
            except ValueError:
                previous = {}
            for ident, entry in (previous.get("fixtures") or {}).items():
                if (HERE / entry.get("file", "")).is_file():
                    manifest["fixtures"].setdefault(ident, entry)
    manifest["fixtures"] = dict(sorted(manifest["fixtures"].items()))
    MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
    print(f"wrote {MANIFEST} ({len(manifest['fixtures'])} fixtures)")


if __name__ == "__main__":
    main()
