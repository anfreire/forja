"""For every PNG the board lost on quality, does our own top rung already win?

The shipped answer is the cheapest rung clearing the floor. This measures the
other end of the same ladder — 256 colours, flat and dithered — and asks
whether the winning point was in hand all along.

No ECT pass here, so the byte counts are pessimistic by the 1.3-3.9% the
winner-only repack buys. That can only understate a "would have won".
"""
import json, os, shutil, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from forja import codecs, metric, source

OUT = Path("/out/top.jsonl")
WORKERS = int(os.environ.get("W", "4"))
lock = threading.Lock()
targets = json.loads(Path("/targets.json").read_text())
done = set()
if OUT.exists():
    done = {json.loads(l)["file"] for l in OUT.read_text().splitlines() if l.strip()}
targets = [t for t in targets if t["file"] not in done]


def one(t):
    d, base = t["file"].split("/", 1)
    work = Path(tempfile.mkdtemp(prefix="top-"))
    rec = {"file": t["file"], "tinify": t["tinify"], "q_tinify": t["q_tinify"],
           "shipped": t["forja"], "q_shipped": t["q_forja"], "codec": t["codec"]}
    started = time.time()
    try:
        src = source.load(Path("/corpus/original") / d / base, work / "src")
        for tag, dither in (("flat", 0), ("dither", 1.0)):
            out = work / f"{tag}.png"
            cmd = ["pngquant", f"--floyd={dither}" if dither else "--nofs",
                   "--speed", "1", "--strip", "--force", "--output", str(out),
                   "256", "--", str(src.reference)]
            if subprocess.run(cmd, capture_output=True,
                              timeout=1800).returncode not in (0, 98, 99):
                rec[tag] = None; continue
            codecs._oxipng(out)
            codecs.png_restore_colour(out, src)
            try:
                rec[tag] = [out.stat().st_size,
                            round(metric.quality(src.display, out, "png", work, tag=tag), 4)]
            except metric.MetricError as e:
                rec[tag] = None
                rec[tag + "_note"] = str(e)[:120]
    except Exception as exc:
        rec["error"] = f"{exc.__class__.__name__}: {exc}"[:200]
    finally:
        shutil.rmtree(work, ignore_errors=True)
    rec["seconds"] = round(time.time() - started, 1)
    with lock:
        with OUT.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")
        print(f"{rec['file'][:52]:52s} flat={rec.get('flat')} "
              f"dither={rec.get('dither')} vs {rec['tinify']}@{rec['q_tinify']:.2f}",
              flush=True)
    return rec


print(f"{len(targets)} to measure, {len(done)} recorded, {WORKERS} at a time", flush=True)
with ThreadPoolExecutor(max_workers=WORKERS) as pool:
    list(pool.map(one, targets))
print("done", flush=True)
