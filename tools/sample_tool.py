#!/usr/bin/env python3
"""Spotykach sample tool — media URL + time range -> a slot on the instrument.

Turns any yt-dlp supported URL (or a local file) plus a start/end time into a
native Spotykach WAV and puts it on the target tape. Delivery prefers USB: the
unit is asked to switch into transfer mode and the sample is written straight
to the deck. If no unit is reachable, a mounted SD card is used instead.

Why this exists: pulling a 30 s slice of a source into the Spotykach by hand is
a handful of steps that break in known ways — ranged downloads return 403, the
stale system downloader fails on signature challenges, and a WAV written with a
WAVE_FORMAT_EXTENSIBLE header loads silently as nothing. Each of those is
handled here once.

Pipeline:
    1. find a transport (USB first, SD card second) — before any download
    2. resolve the newest usable downloader, fetch the audio once, cached
    3. cut [start, end) with ffmpeg
    4. rewrite the header as plain IEEE float via wav_builder
    5. place the sample on the tape chain (bump into slot 1, or append)

Ordering:
    Tapes play in device order B G P R T Y, six slots each, files always named
    1.WAV .. 6.WAV. In bump mode a new sample takes slot 1 and every occupied
    slot behind it moves one place down the chain — 1.WAV bumps into 2.WAV,
    B/6.WAV bumps into G/1.WAV, and so on, each move renaming the file to its
    new slot. A file can only fall off (and get saved to the card ROOT with a
    timestamp suffix) when the last slot of the chain, Y/6, is full; otherwise
    it always lands in the next directory in order. Nothing is ever deleted.
    Append mode takes the first free slot instead and never moves anything.

Deck maximum loop is 42 s of STORED audio: the picked range divided by the
speed it was heard at. A 63 s range at 1.5x is a 42 s sample and is accepted;
anything that would play longer on the deck is refused rather than silently
truncated.

Sources:
    The downloader is a parameter, not an assumption. ``--source generic``
    (default) treats the URL as an opaque identifier; ``--source youtube``
    additionally parses the video id. The pipeline is identical either way.

Usage:
    python sample_tool.py --url 'https://example.org/watch/abc' \\
        --start 6:40 --end 7:10

    # a local file works too — same pipeline, no download
    python sample_tool.py --url /path/track.wav --start 12:45 --end 13:15 \\
        --mode append

    # what can take a sample right now (used by the GUI)
    python sample_tool.py --status --json
"""

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audio_chain as ac  # noqa: E402
import beat_slice as bs  # noqa: E402
import cards  # noqa: E402
import sk_install  # noqa: E402
import settings as st_settings  # noqa: E402
import volumes  # noqa: E402
import wav_builder as wb  # noqa: E402

# Deck ceiling from the manual: 42 s max loop per deck.
MAX_LOOP_SECONDS = 42.0

# Playback rates a player offers. The deck ceiling applies to what gets
# stored: the picked range divided by the speed it was heard at.
MIN_SPEED = 0.25
MAX_SPEED = 2.0

# The cut is an intermediate, never the file the deck plays: the longest
# source range any speed can still bring back onto the deck is 42 s at the
# player's 2x maximum. The real limit is on the retimed output.
RAW_CUT_CEILING = MAX_LOOP_SECONDS * MAX_SPEED

# wav_builder writes a bare 44-byte canonical WAV header, no fact/ext chunks.
PLAIN_WAV_HEADER = 44

#: Tape a new sample is written to unless another is named.
DEFAULT_TAPE = "B"

DEFAULT_CACHE = Path.home() / ".hermes" / "cache" / "spotykach"


class CardNotFound(RuntimeError):
    """No SD card with an SK/ folder could be located."""


class TransportMissing(RuntimeError):
    """Neither USB nor a card can take a sample right now."""


# --- sources --------------------------------------------------------------

_YOUTUBE_PATTERNS = (
    re.compile(r"(?:v=|/v/|/embed/|/shorts/|/live/)([A-Za-z0-9_-]{11})"),
    re.compile(r"youtu\.be/([A-Za-z0-9_-]{11})"),
)


@dataclass(frozen=True)
class Source:
    """How to identify the thing behind a URL, and what to call it."""

    name: str
    id_patterns: tuple = ()
    description: str = ""

    def identify(self, url):
        """A stable id for this URL, or None for a local path."""
        text = str(url)
        if Path(text).exists():
            return None
        for pattern in self.id_patterns:
            match = pattern.search(text)
            if match:
                return match.group(1)
        # Anything else still needs a stable cache key; hash the URL itself so
        # an unidentified source is cached and reused like any other.
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return digest[:16]


SOURCES = {
    "generic": Source("generic", (), "any URL the downloader supports"),
    "youtube": Source("youtube", _YOUTUBE_PATTERNS, "video URLs with a parseable id"),
}

DEFAULT_SOURCE = "generic"


def resolve_source(name=None):
    """The :class:`Source` for ``name``, defaulting to generic handling."""
    key = (name or DEFAULT_SOURCE).strip().lower()
    if key not in SOURCES:
        raise ValueError(
            f"unknown source {name!r}; known sources: {', '.join(sorted(SOURCES))}"
        )
    return SOURCES[key]


def source_id(url, source=None):
    """A stable identifier for ``url`` under ``source``, or None for a file."""
    return resolve_source(source).identify(url)


@dataclass
class SampleResult:
    source: str
    source_id: str | None
    start: float
    end: float
    tape: str
    slot: int
    segment_path: Path
    installed: bool
    transport: str | None = None
    shifted: int = 0
    archived: Path | None = None
    card_path: Path | None = None
    speed: float = 1.0
    mode: str = "append"
    warning: str | None = None
    # Length of the WAV that ships, after the speed and any beat cut: the
    # picked range (end - start) is only where it came from.
    seconds: float | None = None
    # True when the "card" was the folder chosen to stand in for it.
    folder: bool = False

    def as_dict(self):
        return {
            "source": self.source,
            "source_id": self.source_id,
            "start": self.start,
            "end": self.end,
            "tape": self.tape,
            "slot": self.slot,
            "segment": str(self.segment_path),
            "installed": self.installed,
            "transport": self.transport,
            "shifted": self.shifted,
            "archived": str(self.archived) if self.archived else None,
            "card_path": str(self.card_path) if self.card_path else None,
            "speed": self.speed,
            "mode": self.mode,
            "warning": self.warning,
            "seconds": self.seconds,
            "folder": self.folder,
        }


# --- time parsing --------------------------------------------------------


def parse_time(value):
    """Parse ``SS``, ``MM:SS`` or ``HH:MM:SS`` into seconds (float)."""
    if isinstance(value, bool):
        raise ValueError(f"invalid time {value!r}")
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError(f"invalid time {value!r}: negative")
        return float(value)

    text = str(value).strip()
    if not text:
        raise ValueError("invalid time '': empty")

    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"invalid time {text!r}: too many fields")

    try:
        numbers = [int(p) for p in parts]
    except ValueError:
        raise ValueError(f"invalid time {text!r}") from None

    if any(n < 0 for n in numbers):
        raise ValueError(f"invalid time {text!r}: negative")
    # Everything but the leading field is a minutes/seconds field.
    if any(n > 59 for n in numbers[1:]):
        raise ValueError(f"invalid time {text!r}: field above 59")

    if len(numbers) == 1:
        return float(numbers[0])
    if len(numbers) == 2:
        minutes, seconds = numbers
        return float(minutes * 60 + seconds)
    hours, minutes, seconds = numbers
    return float(hours * 3600 + minutes * 60 + seconds)


def validate_speed(value):
    """Return a playback rate as a float, or raise :class:`ValueError`.

    The accepted range is what a player offers, 0.25x to 2x. ``None`` means
    normal speed, which is also what an old request without the field means.
    """
    if value is None:
        return 1.0
    if isinstance(value, bool):
        raise ValueError(f"invalid speed {value!r}")
    try:
        speed = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"invalid speed {value!r}: not a number") from None
    if not math.isfinite(speed) or not (MIN_SPEED <= speed <= MAX_SPEED):
        raise ValueError(
            f"invalid speed {speed:g}: outside {MIN_SPEED:g}x-{MAX_SPEED:g}x"
        )
    return speed


def atempo_chain(speed):
    """ffmpeg filters that turn the source into the speed that was heard.

    ``atempo`` accepts one stage per 0.5x-2x step, so 0.25x is two halves. At
    1x nothing is added: a needless resample costs accuracy for no reason.
    """
    speed = validate_speed(speed)
    if abs(speed - 1.0) < 1e-9:
        return []
    stages = []
    remaining = speed
    while remaining < 0.5 - 1e-9:
        stages.append(0.5)
        remaining /= 0.5
    while remaining > 2.0 + 1e-9:
        stages.append(2.0)
        remaining /= 2.0
    stages.append(remaining)
    return [f"atempo={stage:.6g}" for stage in stages]


# --- small helpers -------------------------------------------------------


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def archive_target(card, cache):
    """Where a sample that falls off the end of the chain is kept.

    Nothing is ever deleted: the file pushed off the last slot is renamed
    with a timestamp suffix and saved to the card ROOT, where it is visible
    the moment the card is mounted, without digging through SK/. Over USB
    there is no filesystem to write to, so a mounted card still wins; with no
    card at all the archive falls back to the local cache directory.
    """
    if card is not None and (Path(card) / "SK").is_dir():
        try:
            if os.access(Path(card), os.W_OK):
                return Path(card)
        except OSError:
            pass
    return Path(cache) / "archive"


def _version_tuple(text):
    parts = re.findall(r"\d+", text)[:4]
    return tuple(int(p) for p in parts) if parts else ()


_ENVIRONMENT_KEYS = (
    ("HKEY_LOCAL_MACHINE",
     r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ("HKEY_CURRENT_USER", "Environment"),
)


def refresh_windows_path(environ=None):
    """Append PATH folders that installers added after this process started.

    Windows copies PATH into a process when it starts. A terminal opened
    before ``winget install yt-dlp.yt-dlp``, and every VS Code terminal until
    VS Code itself restarts, keeps the old copy, so the new program is not
    found and restarting the bridge in that window does not help. The registry
    holds the current PATH. Folders already present keep their order.
    """
    if os.name != "nt":
        return
    import winreg

    environ = os.environ if environ is None else environ
    current = [p for p in environ.get("PATH", "").split(os.pathsep) if p]
    known = {os.path.normcase(p.rstrip("\\/")) for p in current}
    added = []
    for hive, key in _ENVIRONMENT_KEYS:
        try:
            with winreg.OpenKey(getattr(winreg, hive), key) as handle:
                value, _ = winreg.QueryValueEx(handle, "Path")
        except OSError:
            continue
        for folder in value.split(";"):
            folder = winreg.ExpandEnvironmentStrings(folder.strip())
            name = os.path.normcase(folder.rstrip("\\/"))
            if folder and name not in known:
                known.add(name)
                added.append(folder)
    if added:
        environ["PATH"] = os.pathsep.join(current + added)


def resolve_downloader(candidates=None):
    """Pick the newest working yt-dlp.

    The distro copy is routinely months behind and fails on current signature
    challenges with an HTTP 403 on the media request, so version order decides,
    not PATH order.
    """
    if candidates is None:
        candidates = []
        found = shutil.which("yt-dlp")
        if found:
            candidates.append(Path(found))
        if os.name == "nt":
            # pip puts yt-dlp.exe in a Scripts folder that is often not on
            # PATH, the per-user one most of all.
            for scheme in ("nt_user", "nt"):
                folder = sysconfig.get_path("scripts", scheme)
                exe = folder and shutil.which("yt-dlp", path=folder)
                if exe:
                    candidates.append(Path(exe))
        else:
            candidates.append(Path.home() / ".local" / "bin" / "yt-dlp")
            candidates.append(Path("/usr/local/bin/yt-dlp"))

    best, best_version = None, ()
    for candidate in candidates:
        candidate = Path(candidate) if candidate else None
        if not candidate or not candidate.exists():
            continue
        try:
            out = subprocess.run([str(candidate), "--version"],
                                 capture_output=True, encoding="utf-8",
                                 errors="replace", timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode != 0:
            continue
        version = _version_tuple(out.stdout.strip())
        if version and version > best_version:
            best, best_version = candidate, version

    if best is None:
        if os.name == "nt":
            raise RuntimeError(
                "no usable yt-dlp found; install it with "
                "winget install yt-dlp.yt-dlp"
            )
        raise RuntimeError(
            "no usable yt-dlp found; install one with "
            "pip install -U yt-dlp or drop the binary in ~/.local/bin"
        )
    return best


def node_binary():
    """A JS runtime for the downloader's signature solving, or None."""
    for candidate in (shutil.which("node"),
                      Path.home() / ".hermes" / "node" / "bin" / "node",
                      Path("/usr/bin/node")):
        if candidate and Path(candidate).exists():
            return Path(candidate)
    return None


def _mounted_fat_roots():
    """Mount points of mounted vfat/exfat filesystems (drive letters on Windows)."""
    return volumes.fat_roots()


def find_card(roots=None):
    """Return the Spotykach card to write to (a root with SK/), or None.

    The card chosen in the panel when it is in; else the only card with SK/;
    else None, also when several have one and none is chosen (cards.pick).
    Probes are guarded: system vfat mounts such as /recovery are unreadable for
    a normal user, and one PermissionError must not abort the scan.
    """
    if roots is None:
        roots = _mounted_fat_roots()
    return cards.pick(roots)


def _unmounted_fat_devices():
    """Block devices holding a vfat/exfat filesystem that nothing has mounted."""
    try:
        out = subprocess.run(["lsblk", "-J", "-o", "NAME,FSTYPE,MOUNTPOINT"],
                             capture_output=True, encoding="utf-8",
                             errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    try:
        tree = json.loads(out.stdout)
    except ValueError:
        return []
    devices = []
    for node in tree.get("blockdevices", []):
        for child in node.get("children") or []:
            if child.get("fstype") in ("vfat", "exfat") and not child.get("mountpoint"):
                devices.append(Path("/dev") / child["name"])
    return devices


def autodetect_card(search_roots=None, try_mount=True):
    """Locate the card, mounting an inserted-but-unmounted one when possible."""
    if search_roots is not None:
        return find_card(roots=search_roots)

    card = find_card()
    if card is not None:
        return card
    if not try_mount:
        return None

    mounted_any = False
    for device in _unmounted_fat_devices():
        result = subprocess.run(["udisksctl", "mount", "-b", str(device)],
                                capture_output=True, encoding="utf-8",
                                errors="replace")
        if result.returncode == 0:
            mounted_any = True
    return find_card() if mounted_any else None


@dataclass
class CardStatus:
    """What a card root looks like right now, for `--check-card` and errors."""

    root: Path
    sk: Path
    writable: bool
    free_bytes: int
    slots: dict          # "B/1.WAV" -> bytes, or None when the slot is empty
    tapes_present: list  # tape folders that exist under SK/
    tapes_missing: list  # tape folders the firmware expects but that are absent


def card_status(root):
    """Inspect a card root without changing anything.

    `SK/` is what makes a volume the Spotykach card; the six tape folders
    (B G P R T Y) are what the firmware expects inside it. Loose slots inside
    them are normal — an empty track is just an empty track — so only the
    folders are counted as structure.
    """
    root = Path(root)
    sk = root / "SK"
    free, writable = volumes.space(root)

    tapes_present, tapes_missing = [], []
    for letter in sorted(wb.TAPES):
        (tapes_present if (sk / letter).is_dir() else tapes_missing).append(letter)

    slots = {}
    for tape in sk_install.TAPE_ORDER:
        for track in range(1, sk_install.SLOTS_PER_TAPE + 1):
            path = sk / tape / f"{track}.WAV"
            slots[f"{tape}/{track}.WAV"] = path.stat().st_size if path.is_file() else None
    return CardStatus(root=root, sk=sk, writable=writable, free_bytes=free,
                      slots=slots, tapes_present=tapes_present,
                      tapes_missing=tapes_missing)


def structure_problems(status):
    """Every way this card deviates from the expected layout, worst first."""
    problems = []
    if not status.sk.is_dir():
        problems.append("no SK/ folder")
    if status.sk.is_dir() and status.tapes_missing:
        problems.append("missing tape folder(s) " + " ".join(status.tapes_missing))
    if not status.writable:
        problems.append("mounted read-only")
    return problems


def blocking_problems(status):
    """Problems a write cannot fix by itself; missing tape folders are not one.

    `_install` creates absent tape folders as part of writing the slot, so only
    a missing `SK/` or a read-only mount actually stops a build. `--check-card`
    still reports the soft ones, because "is this card laid out right" and "can
    I write to it" are two different questions.
    """
    problems = []
    if not status.sk.is_dir():
        problems.append("no SK/ folder — not a Spotykach card")
    if not status.writable:
        problems.append("mounted read-only")
    return problems


def require_card(card=None, search_roots=None):
    """Return the card root or raise :class:`CardNotFound` saying why.

    Runs before any download or cut, so an unplugged card costs nothing.
    """
    if card is not None:
        root = Path(card)
        if not root.is_dir():
            raise CardNotFound(
                f"{root} is not a mounted directory. Insert the card and re-run "
                f"— the Spotykach only reads it at power-up, so the card has to "
                f"be in before you turn the unit on."
            )
        return root

    root = autodetect_card(search_roots=search_roots)
    if root is not None:
        return root

    seen = [Path(r) for r in (search_roots if search_roots is not None
                              else _mounted_fat_roots())]
    several = cards.several(seen)
    if several:
        raise CardNotFound(
            f"{len(several)} Spotykach cards are in "
            f"({', '.join(str(p) for p in several)}): choose one in the "
            "panel's card list, or point --card at it."
        )
    if seen:
        raise CardNotFound(
            "a card-like volume is present but none has an SK/ folder "
            f"(looked in {', '.join(str(p) for p in seen)}). Point --card at "
            "the Spotykach card's mount point."
        )
    raise CardNotFound(
        "no SD card found. Insert the Spotykach card and re-run — it is "
        "checked before anything is downloaded, and the unit only reads the "
        "card at power-up."
    )


# --- media ---------------------------------------------------------------

def _with_fallback(fmt):
    """Append the whole-file fallback unless the selector already has one.

    A selector that names only audio-only streams is refused by yt-dlp on a
    page serving one combined file ("Requested format is not available"), which
    is what a player handing over a direct media URL looks like. Making the
    whole file the last resort keeps the preference in charge wherever an
    audio-only stream exists and lets the muxed case through instead of
    failing the sample.
    """
    fmt = str(fmt or "").strip()
    if not fmt:
        return "best"
    alternatives = [part.strip() for part in fmt.split("/")]
    if any(part in ("best", "worst", "b", "w") for part in alternatives):
        return fmt
    return f"{fmt}/best"


SECTION_PAD_SECONDS = 1.0


def _section(span):
    """Bounds for a ranged download, or ``None`` for the whole file.

    ``span`` is ``(start, end)`` in seconds. A second of headroom on each side
    keeps any filter priming or decoder warm-up out of the cut. Clamped at zero
    so a sample taken from the first seconds still asks for a legal range.
    """
    if not span:
        return None
    start, end = (float(value) for value in span)
    return max(0.0, start - SECTION_PAD_SECONDS), end + SECTION_PAD_SECONDS


WHOLE_FILE_WARNING = (
    "fetched the whole file: this downloader cannot cut a range, so the job "
    "downloaded all of it instead of just the picked seconds"
)


@dataclass
class Download:
    """A source file on disk, and how much of it was fetched.

    ``offset`` is the second the file starts at, so the cut is measured from
    there: a ranged download begins at its section's first second, a whole
    file at zero. ``fallback`` is true when the caller asked for a range and
    the downloader refused it or delivered a stub, which is the only case
    where a job silently costs a whole download instead of a few seconds.
    """

    path: Path
    id: str | None = None
    offset: float = 0.0
    fallback: bool = False


def _origin(url):
    """The scheme and host of ``url`` as a Referer, or ``None`` for a file.

    A downloader that fetches the media itself (ffmpeg, whenever a range is
    cut) does not inherit the extractor's headers. A CDN that checks where the
    request came from answers 410 to every segment without this, which reads
    downstream as "the site is broken" rather than "the header was missing".
    """
    parts = urlsplit(str(url))
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}/"


def ensure_source(url, cache_dir, source=None, download_format=None, span=None,
                  media=None):
    """Return a :class:`Download`; downloads once and reuses the cache.

    ``download_format`` is the yt-dlp ``-f`` selector; it defaults to the
    ``download_format`` setting, read per call so a settings save applies to the
    next download without a restart.

    ``span`` is the range the caller is about to cut. When it is given the
    downloader fetches only that part of the stream (``--download-sections``)
    instead of the whole file, which is the difference between seconds and
    minutes on an hour-long film: the segment is what a 12 s sample needs, not
    the other 85 minutes. A downloader that cannot cut a range still gets the
    job done; the result says so with ``fallback``.

    ``media`` is the playlist or file a player was fed, sent along by the page.
    It is only tried after ``url`` itself fails, because a signed media URL
    expires and is refused without the page's Referer, while a page URL is
    neither: a site the downloader can extract always takes the page route.
    """
    path = Path(str(url))
    if path.exists():
        return Download(path)

    page = str(url)
    resolved = resolve_source(source)
    sid = resolved.identify(page)
    if sid is None:
        raise ValueError(f"{page!r} does not exist as a file")

    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    request = _section(span)
    tag = sid if request is None else f"{sid}_sec_{request[0]:g}-{request[1]:g}"
    cached = _downloaded(cache_dir, tag)
    if cached:
        if request is None or _section_landed(cached[0], request):
            return Download(cached[0], sid,
                            request[0] if request is not None else 0.0)
        cached[0].unlink(missing_ok=True)

    fmt = _with_fallback(download_format or st_settings.load().get("download_format")
                         or st_settings.defaults()["download_format"])
    tool = resolve_downloader()
    node = node_binary()
    base = [str(tool), "--no-warnings", "-f", fmt]
    if node is not None:
        base += ["--js-runtimes", f"node:{node}"]
    referer = _origin(page)

    def fetch(target, section, target_url, ask_referer):
        cmd = base + ["-o", str(cache_dir / f"{target}.%(ext)s")]
        if section is not None:
            cmd += ["--download-sections", f"*{section[0]:g}-{section[1]:g}"]
        if ask_referer and referer:
            cmd += ["--referer", referer]
        cmd.append(str(target_url))
        try:
            return subprocess.run(cmd, capture_output=True, encoding="utf-8",
                                  errors="replace",
                                  timeout=SECTION_DOWNLOAD_TIMEOUT)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(
                cmd, 124, "",
                f"downloader timed out after {SECTION_DOWNLOAD_TIMEOUT}s")

    # The page first, the player's own media URL only if the page will not
    # extract. Both are asked for a range before either is asked for the whole
    # file: a full download is the last resort, never the second step.
    urls = [page] if not media or str(media) == page else [page, str(media)]
    live, broadcast_start = _live_probe(tool, node, urls)
    if request is not None and live:
        direct = _sample_live(tool, node, fmt, urls, request, cache_dir, tag,
                              referer, broadcast_start=broadcast_start)
        return Download(direct, sid, request[0], False)
    last = None
    stub = False
    for section in ([request] if request is not None else []) + [None]:
        target = tag if section is not None else sid
        if section is None:
            whole = _downloaded(cache_dir, sid)
            if whole:
                return Download(whole[0], sid, 0.0, request is not None)
        for target_url in urls:
            # The extractor sets its own Referer for a plain download; only the
            # range cut (taken by ffmpeg) and a bare media URL need ours.
            ask = section is not None or target_url != page
            result = fetch(target, section, target_url, ask)
            got = _downloaded(cache_dir, target)
            if result.returncode == 0 and got:
                if section is not None and not _section_landed(got[0], section):
                    got[0].unlink(missing_ok=True)
                    stub = True
                    last = result
                    continue
                offset = section[0] if section is not None else 0.0
                fallback = section is None and request is not None
                return Download(got[0], sid, offset, fallback)
            last = result
        if stub:
            direct = _fetch_range_with_ffmpeg(
                tool, node, fmt, urls, section, cache_dir, tag, referer)
            if direct is not None:
                return Download(direct, sid, section[0], False)
    detail = (last.stderr or last.stdout).strip().splitlines()
    tail = detail[-1] if detail else "no output"
    raise RuntimeError(f"downloader failed: {tail}")


def _downloaded(cache_dir, tag):
    """Finished downloads for ``tag``, ignoring partial and state files."""
    found = sorted(cache_dir.glob(f"{tag}.*"))
    return [p for p in found if p.suffix not in (".part", ".ytdl")]


def _media_seconds(path):
    """Duration of a media file in seconds, or ``0.0`` if it cannot be read."""
    result = subprocess.run(
        [wb.ffprobe(), "-v", "error",
         "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        return 0.0
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0


def _section_landed(path, section):
    """True when a ranged download actually delivered the requested range.

    yt-dlp can exit 0 after writing a stub: a live-derived replay with no
    content length answers a sectioned request with one AAC packet, 23 ms of
    audio, and no error. Trusting that file turns into a cut-time "source is
    shorter than the requested range" failure, so the range is measured
    against what actually landed instead of against the exit code.
    """
    asked = section[1] - section[0]
    return _media_seconds(path) >= asked / 2


def _is_playlist(url):
    """True for an HLS manifest URL (a moving target, not a seekable file)."""
    path = urlsplit(str(url)).path.lower()
    return path.endswith(".m3u8") or "/hls_playlist/" in path


SECTION_DOWNLOAD_TIMEOUT = 300
MEDIA_RESOLVE_TIMEOUT = 60
LIVE_PROBE_TIMEOUT = 60
HLS_REQUEST_TIMEOUT = 20
HLS_RETRIES = 3


class RangeNotBroadcast(ValueError):
    """The stream has not aired the requested range yet.

    The contract is the caller's: a live range is only sampled once it has
    aired, and the UI is the side that picks such a range and waits for it.
    The tool never stalls a job until a live stream catches up.
    """


@dataclass
class LiveSegment:
    """One HLS segment of a live playlist, placed on the broadcast clock."""

    url: str
    start: float
    duration: float


def full_playlist_url(url):
    """``url`` without the ``_HLS_skip`` hint, which truncates the manifest.

    The widget's player is fed a manifest carrying ``_HLS_skip=YES``. That
    manifest lists the live edge as its first segment (``SKIPPED-SEGMENTS``),
    so history cannot be read or placed from it.
    """
    parts = urlsplit(str(url))
    query = [(key, value) for key, value in parse_qsl(parts.query,
                                                      keep_blank_values=True)
             if key != "_HLS_skip"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                       urlencode(query), parts.fragment))


def _parse_stamp(text):
    text = text.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def parse_live_playlist(text, base_url, broadcast_start=None):
    """Segments of an HLS playlist with their banked broadcast second.

    Position comes from ``#EXT-X-PROGRAM-DATE-TIME``, not from summing
    ``#EXTINF``: on the x.com replay the summed durations drift +16.3 s from
    the timestamps, so counting segments picks the wrong audio. A segment
    without its own stamp starts where the previous one ended.

    What second zero *is* differs per site, and the browser's player is the
    reference: it counts the broadcast from its start, not from the first
    segment a playlist happens to list. Three cases:

    * a broadcast start is known (yt-dlp's ``release_timestamp``): every
      stamp is placed at its wall-clock distance from that start. YouTube's
      DVR window opens at media sequence 333 and its first stamp is 1674.277 s
      in, while 333 x 5 s says 1665 s, so the sequence clock is 9.3 s early;
    * no start is known and the playlist opens at the broadcast itself
      (``#EXT-X-MEDIA-SEQUENCE`` 0 or 1, as Rumble's whole-broadcast window
      does): the first listed segment is second 0, not sequence x duration;
    * otherwise the window starts at media sequence x segment duration.

    Between two stamps the EXTINF durations only shape the grid if they agree
    with the wall clock (within 10 per cent); when they disagree the stamp
    re-anchors the grid, which is what a discontinuity or dropped segments look
    like. When they agree the interval is scaled so the next stamp lands
    exactly on its wall-clock second, because sites like Rumble round EXTINF to
    0.01 s and 32 segments of that add up to seconds of drift.
    """
    lines = [raw.strip() for raw in text.splitlines()]
    sequences = [line.split(":", 1)[1].strip() for line in lines
                 if line.startswith("#EXT-X-MEDIA-SEQUENCE:")]
    control = [line.split(":", 1)[1].strip() for line in lines
               if line.startswith("#EXT-X-TARGETDURATION:")]
    try:
        media_sequence = int(sequences[0]) if sequences else 0
    except ValueError:
        media_sequence = 0

    entries = []
    pending_stamp = None
    pending_duration = None
    for line in lines:
        if not line:
            continue
        if line.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            try:
                pending_stamp = _parse_stamp(line.split(":", 1)[1])
            except ValueError:
                pending_stamp = None
            continue
        if line.startswith("#EXTINF:"):
            value = line.split(":", 1)[1].split(",", 1)[0]
            try:
                pending_duration = max(float(value), 0.0)
            except ValueError:
                pending_duration = None
            continue
        if line.startswith("#"):
            continue
        entries.append((urljoin(base_url, line), pending_duration or 0.0,
                        pending_stamp))
        pending_stamp = None
        pending_duration = None
    if not entries:
        return []

    durations = [entry[1] for entry in entries]
    # The segment duration is the one the segments really have: Rumble
    # declares TARGETDURATION 4 while every segment is 2 s.
    step = next((duration for duration in durations if duration > 0), 0.0)
    if step == 0.0:
        try:
            step = float(control[0]) if control else 0.0
        except ValueError:
            step = 0.0
    opens_at_start = media_sequence <= 1
    window_offset = 0.0 if opens_at_start else media_sequence * step

    marks = [(index, entry[2]) for index, entry in enumerate(entries)
             if entry[2] is not None]
    if marks and broadcast_start is not None:
        placed = [stamp.timestamp() - broadcast_start for _, stamp in marks]
    elif marks:
        first = marks[0][1]
        placed = [window_offset + (stamp - first).total_seconds()
                  for _, stamp in marks]

    starts = [0.0] * len(entries)
    if not marks:
        position = window_offset
        for index, duration in enumerate(durations):
            starts[index] = position
            position += duration
        return [LiveSegment(entries[i][0], starts[i], durations[i])
                for i in range(len(entries))]

    scale = None
    for pair in range(len(marks) - 1):
        (begin, _), (end, _) = marks[pair], marks[pair + 1]
        span = sum(durations[begin:end])
        delta = placed[pair + 1] - placed[pair]
        rate = delta / span if span > 0 else 0.0
        if not 0.9 <= rate <= 1.1:
            rate = 1.0
        scale = rate
        position = placed[pair]
        for index in range(begin, end):
            starts[index] = position
            position += durations[index] * rate
        starts[end] = placed[pair + 1]
    first_index, last_index = marks[0][0], marks[-1][0]
    starts[first_index] = placed[0]
    for index in range(first_index - 1, -1, -1):
        starts[index] = max(0.0, starts[index + 1] - durations[index])
    starts[last_index] = placed[-1]
    tail = 1.0 if scale is None else scale
    for index in range(last_index + 1, len(entries)):
        starts[index] = starts[index - 1] + durations[index - 1] * tail
    return [LiveSegment(entries[i][0], starts[i], durations[i])
            for i in range(len(entries))]


def locate_live_range(segments, start, end):
    """Segments overlapping ``[start, end)``; refuses a range not aired yet."""
    if not segments:
        raise RuntimeError("the live playlist lists no segments")
    edge = max(segment.start + segment.duration for segment in segments)
    if end > edge + 0.01:
        raise RangeNotBroadcast(
            f"requested range not yet broadcast: asked for {start:g}-{end:g}s "
            f"but the stream has aired {edge:.1f}s")
    chosen = [segment for segment in segments
              if segment.start < end and segment.start + segment.duration > start]
    if not chosen:
        raise RuntimeError(
            f"the live playlist does not cover {start:g}-{end:g}s")
    return chosen


def _http_get(url, referer, timeout=HLS_REQUEST_TIMEOUT):
    headers = {
        "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
        "Accept": "*/*",
    }
    if referer:
        headers["Referer"] = referer
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _http_get_retry(url, referer):
    last = None
    for attempt in range(1, HLS_RETRIES + 1):
        try:
            return _http_get(url, referer)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            last = error
            if attempt < HLS_RETRIES:
                time.sleep(0.2 * attempt)
    raise RuntimeError(f"{url.rsplit('/', 1)[-1]} failed: {last}")


def _live_probe(tool, node, urls):
    """``(is_live, broadcast_start)`` as the downloader reports them.

    ``broadcast_start`` is seconds since the epoch, or ``None`` when the site
    does not publish one. It is what the browser's player counts its timeline
    from, so it anchors the live segments on the player's clock.
    """
    for url in urls:
        cmd = [str(tool), "--no-warnings", "--skip-download", "--simulate",
               "--print", "%(is_live)s %(release_timestamp)s"]
        if node is not None:
            cmd += ["--js-runtimes", f"node:{node}"]
        cmd.append(str(url))
        try:
            found = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                                   errors="replace", timeout=LIVE_PROBE_TIMEOUT)
        except subprocess.TimeoutExpired:
            continue
        lines = (found.stdout or "").strip().splitlines()
        if found.returncode == 0 and lines:
            fields = lines[-1].split()
            live = fields and fields[0].strip().lower() == "true"
            start = None
            if len(fields) > 1 and fields[1] not in ("NA", "None"):
                try:
                    start = float(fields[1])
                except ValueError:
                    start = None
            return bool(live), start
    return False, None


def _sample_live(tool, node, fmt, urls, section, cache_dir, tag, referer,
                 broadcast_start=None):
    """Fetch ``section`` from a live HLS playlist by downloading its segments.

    No ffmpeg seek and no yt-dlp section download: on a live manifest ffmpeg
    cannot seek, so it waits out the offset at the live edge and hands back
    the wrong part of the broadcast. Segments are addressed by their
    program-date-time instead, then cut locally where seeking is safe.
    """
    media_url = _resolve_media_url(tool, node, fmt, urls)
    if not media_url or not _is_playlist(media_url):
        raise RuntimeError(
            "live stream: the resolved URL is not an HLS playlist, so the "
            "range cannot be sampled without downloading the whole stream")
    media_url = full_playlist_url(media_url)
    text = _http_get_retry(media_url, referer).decode("utf-8", "replace")
    segments = parse_live_playlist(text, media_url, broadcast_start=broadcast_start)
    chosen = locate_live_range(segments, section[0], section[1])

    joined = Path(cache_dir) / f"{tag}.concat.ts"
    dst = Path(cache_dir) / f"{tag}.wav"
    try:
        with open(joined, "wb") as out:
            for segment in chosen:
                out.write(_http_get_retry(segment.url, referer))
        lead = max(0.0, section[0] - chosen[0].start)
        duration = section[1] - section[0]
        # Decoded, not stream-copied: a copy seeks to the nearest keyframe,
        # which on 2 s segments moves the clip up to a second off the second
        # that was asked for. The cut is what gives the sample its position.
        cut = subprocess.run(
            [wb.ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
             "-ss", f"{lead:g}", "-t", f"{duration:g}", "-i", str(joined),
             "-vn", "-c:a", "pcm_s16le", str(dst)],
            capture_output=True, encoding="utf-8", errors="replace",
            timeout=SECTION_DOWNLOAD_TIMEOUT)
        if cut.returncode != 0 or not dst.is_file():
            raise RuntimeError(
                f"live stream: cutting the fetched segments failed: "
                f"{cut.stderr.strip() or 'ffmpeg returned no output'}")
        if not _section_landed(dst, section):
            raise RuntimeError(
                "live stream: the fetched segments did not cover "
                f"{section[0]:g}-{section[1]:g}s")
        return dst
    finally:
        joined.unlink(missing_ok=True)
        if not dst.is_file():
            dst.unlink(missing_ok=True)


def _resolve_media_url(tool, node, fmt, urls):
    """The media URL the downloader resolves for the first working address."""
    for url in urls:
        cmd = [str(tool), "--no-warnings", "-f", fmt, "-g"]
        if node is not None:
            cmd += ["--js-runtimes", f"node:{node}"]
        cmd.append(str(url))
        try:
            found = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                                   errors="replace", timeout=MEDIA_RESOLVE_TIMEOUT)
        except subprocess.TimeoutExpired:
            continue
        lines = (found.stdout or "").strip().splitlines()
        if found.returncode == 0 and lines:
            return lines[0].strip()
    return None


def _fetch_range_with_ffmpeg(tool, node, fmt, urls, section, cache_dir, tag,
                             referer):
    """Fetch only ``section`` by seeking on the resolved media URL.

    A stub from yt-dlp's own ranged download does not mean the CDN cannot
    serve a range: resolving the stream URL with ``-g`` and letting ffmpeg
    ``-ss`` to the second returns just those seconds in one request, so the
    whole file is not pulled for a 12 s sample. Returns the file when the
    range landed, else ``None``.
    """
    media_url = _resolve_media_url(tool, node, fmt, urls)
    if not media_url:
        return None
    if _is_playlist(media_url):
        # A playlist is not a file: ffmpeg's -ss on an HLS manifest counts
        # from the current DVR window, not from the start of the broadcast, so
        # the cut would be the right length from the wrong place. yt-dlp's own
        # fragment-aware section download is the only thing that gets this
        # right, and when it stubs, the whole file is the honest fallback.
        return None
    suffix = ".webm" if "webm" in media_url else ".m4a"
    dst = Path(cache_dir) / f"{tag}{suffix}"
    cmd = [wb.ffmpeg(), "-hide_banner", "-loglevel", "error", "-y"]
    if referer and media_url.startswith(("http://", "https://")):
        cmd += ["-referer", referer]
    cmd += ["-ss", f"{section[0]:g}", "-t", f"{section[1] - section[0]:g}",
            "-i", media_url, "-vn", "-c", "copy", str(dst)]
    cut = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                         errors="replace")
    if cut.returncode == 0 and dst.is_file() and _section_landed(dst, section):
        return dst
    dst.unlink(missing_ok=True)
    return None


def wav_seconds(path):
    """Length of a plain Spotykach WAV, counted from its data chunk."""
    size = Path(path).stat().st_size
    frames = max(size - PLAIN_WAV_HEADER, 0) / (4 * wb.CHANNELS)
    return frames / wb.SAMPLE_RATE


def is_digital_silence(path, chunk=1 << 16):
    """True when every sample byte past the header is zero.

    A cut can come out the right length and still be *digital* silence, which
    the deck loads as a silent sample. ffmpeg is no help here: the de-click
    tapers are absolute times on the filter graph's clock, and one anchored
    outside the kept range holds gain 0 across the whole cut, so ffmpeg exits
    0 with no warning on stderr (see :func:`audio_chain.cut_filters` and
    :func:`_graph_origin`). Only the delivered bytes can tell.
    """
    with open(path, "rb") as handle:
        handle.seek(PLAIN_WAV_HEADER)
        while True:
            block = handle.read(chunk)
            if not block:
                return True
            if any(block):
                return False


def _overall_dc_offset(stderr):
    """Pull the mean DC offset out of ffmpeg ``astats`` stderr.

    The value lives in the ``Overall`` block, labelled exactly
    ``DC offset: <float>``. Raises :class:`RuntimeError` when the block or the
    line is missing rather than returning 0.0: ``dc_shift`` was turned on
    deliberately, and a silent zero would leave it doing nothing.
    """
    lines = stderr.splitlines()
    overall = -1
    for i, line in enumerate(lines):
        if line.rstrip().endswith("Overall"):
            overall = i
    if overall < 0:
        raise RuntimeError(
            "dc_shift: ffmpeg astats output carried no Overall block, so the "
            "DC offset could not be measured"
        )
    for line in lines[overall + 1:]:
        if "DC offset:" in line:
            try:
                return float(line.split("DC offset:", 1)[1].strip())
            except ValueError:
                raise RuntimeError(
                    "dc_shift: ffmpeg astats output carried no parseable "
                    f"DC offset line ({line.strip()!r})"
                ) from None
    raise RuntimeError(
        "dc_shift: ffmpeg astats output carried no DC offset line, so the "
        "offset could not be measured"
    )


def _source_seek_args(src, start, seconds, seek="fast"):
    """The shared ``-ss``/``-t``/``-i`` argv for a ranged ffmpeg read.

    ``seek="fast"`` (the default) puts the range *before* ``-i``: ffmpeg seeks
    to the nearest keyframe and decodes forward, which is quick on a long
    source. ``seek="accurate"`` puts the input first and the range after it, so
    ffmpeg decodes from the file start and honours the in-point exactly on a
    long/compressed source. Both range flags move together: ``-t`` before
    ``-i`` would cap how much is read, and an output ``-ss`` would then drop a
    further slice, yielding a cut one range short. Any value other than
    ``"accurate"`` reads as fast. The DC probe, the loudnorm measurement and
    the cut pass build this identically or they drift, so it lives in one
    place.
    """
    if seek == "accurate":
        return ["-i", str(src), "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}"]
    return ["-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(src)]


def _graph_origin(seek, start):
    """The filter graph's clock for a cut's first sample, from its seek mode.

    The filters in the cut chain see timestamps, and *where* they start depends
    on where the range sits: ``-ss``/``-t`` before ``-i`` (fast) make ffmpeg
    rebase the timeline to the cut, so the first kept sample is 0; with the
    range after ``-i`` (accurate) the demuxer decodes from the file start and
    the muxer drops the head only after the filters, so the chain runs on the
    source's own clock and the first kept sample is at ``start``.

    :func:`audio_chain.cut_filters` anchors the de-click tapers with this, and a
    taper outside the kept range holds its terminal gain across the whole cut:
    a correct-length, all-zero WAV, written with ffmpeg exiting 0.
    """
    return float(start) if seek == "accurate" else 0.0


def _probe_dc_offset(src, start, seconds, seek="fast"):
    """Measure the source's mean DC offset over the cut range (one pass).

    Spawned only when :func:`audio_chain.needs_dc_probe` is true, so the
    default path never grows a second ffmpeg pass. A failed probe raises
    :class:`RuntimeError` naming ``dc_shift`` rather than returning 0.0, which
    would silently leave the shift off. ``seek`` is threaded through so the
    probe reads the same range the cut will.
    """
    cmd = [
        wb.ffmpeg(), "-hide_banner",
        *_source_seek_args(src, start, seconds, seek),
        "-af", "astats", "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                            errors="replace")
    if result.returncode != 0:
        raise RuntimeError(
            "dc_shift: the ffmpeg astats probe failed "
            f"({result.stderr.strip()})"
        )
    return _overall_dc_offset(result.stderr)


def _parse_loudnorm_json(stderr):
    """Map a pass-1 loudnorm measurement onto pass-2 flags, or raise.

    A linear :func:`extract_segment` reads the source's loudness from a
    ``loudnorm=...:print_format=json`` pass. That pass must *not* use
    ``-loglevel error`` — that swallows the block. The JSON arrives on stderr
    with ``input_i``, ``input_tp``, ``input_lra``, ``input_thresh`` and
    ``target_offset``; this returns the exact flag names pass 2 expects.
    Raises :class:`RuntimeError` naming ``loudnorm`` when the block is absent
    or unreadable, rather than normalising blind.
    """
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, re.S)
    if not match:
        raise RuntimeError(
            "loudnorm: ffmpeg printed no measurement block on stderr, so the "
            "linear pass had nothing to correct with"
        )
    try:
        block = json.loads(match.group(0))
        return {
            "measured_I": float(block["input_i"]),
            "measured_TP": float(block["input_tp"]),
            "measured_LRA": float(block["input_lra"]),
            "measured_thresh": float(block["input_thresh"]),
            "offset": float(block["target_offset"]),
        }
    except (ValueError, KeyError) as error:
        raise RuntimeError(
            f"loudnorm: the measurement block was unreadable ({error})"
        ) from None


def _probe_loudnorm(src, start, seconds, cfg, loudnorm_i, dc_offset=0.0,
                    seek="fast"):
    """Measure the source's loudness over the cut range (one pass, linear mode).

    Spawned only when :func:`audio_chain.needs_loudnorm_probe` is true. The
    pass applies the same cut chain the correction pass will, minus the
    ``loudnorm`` term itself, so the reading matches the audio about to be
    corrected (a DC shift or silence trim would shift it otherwise). The
    measurement's target must equal the correction's target: ``target_offset``
    depends on it. ``seek`` is threaded through so the measurement reads the
    same range the cut will -- and anchors its tapers to the same graph-clock
    origin. A failed pass raises :class:`RuntimeError` naming ``loudnorm``.
    """
    chain = ac.cut_filters(cfg, seconds, dc_offset, loudnorm=False,
                           t0=_graph_origin(seek, start))
    measure = (ac.loudnorm_filter(cfg, loudnorm=True, loudnorm_i=loudnorm_i)
               + ":print_format=json")
    cmd = [
        wb.ffmpeg(), "-hide_banner",
        *_source_seek_args(src, start, seconds, seek),
        "-af", f"{chain},{measure}" if chain else measure,
        "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                            errors="replace")
    if result.returncode != 0:
        raise RuntimeError(
            "loudnorm: the linear measurement pass failed "
            f"({result.stderr.strip()})"
        )
    return _parse_loudnorm_json(result.stderr)


def extract_segment(src, dst, start, seconds, loudnorm=False, loudnorm_i=-16.0,
                    cfg=None):
    """Cut ``[start, start+seconds)`` and write a native Spotykach WAV.

    No speed is applied here: this is the plain slice, an intermediate. The
    deck ceiling applies to the retimed output; :func:`retime_segment` is the
    pass that re-times it and enforces the 42 s stored limit at every speed.

    ``loudnorm`` runs ffmpeg's EBU R128 filter over the cut so every sample
    lands at the same perceived loudness; ``loudnorm_i`` is the target in
    LUFS. True peak and LRA come from ``cfg`` (``loudnorm_tp``/``loudnorm_lra``)
    when a settings dict is given, else the customary -1.5 / 11.

    ``cfg`` is a full settings dict (as :func:`settings.load` returns). When it
    is given, the advanced cut-pass filters — high-pass, DC shift, silence trim
    and the edge de-click — are prepended to the ``-af`` chain via
    :func:`audio_chain.cut_filters`, and loudnorm closes it. When ``cfg``
    selects ``loudnorm_mode == "linear"``, the cut becomes a *measured
    two-pass*: a first pass measures the source's loudness (one extra ffmpeg
    run, see :func:`_probe_loudnorm`) and its JSON feeds ``linear=true`` in the
    cut. When ``cfg`` is ``None`` the behaviour is exactly as before — the
    legacy single-command loudnorm — which is what keeps the default path
    byte-for-byte identical.

    Enforces the absolute envelope here as well: :data:`RAW_CUT_CEILING` is
    the longest range any player speed can still fit on the deck (42 s at the
    2x maximum), so a direct library call cannot cut a range no speed saves.
    """
    src, dst = Path(src), Path(dst)
    if seconds > RAW_CUT_CEILING + 1e-9:
        raise ValueError(
            f"segment is {seconds:g}s; {RAW_CUT_CEILING:g}s is the longest "
            f"range any speed fits on a {MAX_LOOP_SECONDS:g}s deck"
        )
    dst.parent.mkdir(parents=True, exist_ok=True)
    rough = dst.with_name(dst.stem + ".cut.wav")

    # The cut_seek mode is read once and threaded through all three passes, so
    # the DC probe, the loudnorm measurement and the cut decode the same range.
    seek = "accurate" if ac.accurate_seek(cfg) else "fast"
    # The de-click tapers are absolute times on the filter graph's clock, and
    # where that clock starts follows the seek shape: a taper anchored to the
    # cut alone lands in the source's past under the accurate seek and holds
    # gain 0 across the whole cut.
    t0 = _graph_origin(seek, start)

    cmd = [
        wb.ffmpeg(), "-y", "-loglevel", "error",
        *_source_seek_args(src, start, seconds, seek),
    ]
    af_parts = []
    if cfg is not None:
        dc_offset = 0.0
        if ac.needs_dc_probe(cfg):
            dc_offset = _probe_dc_offset(src, start, seconds, seek)
        measured = None
        if ac.needs_loudnorm_probe(cfg, loudnorm):
            measured = _probe_loudnorm(src, start, seconds, cfg, loudnorm_i,
                                       dc_offset, seek)
        chain = ac.cut_filters(cfg, seconds, dc_offset, loudnorm=loudnorm,
                               loudnorm_i=loudnorm_i, measured=measured, t0=t0)
        if chain:
            af_parts.append(chain)
    elif loudnorm:
        # No settings dict: the legacy single-command hardcode, unchanged so
        # the default path stays byte-for-byte identical.
        af_parts.append(f"loudnorm=I={float(loudnorm_i):g}:TP=-1.5:LRA=11")
    if af_parts:
        cmd += ["-af", ",".join(af_parts)]
    cmd += [
        "-c:a", wb.PCM_FMT, "-ar", str(wb.SAMPLE_RATE), "-ac", str(wb.CHANNELS),
        str(rough),
    ]
    result = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                            errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {result.stderr.strip()}")

    try:
        # Re-header as plain IEEE float; the cut inherits ffmpeg's EXTENSIBLE
        # header, which the firmware does not read.
        wb.convert(rough, dst)
    finally:
        rough.unlink(missing_ok=True)

    # A start time past the end of the source makes ffmpeg write a header with
    # no samples. That loads on the Spotykach as silence, so refuse it. With
    # silence trim on, a shorter-than-requested segment is the whole point, so
    # only a genuinely empty file (no audio at all) is refused.
    got = wav_seconds(dst)
    if cfg is not None and cfg.get("trim_silence"):
        too_short = got <= 0.0
    else:
        too_short = got < seconds - max(0.25, seconds * 0.01)
    if too_short:
        dst.unlink(missing_ok=True)
        raise RuntimeError(
            f"source is shorter than the requested range: asked for "
            f"{seconds:.2f}s from {start:.2f}s, got {got:.2f}s (empty or "
            f"truncated segment)"
        )

    # The second half of the same trap: the right length is not proof of
    # content. An all-zero cut loads on the deck as a silent sample, and
    # ffmpeg reports nothing, so only the delivered bytes can tell.
    if is_digital_silence(dst):
        dst.unlink(missing_ok=True)
        raise RuntimeError(
            f"the cut of {start:.2f}s..{start + seconds:.2f}s from "
            f"{Path(src).name} is digital silence (every sample zero), which "
            f"loads on the deck as a silent sample: check the source range and "
            f"the cut filters"
        )
    return dst


def retime_video_filter(speed):
    """The ``setpts`` expression for a speed, for callers that keep video.

    ``setpts`` scales timestamps, so a clip that should last ``1/speed`` as
    long multiplies them by ``1/speed``: 0.5x (heard slow) needs 2*PTS. The
    naive ``0.5*PTS`` would halve the length and play twice as fast.
    """
    speed = validate_speed(speed)
    return f"setpts={1.0 / speed:.6g}*PTS"


SPEED_METHODS = ("atempo", "varispeed")


def retime_segment(src, dst, speed, method="atempo"):
    """Re-record ``src`` at ``speed``, writing the sample the deck stores.

    A second ffmpeg pass over the already-sliced segment, exactly like
    ``ffmpeg -i in -filter setpts=... out`` for a video: nothing about the cut
    changes, only how long the result lasts. ``atempo`` is the audio twin of
    ``setpts`` — ``atempo=s`` and ``setpts=PTS/s`` stretch a clip identically —
    and it is what applies here because a Spotykach sample is a bare 48 kHz
    float WAV with no video stream.

    ``method``:
        atempo      time-stretch, pitch stays put (default)
        varispeed   pitch follows speed, like a tape slowing down —
                    ``asetrate`` re-reads the stream at a different clock and
                    ``aresample`` brings it back to 48 kHz

    Both produce the same duration on the deck. 1x copies the cut through
    untouched under either method: no resample, no generation loss.
    """
    src, dst = Path(src), Path(dst)
    speed = validate_speed(speed)
    if method not in SPEED_METHODS:
        raise ValueError(
            f"unknown speed method {method!r} ({' or '.join(SPEED_METHODS)})"
        )
    dst.parent.mkdir(parents=True, exist_ok=True)

    # The deck limit applies at every speed, 1x included: this is the last
    # gate before the file the deck will actually play.
    seconds = wav_seconds(src)
    plays = seconds / speed
    if plays > MAX_LOOP_SECONDS + 1e-9:
        raise ValueError(
            f"{seconds:g}s at {speed:g}x plays for {plays:.2f}s; a deck holds "
            f"{MAX_LOOP_SECONDS:g}s max — shorten the range or raise the speed"
        )

    if abs(speed - 1.0) < 1e-9:
        if src.resolve() != dst.resolve():
            shutil.copyfile(src, dst)
        return dst

    if method == "varispeed":
        af = f"asetrate={wb.SAMPLE_RATE * speed:g},aresample={wb.SAMPLE_RATE}"
    else:
        af = ",".join(atempo_chain(speed))
    rough = dst.with_name(dst.stem + ".retime.wav")
    cmd = [
        wb.ffmpeg(), "-y", "-loglevel", "error",
        "-i", str(src),
        "-af", af,
        "-c:a", wb.PCM_FMT, "-ar", str(wb.SAMPLE_RATE), "-ac", str(wb.CHANNELS),
        str(rough),
    ]
    result = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                            errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {result.stderr.strip()}")

    try:
        wb.convert(rough, dst)
    finally:
        rough.unlink(missing_ok=True)

    got = wav_seconds(dst)
    if got < plays - max(0.25, plays * 0.01):
        dst.unlink(missing_ok=True)
        raise RuntimeError(
            f"re-timed {seconds:.2f}s at {speed:g}x, expected {plays:.2f}s, "
            f"got {got:.2f}s"
        )
    return dst


def apply_final_filters(path, cfg):
    """Run the advanced chain's final pass over ``path``, in place.

    The last pass, applied *after* :func:`retime_segment`, so the true-peak
    limiter protects the file the deck actually stores at every speed —
    including 1x, where :func:`retime_segment` only copies the cut and spawns
    no ffmpeg at all. Returns ``path``.

    A no-op (and no process) when :func:`audio_chain.final_filters` is ``None``,
    which is the default, so the default build gains nothing. Otherwise it is a
    single ffmpeg spawn: ffmpeg filters and strips the container to raw float
    on stdout and the plain Spotykach header is written here through the
    vendor writer, so the pass costs one ffmpeg process rather than the two a
    cut/re-time pass spends.
    """
    filters = ac.final_filters(cfg)
    if not filters:
        return path
    path = Path(path)
    cmd = [
        wb.ffmpeg(), "-y", "-loglevel", "error",
        "-i", str(path),
        "-af", filters,
        "-f", "f32le", "-c:a", wb.PCM_FMT,
        "-ar", str(wb.SAMPLE_RATE), "-ac", str(wb.CHANNELS),
        "-",
    ]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"ffmpeg failed: {result.stderr.decode(errors='replace').strip()}"
        )
    wb._write_plain_float_wav(path, result.stdout, wb.SAMPLE_RATE, wb.CHANNELS)
    return path


# --- status --------------------------------------------------------------


def status_report(card=None, search_roots=None):
    """What can take a sample right now — the single source of truth for the GUI.

    ``ready`` is what the widget colours: False means neither transport is
    usable, which is the red state.
    """
    report = {
        "usb": {"present": False, "detail": ""},
        "card": {"present": False, "root": None, "writable": False, "detail": ""},
        "transport": None,
        "ready": False,
    }

    try:
        port = sk_install.sk_usb.find_serial_port(wait=0.0)
        midi = sk_install.sk_usb.find_midi_port()
        report["usb"]["present"] = bool(port or midi)
        report["usb"]["detail"] = (
            "in transfer mode" if port else
            "connected, will switch to transfer mode" if midi else
            "not connected" if sk_install.sk_usb.SUPPORTED else
            "USB transfer is not available on this system yet"
        )
    except Exception as error:                       # noqa: BLE001 — status never raises
        report["usb"]["detail"] = str(error)

    root = Path(card) if card else None
    if root is None:
        try:
            root = autodetect_card(search_roots=search_roots)
        except Exception as error:                   # noqa: BLE001
            report["card"]["detail"] = str(error)
            root = None

    if root is not None and (root / "SK").is_dir():
        info = card_status(root)
        report["card"].update({
            "present": True,
            "root": str(root),
            "writable": info.writable,
            "detail": "mounted" if info.writable else "mounted read-only",
        })
        try:
            chosen_folder = cards.folder()
        except Exception:                            # noqa: BLE001
            chosen_folder = ""
        if chosen_folder and cards.same(root, chosen_folder):
            report["card"]["folder"] = True
            report["card"]["detail"] = ("folder in place of the card" if info.writable
                                        else "folder in place of the card, read-only")
    elif root is not None:
        report["card"]["detail"] = f"{root} has no SK/ folder"
    else:
        try:
            several = cards.several(search_roots if search_roots is not None
                                    else _mounted_fat_roots())
        except Exception:                            # noqa: BLE001
            several = []
        report["card"]["detail"] = (
            f"{len(several)} cards with an SK folder; none chosen" if several
            else "no card mounted")
        report["card"]["several"] = [str(p) for p in several]

    if report["usb"]["present"]:
        report["transport"] = "usb"
    elif report["card"]["present"] and report["card"]["writable"]:
        report["transport"] = "card"
    report["ready"] = report["transport"] is not None
    try:
        report["hint"] = not_ready_hint(report, search_roots)
    except Exception:                                # noqa: BLE001 — status never raises
        report["hint"] = None
    return report


def not_ready_hint(report, roots=None):
    """The panel's not-ready line when the card needs the user, else None.

    Several cards with SK/ and none chosen: writing to the wrong one is worse
    than asking, and the panel lists them below the line. A drive without SK/
    that can take one is named, since a freshly formatted card has none until
    the Spotykach saves to it, and the panel offers to create it. Linux lists
    every FAT mount, /boot/efi included, so only Windows, which lists
    removable drives only, calls a locked drive a locked card (as
    cards.listing does).
    """
    if report["ready"]:
        return None
    card = report["card"]
    if card.get("several"):
        return (f"{len(card['several'])} Spotykach cards are in: choose the "
                "one to use below")
    if card["present"] and card.get("folder"):
        return f"the folder {card['root']} is read-only: choose another folder below"
    if card["present"]:
        return f"the card in {card['root']} is read-only: check its lock switch"
    roots = list(_mounted_fat_roots() if roots is None else roots)
    for root in roots:
        # Only a card that can take the folder gets the button, so only that
        # one is worth sending the user to.
        if volumes.space(root)[1]:
            return (f"{root} has no SK folder: if it is the Spotykach's card, "
                    "choose \"Set up as Spotykach card\" below")
    if roots and os.name == "nt":
        return f"the card in {roots[0]} is read-only: check its lock switch"
    chosen_folder = cards.folder()
    if chosen_folder:
        return (f"the folder {chosen_folder} is not there: connect its drive, "
                "or choose another folder below")
    if sk_install.sk_usb.SUPPORTED:
        return ("no Spotykach found: connect it over USB (rear USB-C port), put "
                "its SD card in a card reader, or choose a folder below")
    return ("no card found: put the Spotykach's SD card in a card reader, or "
            "choose a folder below")


def _plausible(transport, card_root):
    """Is there anything to deliver to? Presence only — never switches mode."""
    preferred = (transport or "auto").lower()
    if preferred in ("auto", "usb"):
        if (sk_install.sk_usb.find_serial_port(wait=0.0)
                or sk_install.sk_usb.find_midi_port()):
            return True
        if preferred == "usb":
            return False
    if preferred in ("auto", "card") and card_root is not None:
        return (Path(card_root) / "SK").is_dir()
    return False


def _device_lock_path():
    """The lock file serialising device access; env override for tests."""
    override = os.environ.get("SPOTTYTUBE_WRITE_LOCK")
    if override:
        return Path(override)
    return st_settings.config_path().parent / "device.lock"


def _lock_handle(handle):
    """Take an exclusive lock on ``handle``, blocking until it is free."""
    if os.name == "nt":
        import msvcrt
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                time.sleep(0.05)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock_handle(handle):
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def device_lock():
    """Serialise every touch of the one physical device, across processes.

    Several jobs may run at once (the bridge's ``max_threads``), and their
    downloads and cuts may overlap. The USB port and the SD card cannot: two
    writers on the same tape interleave the chain, and two openers fight over
    one serial port. The lock is a file, so it holds between the bridge's tool
    subprocesses and a hand-run CLI alike; the kernel drops it if the process
    dies, and the bridge's job timeout kills a stuck one.
    """
    path = _device_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        _lock_handle(handle)
        try:
            yield
        finally:
            _unlock_handle(handle)


def deliver(transport, card_root, tape, data, archive_dir, mode="bump", attempts=2):
    """Open a transport and put ``data`` on ``tape``, opening it late.

    The unit leaves transfer mode on its own after a few seconds of silence, so
    the transport is opened here, immediately before the write, and never held
    across a download and an ffmpeg pass. The open, the write and the close all
    sit inside :func:`device_lock`, so concurrent jobs wait their turn instead
    of interleaving slots on one tape. A drop before anything reached the tape
    is retried once: the tape is still untouched, so starting over is safe. A
    drop after a write is not retried — the bump is not idempotent.
    """
    last = None
    for attempt in range(attempts):
        chosen = None
        try:
            with device_lock():
                chosen = sk_install.open_transport(
                    transport or "auto", card_root=card_root, archive_dir=archive_dir)
                try:
                    return sk_install.install_sample(
                        chosen, tape, data, archive_dir=archive_dir, mode=mode)
                finally:
                    chosen.close()
        except sk_install.NoTransport as error:
            raise TransportMissing(
                "cannot deliver the sample — " + "; ".join(error.reasons)) from None
        except sk_install.sk_usb.TransferDropped as error:
            last = error
            if getattr(chosen, "wrote", False) or attempt + 1 >= attempts:
                raise
            time.sleep(0.5)
    raise last


def _slice_policy_outcome(cfg, message):
    """What the ``slice_no_bpm`` policy says about ``message``, or ``None``.

    One rule for both ways a cut can fail to happen -- no usable BPM in the
    sample, or no aubio to find one -- so the policy reads the same either way.
    """
    policy = cfg.get("slice_no_bpm")
    if policy == "skip":
        return None
    if policy == "block":
        raise RuntimeError(message)
    return message


def _apply_beat_slice(segment, cfg):
    """Trim a finished segment to its own beats, when the operator asked.

    Reads the four slice settings. Runs after the re-time and the final
    filters so a speed change cannot move the beats out from under the cut.
    Returns the operator-facing warning when nothing could be cut and the
    policy is ``warn``; ``None`` when the sample is re-cut or deliberately
    left alone. Raises ``RuntimeError`` under the ``block`` policy.

    A missing aubio is one of the ways nothing can be cut. The box ships on, so
    an optional tool that is not installed must not fail every build: it takes
    the same route as an unpulsed sample, with a message that names the package
    to install. The cut replaces ``segment`` in place so delivery sees the same
    path it always did.
    """
    if not cfg.get("slice_to_beat"):
        return None
    try:
        beats = bs.detect_beats(segment)
    except bs.AubioMissing:
        return _slice_policy_outcome(cfg, bs.AUBIO_MISSING_MESSAGE)
    bounds = bs.choose_bounds(beats, cfg.get("slice_boundary"),
                              cfg.get("slice_pad_ms", 0),
                              wav_seconds(segment))
    if bounds is None:
        return _slice_policy_outcome(cfg, bs.NO_BPM_MESSAGE)
    start_s, end_s = bounds
    tmp = segment.with_name(segment.stem + ".beat.WAV")
    try:
        bs.reslice(segment, tmp, start_s, end_s)
        os.replace(tmp, segment)
    finally:
        tmp.unlink(missing_ok=True)
    return None


def build_sample(url, start, end, card=None, cache_dir=None,
                 search_roots=None, install=True, source=None, transport=None,
                 tape=None, archive_dir=None, speed=1.0, mode=None,
                 download_format=None, speed_method=None, loudnorm=None,
                 loudnorm_i=None, media=None):
    """Build a segment and (by default) install it on the instrument.

    ``start``/``end`` accept ``SS``/``MM:SS``/``HH:MM:SS``. When ``url`` is an
    existing local file the download step is skipped, which is what the tests
    use and what makes offline use possible.

    Arguments left at ``None`` (``mode``, ``transport``, ``tape``,
    ``cache_dir``, ``download_format``, ``speed_method``, ``loudnorm``,
    ``loudnorm_i``) resolve from the settings file — read per call, so a
    settings save takes effect on the next build without any restart. An
    explicit argument always wins, which is what CLI flags pass through.

    ``speed`` is the playback rate the range was heard at (0.25x-2x, 1x
    default). It is applied as a second pass over the sliced segment, so the
    deck receives an ordinary normal-speed WAV — just a longer or shorter one.

    Which transport will take the sample is checked before anything is
    downloaded, but the transport itself is opened only once the slice exists:
    the unit leaves transfer mode on its own after a few seconds of silence.
    USB first, the card second, unless ``transport`` names one.
    """
    cfg = st_settings.load()
    if mode is None:
        mode = cfg["default_mode"]
    if transport is None:
        transport = cfg["default_transport"] or "auto"
    start_s = parse_time(start)
    end_s = parse_time(end)
    if end_s <= start_s:
        raise ValueError(f"end ({end_s:g}s) must be after start ({start_s:g}s)")
    duration = end_s - start_s
    speed = validate_speed(speed)
    # The deck limit is on what gets STORED: the range divided by the speed
    # it was heard at. 63s of source at 1.5x is a 42s sample and fits.
    plays = duration / speed
    if plays > MAX_LOOP_SECONDS + 1e-9:
        raise ValueError(
            f"{duration:g}s at {speed:g}x plays for {plays:.2f}s; a deck holds "
            f"{MAX_LOOP_SECONDS:g}s max — shorten the range or raise the speed"
        )

    target_tape = (tape or cfg["default_tape"] or DEFAULT_TAPE).upper()
    if target_tape not in wb.TAPES:
        raise ValueError(
            f"tape {target_tape!r} is not one of {' '.join(sorted(wb.TAPES))}"
        )
    if mode not in ("bump", "append"):
        raise ValueError(f"unknown placement mode {mode!r} (bump or append)")
    cache = Path(cache_dir or cfg["cache_dir"] or DEFAULT_CACHE)
    if loudnorm is None:
        loudnorm = bool(cfg["loudnorm"])
    if loudnorm_i is None:
        loudnorm_i = cfg["loudnorm_i"]
    speed_method = speed_method or cfg["speed_method"] or "atempo"
    archive = archive_dir or archive_target(card, cache)

    card_root = None
    if install:
        if card is not None or (transport or "auto").lower() in ("auto", "card"):
            try:
                card_root = require_card(card, search_roots)
            except CardNotFound:
                card_root = None
                if (transport or "auto").lower() == "card":
                    raise
        # Nothing plugged in should be said now, not after the download. Only
        # presence is checked here: opening the transport means switching the
        # unit into transfer mode, and it does not stay there while we work.
        if not _plausible(transport, card_root):
            try:
                with device_lock():
                    sk_install.open_transport(
                        transport or "auto", card_root=card_root, archive_dir=archive
                    ).close()
            except sk_install.NoTransport as error:
                raise TransportMissing(
                    "cannot deliver the sample — " + "; ".join(error.reasons)
                ) from None

    got = ensure_source(url, cache, source=source,
                        download_format=download_format,
                        span=(start_s, end_s), media=media)
    media, sid = got.path, got.id
    label = sid or Path(media).stem
    rate_tag = "" if abs(speed - 1.0) < 1e-9 else f"_{speed:g}x"
    segment = cache / "segments" / f"{label}_{int(start_s)}-{int(end_s)}{rate_tag}.WAV"
    # Slice, then re-record: the cut is always exactly the picked range, and
    # the speed only decides how long the deck's copy of it lasts.
    cut = segment.with_name(segment.stem + ".cut.WAV")
    try:
        # A ranged download starts its clock at the section's first second, so
        # the seek is measured from there; a whole file reports 0 and this is
        # the untouched start_s.
        extract_segment(media, cut, start_s - got.offset, duration,
                        loudnorm=loudnorm, loudnorm_i=loudnorm_i, cfg=cfg)
        retime_segment(cut, segment, speed, method=speed_method)
        apply_final_filters(segment, cfg)
    finally:
        cut.unlink(missing_ok=True)

    # Last, so a retime or a filter change cannot move the beats: the cut is
    # taken from the very bytes that ship. A block policy raises here, before
    # anything is placed on the tape.
    warning = _apply_beat_slice(segment, cfg)
    if got.fallback:
        # The slow path the range exists to avoid, and nothing else would say
        # so: the user sees a job that simply takes minutes.
        warning = "; ".join(filter(None, [WHOLE_FILE_WARNING, warning]))

    result = SampleResult(
        source=str(url), source_id=sid, start=start_s, end=end_s,
        tape=target_tape, slot=1,
        segment_path=segment, installed=False, speed=speed, mode=mode,
        warning=warning, seconds=round(wav_seconds(segment), 2),
    )
    if not install:
        return result

    placement = deliver(
        transport, card_root, target_tape, segment.read_bytes(), archive,
        mode=mode,
    )
    result.installed = True
    result.transport = placement.transport
    result.shifted = placement.shifted
    result.archived = placement.archived
    # The chain decides where the sample really landed: bump always takes
    # slot 1 of the target tape, append takes the first free slot, which may
    # be on a later tape entirely.
    result.tape = placement.tape
    result.slot = placement.slot
    if placement.transport == "card":
        result.card_path = sk_install.CardTransport(card_root).slot_path(
            placement.tape, placement.slot)
        chosen_folder = cards.folder()
        result.folder = bool(chosen_folder) and cards.same(card_root, chosen_folder)
    return result


# --- CLI -----------------------------------------------------------------

def length_note(result):
    """``11.5s, from 19s at 1.65x``: the shipped length, then the picked range
    when the speed or a beat cut made them differ."""
    picked = result.end - result.start
    at = "" if abs(result.speed - 1) < 1e-9 else f" at {result.speed:g}x"
    if result.seconds is None:
        return f"{picked:g}s{at}"
    if not at and abs(result.seconds - picked) < 0.05:
        return f"{result.seconds:.1f}s"
    return f"{result.seconds:.1f}s, from {picked:g}s{at}"


def format_card_status(status):
    """Human-readable card readiness block."""
    free_mb = status.free_bytes / (1024 * 1024)
    problems = structure_problems(status)
    lines = [f"card: {status.root}"]
    lines.append(f"  SK/ folder: {'yes' if status.sk.is_dir() else 'MISSING'}")
    if status.sk.is_dir():
        tapes = " ".join(status.tapes_present) or "none"
        if status.tapes_missing:
            tapes += f"   (missing: {' '.join(status.tapes_missing)})"
        lines.append(f"  tapes:      {tapes}")
    lines.append(f"  writable:   {'yes' if status.writable else 'no'}")
    lines.append(f"  free:       {free_mb:,.1f} MB")
    for name, size in status.slots.items():
        if size is None:
            lines.append(f"  slot {name}: empty")
        else:
            seconds = max(size - PLAIN_WAV_HEADER, 0) / (4 * wb.CHANNELS) / wb.SAMPLE_RATE
            lines.append(f"  slot {name}: {size:,} bytes ({seconds:.1f}s)")
    if problems:
        lines.append("state: not ready — " + "; ".join(problems))
    else:
        lines.append("state: ready")
    return "\n".join(lines)


def format_status(report):
    """Human-readable version of :func:`status_report`."""
    lines = [f"transport: {report['transport'] or 'NONE — red in the GUI'}"]
    lines.append(f"  usb:  {'yes' if report['usb']['present'] else 'no'}"
                 f"  ({report['usb']['detail']})")
    lines.append(f"  card: {'yes' if report['card']['present'] else 'no'}"
                 f"  ({report['card']['detail']})")
    return "\n".join(lines)


def _check_card(args):
    """`--check-card`: report readiness without downloading or writing."""
    root = require_card(args.card, None)
    status = card_status(root)
    print(format_card_status(status))
    problems = structure_problems(status)
    if problems:
        print(f"error: {root} is not usable: {'; '.join(problems)}. "
              "Run wav_builder.py build-card --card-root <mount> to lay out a "
              "fresh SK/ tree, or point --card at the real card.", file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    refresh_windows_path()
    parser = argparse.ArgumentParser(
        prog="sample_tool.py",
        description=(
            "Cut a segment of any supported URL into a Spotykach slot "
            "(USB first, SD card as fallback)."
        ),
    )
    parser.add_argument("--url", "--source-url", dest="url",
                        help="URL the downloader supports, or a local file")
    parser.add_argument("--source", default=None,
                        help=f"how to identify the URL ({', '.join(sorted(SOURCES))}; "
                             f"default {DEFAULT_SOURCE})")
    parser.add_argument("--media", default=None,
                        help="the playlist or file the page's player was fed; "
                             "tried only if --url cannot be extracted")
    parser.add_argument("--start", help="SS, MM:SS or HH:MM:SS")
    parser.add_argument("--end", help="SS, MM:SS or HH:MM:SS")
    parser.add_argument("--mode", choices=["bump", "append"], default=None,
                        help="bump: slot 1, everything behind it moves one "
                             "slot down B G P R T Y, and only what falls off "
                             "Y/6 is archived to the card root; append: first "
                             "free slot, nothing moves (default from "
                             "settings: append)")
    parser.add_argument("--tape", default=None,
                        help=f"tape to write ({' '.join(sorted(wb.TAPES))}; "
                             f"default from settings: {DEFAULT_TAPE})")
    parser.add_argument("--transport", choices=["auto", "usb", "card"], default=None,
                        help="delivery path (default from settings: auto — "
                             "usb, then card)")
    parser.add_argument("--speed", type=float, default=1.0,
                        help="playback rate the range was heard at "
                             f"({MIN_SPEED:g}-{MAX_SPEED:g}; default 1.0)")
    parser.add_argument("--download-format", default=None,
                        help="yt-dlp -f selector for the source download "
                             f"(default from settings: "
                             f"{st_settings.defaults()['download_format']})")
    parser.add_argument("--speed-method", choices=list(SPEED_METHODS), default=None,
                        help="how a speed change is baked in: atempo keeps "
                             "pitch, varispeed shifts pitch with speed "
                             "(default from settings: atempo)")
    parser.add_argument("--loudnorm", dest="loudnorm", action="store_true",
                        default=None,
                        help="normalize loudness via ffmpeg loudnorm "
                             "(default from settings: off)")
    parser.add_argument("--no-loudnorm", dest="loudnorm", action="store_false",
                        help="disable loudness normalization for this run")
    parser.add_argument("--loudnorm-i", type=float, default=None,
                        help="loudnorm target in LUFS (default from "
                             "settings: -16)")
    parser.add_argument("--card", help="card mount point (auto-detected if omitted)")
    parser.add_argument("--cache-dir", default=None,
                        help=f"download cache (default from settings: "
                             f"{DEFAULT_CACHE})")
    parser.add_argument("--archive-dir", help="where samples that fall off a tape go")
    parser.add_argument("--check-card", action="store_true",
                        help="only report whether the SD card is ready, then exit")
    parser.add_argument("--status", action="store_true",
                        help="report which transports are usable right now, then exit")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    if args.status:
        report = status_report(card=args.card)
        print(json.dumps(report, indent=2) if args.json else format_status(report))
        return 0 if report["ready"] else 1

    if args.check_card:
        try:
            return _check_card(args)
        except (ValueError, RuntimeError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1

    missing = [flag for flag, value in (("--url", args.url), ("--start", args.start),
                                        ("--end", args.end))
               if value is None]
    if missing:
        parser.error("the following arguments are required: " + ", ".join(missing))

    try:
        result = build_sample(
            args.url, args.start, args.end,
            card=args.card, cache_dir=args.cache_dir, source=args.source,
            transport=args.transport, tape=args.tape, archive_dir=args.archive_dir,
            speed=args.speed, mode=args.mode,
            download_format=args.download_format,
            speed_method=args.speed_method, media=args.media,
            loudnorm=args.loudnorm, loudnorm_i=args.loudnorm_i,
        )
    except (ValueError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.as_dict(), indent=2))
    else:
        # Lead with where the sample now lives ON THE UNIT — that is the path
        # the player shows; the generated segment file is only the source.
        print(f"{result.mode}: tape {result.tape} slot {result.slot}"
              f" via {result.transport}")
        if result.card_path:
            print(f"on card: {result.card_path}")
        print(f"segment: {result.segment_path} ({length_note(result)})")
        print(f"installed: yes, verified"
              f"{' (bumped ' + str(result.shifted) + ' slots)' if result.shifted else ''}")
        if result.archived:
            print(f"fell off the end of the chain, archived to: {result.archived}")
        if result.transport == "card":
            print("Power-cycle with the card in, then load the slot on the deck "
                  "once — that is what registers its pre-load.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
