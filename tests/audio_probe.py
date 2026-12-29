"""Measure a delivered sample so a setting's aural effect becomes a number.

Stdlib only, like the tools: ffmpeg, ffprobe and aubio do the signal work and
everything here parses their output or the raw PCM they hand back. The
generator in ``tests/fixtures/audio/generate.py`` and the assertions in
``tests/test_aural_effects.py`` both measure through this module, so a fixture
and the test that leans on it can never disagree about what "the noise floor"
means.

No ``TestCase`` lives here: discovery imports this module and collects nothing.
"""

import json
import math
import os
import shutil
import subprocess
import tempfile
import wave
from array import array
from pathlib import Path

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"
AUBIO = shutil.which("aubio") or "aubio"

FLOAT_WAV_TAG = 3  # WAVE_FORMAT_IEEE_FLOAT

_decode_cache = {}
_probe_cache = {}


def _spawn(argv, timeout=120):
    """Run a tool and return the completed process.

    A missing binary is reported by name: Windows' WinError 2 does not say
    which tool it could not find, so a box without aubio would otherwise look
    like a broken test instead of a missing tool.
    """
    try:
        return subprocess.run(argv, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise RuntimeError(f"{Path(argv[0]).name} is not installed or not on "
                           "PATH") from None


def _run(argv, timeout=120):
    """Run a tool, return stdout bytes. stderr rides along in the error."""
    done = _spawn(argv, timeout)
    if done.returncode != 0:
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-4:]
        raise RuntimeError(f"{Path(argv[0]).name} failed ({done.returncode}): "
                           + " | ".join(tail))
    return done.stdout


def _run_both(argv, timeout=120):
    """Run a tool, return ``(stdout, stderr)``.

    ffmpeg's filters write their meters to stderr, so anything that reads a
    printed measurement has to keep both streams.
    """
    done = _spawn(argv, timeout)
    if done.returncode != 0:
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-4:]
        raise RuntimeError(f"{Path(argv[0]).name} failed ({done.returncode}): "
                           + " | ".join(tail))
    return done.stdout, done.stderr.decode("utf-8", "replace")



def probe(path):
    """Container facts: ``sample_rate``, ``channels``, ``duration``, ``codec``."""
    path = str(path)
    if path in _probe_cache:
        return dict(_probe_cache[path])
    raw = _run([FFPROBE, "-v", "error", "-show_streams", "-show_format",
                "-of", "json", path])
    info = json.loads(raw.decode("utf-8"))
    stream = next(s for s in info["streams"] if s.get("codec_type") == "audio")
    facts = {
        "codec": stream.get("codec_name", ""),
        "sample_rate": int(stream.get("sample_rate") or 0),
        "channels": int(stream.get("channels") or 0),
        "duration": float(info.get("format", {}).get("duration")
                          or stream.get("duration") or 0.0),
    }
    _probe_cache[path] = dict(facts)
    return facts


def window_rms_db(path, start_s, length_s, rate=None):
    """RMS of one short window, for measuring a fade that only exists at an edge.

    Same one-pole-free path as ``band_rms_db``: decode straight to float and
    take the level of exactly the span asked for.
    """
    argv = [FFMPEG, "-v", "error", "-ss", f"{start_s:.6f}", "-t", f"{length_s:.6f}",
            "-i", str(path), "-vn", "-ac", "1"]
    if rate:
        argv += ["-ar", str(rate)]
    argv += ["-f", "f32le", "-acodec", "pcm_f32le", "-"]
    samples = array("f")
    samples.frombytes(_run(argv))
    return rms_db(samples)


def boundary_step(path):
    """First and last sample magnitudes: a hard cut leaves a step, a fade does not."""
    samples = decode(path, channels=1, cache=False)
    if not samples:
        return {"first": 0.0, "last": 0.0}
    return {"first": abs(samples[0]), "last": abs(samples[-1])}


def wav_layout(path):
    """Header facts for a RIFF file: format tag, rate, channels, frames.

    Read by hand rather than through ffprobe because two of these are the
    pipeline's contract and must be checked as bytes: a float tag that ffprobe
    would happily report as plain pcm, and an exact frame count.
    """
    with open(path, "rb") as fh:
        riff = fh.read(12)
        if riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
            raise ValueError(f"{path} is not a RIFF/WAVE file")
        fmt = channels = rate = 0
        tag = bits = 0
        data_bytes = 0
        while True:
            head = fh.read(8)
            if len(head) < 8:
                break
            chunk_id, size = head[:4], int.from_bytes(head[4:], "little")
            if chunk_id == b"fmt ":
                body = fh.read(size)
                tag = int.from_bytes(body[0:2], "little")
                channels = int.from_bytes(body[2:4], "little")
                rate = int.from_bytes(body[4:8], "little")
                bits = int.from_bytes(body[14:16], "little")
                if size % 2:
                    fh.seek(1, os.SEEK_CUR)
            elif chunk_id == b"data":
                data_bytes = size
                fh.seek(size + (size % 2), os.SEEK_CUR)
            else:
                fh.seek(size + (size % 2), os.SEEK_CUR)
    frame_bytes = max(1, channels * max(1, bits // 8))
    return {
        "format_tag": tag,
        "is_float": tag == FLOAT_WAV_TAG,
        "channels": channels,
        "sample_rate": rate,
        "bits": bits,
        "frames": data_bytes // frame_bytes,
        "seconds": (data_bytes / frame_bytes / rate) if rate else 0.0,
    }


def decode(path, rate=None, channels=1, cache=True):
    """Decoded PCM as ``array('f')``, mono by default.

    ``rate`` defaults to the source rate, so a comparison against a delivered
    48 kHz file asks for 48000 explicitly and lets ffmpeg do the one resample.
    """
    key = (str(path), rate, channels)
    if cache and key in _decode_cache:
        return _decode_cache[key]
    argv = [FFMPEG, "-v", "error", "-i", str(path), "-vn", "-ac", str(channels)]
    if rate:
        argv += ["-ar", str(rate)]
    argv += ["-f", "f32le", "-acodec", "pcm_f32le", "-"]
    raw = _run(argv)
    samples = array("f")
    samples.frombytes(raw)
    # A 60 s 48 kHz stereo decode is 11 MB; caching every fixture would trade
    # one test's speed for another's memory, so long files are re-decoded.
    if cache and len(samples) <= 1_000_000:
        _decode_cache[key] = samples
    return samples


def rms(samples):
    if not samples:
        return 0.0
    return math.sqrt(sum(v * v for v in samples) / len(samples))


def db(amplitude):
    """Linear amplitude to dBFS; digital silence is ``-inf``."""
    return 20.0 * math.log10(amplitude) if amplitude > 0 else float("-inf")


def rms_db(samples):
    return db(rms(samples))


def peak_db(samples):
    return db(max((abs(v) for v in samples), default=0.0))


def true_peak_dbtp(path):
    """Inter-sample peak: 4x oversample, then the peak meter.

    Resampling to 192 kHz puts the reconstructed waveform's peaks under a plain
    sample meter, which is what "true peak" means for a limiter ceiling.
    """
    _, text = _run_both([FFMPEG, "-hide_banner", "-nostats", "-i", str(path),
                         "-af", ("aresample=192000,"
                                 "astats=measure_overall=Peak_level:"
                                 "measure_perchannel=none"),
                         "-f", "null", "-"])
    return _astats_fallback(path, "Peak level dB", text)


def _astats_fallback(path, label, text):
    for line in text.splitlines():
        if label in line:
            try:
                return float(line.split(":")[-1].strip())
            except ValueError:
                continue
    raise RuntimeError(f"astats did not report {label!r} for {path}")


def band_rms_db(path, highpass=None, lowpass=None, rate=None):
    """RMS in a band, filtered first so the number is not dominated by tails.

    Two cascaded one-pole filters are enough to answer "did the low end go
    away", and they add no gain of their own at these cutoffs.
    """
    argv = [FFMPEG, "-v", "error", "-i", str(path), "-vn", "-ac", "1"]
    if rate:
        argv += ["-ar", str(rate)]
    chain = []
    if highpass:
        chain.append(f"highpass=f={highpass}:poles=2")
    if lowpass:
        chain.append(f"lowpass=f={lowpass}:poles=2")
    if chain:
        argv += ["-af", ",".join(chain)]
    argv += ["-f", "f32le", "-acodec", "pcm_f32le", "-"]
    samples = array("f")
    samples.frombytes(_run(argv))
    return rms_db(samples)


def loudness(path):
    """Integrated LUFS and loudness range from the loudnorm meter.

    The meter writes its JSON to stderr, not stdout: a stdout-only reader gets
    an empty string and silently reports nan for every file.
    """
    _, text = _run_both([FFMPEG, "-hide_banner", "-nostats", "-i", str(path),
                         "-af", "loudnorm=print_format=json", "-f", "null", "-"])
    blob = text[text.rfind("{"):text.rfind("}") + 1]
    try:
        data = json.loads(blob)
    except ValueError:
        return {"i": float("nan"), "lra": float("nan")}
    return {"i": float(data.get("input_i", "nan")),
            "lra": float(data.get("input_lra", "nan")),
            "tp": float(data.get("input_tp", "nan"))}


def pitch_hz(samples, rate, low=60.0, high=800.0):
    """Fundamental by normalized autocorrelation over the strongest window.

    Autocorrelation rather than an FFT: no numpy here, and a held note has one
    obvious period. The window is decimated to 8 kHz first, which keeps a 10 s
    fixture inside a second while still resolving everything from 60 Hz up.
    """
    if not samples:
        return 0.0
    step = max(1, int(rate // 8000))
    small_rate = rate / step
    window = min(len(samples) // step, int(small_rate * 0.4))
    if window < 64:
        return 0.0
    best_overall = 0.0
    best_pitch = 0.0
    hop = max(1, (len(samples) // step - window) // 6)
    for start in range(0, max(1, len(samples) // step - window), hop or 1):
        chunk = [samples[(start + i) * step] for i in range(window)]
        energy = sum(v * v for v in chunk)
        if energy <= 0:
            continue
        lag_min = max(2, int(small_rate / high))
        lag_max = min(int(small_rate / low), len(chunk) // 2)
        if lag_max <= lag_min + 2:
            continue
        for lag in range(lag_min, lag_max):
            corr = 0.0
            for i in range(0, len(chunk) - lag, 2):
                corr += chunk[i] * chunk[i + lag]
            corr /= energy
            if corr > best_overall:
                best_overall, best_pitch = corr, small_rate / lag
    return best_pitch



def beat_times(path, rate=48000):
    """Beat times in seconds from aubio, on a decoded WAV.

    aubio is measurably fussy: on a bare 120 BPM click it reports a first beat
    around 1.5 s and drops others outright. Measuring what it actually says is
    the point; the manifest pins that, so a tracker change shows up as drift
    instead of a mystery failure.
    """
    with tempfile.TemporaryDirectory(prefix="aubio-") as tmp:
        wav = Path(tmp) / "probe.wav"
        _run([FFMPEG, "-v", "error", "-y", "-i", str(path), "-vn", "-ac", "2",
              "-ar", str(rate), "-acodec", "pcm_s16le", str(wav)])
        raw = _run([AUBIO, "beat", "-T", "seconds", str(wav)])
    times = []
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            times.append(round(float(line), 4))
        except ValueError:
            continue
    return times


def bpm_from_beats(times):
    """Median inter-beat tempo, rounded: one missed beat must not fake a tempo."""
    gaps = [b - a for a, b in zip(times, times[1:]) if b > a]
    if not gaps:
        return 0.0
    gaps.sort()
    median = gaps[len(gaps) // 2]
    while median > 1.5:  # a dropped beat, halve until it lands in a sane range
        median /= 2.0
    return round(60.0 / median, 1) if median else 0.0


def frame_rms_db(samples, rate, frame_s=0.25):
    """Per-frame level in dB, for finding a pause and reading its floor."""
    size = max(1, int(rate * frame_s))
    out = []
    for start in range(0, len(samples) - size + 1, size):
        out.append(rms_db(samples[start:start + size]))
    return out


def pause_floor_db(samples, rate, frame_s=0.25, percentile=10):
    """The quiet tenth of the file: a noise floor that speech does not hide."""
    levels = [v for v in frame_rms_db(samples, rate, frame_s) if v > float("-inf")]
    if not levels:
        return float("-inf")
    levels.sort()
    index = max(0, min(len(levels) - 1, int(len(levels) * percentile / 100.0)))
    return levels[index]


def first_nonsilent_s(samples, rate, threshold_db=-50.0, block_ms=5.0):
    """Seconds until the signal first crosses a level and stays up briefly.

    Measured on a short RMS envelope, not on raw samples. A 220 Hz tone crosses
    zero every 109 samples at 48 kHz, so no 10 ms run of individual samples is
    ever above the threshold and a sample-wise hold reports silence for a tone
    that is plainly audible. Two blocks above threshold is the audible start.
    """
    limit = 10.0 ** (threshold_db / 20.0)
    block = max(1, int(rate * block_ms / 1000.0))
    needed = 2
    run = 0
    for start in range(0, len(samples) - block + 1, block):
        window = samples[start:start + block]
        level = math.sqrt(sum(value * value for value in window) / block)
        if level > limit:
            run += 1
            if run >= needed:
                return (start - block * (needed - 1)) / float(rate)
        else:
            run = 0
    return -1.0


def dc_mean(samples):
    return (sum(samples) / len(samples)) if samples else 0.0


def correlation(a, b):
    """Normalized zero-lag cross-correlation of two mono signals."""
    size = min(len(a), len(b))
    if not size:
        return 0.0
    num = 0.0
    ea = 0.0
    eb = 0.0
    for i in range(size):
        va, vb = a[i], b[i]
        num += va * vb
        ea += va * va
        eb += vb * vb
    if ea <= 0 or eb <= 0:
        return 0.0
    return num / math.sqrt(ea * eb)


def best_offset(samples_long, samples_short, rate, span=0.5, step_s=0.005):
    """Offset in seconds where a short clip best matches the long one.

    A town crier for the wrong module: if the cut lands a second late, the
    correlation at zero lag looks fine but the peak is elsewhere.
    """
    step = max(1, int(rate * step_s))
    reach = int(rate * span)
    best = (0.0, 0.0)
    for offset in range(-reach, reach + 1, step):
        a = samples_short
        if offset >= 0:
            b = samples_long[offset:offset + len(a)]
        else:
            a = samples_short[-offset:]
            b = samples_long[:len(a)]
        score = correlation(a, b)
        if abs(score) > abs(best[1]):
            best = (offset / float(rate), score)
    return best


def load_manifest(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def wav_seconds(path):
    return wav_layout(str(path))["seconds"]


def write_wav(path, samples_left, samples_right=None, rate=44100):
    """Write interleaved 16-bit PCM: stereo, or mono when no right channel."""
    mono = samples_right is None
    frames = bytearray()
    if mono:
        for value in samples_left:
            clipped = max(-1.0, min(1.0, value))
            frames += int(clipped * 32767.0).to_bytes(2, "little", signed=True)
    else:
        for left, right in zip(samples_left, samples_right):
            for value in (left, right):
                clipped = max(-1.0, min(1.0, value))
                frames += int(clipped * 32767.0).to_bytes(2, "little", signed=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1 if mono else 2)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(frames))
