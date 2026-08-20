"""Replay aim policies over the archive's cached rung sweep.

The sweep at `.forja/corpus/results/sweep.jsonl` records every rung of every
ladder — image, codec, knob, bytes, SSIMULACRA 2 — for 148 of the 149 corpus
images. A policy here is a function from one image's measured points to the
point it would ship. Nothing is encoded: only the shape of the choice differs
between runs, which is the one thing this file is entitled to compare.

The pick key is `search._chosen`'s own: (bytes, not exact, registry order).
Reproducing it is not a detail. A `min()` over plain tuples breaks byte ties
toward the *lower* quality candidate — the opposite of what ships — and it
invented three free wins that were not there before this was fixed.

    python3 aim.py            # control, then every policy, then the ceiling

Reads the sweep and `../v0.2.0-149/run149.jsonl`; writes nothing.
"""
import json, math, os, statistics as st
import sys
from collections import defaultdict
from pathlib import Path

#: The archive's cached rung sweep. It is not in this repository — see
#: `runs/README.md` — so its location is asked for rather than assumed, and a
#: missing one says so instead of failing somewhere further in.
SWEEP = Path(os.environ.get(
    "FORJA_SWEEP",
    Path.home() / "Documents/Projects/.forja/corpus/results/sweep.jsonl"))
RUN = Path(__file__).resolve().parent.parent / "v0.2.0-149/run149.jsonl"
FLOOR, EQ, PIXEL = 75.0, 0.05, 99.99

EXACT = {"jpeg/repack", "webp/lossless", "avif/repack", "png/lossless"}
ORDER = {n: i for i, n in enumerate("""jpeg/jpegli/grey jpeg/mozjpeg/grey jpeg/jpegli/420
 jpeg/mozjpeg/420 jpeg/jpegli/422 jpeg/mozjpeg/422 jpeg/jpegli/444 jpeg/mozjpeg/444
 jpeg/repack webp/lossy webp/lossy-sharp webp/near-lossless webp/lossless
 webp/lossy-native webp/lossy-soft-alpha webp/lossy-native-soft-alpha avif/iq/444/8b
 avif/ssimulacra2/444/8b avif/iq/444/10b avif/ssimulacra2/444/10b avif/iq/420/8b
 avif/ssimulacra2/420/8b avif/iq/420/10b avif/ssimulacra2/420/10b avif/iq/400/8b
 avif/ssimulacra2/400/8b avif/native/iq avif/native/ssimulacra2
 avif/iq/444/8b/exact-alpha avif/lossless avif/repack png/palette/dither
 png/palette/half-dither png/palette/flat png/palette/dither-post png/palette/smooth
 png/posterise png/posterise-flat png/lossless png/lossless/8bit""".split())}


class P:
    __slots__ = ("b", "q", "c", "k")
    def __init__(s, b, q, c, k): s.b, s.q, s.c, s.k = b, q, c, k
    @property
    def key(s): return (s.b, s.c not in EXACT, ORDER.get(s.c, 99))


def load():
    if not SWEEP.is_file():
        sys.exit(f"no sweep at {SWEEP}\n"
                 "It is not carried in this repository. Point FORJA_SWEEP at a "
                 "copy to replay these policies; runs/README.md says what it is.")
    pts = defaultdict(list)
    for line in SWEEP.read_text().splitlines():
        if not line.strip(): continue
        r = json.loads(line)
        if not r.get("ok") or r.get("q") is None: continue
        if r["bytes"] >= r["source_bytes"]: continue   # never emit larger than input
        pts[r["image"]].append(P(r["bytes"], r["q"], r["codec"], r["knob"]))
    run = {r["file"]: r for r in
           (json.loads(l) for l in RUN.read_text().splitlines() if l.strip())
           if "error" not in r}
    ims = [i for i in sorted(set(pts) & set(run)) if run[i].get("q_tinify") is not None]
    return pts, run, ims


PTS, RUN_, IMS = load()


def frontier(points):
    """Efficient staircase: nothing kept that a cheaper point already beats."""
    out, best = [], None
    for p in sorted(points, key=lambda p: (p.b, -p.q)):
        if best is None or p.q > best:
            best = p.q; out.append(p)
    return out


def floor_only(points):
    """What ships today, modulo `refine`: cheapest floor-clearing point."""
    good = [p for p in points if p.q >= FLOOR]
    return min(good, key=lambda p: p.key) if good else None


def exact_premium(alpha):
    """A preserved original is worth a small premium over a damaged one."""
    def pol(points):
        base = floor_only(points)
        if base is None or base.q >= PIXEL: return base
        ex = [p for p in points if p.q >= PIXEL and p.b <= base.b * (1 + alpha)]
        return min(ex, key=lambda p: p.key) if ex else base
    return pol


def best_within(alpha):
    """Highest quality available for at most (1+alpha)x the floor-only bytes."""
    def pol(points):
        base = floor_only(points)
        if base is None: return base
        cand = [p for p in points if p.q >= FLOOR and p.b <= base.b * (1 + alpha)]
        return max(cand, key=lambda p: (p.q, -p.b)) if cand else base
    return pol


def uniform(f):
    def pol(points):
        good = [p for p in points if p.q >= f]
        return min(good, key=lambda p: p.key) if good else floor_only(points)
    return pol


def knee(rate, ceil=100.0):
    """Above the floor, buy a quality point only while it is cheap.

    `rate` is d(log bytes)/d(quality point): the climb stops at the first
    step that costs more than it. The floor stays a hard promise; this only
    decides how far past it the climb goes.
    """
    def pol(points):
        base = floor_only(points)
        if base is None: return None
        cur = base
        for nxt in frontier(points):
            if nxt.b <= cur.b or nxt.q <= cur.q or nxt.q > ceil: continue
            if math.log(nxt.b / cur.b) / (nxt.q - cur.q) > rate: break
            cur = nxt
        return cur
    return pol


def verdict(b, q, r):
    """The bar: win one axis, same or better on the other."""
    tq, tb = r["q_tinify"], r["tinify"]
    if b <= tb and q >= tq - EQ and (b < tb or q > tq + EQ): return "ok"
    if b < tb: return "smaller-worse"
    if q > tq + EQ: return "bigger-better"
    return "dominated"


def score(pol, name):
    ts = to = 0; qs = []; v = defaultdict(int)
    for im in IMS:
        r = RUN_[im]; pick = pol(PTS[im])
        b, q = (r["forja"], r["q_forja"]) if pick is None else (pick.b, pick.q)
        ts += r["original"]; to += b; qs.append(q); v[verdict(b, q, r)] += 1
    print(f"{name:30s} corpus {to/ts:6.2%}  medq {st.median(qs):6.2f}  bar {v['ok']:3d}/{len(IMS)}"
          f"   sw {v['smaller-worse']:3d}  bb {v['bigger-better']:3d}  dom {v['dominated']:2d}")


def dial():
    """The one constant the tool has, swept both ways against the bar."""
    print("\nthe floor dial")
    print(f"  {'floor':>5} {'corpus':>8} {'med q':>7} {'on the bar':>12}  "
          f"{'sw':>3} {'bb':>3}  {'shipped under 75':>17}")
    for f in (65, 70, 72, 73, 74, 75, 76, 78, 80):
        ts = to = 0; qs = []; v = defaultdict(int); under = 0
        for im in IMS:
            r = RUN_[im]
            good = [p for p in PTS[im] if p.q >= f]
            pick = min(good, key=lambda p: p.key) if good else None
            b, q = (r["forja"], r["q_forja"]) if pick is None else (pick.b, pick.q)
            ts += r["original"]; to += b; qs.append(q)
            v[verdict(b, q, r)] += 1; under += q < FLOOR
        print(f"  {f:>5} {to/ts:>7.2%} {st.median(qs):>7.2f} {v['ok']:>8}/{len(IMS)}  "
              f"{v['smaller-worse']:>3} {v['bigger-better']:>3}  {under:>17}")


def r2(xs, ys):
    n = len(xs); mx, my = st.mean(xs), st.mean(ys)
    sx, sy = st.pstdev(xs), st.pstdev(ys)
    if not (sx and sy): return 0.0
    return (sum((a-mx)*(b-my) for a, b in zip(xs, ys)) / n / (sx*sy)) ** 2


def control():
    """Prove the instrument: does the replay reproduce what actually shipped?"""
    dq, db, exact = [], [], 0
    for im in IMS:
        pick, r = floor_only(PTS[im]), RUN_[im]
        if pick is None or r["codec"] == "unchanged": continue
        dq.append(pick.q - r["q_forja"]); db.append(pick.b / r["forja"])
        if pick.b == r["forja"] and abs(pick.q - r["q_forja"]) < 1e-6: exact += 1
    n = len(dq)
    print(f"control: replayed floor-only vs what v0.2.0 shipped, n={n}")
    print(f"  byte-and-score exact agreement  {exact}/{n}")
    print(f"  quality  median {st.median(dq):+.3f}  p90 {sorted(dq)[9*n//10]:+.2f}")
    print(f"  bytes    median {st.median(db):.4f}x  p90 {sorted(db)[9*n//10]:.3f}x")
    print("  the spread is `refine`, which the sweep predates: it lands between\n"
          "  rungs, so the replay reads slightly bigger and slightly better.\n")


def ceiling():
    """What an oracle that could see the rival would reach on our own rungs."""
    above, below, never = [], [], []
    for im in IMS:
        r = RUN_[im]
        hit = [p for p in PTS[im] if verdict(p.b, p.q, r) == "ok"]
        if not hit: never.append((im, r))
        elif any(p.q >= FLOOR for p in hit): above.append((im, r, hit))
        else: below.append((im, r, hit))
    n = len(IMS)
    print(f"\nthe ceiling — an oracle picking from our own measured rungs, {n} images")
    print(f"  meets the bar at or above the floor   {len(above):3d}  ({len(above)/n:.0%})")
    print(f"  meets it only by shipping under 75    {len(below):3d}  ({len(below)/n:.0%})")
    print(f"  no measured rung meets it at all      {len(never):3d}  ({len(never)/n:.0%})")

    gap = []
    for im, r, hit in above:
        base = floor_only(PTS[im])
        if base and verdict(base.b, base.q, r) != "ok":
            gap.append((im, base, min((p for p in hit if p.q >= FLOOR), key=lambda p: p.b)))
    cost = sorted(p.b / b.b for _, b, p in gap)
    print(f"\nthe aim gap: {len(gap)} images our rungs already win and the search does not pick")
    print(f"  bytes vs today  median {st.median(cost):.3f}x  p25 {cost[len(cost)//4]:.3f}x  "
          f"p75 {cost[3*len(cost)//4]:.3f}x  max {cost[-1]:.3f}x")
    print(f"  quality it would have to ship  median {st.median([p.q for *_, p in gap]):.2f}")
    print(f"  free (<=1.02x) {sum(1 for c in cost if c <= 1.02)}   "
          f"cheap (<=1.10x) {sum(1 for c in cost if c <= 1.10)}   "
          f"dear (>1.25x) {sum(1 for c in cost if c > 1.25)}")

    print(f"\nthe {len(never)} no rung of ours reaches — capability, not aim:")
    for im, r in never:
        base = floor_only(PTS[im])
        ours = f"{base.b}@{base.q:.1f}" if base else "nothing clears the floor"
        print(f"  {im[:52]:52s} ours {ours:>24s}  theirs {r['tinify']:8d}@{r['q_tinify']:6.2f}")


def predictors():
    """Can our own frontier tell us where the rival will land?"""
    def feats(im):
        pts = PTS[im]; base = floor_only(pts); r = RUN_[im]
        if base is None: return None
        f = frontier(pts)
        up = [p for p in f if p.q > base.q + 0.5 and p.b > base.b]
        hi = [p for p in up if p.q >= 85]
        return {
            "marginal price at floor": (math.log(up[0].b/base.b)/(up[0].q-base.q)
                                        if up else None),
            "price of the 75->85 span": (lambda h: math.log(h.b/base.b)/(h.q-base.q))(
                min(hi, key=lambda p: p.b)) if hi else None,
            "our ratio b/source": base.b / r["original"],
            "log source bytes": math.log(r["original"]),
            "quality of our cheapest rung": min(pts, key=lambda p: p.b).q,
            "ceiling our rungs reach": max(p.q for p in pts),
            "how many rungs clear the floor": sum(1 for p in pts if p.q >= FLOOR),
            "an intact rung exists": float(any(p.q >= PIXEL for p in pts)),
        }
    rows = [(im, f) for im in IMS if (f := feats(im))]
    print(f"\npredicting the rival from our own frontier alone (n<={len(rows)})")
    print(f"  {'feature':32s} {'n':>4} {'r2 vs their q':>14} {'r2 vs the gap':>14}")
    for k in rows[0][1]:
        have = [(im, f[k]) for im, f in rows if f[k] is not None]
        xs = [v for _, v in have]
        y1 = [RUN_[im]["q_tinify"] for im, _ in have]
        y2 = [RUN_[im]["q_tinify"] - floor_only(PTS[im]).q for im, _ in have]
        print(f"  {k:32s} {len(xs):>4} {r2(xs, y1):>14.3f} {r2(xs, y2):>14.3f}")

    sw = [f["marginal price at floor"] for im, f in rows
          if f["marginal price at floor"] is not None
          and verdict(floor_only(PTS[im]).b, floor_only(PTS[im]).q, RUN_[im]) == "smaller-worse"]
    bb = [f["marginal price at floor"] for im, f in rows
          if f["marginal price at floor"] is not None
          and verdict(floor_only(PTS[im]).b, floor_only(PTS[im]).q, RUN_[im]) == "bigger-better"]
    best = max((sum(1 for m in sw if m <= t) + sum(1 for m in bb if m > t), t)
               for t in sorted(set(sw + bb)))
    tot = len(sw) + len(bb)
    print(f"\n  the two classes any climb rule must separate: climb ({len(sw)}) vs hold ({len(bb)})")
    print(f"    best single threshold on the marginal price  {best[0]}/{tot} ({best[0]/tot:.0%})")
    print(f"    guessing the larger class every time         {max(len(sw), len(bb))}/{tot}"
          f" ({max(len(sw), len(bb))/tot:.0%})")


if __name__ == "__main__":
    control()
    print(f"policies over {len(IMS)} judged images\n")
    score(floor_only, "floor 75 (today)")
    print()
    for f in (76, 78, 80, 82, 85): score(uniform(f), f"uniform floor {f}")
    print()
    for a in (0.05, 0.12, 0.20, 0.35): score(exact_premium(a), f"exact premium +{a:.0%}")
    print()
    for a in (0.01, 0.03, 0.05, 0.12, 0.20): score(best_within(a), f"best within +{a:.0%}")
    print()
    for r in (0.006, 0.012, 0.024, 0.036, 0.050): score(knee(r), f"knee {r:.3f}")
    dial()
    ceiling()
    predictors()
