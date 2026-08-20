"""Re-measure the archive's 149-image corpus with the shipped build.

Runs inside the forja image. For each image: compress it with this build,
then judge our output and tinify's with the same colour-managed,
geometry-aware judge against the same original — forja's own metric, called
exactly as the search calls it, so the only thing being compared is the
compression.

The archive is mounted read-only and nothing is written to it. Results go to
one JSONL in the output directory, appended as they settle, so the run is
resumable and a partial run is still a sample (cheapest images first).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from forja import metric, search, source

CORPUS = Path("/corpus")  # a root holding original/ and tinify/
OUT = Path("/out/run149.jsonl")
WORKERS = int(os.environ.get("RUN_WORKERS", "3"))

lock = threading.Lock()


def judged(display: Path, candidate: Path, fmt: str, work: Path, tag: str):
    """(score, note) for one file, judged as the search judges its own."""
    try:
        return metric.quality(display, candidate, fmt, work, tag=tag), ""
    except metric.MetricError as exc:
        return None, f"unjudged: {exc}"[:200]


def one(item: tuple[str, Path, Path]) -> dict:
    fmt_dir, original, rival = item
    fmt = "jpeg" if fmt_dir == "jpg" else fmt_dir
    key = f"{fmt_dir}/{original.name}"
    work = Path(tempfile.mkdtemp(prefix="run149-"))
    rec: dict = {"file": key, "fmt": fmt_dir,
                 "original": original.stat().st_size,
                 "tinify": rival.stat().st_size}
    started = time.time()
    try:
        data = original.read_bytes()
        (work / "search").mkdir(parents=True, exist_ok=True)
        result = search.best(data, workdir=work / "search")
        rec["forja"] = result.size
        rec["codec"] = result.codec
        rec["note"] = result.note
        rec["q_reported"] = round(result.quality, 4)

        # Judge both sides from the same reference, built the way the search
        # builds it: colour-managed, and cut and turned into what a viewer
        # sees before anything is compared.
        src = source.load(original, work / "src")
        mine = work / f"mine{source.EXTENSION[fmt]}"
        mine.write_bytes(result.data)
        q_mine, note_mine = judged(src.display, mine, fmt, work, "mine")
        q_rival, note_rival = judged(src.display, rival, fmt, work, "rival")
        rec["q_forja"] = None if q_mine is None else round(q_mine, 4)
        rec["q_tinify"] = None if q_rival is None else round(q_rival, 4)
        if note_mine:
            rec["forja_note"] = note_mine
        if note_rival:
            rec["tinify_note"] = note_rival
    except Exception as exc:                       # noqa: BLE001 — recorded, not raised
        rec["error"] = f"{exc.__class__.__name__}: {exc}"[:200]
    finally:
        shutil.rmtree(work, ignore_errors=True)
    rec["seconds"] = round(time.time() - started, 1)

    with lock:
        with OUT.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")
        print(f"{key}  {rec.get('original')} -> {rec.get('forja')} "
              f"q={rec.get('q_forja')}  tinify {rec['tinify']} "
              f"q={rec.get('q_tinify')}  {rec['seconds']}s"
              + (f"  ERROR {rec['error']}" if "error" in rec else ""), flush=True)
    return rec


def main() -> int:
    done = set()
    if OUT.exists():
        for line in OUT.read_text().splitlines():
            try:
                done.add(json.loads(line)["file"])
            except Exception:
                pass

    items = []
    for fmt_dir in ("png", "jpg", "webp", "avif"):
        for original in sorted((CORPUS / "original" / fmt_dir).iterdir()):
            rival = CORPUS / "tinify" / fmt_dir / original.name
            if rival.is_file() and f"{fmt_dir}/{original.name}" not in done:
                items.append((fmt_dir, original, rival))
    items.sort(key=lambda i: i[1].stat().st_size)     # cheapest first

    print(f"{len(items)} to measure, {len(done)} already recorded, "
          f"{WORKERS} at a time", flush=True)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(one, items))
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
