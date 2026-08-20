"""The README's receipt, recomputed from a run of the shipped build.

Definitions taken from the archive so the rows are comparable to the ones
they would replace: corpus shipped = total output bytes over total source
bytes; median quality = median of the judged scores; below the floor = how
many shipped files score under it. The matched-quality row is deliberately
absent — the archive computes it from a full sweep cache, not from shipped
results, so it cannot be honestly recomputed from a run.
"""

import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

EQUAL = 0.05          # bench/report.py: below this the two are called equal
FLOOR = 75.0

rows = [json.loads(l) for l in Path(sys.argv[1]).read_text().splitlines() if l.strip()]
ok = [r for r in rows if "error" not in r]
print(f"{len(rows)} rows, {len(rows) - len(ok)} errors\n")

for r in rows:
    if "error" in r:
        print(f"  ERROR {r['file']}: {r['error']}")

src = sum(r["original"] for r in ok)
mine = sum(r["forja"] for r in ok)
theirs = sum(r["tinify"] for r in ok)

mine_q = [r["q_forja"] for r in ok if r.get("q_forja") is not None]
their_q = [r["q_tinify"] for r in ok if r.get("q_tinify") is not None]
unjudged = [r for r in ok if r.get("q_tinify") is None]

print(f"corpus source        {src/1e6:10.2f} MB  ({len(ok)} images)")
print(f"corpus shipped at    forja {mine/src:7.1%}   tinify {theirs/src:7.1%}")
print(f"                     forja {mine/1e6:.2f} MB   tinify {theirs/1e6:.2f} MB")
print(f"median quality       forja {statistics.median(mine_q):7.2f}   "
      f"tinify {statistics.median(their_q):7.2f}")
print(f"below the floor (75) forja {sum(1 for q in mine_q if q < FLOOR):3d} of {len(mine_q)}"
      f"   tinify {sum(1 for q in their_q if q < FLOOR):3d} of {len(their_q)}")
if unjudged:
    print(f"\ntinify unjudged: {len(unjudged)}")
    for r in unjudged:
        print(f"  {r['file']}: {r.get('tinify_note', 'no note')[:90]}")

# The instrument: what the search believed against what the judge said.
gaps = [r["q_forja"] - r["q_reported"] for r in ok
        if r.get("q_forja") is not None and r.get("q_reported") is not None
        and r.get("codec") != "unchanged"]
if gaps:
    print(f"\nmetric vs judge      median {statistics.median(gaps):+.3f}   "
          f"worst {max(gaps, key=abs):+.3f}   (n={len(gaps)})")


def verdict(r):
    """bench/report.py's rule: dominating on both axes, or it is not a win."""
    if r.get("q_tinify") is None or r.get("q_forja") is None:
        return "unjudged"
    dq = r["q_forja"] - r["q_tinify"]
    smaller = r["forja"] < r["tinify"]
    if r["q_tinify"] >= 100.0 - EQUAL:
        if smaller and r["q_forja"] >= 100.0 - EQUAL:
            return "tie"
        if r["forja"] == r["tinify"] and r["q_forja"] >= 100.0 - EQUAL:
            return "draw"
        return "loss"
    if smaller and dq > EQUAL:
        return "win"
    return "loss"


counts = defaultdict(int)
per_fmt = defaultdict(lambda: defaultdict(int))
for r in ok:
    v = verdict(r)
    counts[v] += 1
    per_fmt[r["fmt"]][v] += 1
print("\nboth axes at once (win = smaller AND better):")
print("  " + "   ".join(f"{k} {v}" for k, v in sorted(counts.items())))
for fmt in sorted(per_fmt):
    print(f"  {fmt:5s} " + "  ".join(f"{k} {v}" for k, v in sorted(per_fmt[fmt].items())))

secs = sum(r.get("seconds", 0) for r in ok)
print(f"\nwall {secs/3600:.2f} h of measured time, median "
      f"{statistics.median([r.get('seconds', 0) for r in ok]):.1f}s per image")
