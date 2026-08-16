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
        self.probes = 0
        #: Of `probes`, the ones `refine` spent. Kept apart because the walk's
        #: cost and the refinement's cost move independently, and a single
        #: total would let a regression in one hide inside the other.
        self.refined = 0

    def cheapest(self, codec: codec_mod.Codec, limit: int) -> Walked | None:
        """The fewest bytes this codec can reach `FLOOR` in, under `limit`, or
        None — with the measured bracket the winner sits in, for `refine`.

        Every rung of its ladder, in order. That is the whole of the algorithm,
        and it is deliberately not a search: the binary search it replaces
        assumed that quality rises with the knob, and 19 of 28 measured
        `png/posterise` ladders walk backwards, by as much as 42 points. The
        cost of assuming it is not paid where the curve is ugly, either — on one
        AVIF the curve dips 0.12 points across a target of 90 and the bisection
        walked past the encoding that met it to settle 48% larger.

        Cheaper than trying everything sounds, because of `limit`: the size of
        the smallest good-enough encoding found so far, anywhere. A rung that is
        not smaller than that cannot win however good it is, so the walk stops
        there and every encoding above it goes unmade. That is where the saving
        is — on a one-megapixel AVIF the encoder takes 5.3 seconds against the
        metric's 0.19, so skipping a probe is worth twenty-eight times skipping
        a measurement. Pixel-exact codecs run first because they always clear
        the floor, so they set a tight `limit` before anything expensive starts.

        Stopping rather than skipping assumes the rungs above are no smaller.
        That is exactly backwards for `png/lossless`, whose knob is an oxipng
        effort level — but a ladder whose sizes only fall never trips the test
        in the first place, so the assumption costs nothing there. What it can
        cost anywhere else is what `levers.stop_rule_cost` measures, and the
        honest reason to keep it is that the price has been measured and stayed
        small, not that nothing has gone visibly wrong.
        """
        best: Candidate | None = None
        below: int | None = None
        bracket: int | None = None
        stem = codec.name.replace("/", ".")
        for knob in codec.rungs(self.src):
            out = self.work / f"{stem}-{knob}{source.EXTENSION[codec.fmt]}"
            self.probes += 1
            if not codec.encode(self.src, knob, out, self.work):
                continue
            size = out.stat().st_size
            if size >= limit:
                break
            try:
                q = metric.quality(self.src.display, out, codec.fmt,
                                   self.work, tag=f"p{self.probes}")
            except metric.MetricError:
                continue
            got = Candidate(out, size, q, codec.name, knob)
            if got.good_enough:
                best, limit, bracket = got, size, below
            else:
                below = knob
        return None if best is None else Walked(best, bracket)

    def probe(self, codec: codec_mod.Codec, knob: int) -> Candidate | None:
        """One knob, encoded and measured. What every rung of `cheapest` pays."""
        stem = codec.name.replace("/", ".")
        out = self.work / f"{stem}-{knob}{source.EXTENSION[codec.fmt]}"
        self.probes += 1
        if not codec.encode(self.src, knob, out, self.work):
            return None
        size = out.stat().st_size
        try:
            q = metric.quality(self.src.display, out, codec.fmt,
                               self.work, tag=f"p{self.probes}")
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

    # Pixel-exact codecs first: they are cheap, they keep every pixel, and
    # whatever they produce is a floor that prunes everything else hard.
    ordered = sorted(codec_mod.codecs_for(src), key=lambda c: not c.exact)

    # The input is a candidate like any other. It kept every pixel, so it clears
    # the floor by definition and wins unless something smaller also clears it —
    # which is also why nothing bigger can ever be emitted, and why a passthrough
    # needs no special case to produce.
    best: Walked | None = None
    winner: codec_mod.Codec | None = None
    limit = len(data)
    for codec in ordered:
        got = search.cheapest(codec, limit)
        if got is not None:
            best, limit, winner = got, got.candidate.size, codec

    if best is None:
        return unchanged("nothing smaller was good enough", search.probes)
    chosen = search.refine(best, winner)
    return Result(chosen.path.read_bytes(), chosen.quality, chosen.codec,
                  chosen.knob, len(data), search.probes,
                  refined=search.refined)
