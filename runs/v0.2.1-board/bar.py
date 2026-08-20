"""The board scored on the bar: win one axis, same or better on the other.

`report149.py` prints the corpus receipt — total bytes, median quality, how
many land under the floor. This prints the per-file scoreboard instead, and
the decomposition of what is left: which failures are ours to fix and which
are the rival shipping below a floor we keep.

    python3 bar.py run149.jsonl
"""
import json, statistics as st, sys
from collections import defaultdict
from pathlib import Path

EQ, FLOOR, INTACT = 0.05, 75.0, 99.99

rows = [json.loads(l) for l in Path(sys.argv[1]).read_text().splitlines() if l.strip()]
ok = [r for r in rows if "error" not in r]
judged = [r for r in ok if r.get("q_tinify") is not None and r.get("q_forja") is not None]
errs = [r for r in rows if "error" in r]


def verdict(r):
    b, q, tb, tq = r["forja"], r["q_forja"], r["tinify"], r["q_tinify"]
    if b <= tb and q >= tq - EQ and (b < tb or q > tq + EQ): return "ok"
    if b < tb: return "smaller-worse"
    if q > tq + EQ: return "bigger-better"
    return "dominated"


print(f"{len(rows)} rows, {len(errs)} errors, {len(judged)} judged both sides")
for r in errs:
    print(f"  ERROR {r['file']}: {r['error'][:110]}")
unjudged = [r for r in ok if r.get("q_tinify") is None]
if unjudged:
    print(f"  {len(unjudged)} unjudgeable on the rival's side "
          f"(they are excluded from the bar, kept in the corpus totals)")

src = sum(r["original"] for r in ok)
print(f"\ncorpus source {src/1e6:.2f} MB over {len(ok)} images")
print(f"  shipped at   forja {sum(r['forja'] for r in ok)/src:6.1%}"
      f"   tinify {sum(r['tinify'] for r in ok)/src:6.1%}")
mq = [r["q_forja"] for r in ok if r.get("q_forja") is not None]
tq_ = [r["q_tinify"] for r in ok if r.get("q_tinify") is not None]
print(f"  median q     forja {st.median(mq):6.2f}   tinify {st.median(tq_):6.2f}")
print(f"  under 75     forja {sum(q < FLOOR for q in mq):4d} of {len(mq)}"
      f"   tinify {sum(q < FLOOR for q in tq_):4d} of {len(tq_)}")

v = defaultdict(list)
for r in judged: v[verdict(r)].append(r)
n = len(judged)
print(f"\nthe bar — win one axis, same or better on the other ({n} judged)")
print(f"  ACCEPTABLE            {len(v['ok']):4d}  {len(v['ok'])/n:5.1%}")
for k, why in (("smaller-worse", "we are smaller, they look better"),
               ("bigger-better", "we look better, they are smaller"),
               ("dominated", "they beat us on both")):
    print(f"  {k:21s} {len(v[k]):4d}  {len(v[k])/n:5.1%}   {why}")

print(f"\n  of the {len(v['bigger-better'])} bigger-better, "
      f"{sum(1 for r in v['bigger-better'] if r['q_tinify'] < FLOOR)} are the rival "
      f"shipping under 75")
if v["smaller-worse"]:
    g = [r["q_tinify"] - r["q_forja"] for r in v["smaller-worse"]]
    s = [r["forja"] / r["tinify"] for r in v["smaller-worse"]]
    print(f"  of the {len(v['smaller-worse'])} smaller-worse, median quality owed "
          f"{st.median(g):.2f} at median {st.median(s):.3f}x their bytes")

print("\nby format")
print(f"  {'fmt':5s} {'n':>4} {'acceptable':>11} {'sw':>5} {'bb':>5} {'dom':>5}"
      f" {'ours':>8} {'theirs':>8}  {'med q':>13}")
for fmt in ("png", "jpg", "webp", "avif"):
    f = [r for r in judged if r["fmt"] == fmt]
    if not f: continue
    fv = defaultdict(int)
    for r in f: fv[verdict(r)] += 1
    fs = sum(r["original"] for r in f)
    print(f"  {fmt:5s} {len(f):>4} {fv['ok']:>6} {fv['ok']/len(f):>5.0%} "
          f"{fv['smaller-worse']:>5} {fv['bigger-better']:>5} {fv['dominated']:>5}"
          f" {sum(r['forja'] for r in f)/fs:>7.1%} {sum(r['tinify'] for r in f)/fs:>7.1%}"
          f"  {st.median([r['q_forja'] for r in f]):>6.2f}"
          f"/{st.median([r['q_tinify'] for r in f]):<6.2f}")

print("\nwhat won it, by codec")
c = defaultdict(lambda: [0, 0])
for r in judged:
    c[r["codec"]][0] += 1
    c[r["codec"]][1] += verdict(r) == "ok"
for k in sorted(c, key=lambda k: -c[k][0]):
    print(f"  {k:28s} chosen {c[k][0]:4d}   acceptable {c[k][1]:4d}")

intact = [r for r in judged if r["q_forja"] >= INTACT]
print(f"\nshipped intact (q >= {INTACT}): {len(intact)} of {n}, "
      f"{sum(1 for r in intact if verdict(r) == 'ok')} of them acceptable")

# the instrument: what the search believed against what the judge said
gaps = [r["q_forja"] - r["q_reported"] for r in ok
        if r.get("q_forja") is not None and r.get("q_reported") is not None
        and r.get("codec") != "unchanged"]
if gaps:
    print(f"\ncontrol: search score vs independent judge, n={len(gaps)}, "
          f"median {st.median(gaps):+.3f}, worst {max(gaps, key=abs):+.3f}")
secs = [r.get("seconds", 0) for r in ok]
print(f"wall {sum(secs)/3600:.2f} h of measured time, median {st.median(secs):.1f}s per image")
