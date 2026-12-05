#!/usr/bin/env python3
"""Serve the e2e fixtures with HTTP Range support.

The stock SimpleHTTPRequestHandler answers 200 with no Accept-Ranges, so
``video.seekable.length`` stays 0 and every seek silently no-ops; that would
make a playback-position assertion vacuous. This handler answers byte ranges
with 206 and Content-Range.

Usage:
    python3 e2e/fixtures/serve.py [PORT] [DIR]

It also generates ``media.mp4`` (a 5 s sine + solid colour clip) on first run
using ffmpeg, so the fixture pages always have a seekable source.
"""

import os
import re
import subprocess
import sys
import threading
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

HERE = Path(__file__).resolve().parent
MEDIA = HERE / "media.mp4"
RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


def ensure_media():
    """Create the fixture clip once; a fixed recipe keeps the bytes stable."""
    if MEDIA.exists() and MEDIA.stat().st_size > 0:
        return MEDIA
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
            "-f", "lavfi", "-i", "color=c=0x203040:s=160x120:d=5:r=24",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k", str(MEDIA),
        ],
        check=True,
    )
    return MEDIA


class RangeHandler(SimpleHTTPRequestHandler):
    """Static files with byte-range responses for media."""

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            return super().do_GET()
        size = os.path.getsize(path)
        match = RANGE_RE.search(self.headers.get("Range", ""))
        if not match:
            return super().do_GET()
        first, last = match.group(1), match.group(2)
        if first:
            start = int(first)
            end = int(last) if last else size - 1
        else:                                  # suffix range: bytes=-N
            start = max(0, size - int(last or 0))
            end = size - 1
        if start >= size or start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        with open(path, "rb") as fh:
            fh.seek(start)
            chunk = fh.read(end - start + 1)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)

    def log_message(self, format, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), format % args))


def main(argv):
    port = int(argv[1]) if len(argv) > 1 else 8798
    root = Path(argv[2]) if len(argv) > 2 else HERE
    ensure_media()
    handler = partial(RangeHandler, directory=str(root))
    server = HTTPServer(("127.0.0.1", port), handler)
    print(f"serving {root} on http://127.0.0.1:{port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main(sys.argv)
