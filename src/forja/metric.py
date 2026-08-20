"""How much of the image survived, as a viewer would see it.

SSIMULACRA 2 is the judge: it is the best-correlated open metric for exactly
this question, it is colour-managed, and it handles alpha the way we need
(differences hidden under fully transparent pixels cost nothing, differences in
the alpha channel itself cost a great deal).

We call libjxl's own binary rather than porting it. A port is a second thing
that can be wrong, and the previous attempt at this tool was bitten precisely
there: its numpy port disagreed with the reference on 16-bit input, and was slow
enough that large images had to be scored on tiles.

Both sides are converted through whatever profile they carry into sRGB before
being compared, and that is not a nicety. Grading stored code values instead
means grading in whatever space the file happens to be written in, and the
metric is calibrated for what reaches a display: on this corpus the two readings
agreed exactly on every image without a profile and disagreed by up to 11.89
points on the ones with, always in the same direction — the stored-space reading
was optimistic. It also made candidates in different colour spaces comparable
when they are not, which let the greyscale path ship a file that renders darker
than its input and score well for it.

An image with no profile is already in the space the metric wants, so it takes
the same path it always did, byte for byte. That is most of any corpus.
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

from .source import (SRGB, Undecodable, avif_transforms, cicp_srgb_args,
                     display_geometry, jpeg_frame, jpeg_icc, jpeg_strip,
                     png_cicp, png_icc, strip_png_chunks, webp_icc)

WORST = -100.0  # SSIMULACRA 2 is unbounded below; this is well past unusable

def _slots() -> int:
    """`FORJA_JOBS` as a count, quietly falling back to the default of 2.

    The served doors validate the same variable loudly before they open a
    socket; here a nonsense value must not turn `import forja` into a crash.
    """
    try:
        return max(1, int(os.environ.get("FORJA_JOBS", "2")))
    except ValueError:
        return 2


def _ram() -> int | None:
    """The bytes of memory this process can actually see, or None.

    The cgroup limit first, because inside a fenced container the machine's
    total is a lie; the machine's total otherwise. Read once, at import.
    """
    try:
        text = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        if text.isdigit():
            return int(text)
    except OSError:
        pass
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError, AttributeError):
        return None


class _Admission:
    """Admits measurements by the pixels they hold, not by their count.

    A measurement is the working set's whole story — ~180 bytes per pixel
    while one runs (measured; `docs/config.md` carries the reasoning), and
    nothing else here comes close. A fixed count of slots therefore priced
    every image at the biggest image's cost: two icons queued behind each
    other as if each held gigabytes. Charging actual pixels against a
    budget of half the visible RAM keeps the same promise — the metric
    cannot blow the machine — while letting small measurements run beside
    each other the way they always could have.

    First come, first admitted, strictly: a large measurement at the head
    of the line blocks smaller ones that would fit, which is the price of
    never starving it. An image over the whole budget is charged the whole
    budget and runs alone rather than deadlocking. When the RAM cannot be
    read, the budget falls back to the served doors' old worst case —
    `FORJA_JOBS` slots of the API's 64-megapixel line.
    """

    def __init__(self, budget: int):
        self.budget = max(1, budget)
        self.free = self.budget
        self.serving = 0
        self.next = 0
        self.door = threading.Condition()

    def __enter__(self) -> "_Admission":
        raise TypeError("admit pixels: use `with _MEASURING.holding(pixels)`")

    def holding(self, pixels: int):
        return _Held(self, min(max(1, pixels), self.budget))


class _Held:
    def __init__(self, admission: _Admission, need: int):
        self.admission = admission
        self.need = need

    def __enter__(self) -> None:
        a = self.admission
        with a.door:
            me = a.next
            a.next += 1
            while a.serving != me or a.free < self.need:
                a.door.wait()
            a.free -= self.need
            a.serving += 1
            a.door.notify_all()

    def __exit__(self, *exc) -> None:
        a = self.admission
        with a.door:
            a.free += self.need
            a.door.notify_all()


def _budget() -> int:
    ram = _ram()
    if ram is None:
        return _slots() * 64_000_000
    return int(ram / 2 / 180)


def _pixels(png: Path) -> int:
    """Width times height, straight from the IHDR the reference always has.

    Every reference this module measures against is a PNG our own pipeline
    wrote, and a PNG's first chunk is IHDR by specification — 26 bytes
    answer the question. A header that fails to parse is charged as the
    API's whole pixel line rather than trusted to be small.
    """
    try:
        with open(png, "rb") as f:
            head = f.read(24)
        if head[12:16] == b"IHDR":
            return (int.from_bytes(head[16:20], "big")
                    * int.from_bytes(head[20:24], "big"))
    except OSError:
        pass
    return 64_000_000


_MEASURING = _Admission(_budget())


class MetricError(RuntimeError):
    pass


def to_srgb(png: Path, work: Path, tag: str) -> Path:
    """Convert a decoded PNG through its own colour signalling into sRGB.

    Returns it untouched when it carries none, which is both the common case
    and the correct one: a file with nothing to say about its colour is
    already in the space the metric expects. A profile is honoured first; a
    `cICP` chunk, the way libavif signals Display-P3 and PQ, second — the
    reference went through the identical branch in `display_reference`, so
    the two sides never meet in different spaces.

    Reading the signalling off the candidate rather than being handed the
    source's is deliberate. They are not always the same — a single-component
    JPEG cannot carry an RGB-class profile, so the greyscale path legitimately
    drops it, and `avif/lossless` legitimately drops the CICP its identity
    matrix cannot keep — and the file as it stands is what a viewer will open,
    so a candidate that stopped saying PQ is graded as the sRGB it will be
    rendered as, and pays for it honestly.
    """
    data = png.read_bytes()
    if png_icc(data) is None:
        cicp = cicp_srgb_args(png_cicp(data))
        if cicp is None:
            return png
        out = work / f"{tag}_srgb.png"
        r = subprocess.run(["magick", str(png), "-quiet", *cicp, str(out)],
                           capture_output=True)
        if r.returncode != 0 or not out.exists():
            raise MetricError(f"cannot render CICP of {png.name}: {r.stderr[:160]!r}")
        return out
    if not SRGB.exists():
        raise MetricError(f"no sRGB profile at {SRGB}; cannot compare colour-managed files")
    out = work / f"{tag}_srgb.png"
    r = subprocess.run(["magick", str(png), "-quiet", "-profile", str(SRGB), str(out)],
                       capture_output=True)
    if r.returncode != 0 or not out.exists():
        raise MetricError(f"cannot convert {png.name} to sRGB: {r.stderr[:160]!r}")
    return out


def _viewable(path: Path, fmt: str, work: Path, tag: str) -> Path:
    """Decode to something the metric can read, on the same footing as the reference.

    Colour signalling is carried as far as the conversion to sRGB and stripped
    only after it, because libjxl's PNG reader rejects the `cICP` chunk libavif
    emits. Stripping it *before* would throw away the only description of what
    the code values mean.
    """
    if fmt == "jpeg":
        out = work / f"{tag}.jpg"
        data = path.read_bytes()
        if jpeg_icc(data) is not None:
            # Profiled: it has to be rendered before it can be compared, and
            # magick is the only thing here that applies a profile. Unprofiled
            # JPEGs skip this and go straight to libjxl's own decoder, as they
            # always have — which is most of them, and the faster path.
            rgb = work / f"{tag}_rgb.png"
            r = subprocess.run(["magick", str(path), "-quiet", str(rgb)],
                               capture_output=True)
            if r.returncode != 0 or not rgb.exists():
                raise MetricError(f"cannot render {path.name}")
            return _stripped(to_srgb(rgb, work, tag), work, f"{tag}_flat")
        if _components(data) == 4:
            # Four-component (CMYK/YCCK) JPEG, which libjxl will not read.
            # Render it the way a viewer would instead of declaring the file
            # unmeasurable — from the file as it stands, profile included,
            # because for CMYK the profile *is* the definition of the colour
            # and the reference was rendered through it too.
            return _rendered_jpeg(path, work, tag)
        out.write_bytes(jpeg_strip(data, None, None))
        return out
    out = work / f"{tag}.png"
    if fmt == "png":
        out.write_bytes(path.read_bytes())
    elif fmt == "webp":
        # dwebp is the one decoder here that drops the profile, so a colour
        # managed WebP goes through magick instead — which is also what decoded
        # the reference, leaving one decoder on both sides rather than two.
        cmd = (["magick", str(path), "-quiet", str(out)]
               if webp_icc(path.read_bytes()) is not None
               else ["dwebp", "-quiet", str(path), "-o", str(out)])
        _decode(cmd, out, fmt)
    elif fmt == "avif":
        _decode(["avifdec", "--png-compress", "0", "-j", "1", str(path), str(out)],
                out, fmt)
        # CICP is honoured straight off the decode, before the geometry pass:
        # ImageMagick drops the `cICP` chunk on any rewrite (measured), so
        # converting after `display_geometry` would silently grade a
        # transformed P3 or PQ candidate as sRGB. This is also the reference
        # side's order — `display_reference`, then geometry. The profile
        # branch keeps its geometry-first order below because `iCCP` survives
        # the rewrite, and always has.
        data = out.read_bytes()
        if png_icc(data) is None and png_cicp(data) is not None:
            out = to_srgb(out, work, tag)
        # Into displayed geometry — the candidate's own clap/irot/imir, read
        # off the candidate, the same way the profile is. The reference side
        # was cut and turned identically at load, so the two always compare in
        # the geometry a viewer sees; a candidate that failed to carry the
        # boxes forward arrives here a different size and fails loudly rather
        # than scoring its letterbox bars.
        geometry = avif_transforms(path)
        if geometry:
            try:
                out = display_geometry(out, geometry, work, f"{tag}_geometry.png")
            except Undecodable as exc:
                raise MetricError(str(exc))
    else:
        raise MetricError(f"cannot view {fmt}")
    return _stripped(to_srgb(out, work, tag), work, f"{tag}_flat")


def _decode(cmd: list[str], out: Path, fmt: str) -> None:
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0 or not out.exists():
        raise MetricError(f"decode failed for {fmt}: {r.stderr[:200]!r}")


def _stripped(png: Path, work: Path, tag: str) -> Path:
    """Drop colour signalling, which libjxl's PNG reader refuses to parse.

    Last, never first: `cICP` and `iCCP` are what `to_srgb` needs to know what
    the code values meant, and by the time they are dropped they have been
    honoured.
    """
    flat = work / f"{tag}.png"
    flat.write_bytes(strip_png_chunks(png.read_bytes()))
    return flat


def _components(data: bytes) -> int | None:
    """The start-of-frame component count, or None when the header defeats
    the parser.

    `jpeg_frame` is not a total parser — a truncated frame header can raise —
    and an unknown count must decide nothing: the caller scores the file
    directly, and the lazy `_readable` diagnostic sorts out a refusal.
    """
    try:
        return jpeg_frame(data)[0]
    except Exception:
        return None


def _rendered_jpeg(path: Path, work: Path, tag: str) -> Path:
    """A JPEG as a viewer would decode it, for the files libjxl will not read."""
    rgb = work / f"{tag}_rgb.png"
    r = subprocess.run(["magick", str(path), "-quiet", str(rgb)],
                       capture_output=True)
    if r.returncode != 0 or not rgb.exists():
        raise MetricError(f"cannot render {path.name}")
    return rgb


def _readable(path: Path) -> bool:
    """Whether libjxl's reader will take this file at all.

    A full self-comparison — the same O(pixels) as a real score — which is
    why it no longer runs up front: it used to precede every unprofiled JPEG
    measurement and was 24-50% of the metric's cost there, spent discovering
    a component count `jpeg_frame` reads from six bytes of header. It
    survives as the diagnostic behind a failed direct score, reproducing
    exactly the decision the up-front probe used to make, paid only when
    something actually refuses.
    """
    r = subprocess.run(["ssimulacra2", str(path), str(path)], capture_output=True)
    return r.returncode == 0


def _judged(binary: str, reference: Path, candidate: Path, fmt: str,
            work: Path, tag: str) -> subprocess.CompletedProcess:
    """Run a judge over the viewable candidate, falling back the way the
    old pre-check would have.

    A direct-fed JPEG the judge refuses gets one `_readable` diagnostic: if
    libjxl cannot read the file, it is rendered the way a viewer would and
    judged again — the choice the eager probe used to make for every file,
    now made only for the one that failed. If libjxl *can* read it, the
    failure was never about the candidate's coding, and the original error
    stands untouched.
    """
    view = _viewable(candidate, fmt, work, tag)
    r = subprocess.run([binary, str(reference), str(view)],
                       capture_output=True, text=True)
    if (r.returncode != 0 and fmt == "jpeg" and view.suffix == ".jpg"
            and not _readable(view)):
        view = _rendered_jpeg(candidate, work, tag)
        r = subprocess.run([binary, str(reference), str(view)],
                           capture_output=True, text=True)
    return r


def quality(reference: Path, candidate: Path, fmt: str, work: Path, tag: str = "cand") -> float:
    """SSIMULACRA 2 of `candidate` against `reference`. 100 is bit-exact."""
    with _MEASURING.holding(_pixels(reference)):
        r = _judged("ssimulacra2", reference, candidate, fmt, work, tag)
    if r.returncode != 0:
        raise MetricError(f"ssimulacra2 failed: {r.stderr.strip()[:200]}")
    try:
        return float(r.stdout.strip().split()[0])
    except (ValueError, IndexError):
        raise MetricError(f"unparseable score: {r.stdout!r}")


def butteraugli(reference: Path, candidate: Path, fmt: str, work: Path,
                tag: str = "cand") -> float:
    """A second opinion, for validation only. Lower is better; 0 is identical.

    Never used to make a decision — only to check that a win measured by
    SSIMULACRA 2 is a real win and not a metric artefact.

    The 3-norm, specifically. `butteraugli_main` prints the max-norm first and
    the 3-norm on a labelled line after it, and taking the first float means
    grading every candidate by its single worst pixel — the most
    outlier-dominated number the tool prints. Measured over 554 pairs of
    similar-size encodings, the max-norm disagrees with SSIMULACRA 2 on 21.7%
    where the 3-norm disagrees on 13.0%: half the noise, for free, in the one
    instrument whose job is to break ties.
    """
    with _MEASURING.holding(_pixels(reference)):
        r = _judged("butteraugli_main", reference, candidate, fmt, work, tag)
    if r.returncode != 0:
        raise MetricError(f"butteraugli failed: {r.stderr.strip()[:200]}")
    for line in r.stdout.splitlines():
        label, _, value = line.strip().partition(":")
        if label == "3-norm":
            try:
                return float(value)
            except ValueError:
                break
    raise MetricError(f"unparseable butteraugli: {r.stdout!r}")
