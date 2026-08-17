"""Choosing what to emit.

The tool has exactly one decision to make — how good the answer has to be — and
everything else is search. Every codec is tried, every encoding any of them can
produce is measured, and the cheapest one still good enough wins. The input is
one of the candidates, and it is pixel-exact, so nothing larger than the input
can ever be emitted.

The constant is a standard and not a price, and that is a measured choice rather
than a taste. A price — emit whatever maximises `q - RATE*log(bytes)` — can only
ever select a point on the upper convex hull of an image's rate-distortion
curve, because that is what maximising a linear function over a set of points
does. On this corpus 31 of the 80 images where our encoders hold an answer that
beats the rival on both axes hold it only inside a concave dip, so no value of
`RATE` reaches them: the price shape tops out at 48 of 114 images where the
standard shape reaches 96. Replayed over the same cached measurements, so that
the shape is the only thing differing, the price's best constant took 43 images
at 72.9 MB and left nine under 70 points, and the standard's took 44 at 56.0 MB
and left none. `bench/levers.py` prints both ceilings.

There are no per-format constants and nothing here is calibrated against any
other tool. That is deliberate. The previous attempt at this problem spent
almost all of its effort fitting constants that predicted a competitor's byte
count, and its own notes record that the fits had to be redone whenever anything
upstream changed, that a richer model never beat a single constant, and that
widening the set of encoders paid every single time. So: no prediction, only
measurement, and the effort goes into the encoders.
"""

from __future__ import annotations

import shutil
import tempfile
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import codecs as codec_mod
from . import metric, source
from .source import Source


# --- the one decision -----------------------------------------------------

#: How good the answer has to be, on SSIMULACRA 2's scale.
#:
#: The whole of the tool's policy. It is a promise about every image rather than
#: an average: nothing is emitted that scores below it, so the number is a floor
#: and not an aim, and the search spends bytes only to reach it.
#:
#: The metric names its own anchors — 30 low, 50 medium, 70 high quality, 90
#: impossible to distinguish at 1:1 — so the scale is not ours to invent. It
#: names them as *averages*, though: 70 is the average output of mozjpeg at
#: quality 70 and the tenth percentile of it at quality 80. A floor delivered
#: exactly puts every image where the anchor's worst examples are, so it sits
#: above the anchor it means to honour rather than on it.
#:
#: Above 75 the bytes climb faster than the quality is worth: 90 costs 2.4x the
#: corpus, 85 costs 1.7x. Below it they fall — 70 is 20% less again — and so
#: does the quality, to a median under what the rival delivers.
#:
#: Re-picked once the ladder stopped overshooting the floor and the metric
#: stopped reading high on colour-managed images, since it had been chosen
#: against both. The re-pick's real finding is that the scoreboard cannot
#: choose this number. Wins peak at 74 and collapse either side — 41, 48, 46, 40
#: across 73 to 76 — and that is not a property of forja: every one of the twelve
#: images gained by moving 73 to 74 has a rival scoring between 73.2 and 75.1,
#: and the rival's own quality is densest in exactly that bin, median 74.65. The
#: column is a readout of the competition's histogram, so tuning to its peak is
#: fitting a competitor, which is the one thing this tool does not do.
#:
#: So it is picked on the two axes no rival appears in. The metric's anchors are
#: averages, and a floor delivered exactly puts every image where the anchor's
#: worst examples are, so it belongs above 70 rather than on it. And the corpus
#: prices quality at about 2.6% of itself per point up to 70 and 4.4% per point
#: after, so the ground gets expensive right where the anchor sits.
#:
#: 70 is defensible on both of those and would save a further 20%. It is not the
#: goal here: at 75 the tool is smaller than the rival *and* better than it,
#: 29.9% of the corpus against 30.2% at a median 76.1 against 74.6, with no
#: image below the anchor where the rival leaves 40. At 70 only the size holds.
#: `bench/fidelity.py` prints the whole dial; that trade is the thing to change
#: if the preference ever does.
#:
#: Re-picked a third time when `Search.refine` removed the ladder's overshoot
#: and the CICP fix moved twelve images' grades into the space a viewer sees —
#: the two accidents it had been chosen under both gone. The axes held:
#: delivered median lands on 75.3 rather than 76.1, still above the rival's
#: 74.6 and still smaller, 28.2% of the corpus against their 30.2%, and the
#: cost curve's knee still breaks upward at 76 — 3.3-3.8% a point through
#: 73-75, 4.3-4.7% after (`.work/probes-20260816/floor_dial.py`, the dial
#: with the refinement modelled in). The number stands because its reasons
#: stand, not because it went unexamined.
FLOOR = 75.0


@dataclass(frozen=True)
class Candidate:
    path: Path
    size: int
    quality: float
    codec: str
    knob: int

    @property
    def good_enough(self) -> bool:
        return self.quality >= FLOOR


@dataclass(frozen=True)
class Walked:
    """One codec's walk: the winner, and the measured end of its bracket.

    `below` is the highest knob this walk *scored* under the floor before the
    winner was chosen — the bracket refinement is entitled to search. Carried
    out of the walk rather than re-derived from the ladder afterwards, because
    the rung below the winner is not always a measured fact: its encode can
    have failed, and a bracket whose lower end was never scored is not a
    bracket, it is a guess. None means nothing below the winner was ever
    measured, and there is nothing to refine into.
    """
    candidate: Candidate
    below: int | None


@dataclass
class Result:
    data: bytes
    quality: float
    codec: str
    knob: int
    original_size: int
    probes: int
    #: Why the input came back untouched, when it did. Passing a file through
    #: because nothing beat it and passing it through because we could not read
    #: it are very different events that otherwise look identical from outside.
    note: str = ""
    #: Of `probes`, the ones the between-rung refinement spent. The walk's
    #: cost and the refinement's cost answer different questions, and their
    #: sum answers neither.
    refined: int = 0

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def ratio(self) -> float:
        return self.size / max(1, self.original_size)

    @property
    def changed(self) -> bool:
        return self.codec != "unchanged"


class Search:
    """Runs and measures encodings of one image."""

    def __init__(self, src: Source, work: Path):
        self.src = src
        self.work = work
        #: What the walks spent, aggregated at the join — each lane counts its
        #: own work while it runs, so the total is a sum of deterministic
        #: parts rather than a shared counter racing across threads.
        self.probes = 0
        #: Of `probes`, the ones `refine` spent. Kept apart because the walk's
        #: cost and the refinement's cost move independently, and a single
        #: total would let a regression in one hide inside the other.
        self.refined = 0

    def walk(self, codec: codec_mod.Codec, quiet: bool = False
             ) -> tuple[Walked | None, int, bool]:
        """One codec's whole walk, alone: its cheapest good-enough encoding
        under the input's own size, the measured bracket `refine` needs, what
        it spent, and whether a probe hit the clock line.

        Alone is the point. The sequential search handed each codec the limit
        its predecessors had set, and that was a real economy — but run the
        ladders side by side and an inherited limit depends on finishing
        order, which makes the set of measurements a property of the
        scheduler. Bounded by the input alone, what a walk measures is a
        function of the image and nothing else: every lane can run beside
        every other, and the choice between them is a pure minimum after the
        join. The price, replayed over the archive's cached sweep, is +13%
        of probes for the encodings the old pruning skipped; the bisection
        below buys them back and more.

        Within a ladder the walk climbs rung by rung exactly as it always
        did, except where the codec declares `rises`: there the below-floor
        rungs — 67% of the sequential search's whole clock, spent proving
        encodings not good enough — are bisected past on the quality verdict
        alone, and the climb resumes at the crossing under the same rules as
        ever. The moment any rung refuses to encode or to grade, the
        bisection stops trusting position and the rest of the ladder walks
        linear. Replayed over the cached corpus, winners and refine brackets
        are identical to the sequential walk's on 143 of 143 images, at 12%
        fewer probes than it spent even with the pruning gone.

        Past the crossing the climb pays two rungs on one clock: the moment
        a rung's size clears the stop rule, the next rung's encoder starts
        beside the current rung's grading. Nothing is speculative in it —
        the climb only ever breaks on a size it learns before it grades, so
        the sequential walk already paid that next encode on every path
        that reaches it. Same probes, same decisions, and the ladder's
        serial spine — encoder, judge, encoder, judge — folds to whichever
        of the two runs longer.

        The climb still stops at the first rung no smaller than the best so
        far, and stopping rather than skipping assumes the rungs above are no
        smaller. That is exactly backwards for `png/lossless`, whose knob is
        an oxipng effort level — but a ladder whose sizes only fall never
        trips the test, so the assumption costs nothing there. What it can
        cost anywhere else is what `levers.stop_rule_cost` measures, and the
        honest reason to keep it is that the price has been measured and
        stayed small, not that nothing has gone visibly wrong.

        A `Timeout` is not a failure, in one direction only: alone — the
        rerun `_chosen` grants a lane that timed out in company, serial even
        against its own lookahead — a probe over the line is the same failed
        rung it always was, but in company it proves nothing, so the lane
        stops and asks to be rerun alone rather than let the company this
        search created decide which candidates exist.
        """
        work = self.work / codec.name.replace("/", ".")
        if work.exists():
            shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        rungs = codec.rungs(self.src)
        bound = len(self.src.data)
        stem = codec.name.replace("/", ".")
        spent = 0
        encoded: dict[int, tuple[bool, int, Path]] = {}
        graded: dict[int, Candidate | None] = {}

        def raw(i: int) -> tuple[bool, int, Path]:
            out = work / f"{stem}-{rungs[i]}{source.EXTENSION[codec.fmt]}"
            try:
                ok = codec.encode(self.src, rungs[i], out, work)
            except codec_mod.Timeout:
                if not quiet:
                    raise
                ok = False
            return ok, out.stat().st_size if ok else 0, out

        #: The one encode running ahead of the climb, if any. Launched only
        #: after the current rung's size has cleared the stop rule — the
        #: exact condition under which the sequential walk reaches the next
        #: iteration and pays this encode itself — and always consumed by
        #: the very next `encode`, which is where its `Timeout` surfaces.
        #: Never launched on the quiet rerun, whose promise is a lane with
        #: no company at all — not even its own.
        ahead: tuple[int, Future] | None = None

        def encode(i: int) -> tuple[bool, int, Path]:
            nonlocal spent, ahead
            if i not in encoded:
                spent += 1
                if ahead is not None and ahead[0] == i:
                    fut = ahead[1]
                    ahead = None
                    encoded[i] = fut.result()
                else:
                    encoded[i] = raw(i)
            return encoded[i]

        def grade(i: int) -> Candidate | None:
            if i not in graded:
                _, size, out = encoded[i]
                try:
                    q = metric.quality(self.src.display, out, codec.fmt,
                                       work, tag=f"k{rungs[i]}")
                    graded[i] = Candidate(out, size, q, codec.name, rungs[i])
                except metric.MetricError:
                    graded[i] = None
            return graded[i]

        try:
            start: int = 0
            below: int | None = None
            if codec.rises and len(rungs) > 2:
                lo, hi = -1, len(rungs)
                found: int | None = None
                stuck: int | None = None
                while lo + 1 < hi:
                    mid = (lo + hi) // 2
                    ok, _, _ = encode(mid)
                    got = grade(mid) if ok else None
                    if got is None:
                        stuck = lo + 1
                        break
                    if got.good_enough:
                        hi, found = mid, mid
                    else:
                        lo, below = mid, rungs[mid]
                if stuck is not None:
                    start = stuck
                else:
                    start = len(rungs) if found is None else found

            best: Candidate | None = None
            bracket: int | None = None
            limit = bound
            with ThreadPoolExecutor(max_workers=1) as lookahead:
                for i in range(start, len(rungs)):
                    ok, size, _ = encode(i)
                    if not ok:
                        continue
                    if size >= limit:
                        break
                    if (not quiet and i + 1 < len(rungs)
                            and i + 1 not in encoded):
                        ahead = (i + 1, lookahead.submit(raw, i + 1))
                    got = grade(i)
                    if got is None:
                        continue
                    if got.good_enough:
                        best, limit, bracket = got, got.size, below
                    else:
                        below = rungs[i]
            return (None if best is None else Walked(best, bracket)), spent, False
        except codec_mod.Timeout:
            return None, spent, True

    def probe(self, codec: codec_mod.Codec, knob: int) -> Candidate | None:
        """One knob, encoded and measured. What every step of `refine` pays.

        Runs after the join, on a machine the walks have gone quiet on, so a
        timeout here is the clock line itself and answers exactly as a failed
        encode always has.
        """
        work = self.work / "refine"
        work.mkdir(parents=True, exist_ok=True)
        stem = codec.name.replace("/", ".")
        out = work / f"{stem}-{knob}{source.EXTENSION[codec.fmt]}"
        self.probes += 1
        try:
            ok = codec.encode(self.src, knob, out, work)
        except codec_mod.Timeout:
            return None
        if not ok:
            return None
        size = out.stat().st_size
        try:
            q = metric.quality(self.src.display, out, codec.fmt,
                               work, tag=f"r{self.probes}")
        except metric.MetricError:
            return None
        return Candidate(out, size, q, codec.name, knob)

    def refine(self, walked: Walked, codec: codec_mod.Codec) -> Candidate:
        """Land the winner on the floor instead of on the rung above it.

        The ladder's step is the tool's resolution, and stopping at a rung
        delivers whatever the rung happens to overshoot — a median 0.77
        points, which is bytes bought and not asked for. This walks the
        integer interior of the winning bracket — the walk's own measured
        below-floor knob, exclusive, to the winner — by bisection for the
        smallest knob still clearing `FLOOR`: measured over 15
        fully-enumerated brackets it found the interval optimum on 15 of 15
        at a median 3 extra probes, and modelled over the corpus it is worth
        -4.7% of shipped bytes at this floor for +6.7% probes.

        Safe by construction rather than by assumption: the result is the
        smallest *measured* candidate among those clearing the floor, the
        winner included, so it cannot ship below the floor or above the
        walk's bytes — only fail to improve them. What it can miss is
        measured and accepted, three ways. Quality is non-monotone in the
        knob on 0.8% of floor-crossing ladders, where the bisection stops
        short and the winner stands. Byte size can dip inside a bracket, so
        the smallest *good* knob found is not always the smallest good knob
        there is. And only the final winner is refined: a losing codec's
        bracket can hold an encoding that would undercut it — refining every
        codec inline was measured to spend 291 more probes buying 0.13% —
        and a codec whose walk stopped early at the byte limit never shows a
        bracket at all. The ladder is no longer the whole of what ships, and
        these are the terms.

        Only where the interior holds distinct encoder settings —
        `Codec.setting` is how avifenc's 64-step quantizer keeps 16 of 47 of
        its brackets from costing anything at all.
        """
        best = walked.candidate
        if (codec.exact or not codec.refine or best.quality >= 99.99
                or walked.below is None):
            return best
        setting = codec.setting or (lambda knob: knob)
        seen = {setting(walked.below), setting(best.knob)}
        interior = []
        for knob in range(walked.below + 1, best.knob):
            if setting(knob) not in seen:
                seen.add(setting(knob))
                interior.append(knob)
        start = self.probes
        lo, hi = -1, len(interior)  # past `hi` sits the winner, known good
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            got = self.probe(codec, interior[mid])
            if got is not None and got.good_enough:
                hi = mid
                if got.size < best.size:
                    best = got
            else:
                lo = mid
        self.refined += self.probes - start
        return best


def best(data: bytes, workdir: Path | None = None) -> Result:
    """The most valuable encoding of `data` there is, and what it cost finding it.

    `forja.compress` is the public form of this. The extra detail exists so the
    benchmark can record what was chosen and how much work it took to find.

    Without a `workdir` the scratch goes wherever `tempfile` puts it, which is
    the right default for a library but is worth knowing about here: the working
    set is a decoded PNG of the image plus, depending on the codec, an
    uncompressed ppm or a raw y4m of it, so on a large image it is measured in
    gigabytes rather than megabytes. Several distributions mount `/tmp` on a
    tmpfs, where that is memory. Pass a `workdir` on real storage, or set
    `TMPDIR`, before running this over anything big or in parallel.
    """
    owned = workdir is None
    work = Path(workdir or tempfile.mkdtemp(prefix="forja-"))
    try:
        return _chosen(data, work)
    finally:
        if owned:
            shutil.rmtree(work, ignore_errors=True)


def _chosen(data: bytes, work: Path) -> Result:
    def unchanged(note: str, probes: int = 0) -> Result:
        # `probes` is not decoration: passing the input back because nothing beat
        # it can cost most of a full search, and reporting that as no work makes
        # it indistinguishable from passing it back because we could not read it.
        return Result(data, 100.0, "unchanged", 0, len(data), probes, note)

    path = work / f"input{source.EXTENSION.get(source.sniff(data) or '', '.bin')}"
    path.write_bytes(data)
    try:
        src = source.load(path, work / "src")
    except Exception as exc:
        # Whatever we cannot read, we cannot verify we did no harm to. A format
        # we do not handle, a truncated file, a decoder that gave up and a
        # buffer that was never an image at all all end here, and all of them
        # get their bytes back exactly as they were given. This is the one place
        # allowed to catch everything: past it, we have pixels.
        return unchanged(f"{exc.__class__.__name__}: {exc}"[:160])

    search = Search(src, work / "probe")
    (work / "probe").mkdir(parents=True, exist_ok=True)

    # Every applicable codec walks at once, each in its own lane. Exact-first
    # is no longer an economy — every lane is bounded by the input alone — it
    # is the tie: at equal bytes the pixel-exact encoding wins, then the
    # registry's own order, which is exactly the preference the sequential
    # walk expressed by running them first. The order is spelled out because
    # equal byte counts genuinely happen — seven corpus images tie at their
    # winning size — and a tie a scheduler resolves is output that depends on
    # scheduling.
    order = {c.name: i for i, c in enumerate(codec_mod.REGISTRY)}
    ordered = sorted(codec_mod.codecs_for(src), key=lambda c: not c.exact)
    with ThreadPoolExecutor(max_workers=max(1, len(ordered))) as lanes:
        ran = list(lanes.map(search.walk, ordered))

    # The input is a candidate like any other. It kept every pixel, so it
    # clears the floor by definition and wins unless something strictly
    # smaller also clears it — every lane's bound is the input's own size, so
    # nothing bigger can ever be emitted and a passthrough needs no special
    # case to produce.
    best: Walked | None = None
    winner: codec_mod.Codec | None = None
    key: tuple | None = None
    for codec, (walked, spent, timed_out) in zip(ordered, ran):
        if timed_out:
            # The lanes are done and the machine is quiet: the one that hit
            # the clock in company gets its walk alone, where the line means
            # what it has always meant.
            walked, again, _ = search.walk(codec, quiet=True)
            spent += again
        search.probes += spent
        if walked is None:
            continue
        k = (walked.candidate.size, not codec.exact, order[codec.name])
        if key is None or k < key:
            key, best, winner = k, walked, codec

    if best is None:
        return unchanged("nothing smaller was good enough", search.probes)
    chosen = search.refine(best, winner)
    return Result(chosen.path.read_bytes(), chosen.quality, chosen.codec,
                  chosen.knob, len(data), search.probes,
                  refined=search.refined)
