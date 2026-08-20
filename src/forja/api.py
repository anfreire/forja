"""forja over HTTP: POST an image, and it comes back smaller.

One capability, two grips on it. `POST /` is the whole answer in one
breath — the request body is the image, the response body is the result,
and the receipt travels as headers where it cannot contaminate the bytes:
`Forja-Codec` always, `Forja-Quality` when the image was re-encoded,
`Forja-Note` when it came back untouched and the reason deserves saying.
The core has no knobs, so neither door takes parameters — no route, query
or header changes what happens to an image.

`POST /jobs` is the same capability made durable, because a search runs for
minutes and a socket does not owe anyone minutes of silence. It answers at
once with a job the wire cannot kill: watch it (`GET /jobs/<id>` for a
snapshot, `/events` for a live stream), take the best proven so far at any
moment (`GET /jobs/<id>/result` — every byte it ever serves cleared the
floor), or walk away and collect the settled answer later; a lost
connection costs the reconnect and nothing else. `DELETE` stops the search
and forgets the job. A settled answer waits an hour to be collected, then
the sweep reclaims it.

What the server shapes is its own load. `FORJA_JOBS` (default 2) is how
many searches may run at once — an operational lever, not a compression
knob: the answer for any image is identical at any setting, only RAM and
wall clock move. A one-shot request that arrives with every slot busy is
answered 503 with Retry-After rather than parked — a parked request would
own a thread and its body for an unbounded wait. A job waits its turn for
free: its body is on disk and no thread holds it, so the queue is honest
where parking a socket was not. Errors travel as one plain line of text.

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
import secrets
import shutil
import signal
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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

#: How long a settled job's answer waits to be collected. Long enough to
#: close a laptop and come back; short enough that a forgotten batch cannot
#: hold the disk for good. A line, not a knob.
LINGER = 3600

#: The most jobs the bench holds at once, settled and waiting alike. Each
#: queued body sits on disk at up to the byte line, so this bounds the disk
#: the way LIMIT bounds one request. A line, not a knob.
BENCH = 64

#: The jobs alive, by id; the workers that forge them; where their bodies
#: and answers sleep. All set in `main`, before the socket opens.
REGISTRY: dict[str, "Job"] = {}
FORGE: ThreadPoolExecutor | None = None
ROOT = Path(tempfile.gettempdir()) / "forja-jobs"


class Job:
    """One image in the forge, addressable while — and after — it burns.

    Exists so the wire can fail without costing the work. The body lands on
    disk before the job is answered, the best candidate so far lands beside
    it every time one is proven, and the settled answer waits there to be
    collected — so a dropped connection, a closed tab or a slept laptop
    costs a reconnect and nothing else. Every byte this ever serves came
    out of the search fully judged: floor-clearing and smaller than the
    input, or the settled answer, which may be the input untouched.
    """

    def __init__(self, data: bytes):
        self.id = secrets.token_urlsafe(9)
        self.dir = ROOT / self.id
        self.dir.mkdir(parents=True)
        (self.dir / "input").write_bytes(data)
        self.input = len(data)
        self.state = "queued"  # -> forging -> settled | failed
        self.probes = 0
        self.best: dict | None = None
        self.settled: dict | None = None
        self.born = time.monotonic()
        self.done: float | None = None
        self.stop = threading.Event()
        self.keep = True
        self.turn = threading.Condition()

    def bump(self) -> None:
        with self.turn:
            self.turn.notify_all()

    def snapshot(self) -> dict:
        """The whole truth about this job, small enough to say often."""
        out = {"job": self.id, "state": self.state, "probes": self.probes,
               "elapsed": round(time.monotonic() - self.born, 1),
               "input": self.input, "best": self.best}
        if self.settled is not None:
            out.update(self.settled)
        return out


def _forge_one(job: Job) -> None:
    """A worker's whole turn: wait for a slot, search, leave the answer.

    The worker pool is as wide as `JOBS`, so the gate below rarely holds
    anyone — it exists so one-shot requests and jobs draw from the same
    budget, and the RAM story stays what `docs/config.md` says it is.
    """
    if job.stop.is_set():
        return _drop(job)
    with GATE:
        if job.stop.is_set():
            return _drop(job)
        job.state = "forging"
        job.bump()

        def watch(seen: int, better) -> None:
            job.probes = seen
            if better is not None:
                # Read now — the candidate's file lives only as long as the
                # search does — and land the copy whole, because `result`
                # may be reading the previous one this very moment.
                tmp = job.dir / "best.tmp"
                tmp.write_bytes(better.path.read_bytes())
                os.replace(tmp, job.dir / "best")
                job.best = {"size": better.size, "codec": better.codec,
                            "quality": round(better.quality, 1)}
            job.bump()

        try:
            result = best((job.dir / "input").read_bytes(),
                          watch=watch, stop=job.stop)
            (job.dir / "answer").write_bytes(result.data)
        except Exception as exc:  # the search promises not to raise; a
            # broken promise still owes the watcher an ending it can read.
            job.state = "failed"
            job.settled = {"note": header_safe(f"{exc.__class__.__name__}: {exc}"[:160])}
        else:
            job.state = "settled"
            job.settled = {"size": result.size, "codec": result.codec,
                           "quality": round(result.quality, 1),
                           "note": result.note, "spent": result.probes}
            print(f"forja: job {job.id}: {receipt(result)}", file=sys.stderr)
    job.done = time.monotonic()
    job.bump()
    if not job.keep:
        _drop(job)


def _drop(job: Job) -> None:
    """Forget a job entirely: the registry entry, the files, the watchers."""
    REGISTRY.pop(job.id, None)
    shutil.rmtree(job.dir, ignore_errors=True)
    job.state = "gone"
    job.done = job.done or time.monotonic()
    job.bump()


def _sweep() -> None:
    """Reclaim settled jobs nobody collected. Runs for the server's life."""
    while True:
        time.sleep(60)
        now = time.monotonic()
        for job in list(REGISTRY.values()):
            if job.done is not None and now - job.done > LINGER:
                _drop(job)


def jobs() -> int:
    """How many searches may run at once — `FORJA_JOBS`, default 2.

    The one operational lever the served doors own. It paces the work: how
    many images are in the fire at a time, across the one-shot door, the
    bench and the MCP door alike. The RAM is not its business any more —
    the metric admits its own measurements against a pixel budget drawn
    from the memory it can actually see (`metric._Admission`), so the peak
    holds whatever this count says.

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
        if self.path in ("/jobs", "/jobs/"):
            return self.enqueue()
        if self.path != "/":
            self.send_error(404, "POST an image to / for the whole answer "
                                 "in one breath, or to /jobs for a job that "
                                 "survives the wire")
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
        if self.path == "/":
            body = (json.dumps({"forja": __version__, "jobs": JOBS,
                                "byte_line": LIMIT, "pixel_line": PIXELS,
                                "doors": ["/", "/jobs"]})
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
            return
        job, view = self.addressed()
        if job is None:
            return
        if view is None:
            return self.status(job)
        if view == "events":
            return self.events(job)
        if view == "result":
            return self.result(job)
        self.send_error(404, "a job answers at /jobs/<id>, "
                             "/jobs/<id>/events and /jobs/<id>/result")

    def do_DELETE(self) -> None:
        job, view = self.addressed()
        if job is None:
            return
        if view is not None:
            self.send_error(404, "DELETE the job itself: /jobs/<id>")
            return
        # Stop what is running, forget what is kept. The worker sweeps its
        # own files once the search settles; a job already done is swept
        # here and now.
        job.keep = False
        job.stop.set()
        REGISTRY.pop(job.id, None)
        if job.done is not None:
            _drop(job)
        self.line(200, "forja: the job is forgotten\n")

    def addressed(self) -> tuple["Job | None", str | None]:
        """The job a /jobs path names, answering the 404s on the way."""
        parts = self.path.strip("/").split("/")
        if parts[0] != "jobs" or len(parts) not in (2, 3) or not parts[1]:
            self.send_error(404, "GET / for discovery, POST an image to / "
                                 "or /jobs, or address a job at /jobs/<id>")
            return None, None
        job = REGISTRY.get(parts[1])
        if job is None:
            # ASCII only: this line becomes the HTTP reason phrase, and the
            # wire's alphabet there is latin-1 with no room for argument.
            self.send_error(404, "no such job; settled answers wait "
                                 f"{LINGER // 60} minutes to be collected, "
                                 "then the sweep reclaims them")
            return None, None
        return job, parts[2] if len(parts) == 3 else None

    def line(self, code: int, text: str) -> None:
        """One plain line, the way this server says everything small."""
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def enqueue(self) -> None:
        """POST /jobs: put the image on the bench and answer with its name."""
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
        if sum(1 for j in REGISTRY.values() if j.done is None) >= BENCH:
            return self.busy()
        data = self.rfile.read(length)
        if len(data) < length:
            return  # the client hung up mid-body; there is nobody to answer
        wide = dims(data, sniff(data) or "")
        if wide and wide[0] * wide[1] > PIXELS:
            self.send_error(413, f"{wide[0]}x{wide[1]} is over the "
                                 f"{PIXELS // 1_000_000}-megapixel line; "
                                 "the CLI has no such line")
            return
        job = Job(data)
        REGISTRY[job.id] = job
        FORGE.submit(_forge_one, job)
        at = f"/jobs/{job.id}"
        body = (json.dumps({"job": job.id, "status": at,
                            "events": f"{at}/events",
                            "result": f"{at}/result"}) + "\n").encode()
        self.send_response(202)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Location", at)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def status(self, job: "Job") -> None:
        body = (json.dumps(job.snapshot()) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def events(self, job: "Job") -> None:
        """GET /jobs/<id>/events: the snapshot, streamed as it changes.

        Server-sent events, because the page's EventSource reconnects by
        itself and every event here is a whole snapshot — a client that
        missed ten of them missed nothing. The stream closes when the job
        settles; a quiet stretch carries a heartbeat so the proxy and the
        client both know the forge is alive, not gone.
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        # The web proxy buffers responses so a slow reader cannot hold a
        # worker; a stream of progress is the one answer that must not wait
        # in that buffer, and this header is how nginx is told so.
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        last = None
        try:
            self.wfile.write(b"retry: 2000\n\n")
            while True:
                snap = json.dumps(job.snapshot())
                if snap != last:
                    self.wfile.write(f"data: {snap}\n\n".encode())
                    last = snap
                else:
                    self.wfile.write(b": still forging\n\n")
                self.wfile.flush()
                if job.state in ("settled", "failed", "gone"):
                    return
                with job.turn:
                    job.turn.wait(timeout=15)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass  # the watcher left; the job burns on regardless

    def result(self, job: "Job") -> None:
        """GET /jobs/<id>/result: the best bytes proven so far, or settled.

        `Forja-State` says which. Everything served here cleared the floor
        when it was judged; while the search runs it is simply the smallest
        so far, and 204 means nothing smaller has been proven yet.
        """
        if job.state == "failed":
            self.send_error(500, header_safe(
                (job.settled or {}).get("note", "the search failed")))
            return
        if job.state == "settled":
            try:
                body = (job.dir / "answer").read_bytes()
            except OSError:
                self.send_error(404, "the answer was swept mid-read; "
                                     "it is gone")
                return
            done = job.settled or {}
            self.send_response(200)
            self.send_header("Content-Type",
                             MIME.get(sniff(body) or "", "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Forja-State", "settled")
            self.send_header("Forja-Codec", done.get("codec", "unchanged"))
            if done.get("codec", "unchanged") != "unchanged":
                self.send_header("Forja-Quality", f"{done.get('quality', 0):.1f}")
            elif done.get("note"):
                self.send_header("Forja-Note", header_safe(done["note"]))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        held = job.best
        if held is None:
            self.send_response(204)
            self.send_header("Forja-State", job.state)
            self.end_headers()
            return
        try:
            body = (job.dir / "best").read_bytes()
        except OSError:
            self.send_error(404, "the job was swept mid-read; ask again")
            return
        self.send_response(200)
        self.send_header("Content-Type",
                         MIME.get(sniff(body) or "", "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Forja-State", "forging")
        self.send_header("Forja-Codec", held["codec"])
        self.send_header("Forja-Quality", f"{held['quality']:.1f}")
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
    global JOBS, GATE, FORGE
    absent = missing()
    if absent:
        print(f"forja: missing encoder binaries: {', '.join(absent)}\n"
              "forja: refusing to serve — every image would pass through "
              "untouched; run the docker image, which carries them all",
              file=sys.stderr)
        return 2
    JOBS = jobs()  # loud exit on nonsense, before the socket opens
    GATE = threading.BoundedSemaphore(JOBS)
    # The bench starts empty: a job names a running search or a settled
    # answer this server can vouch for, and a leftover directory from an
    # earlier life is neither.
    shutil.rmtree(ROOT, ignore_errors=True)
    ROOT.mkdir(parents=True)
    FORGE = ThreadPoolExecutor(max_workers=JOBS, thread_name_prefix="forge")
    threading.Thread(target=_sweep, daemon=True, name="sweep").start()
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
