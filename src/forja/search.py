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
widening the set of encoders paid every single time. So: prediction may order
the probes — a scout's cheap crossing chooses where the full effort looks
first — but it never touches the answer; every byte that ships is canonical
measurement, and the effort goes into the encoders.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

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

#: The score at or above which an encoding is treated as the original itself.
#: The metric's own top is 100 and it is reached by identity; the hair below
#: it absorbs the arithmetic, not a visible difference. `refine` has always
#: used this number to know when there is nothing left to refine towards.
INTACT = 99.99

#: How much more the tool will pay to hand back the original rather than a
#: copy of it.
#:
#: The join already prefers the pixel-exact encoding at *equal* bytes, on the
#: grounds that a tie a scheduler resolves is output that depends on
#: scheduling. This says the preference does not switch off the instant the
#: bytes stop being exactly equal: an encoding that keeps every pixel is
#: worth a few percent over one that throws some away.
#:
#: It is a trade and not a gain — bytes bought with quality — so it is priced.
#: Replayed over the archive's cached sweep — rungs only, so these are the
#: replay's own pairs and not the shipped build's — 5% costs 1.00017x of the
#: corpus and changes two images of 143: `png/palette_indexed_8bit_pixel_art`
#: ships 146,821 bytes intact instead of 139,843 at 85.68, and
#: `avif/progressive_3layer_three_resolutions` 64,920 instead of 62,235 at
#: 75.00. One of the two turns a loss against the rival into a win; the other
#: was already losing on bytes and still is.
#:
#: The number is small because what it buys is rare, and it sits in a gap
#: rather than on an edge: across the corpus the premium a pixel-exact
#: candidate asks for is 1.043x, 1.050x, then nothing until 1.148x. Any
#: value from 5% to 14% selects exactly these two images. Widening it is a
#: bigger trade and a different decision — 20% takes two more at 1.004x of
#: the corpus, 30% three more at the same price.
#: `runs/aim-20260820/aim.py` prices the whole dial.
SLACK = 0.05

#: The suffix a scout lane wears. A fact about the lane's name because the
#: name is what reaches the watcher's receipts, and an early candidate that
#: came from a cheap-effort encode should say so.
SCOUT = "@scout"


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
    #: What the scout lanes spent, apart from `probes` entirely: cheap-effort
    #: probes whose bisection hands the full walk its seed and, when someone
    #: watches, whose climb hands the watcher early candidates — an unwatched
    #: scout stops at its crossing, so this counter is smaller unwatched.
    #: Never part of the walk: `probes` stays comparable with every number
    #: the archive ever recorded.
    scouted: int = 0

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

    def __init__(self, src: Source, work: Path,
                 watch: Callable[[int, Candidate | None], None] | None = None,
                 stop: threading.Event | None = None):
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
        #: What the scout lanes spent, apart from both of the above.
        self.scouted = 0
        #: Who is watching the search happen, if anyone. Called under a lock
        #: as `watch(seen, better)`: `seen` counts encodes so far — a live
        #: reading for eyes, never the measured `probes` above — and `better`
        #: is a fully judged candidate exactly when one beat everything so
        #: far: floor-clearing, smaller than the input, smaller than any
        #: before it. Its file lives only as long as the search does, so a
        #: watcher that wants the bytes reads them inside the call.
        self.watch = watch
        #: Asks the search to settle for what it has already measured. Checked
        #: between probes, never mid-encode, so the answer arrives within one
        #: probe's clock. What ships is still a measured, floor-clearing
        #: candidate or the untouched input — stopping trades bytes left on
        #: the table, never the floor.
        self.stop = stop
        self._lock = threading.Lock()
        self._incumbent: Candidate | None = None
        self._seen = 0
        #: Set the moment the first incumbent exists — the signal the join
        #: uses to release the full-effort lanes after the scouts have had
        #: the machine to themselves.
        self.first = threading.Event()
        #: One crossing per scouted lane, published exactly once when the
        #: scout's bisection resolves: base codec name -> rung index, or None
        #: where the scout could not cross. Held for the search's whole life,
        #: so a lane rerun after a timeout reads the same seed its first walk
        #: did — the rerun exists to remove company effects, and a re-derived
        #: seed would add one back.
        self._seeds: dict[str, int | None] = {}
        self._crossed: dict[str, threading.Event] = {}

    def _gate(self, name: str) -> threading.Event:
        with self._lock:
            return self._crossed.setdefault(name, threading.Event())

    def offered(self, name: str, crossing: int | None) -> None:
        """A scout's crossing, published once. Later offers change nothing:
        a scout that times out streaming its climb must not revoke the seed
        its bisection already handed over."""
        gate = self._gate(name)
        if not gate.is_set():
            self._seeds[name] = crossing
            gate.set()

    def seed(self, name: str) -> int | None:
        """The twin scout's crossing, waited for. None means walk blind."""
        gate = self._gate(name)
        while not gate.wait(0.2):
            if self._stopped():
                return None
        return self._seeds[name]

    def _spent(self) -> None:
        """One encode paid, for the watcher's running count."""
        if self.watch is None:
            return
        with self._lock:
            self._seen += 1
            self.watch(self._seen, None)

    def _graded(self, got: Candidate | None) -> None:
        """One candidate judged; surfaced if it beats everything so far."""
        if self.watch is None or got is None or not got.good_enough:
            return
        with self._lock:
            if (got.size < len(self.src.data)
                    and (self._incumbent is None
                         or got.size < self._incumbent.size)):
                self._incumbent = got
                self.first.set()
                self.watch(self._seen, got)

    def _stopped(self) -> bool:
        return self.stop is not None and self.stop.is_set()

    def _faithful(self, path: Path) -> bool:
        """Whether a candidate keeps the source's playback.

        Trivially yes for a still image. For an animated one the lane that
        ran was already sworn to carry animation (`Codec.animates`), but the
        promise is checked on the bytes rather than extended: the metric
        grades the one frame a still viewer sees, so this is the only judge
        the other frames get. Checked before the metric is paid, wherever a
        candidate is born — a watcher can take an incumbent long before the
        join, so there is no later place that would be soon enough.
        """
        if self.src.playback is None:
            return True
        try:
            return source.png_playback(path.read_bytes()) == self.src.playback
        except source.Undecodable:
            return False

    def held(self) -> tuple[bytes, Candidate] | None:
        """What a stopped search can still hand over: the incumbent, read now.

        Only a stopped search answers — left to finish, the join and the
        refinement decide, deterministically, exactly as they always have.
        The incumbent can undercut the join when the stop caught a lane
        between proving a candidate and finishing its walk, and it can be
        gone when the lane that produced it was re-walked and swept; a read
        that fails means the join's answer stands.
        """
        if not self._stopped() or self._incumbent is None:
            return None
        try:
            return self._incumbent.path.read_bytes(), self._incumbent
        except OSError:
            return None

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

        Where the codec has a scout, the bisection does not even start
        blind. The cheap twin ran the same ladder first, and the crossing
        its own bisection measured — published the moment it resolves, held
        for the search's life so a lane rerun alone reads the same value —
        names where the full lane looks: one rung under it, then at most
        two adjacent steps toward the truth, then bisection of whatever
        bracket remains, so a seed within a rung resolves the crossing in
        two or three probes where blind bisection pays four, and a seed
        wrong by the whole ladder costs at most four over it. What a seed
        can move is only which adjacent pair a dipped ladder settles on:
        replayed over the cached corpus — this code, every scouted ladder,
        every one of the fifteen possible seeds — the landing moves on 4 of
        672 ladders and the join's answer on 0 of 148 images, so the
        settled bytes are invariant to the seed, right or wrong. With the
        crossings the scouts actually measure, the scouted lanes spend
        2114 probes where blind bisection spent 2947, -28% and -31% of
        their modelled clock. A scout that cannot cross — a failed rung, a
        stop, or a timeout — publishes None and the lane bisects blind
        exactly as it always did; the one way scheduling can reach the
        seed is that timeout, and the line sits 29x beyond the slowest
        scout probe the corpus ever measured.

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
        outrider = codec.name.endswith(SCOUT)
        base = codec.name.removesuffix(SCOUT)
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
                self._spent()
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
                if not self._faithful(out):
                    graded[i] = None
                    return None
                try:
                    q = metric.quality(self.src.display, out, codec.fmt,
                                       work, tag=f"k{rungs[i]}")
                    graded[i] = Candidate(out, size, q, codec.name, rungs[i])
                except metric.MetricError:
                    graded[i] = None
                self._graded(graded[i])
            return graded[i]

        try:
            start: int = 0
            below: int | None = None
            if codec.rises and len(rungs) > 2:
                lo, hi = -1, len(rungs)
                stuck: int | None = None
                seed = self.seed(codec.name) if codec.scout is not None else None
                steps = 0
                while lo + 1 < hi and not self._stopped():
                    if seed is None or steps > 2:
                        mid = (lo + hi) // 2
                    elif steps == 0:
                        # One rung under the published crossing: cheap grades
                        # read low, so the scout's crossing lands high of the
                        # true one — by +0.2 to +1.7 rungs depending on the
                        # family, measured over all 672 corpus lanes.
                        mid = min(max(seed - 1, lo + 1), hi - 1)
                    elif hi <= seed:
                        mid = hi - 1
                    else:
                        mid = lo + 1
                    steps += 1
                    ok, _, _ = encode(mid)
                    got = grade(mid) if ok else None
                    if got is None:
                        stuck = lo + 1
                        break
                    if got.good_enough:
                        hi = mid
                    else:
                        lo, below = mid, rungs[mid]
                if outrider:
                    self.offered(base, hi if stuck is None and hi < len(rungs)
                                 and not self._stopped() else None)
                start = stuck if stuck is not None else hi
            if outrider and self.watch is None:
                return None, spent, False

            best: Candidate | None = None
            bracket: int | None = None
            limit = bound
            with ThreadPoolExecutor(max_workers=1) as lookahead:
                for i in range(start, len(rungs)):
                    if self._stopped():
                        break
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
        finally:
            # Whatever way a scout's walk ends — resolved, stopped, or a bug —
            # its twin must not be left waiting; a publication that already
            # happened stays exactly as it was.
            if outrider:
                self.offered(base, None)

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
        self._spent()
        try:
            ok = codec.encode(self.src, knob, out, work)
        except codec_mod.Timeout:
            return None
        if not ok or not self._faithful(out):
            return None
        size = out.stat().st_size
        try:
            q = metric.quality(self.src.display, out, codec.fmt,
                               work, tag=f"r{self.probes}")
        except metric.MetricError:
            return None
        got = Candidate(out, size, q, codec.name, knob)
        self._graded(got)
        return got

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
        if (codec.exact or not codec.refine or best.quality >= INTACT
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
        while lo + 1 < hi and not self._stopped():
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


def best(data: bytes, workdir: Path | None = None,
         watch: Callable[[int, Candidate | None], None] | None = None,
         stop: threading.Event | None = None) -> Result:
    """The most valuable encoding of `data` there is, and what it cost finding it.

    `forja.compress` is the public form of this. The extra detail exists so the
    benchmark can record what was chosen and how much work it took to find.

    A search left alone is deterministic: what it measures is a function of
    the image. `watch` observes it without touching it — every encode, and
    every candidate that beat the rest so far (see `Search.watch` for the
    contract). `stop` ends it early with the best it has proven, which is the
    one way an answer here can depend on timing, and it is a hand on a switch:
    still floor-clearing or untouched, still never larger, only possibly
    short of bytes the rest of the search would have found.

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
        return _chosen(data, work, watch, stop)
    finally:
        if owned:
            shutil.rmtree(work, ignore_errors=True)


def _chosen(data: bytes, work: Path,
            watch: Callable[[int, Candidate | None], None] | None = None,
            stop: threading.Event | None = None) -> Result:
    def unchanged(note: str, probes: int = 0, scouted: int = 0) -> Result:
        # `probes` is not decoration: passing the input back because nothing beat
        # it can cost most of a full search, and reporting that as no work makes
        # it indistinguishable from passing it back because we could not read it.
        return Result(data, 100.0, "unchanged", 0, len(data), probes, note,
                      scouted=scouted)

    path = work / f"input{source.EXTENSION.get(source.sniff(data) or '', '.bin')}"
    path.write_bytes(data)
    try:
        src = source.load(path, work / "src")
    except source.Undecodable as exc:
        # A refusal is a decision, and its note reads as the reason alone —
        # the exception class below is for accidents, which this is not.
        return unchanged(str(exc)[:160])
    except Exception as exc:
        # Whatever we cannot read, we cannot verify we did no harm to. A format
        # we do not handle, a truncated file, a decoder that gave up and a
        # buffer that was never an image at all all end here, and all of them
        # get their bytes back exactly as they were given. This is the one place
        # allowed to catch everything: past it, we have pixels.
        return unchanged(f"{exc.__class__.__name__}: {exc}"[:160])

    search = Search(src, work / "probe", watch, stop)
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

    # The scouts: cheap-effort twins of the lanes whose encodes dominate
    # their probes. Two products, told apart by who is looking. Their
    # bisection's crossing seeds the full twin's walk, always — that is why
    # they run whether or not anyone watches. Their climb streams early
    # floor-clearing candidates through the watcher, so an unwatched scout
    # stops at its crossing and spends nothing more. Nothing they produce
    # enters the join below; the settled answer is the full walk's, byte
    # for byte, watched or not.
    scouts = [replace(c, name=c.name + SCOUT, run=c.scout, scout=None)
              for c in ordered if c.scout is not None]
    # The pool holds every lane at once, so a full lane blocked on its
    # twin's crossing can never starve the scout that will publish it.
    with ThreadPoolExecutor(max_workers=max(1, len(ordered) + len(scouts))) as lanes:
        rode = [lanes.submit(search.walk, s, True) for s in scouts]
        # For a watcher, the scouts also get the machine to themselves until
        # the first proof lands. Released all together, the full lanes'
        # multithreaded encodes saturate every core and starve the very
        # grades that exist to answer first: on a 38-megapixel WebP the
        # first proof came at 88 seconds in company and 67 alone, and on a
        # 2.4-megapixel one at 2.7 seconds. The wait moves no decision —
        # every lane measures what it always measures, only later on the
        # clock, and the walk's own timeout already answers by rerunning
        # alone. Since the crossings began seeding the walks the escort has
        # cost the settle nothing measurable: watched and unwatched settle
        # within a second of each other on both the 2.4- and 38-megapixel
        # cases, where the escort once priced at +38 of 166 and +13 of 488
        # seconds. Unwatched, the full lanes launch at once and each
        # scouted one holds itself until its own twin's crossing arrives.
        if watch is not None:
            while rode and not search.first.wait(0.2):
                if all(r.done() for r in rode) or search._stopped():
                    break
        ran = list(lanes.map(search.walk, ordered))
    for outrider in rode:
        _, spent, _ = outrider.result()
        search.scouted += spent

    # The input is a candidate like any other. It kept every pixel, so it
    # clears the floor by definition and wins unless something strictly
    # smaller also clears it — every lane's bound is the input's own size, so
    # nothing bigger can ever be emitted and a passthrough needs no special
    # case to produce.
    best: Walked | None = None
    winner: codec_mod.Codec | None = None
    key: tuple | None = None
    #: Every lane that came back holding the original itself, by the same key
    #: the join ranks on. Collected here because this is the only place all
    #: the lanes' answers exist at once, and `SLACK` needs the cheapest of
    #: them whether or not it won.
    intact: list[tuple[tuple, Candidate]] = []
    for codec, (walked, spent, timed_out) in zip(ordered, ran):
        if timed_out and not search._stopped():
            # The lanes are done and the machine is quiet: the one that hit
            # the clock in company gets its walk alone, where the line means
            # what it has always meant.
            walked, again, _ = search.walk(codec, quiet=True)
            spent += again
        search.probes += spent
        if walked is None:
            continue
        k = (walked.candidate.size, not codec.exact, order[codec.name])
        if walked.candidate.quality >= INTACT:
            intact.append((k, walked.candidate))
        if key is None or k < key:
            key, best, winner = k, walked, codec

    if best is None:
        held = search.held()
        if held is not None:
            payload, kept = held
            return Result(payload, kept.quality, kept.codec, kept.knob,
                          len(data), search.probes, refined=search.refined,
                          scouted=search.scouted)
        return unchanged("stopped before anything smaller was proven"
                         if search._stopped() else
                         "nothing smaller was good enough",
                         search.probes, search.scouted)
    chosen = search.refine(best, winner)
    # A copy that won by a few bytes loses to the original itself. The join
    # ranks on size and breaks its ties toward the pixel-exact codec; this is
    # that same preference, holding for a little past the tie instead of
    # switching off the moment the counts stop matching exactly. Applied to
    # the refined winner rather than the walk's, so the slack is measured
    # against the bytes that would actually have shipped — the tighter of the
    # two readings, and the one the price in `SLACK` was measured at.
    if chosen.quality < INTACT and intact:
        kept = min(intact, key=lambda p: p[0])[1]
        if kept.size <= chosen.size * (1 + SLACK):
            chosen = kept
    # The winner, and only the winner, gets one deep repack: pixel-identical
    # by verification, smaller or discarded, so it can only shave bytes off
    # what already won. Per-rung it was priced and declined (4.1× the rung
    # cost for −0.13%); on the settled file it is a straight gain.
    if src.fmt == "png" and codec_mod.png_pack(chosen.path, work / "pack"):
        chosen = replace(chosen, size=chosen.path.stat().st_size)
    payload = chosen.path.read_bytes()
    held = search.held()
    if held is not None and held[1].size < chosen.size:
        payload, chosen = held
    return Result(payload, chosen.quality, chosen.codec,
                  chosen.knob, len(data), search.probes,
                  refined=search.refined, scouted=search.scouted)
