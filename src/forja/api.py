"""forja over HTTP: POST an image to /, and it comes back smaller.

One endpoint, because the tool has one capability. The request body is the
image, the response body is the answer, and the receipt the CLI prints to
stderr travels as response headers instead, where it cannot contaminate the
bytes: `Forja-Codec` always, `Forja-Quality` when the image was re-encoded,
`Forja-Note` when it came back untouched and the reason deserves saying. The
core has no knobs, so the server takes no parameters — no route, query or
header changes what happens to an image.

What the server does shape is its own load, because a search is expensive
and a socket is not. `FORJA_JOBS` (default 2) is how many searches may run
at once — an operational lever, not a compression knob: the answer for any
image is identical at any setting, only RAM and wall clock move. A request
that arrives with every slot busy is answered 503 with Retry-After rather
than parked: a parked request would own a thread and its body for an
unbounded wait, and both the page and `curl --retry` know how to knock
again. Errors travel as one plain line of text, so a client reads the
reason instead of fishing it out of an HTML error page.

GET / answers a line of JSON naming the version, the job count and the two
lines, so a client can pace itself before it uploads. Discovery, not
configuration: nothing in it changes what a POST does.

The listener is fixed at 0.0.0.0:8000. This server's home is the docker
image, where the port is a private fact of the container and the operator
maps it wherever they like.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, isobmff
from .cli import missing, receipt
from .search import best
from .source import sniff

ADDRESS = ("0.0.0.0", 8000)

#: The most bytes one request may carry. Not a knob — a fixed bound so that
#: no single request can hold the whole process's memory, set far above any
#: image the web serves. Anything bigger belongs on the CLI.
LIMIT = 64 * 2**20

#: The most pixels one request may carry — the byte line's decoded twin,
#: because bytes do not bound pixels: the corpus's own 128-megapixel PNG
#: arrives in 3.2 MB and costs ~23 GB to judge at the metric's measured
#: ~180 bytes per pixel. 64 megapixels (~11.5 GB in flight) is far above
#: any image the web serves and still a promise the RAM can keep. Not a
#: knob, same as LIMIT. Anything bigger belongs on the CLI, which has no
#: lines at all.
PIXELS = 64_000_000

MIME = {"png": "image/png", "jpeg": "image/jpeg",
        "webp": "image/webp", "avif": "image/avif"}

#: JPEG frame headers that carry the geometry: SOF0-15, minus the three
#: values in that range that are not frame headers at all (DHT, JPG, DAC).
_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

#: Set once in `main`, before the socket opens. Module-level because the
#: handler class has no instance of ours to hang state on.
JOBS = 2
GATE = threading.BoundedSemaphore(JOBS)


def jobs() -> int:
    """How many searches may run at once — `FORJA_JOBS`, default 2.

    The one operational lever the served doors own, and it is a RAM budget
    before it is a CPU one: a search runs its codec ladders in parallel now,
    but the working set belongs almost entirely to the metric — ~180 bytes
    per pixel while a measurement runs — and `metric` holds every
    measurement in the process to this same number. Admitting searches and
    measurements by one count keeps the peak where it has always been:
    jobs times the biggest image in flight. The MCP door borrows this same
    number for its own throttle.

    Validated loudly, because a count under one is not a smaller setting —
    it is a server that can never answer anything.
    """
    raw = os.environ.get("FORJA_JOBS", "2")
    try:
        n = int(raw)
    except ValueError:
        n = 0
    if n < 1:
        print(f"forja: FORJA_JOBS={raw!r} makes no sense; it is a count of "
              "concurrent searches, an integer of at least 1", file=sys.stderr)
        raise SystemExit(2)
    return n


def dims(data: bytes, fmt: str) -> tuple[int, int] | None:
    """Width and height read from the container's headers, never by decoding.

    The pixel line has to hold before the search decodes anything, so the
    geometry is read the cheap way: IHDR for PNG, the frame header for
    JPEG, the container for WebP, and every `ispe` box for AVIF — an AVIF
    can carry several items, and the largest is the honest bound. None
    means the headers did not say; that request is let through, because
    the search already answers unreadable input by handing it back
    untouched, and a header crafted to slip this parser is not a
    self-hosted tool's threat model.
    """
    try:
        if fmt == "png":
            if data[12:16] != b"IHDR":
                return None
            return (int.from_bytes(data[16:20], "big"),
                    int.from_bytes(data[20:24], "big"))
        if fmt == "jpeg":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    return None
                marker = data[i + 1]
                if marker == 0xFF:
                    i += 1
                    continue
                if marker in _SOF:
                    return (int.from_bytes(data[i + 7:i + 9], "big"),
                            int.from_bytes(data[i + 5:i + 7], "big"))
                if marker in (0xD9, 0xDA):  # past the headers; give up
                    return None
                if 0xD0 <= marker <= 0xD8 or marker == 0x01:
                    i += 2
                    continue
                i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
            return None
        if fmt == "webp":
            kind = data[12:16]
            if kind == b"VP8X":
                return (int.from_bytes(data[24:27], "little") + 1,
                        int.from_bytes(data[27:30], "little") + 1)
            if kind == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if kind == b"VP8 ":
                return (int.from_bytes(data[26:28], "little") & 0x3FFF,
                        int.from_bytes(data[28:30], "little") & 0x3FFF)
            return None
        if fmt == "avif":
            # The underscore is the core's privacy, borrowed knowingly:
            # one box walker, written once, in `isobmff`.
            ipco = isobmff._find(data, (b"meta", b"iprp", b"ipco"))
            if ipco is None:
                return None
            at, header, size = ipco
            widest = None
            for o, h, s, kind in isobmff._boxes(data, at + header, at + size):
                if kind == b"ispe" and s >= h + 12:
                    w = int.from_bytes(data[o + h + 4:o + h + 8], "big")
                    tall = int.from_bytes(data[o + h + 8:o + h + 12], "big")
                    if widest is None or w * tall > widest[0] * widest[1]:
                        widest = (w, tall)
            return widest
    except (IndexError, ValueError):
        return None
    return None


def header_safe(note: str) -> str:
    """Fold a note onto one printable ASCII line, whatever an exception put
    in it — a header must never carry a line break it did not mean."""
    return " ".join(note.split()).encode("ascii", "backslashreplace").decode()


class Api(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"forja/{__version__}"
    sys_version = ""
    #: A socket silent this long mid-request is a client that left. The
    #: search itself can run longer; computing does not touch the socket.
    #: It also bounds how long an idle keep-alive connection may hold a
    #: handler thread.
    timeout = 300
    #: Errors are one plain line, machine- and eye-readable alike.
    error_message_format = "forja: %(message)s\n"
    error_content_type = "text/plain; charset=utf-8"
    #: What a busy answer suggests. There is no queue to measure, so this
    #: is a knock interval, not a promise.
    RETRY = 30

    def do_POST(self) -> None:
        if self.path != "/":
            self.send_error(404, "one endpoint: POST an image to /")
            return
        try:
            length = int(self.headers["Content-Length"])
        except (TypeError, ValueError):
            self.send_error(411, "say how many bytes are coming")
            return
        if length > LIMIT:
            self.send_error(413, f"over the {LIMIT >> 20} MiB line; "
                                 "the CLI has no such line")
            return
        if length <= 0:
            self.send_error(400, "the input is empty")
            return

        # Admission before the body: a request this server cannot work on
        # yet is answered now, not parked. Behind the web door nginx has
        # already buffered the upload, so an admitted read is local and
        # fast; a slow direct uploader is bounded by the socket timeout.
        if not GATE.acquire(blocking=False):
            self.busy()
            return
        try:
            data = self.rfile.read(length)
            if len(data) < length:
                return  # the client hung up mid-body; there is nobody to answer

            wide = dims(data, sniff(data) or "")
            if wide and wide[0] * wide[1] > PIXELS:
                self.send_error(413, f"{wide[0]}x{wide[1]} is over the "
                                     f"{PIXELS // 1_000_000}-megapixel line; "
                                     "the CLI has no such line")
                return

            result = best(data)
            self.log_message("%s", receipt(result))

            body = result.data
            self.send_response(200)
            self.send_header("Content-Type",
                             MIME.get(sniff(body) or "", "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Forja-Codec", result.codec)
            if result.changed:
                self.send_header("Forja-Quality", f"{result.quality:.1f}")
            elif result.note:
                self.send_header("Forja-Note", header_safe(result.note))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client left; the work is done and the log holds the receipt
        finally:
            GATE.release()

    def do_GET(self) -> None:
        if self.path != "/":
            self.send_error(404, "one endpoint: POST an image to /")
            return
        body = (json.dumps({"forja": __version__, "jobs": JOBS,
                            "byte_line": LIMIT, "pixel_line": PIXELS})
                + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def busy(self) -> None:
        """503 with Retry-After: the honest form of "not yet"."""
        body = b"forja: every slot is forging; knock again shortly\n"
        self.send_response(503, "Busy")
        self.send_header("Retry-After", str(self.RETRY))
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True

    def log_request(self, code="-", size="-") -> None:
        """The receipt is the log line; the status line would say it worse."""


def main() -> int:
    global JOBS, GATE
    absent = missing()
    if absent:
        print(f"forja: missing encoder binaries: {', '.join(absent)}\n"
              "forja: refusing to serve — every image would pass through "
              "untouched; run the docker image, which carries them all",
              file=sys.stderr)
        return 2
    JOBS = jobs()  # loud exit on nonsense, before the socket opens
    GATE = threading.BoundedSemaphore(JOBS)
    # As PID 1 of a container there is no default SIGTERM handler, and ten
    # seconds of docker's patience is a poor trade for one line.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"forja: listening on {ADDRESS[0]}:{ADDRESS[1]} — "
          f"POST an image to /; {JOBS} at a time", file=sys.stderr)
    with ThreadingHTTPServer(ADDRESS, Api) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
