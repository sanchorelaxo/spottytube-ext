#!/usr/bin/env python3
"""Driver behind tests/test_live_e2e.mjs — live streams are transient, so the
node test asks this script what is live right now and samples from it.

Two verbs, each printing one JSON object on stdout:

    live <page-url>
        {"live": bool, "edge": seconds|null, "broadcast_start": epoch|null}
    sample <page-url> <start> <end> <cache-dir>
        {"ok": true, "segment": path, "seconds": s, "silent": bool,
         "warning": text|null}
        or {"ok": false, "not_broadcast": bool, "error": text}

``edge`` is the broadcast second the playlist has aired up to, computed with
sample_tool's own live-playlist parser so the node test picks its range on the
same clock the tool uses.

``sample`` calls sample_tool.build_sample(..., install=False), the same entry
point the CLI and the bridge use, with delivery off so the test never touches
a deck or a card.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import sample_tool as st  # noqa: E402


def live(page_url):
    """Probe a page for liveness and, when live, the aired edge."""
    tool = st.resolve_downloader()
    node = st.node_binary()
    is_live, broadcast_start = st._live_probe(tool, node, [page_url])
    edge = None
    if is_live:
        fmt = st._with_fallback(st.st_settings.load().get("download_format")
                                or st.st_settings.defaults()["download_format"])
        media = st._resolve_media_url(tool, node, fmt, [page_url])
        if media and st._is_playlist(media):
            media = st.full_playlist_url(media)
            text = st._http_get_retry(media, st._origin(page_url)).decode("utf-8", "replace")
            segments = st.parse_live_playlist(text, media, broadcast_start=broadcast_start)
            if segments:
                edge = max(segment.start + segment.duration for segment in segments)
    return {"live": bool(is_live), "edge": edge, "broadcast_start": broadcast_start}


def sample(page_url, start, end, cache_dir):
    """Run the real build with delivery off and report what came out."""
    try:
        result = st.build_sample(page_url, start, end, install=False, cache_dir=cache_dir)
    except st.RangeNotBroadcast as error:
        return {"ok": False, "not_broadcast": True, "error": str(error)}
    except Exception as error:  # noqa: BLE001 - handed to the node test as text
        return {"ok": False, "not_broadcast": False,
                "error": f"{type(error).__name__}: {error}"}
    return {"ok": True, "segment": str(result.segment_path),
            "seconds": result.seconds,
            "silent": st.is_digital_silence(result.segment_path),
            "warning": result.warning}


def main(argv):
    if len(argv) >= 3 and argv[1] == "live":
        out = live(argv[2])
    elif len(argv) >= 6 and argv[1] == "sample":
        out = sample(argv[2], float(argv[3]), float(argv[4]), argv[5])
    else:
        print(__doc__, file=sys.stderr)
        return 2
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
