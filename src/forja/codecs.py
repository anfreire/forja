"""The ways an image can be written, and the knob each of them turns.

Every codec here is a way of spending bytes. None of them is preferred a priori:
the search runs all of them and keeps whichever bought the most quality for the
fewest bytes on *this* image. That is the whole reason the tool needs no
presets — a setting that is wasteful on a photograph and destructive on a
screenshot cannot be chosen in advance, so it isn't.

Adding a codec here can only ever improve the result, never worsen it, because
nothing downstream is calibrated against this list.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from . import isobmff, palette
from .source import (RENDERING_CHUNKS, Source, jpeg_strip, png_insert_chunks,
                     webp_vp8l)

# --- metadata that must survive ------------------------------------------


def minimal_exif(orientation: int) -> bytes:
    """An EXIF payload carrying nothing but the orientation tag.

    Orientation is not description, it is geometry: drop it and the image
    displays rotated. Everything else in EXIF is description and goes.
    """
    if orientation == 1:
        return b""
    tiff = struct.pack("<2sHI", b"II", 42, 8)
    tiff += struct.pack("<H", 1)
    tiff += struct.pack("<HHIHH", 0x0112, 3, 1, orientation, 0)
    tiff += struct.pack("<I", 0)
    return b"Exif\x00\x00" + tiff


def png_restore_colour(path: Path, src: Source) -> None:
    """Give a PNG back everything that described its colour.

    An ICC profile is the obvious carrier, but `gAMA`, `cHRM` and `sRGB` bind
    just as hard, and most PNGs that have them have no profile at all. Carrying
    only the profile would quietly change how a third of the corpus renders.
    """
    data = path.read_bytes()
    if src.colour_chunks:
        path.write_bytes(png_insert_chunks(data, src.colour_chunks))
        return
    if not src.icc or b"iCCP" in data[:4096]:
        return
    import zlib

    payload = b"icc\x00\x00" + zlib.compress(src.icc, 9)
    chunk = (len(payload).to_bytes(4, "big") + b"iCCP" + payload
             + zlib.crc32(b"iCCP" + payload).to_bytes(4, "big"))
    path.write_bytes(png_insert_chunks(data, chunk))


def webp_with_profile(path: Path, icc: bytes | None) -> None:
    """Give a WebP back its colour profile, extending the container if needed.

    Only the extended (`VP8X`) container has anywhere to put a profile, so a
    bare `VP8 ` or `VP8L` bitstream has to be wrapped in one first.

    Those flags are a promise about what follows, and both halves of the promise
    have to be kept. Announcing a profile while denying the alpha that is
    genuinely in the bitstream produces a file libwebp's own checker rejects and
    that every decoder we tried renders correctly anyway — so it ships looking
    perfectly fine.
    """
    if not icc:
        return
    data = path.read_bytes()
    if data[12:16] in (b"VP8 ", b"VP8L"):
        w, h, alpha = _simple_container(data)
        head = (b"VP8X" + (10).to_bytes(4, "little")
                + bytes([0x20 | (0x10 if alpha else 0), 0, 0, 0])
                + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little"))
        body = head + data[12:]
    elif data[12:16] == b"VP8X":
        extended = bytearray(data[12:])
        extended[8] |= 0x20
        body = bytes(extended)
    else:
        return  # an animation, or something we did not write; leave it alone
    pad = b"\x00" if len(icc) % 2 else b""
    iccp = b"ICCP" + len(icc).to_bytes(4, "little") + icc + pad
    at = 8 + 10  # past the VP8X chunk header and its ten-byte payload
    body = body[:at] + iccp + body[at:]
    path.write_bytes(b"RIFF" + (len(body) + 4).to_bytes(4, "little") + b"WEBP" + body)


def _simple_container(data: bytes) -> tuple[int, int, bool]:
    """Canvas size and whether alpha is used, read out of a simple container.

    A bare `VP8 ` bitstream cannot carry alpha at all — that needs an `ALPH`
    chunk, which needs the extended container. A `VP8L` one carries the fact in
    its own header, one bit past the dimensions.
    """
    if data[12:16] == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1,
                bool((bits >> 28) & 1))
    off = 20 + 6  # chunk header, then the frame tag and the start code
    return (int.from_bytes(data[off : off + 2], "little") & 0x3FFF,
            int.from_bytes(data[off + 2 : off + 4], "little") & 0x3FFF,
            False)


# --- codec description ----------------------------------------------------


def _always(src: Source) -> bool:
    return True


class Timeout(Exception):
    """An encoder ran out of clock, which is not the same as it failing.

    The distinction exists because the walk runs ladders in parallel: a probe
    that would finish alone can cross the line only because of the company it
    kept, and whether a candidate exists must never depend on the company the
    search itself creates. The walk answers a timeout by re-running that
    ladder alone — no sibling lanes, no lookahead; a probe that times out
    even then has met the line itself, which is the same failed rung it
    always was.
    """


@dataclass(frozen=True)
class Codec:
    name: str
    fmt: str
    run: Callable[[Source, int, Path, Path], bool]
    #: The knob settings worth trying. The walk tries all of them and nothing
    #: else; the one refinement after it can land the final winner between
    #: two of them, so the ladder is the sampling of what a codec offers
    #: rather than the whole of it. Adding a rung, like adding a codec, can
    #: only improve the result and never worsen it.
    ladder: tuple[int, ...] | Callable[[Source], tuple[int, ...]]
    exact: bool = False  # produces pixel-identical output at every knob
    #: Whether this codec is worth trying on this image at all. A greyscale
    #: encoder needs a greyscale image and y4m has nowhere to put an alpha
    #: channel: those are facts about the encoder, so they live on the encoder
    #: rather than in the registry, which is why the registry has no branches.
    applies: Callable[[Source], bool] = _always
    #: Whether the integers between this codec's rungs are settings at all.
    #: True for every quality knob; False where the knob is something else —
    #: `avif/lossless` steps through bit depths, and a depth of 9 is not a
    #: setting an encoder will take. Exact codecs are never refined regardless,
    #: since every knob keeps every pixel and only the bytes differ.
    refine: bool = True
    #: The encoder-level setting a knob maps to, where that is coarser than
    #: the knob. avifenc truncates its 0-100 quality to 64 quantizer steps,
    #: so 16 of 47 measured winning brackets hold no distinct interior setting
    #: at all — knobs that cannot produce a new encoding are skipped rather
    #: than paid for. None means the knob is the setting.
    setting: Callable[[int], int] | None = None
    #: A cheap-effort twin of `run`, where the family has one worth having:
    #: same encoder, same knob, the effort flags dropped. Two jobs, neither
    #: of them the answer. Its bisection's crossing seeds the full lane's
    #: own search for the floor, which is why it runs whether or not anyone
    #: watches; and for a watcher its climb proves a floor-clearing
    #: candidate in seconds where the full effort takes a minute, streamed
    #: as best-so-far and takeable early. The settled result is the full
    #: walk's, byte for byte. Declared only where the encode dominates the
    #: probe (WebP's -m 6 -pass 10 was measured 27x the clock of the
    #: default encode at 38 MP for 6.6% of bytes; aom's slow speeds are the
    #: same story); a JPEG probe is almost all metric, so a cheap JPEG
    #: encode would scout nothing — and seed nothing, the grades being the
    #: cost either way.
    scout: Callable[[Source, int, Path, Path], bool] | None = None
    #: Whether this codec carries an animation through whole. False until
    #: proven, like `rises`, because the metric cannot catch a lie here: it
    #: grades the one frame a still viewer sees, so a lane that flattened a
    #: hundred frames to one scored 84 and shipped — measured, on a 102-frame
    #: corpus APNG, before this flag existed. Only `png/lossless` earns it:
    #: the pinned oxipng, seeing a real `acTL`, disables every reduction and
    #: recompresses each frame in place, verified on all five corpus APNGs
    #: (frame controls identical, 64-96% of source). An animated source runs
    #: nothing else, and the search checks the promise on every candidate
    #: rather than extending trust (`Search` holds them to `Source.playback`).
    animates: bool = False
    #: Whether quality rises with the knob, measured — the licence for the
    #: walk to bisect for the floor instead of climbing every rung below it.
    #: A fact about the encoder, declared like `exact`, and false until an
    #: entry's family has been censused, because assuming it is how bisection
    #: failed here once before: 18 of 28 measured `png/posterise` ladders walk
    #: backwards, by as much as 42 points, and on one AVIF a 0.12-point dip
    #: sent an unguarded bisection past the encoding that met its target to
    #: settle 48% larger. Over the corpus's 1057 measured ladders a
    #: below-floor rung sits above a good one on 7: three are posterise —
    #: level count is exactly the axis that walks backwards, so it stays
    #: linear — and four live in rising-declared families, where a dip can
    #: cost a higher landing on that one ladder, never a floor violation or
    #: growth. On the corpus it costs nothing: the walk's winners and refine
    #: brackets replay identically on 143 of 143 images either way.
    rises: bool = False

    def rungs(self, src: Source) -> tuple[int, ...]:
        """The knob settings worth sampling, which some codecs read off `src`."""
        return self.ladder(src) if callable(self.ladder) else self.ladder

    def encode(self, src: Source, knob: int, out: Path, work: Path) -> bool:
        try:
            ok = self.run(src, knob, out, work)
        except (subprocess.SubprocessError, OSError):
            return False
        return bool(ok) and out.exists() and out.stat().st_size > 0


def _sh(cmd: list[str], timeout: float = 900) -> bool:
    try:
        r = subprocess.run([str(c) for c in cmd], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Timeout(cmd[0])
    return r.returncode == 0


#: The quality settings worth trying. Rungs go where the search stops.
#:
#: A ladder's step is the tool's resolution: land on a rung and the file can be
#: most of a step larger than the quality actually wanted, which is pure waste —
#: the same picture in more bytes. The old ladder stepped +80%, +38%, +19%,
#: +12%, +10%, +10%, +12% in size, so it was coarsest exactly where the floor
#: falls. Overshoot ran to a median of 3.2% and a p90 of 17%.
#:
#: Where the floor falls is a measurement and needs no rival: across the corpus,
#: 30 of 104 images stopped at 50 and 17 at 58, so the gaps below those two hold
#: most of the waste. Everything below a new rung is walked on every image
#: whether it is stopped at or not, so a rung nobody stops at is cost with no
#: return, and the ladder is priced rather than densified on principle: filling
#: 40-58 costs 29% more probes and saves 2.0% of the corpus, where filling every
#: knob costs 457% more and saves 5.0%. This is that curve's knee.
#:
#: On the three AVIFs the rival beat at its own size, the answer sat squarely in
#: the old hole: 48 comes out 1.8% smaller than Tinify and 3.5 points better,
#: where 50 is 2% larger and 46 gives up two of the points.
#:
#: The coarseness was also quietly acting as quality margin — a rung overshoots
#: the floor rather than landing on it — so a denser ladder delivers closer to
#: `search.FLOOR` and the floor is worth re-picking against it.
QUALITY = (25, 40, 46, 48, 50, 54, 58, 65, 71, 77, 82, 87, 92, 96, 99)


# --- JPEG -----------------------------------------------------------------


def _finish_jpeg(out: Path, src: Source, grey: bool = False) -> bool:
    # An RGB-class profile means nothing on a single-component JPEG, so when we
    # drop to greyscale we drop the profile with it rather than emit a file that
    # claims a colour space it no longer has.
    icc = None if grey else src.icc
    data = out.read_bytes()
    out.write_bytes(jpeg_strip(data, icc, minimal_exif(src.orientation) or None))
    return True


def _grey_input(src: Source, work: Path) -> Path | None:
    """A single-channel copy of the reference, in the space a viewer assumes.

    Worth having because plenty of greyscale photographs are stored as three
    identical colour components; dropping the two that carry nothing is close
    to free on quality and not at all free on size.

    From `display` rather than `reference`, which is the whole of the fix for a
    bug this shipped. A single-component JPEG has nowhere to carry an RGB-class
    profile, so the profile is dropped — and that means the pixels have to
    already mean what a viewer will assume they mean. Taking the grey from Adobe
    RGB code values and then dropping the profile that said so put out a file
    rendering darker than its input, by 11.89 points on the corpus's darkest
    image, and the search could not see it because it was grading in the same
    wrong space. Corrected, that image reaches the same displayed quality in 45%
    fewer bytes.

    `-strip`, because ImageMagick otherwise attaches an RGB-class sRGB profile
    to the greyscale result, which libpng then refuses to read.
    """
    grey = work / "grey.png"
    if grey.exists():
        return grey
    if not _sh(["magick", str(src.display), "-quiet", "-colorspace", "Gray",
                "-strip", str(grey)]):
        return None
    return grey


def _jpegli(sub: str, grey: bool = False):
    def run(src: Source, knob: int, out: Path, work: Path) -> bool:
        source_png = _grey_input(src, work) if grey else src.reference
        if source_png is None:
            return False
        cmd = ["cjpegli", str(source_png), str(out), "-q", str(knob)]
        if not grey:
            cmd += ["--chroma_subsampling", sub]
        if not _sh(cmd):
            return False
        # Re-pack the entropy data before the strip: cjpegli does not search
        # scan scripts the way mozjpeg does, and on some images mozjpegtran
        # finds a strictly smaller coding of the same coefficients — decoded
        # pixels byte-identical on 540 probe points and 30 fresh ones, never
        # larger anywhere, worth up to 1.5% of the file. Kept only when it is
        # actually smaller, so this cannot cost a byte. mozjpeg's own output
        # never moves (+0.000% on all 270 control points), so the pass lives
        # here rather than in `_finish_jpeg`.
        packed = work / "repack.jpg"
        if packed.exists():
            packed.unlink()
        if (_sh(["mozjpegtran", "-copy", "all", "-optimize",
                 "-outfile", str(packed), str(out)])
                and packed.exists()
                and 0 < packed.stat().st_size < out.stat().st_size):
            out.write_bytes(packed.read_bytes())
        return _finish_jpeg(out, src, grey)

    return run


def _mozjpeg(sub: str, grey: bool = False):
    flag = {"444": "1x1", "422": "2x1", "420": "2x2"}[sub]

    def run(src: Source, knob: int, out: Path, work: Path) -> bool:
        ppm = work / ("moz_grey.pgm" if grey else "moz_in.ppm")
        if not ppm.exists():
            args = ["magick", str(src.reference), "-quiet"]
            if grey:
                args += ["-colorspace", "Gray", "-strip"]
            if not _sh(args + [str(ppm)]):
                return False
        # No `-quant-table`: the default tuning already selects table 3, and
        # passing it explicitly was byte-for-byte a no-op on all 270 control
        # rungs it was checked against.
        cmd = ["mozcjpeg", "-quality", str(knob), "-progressive", "-optimize"]
        if grey:
            cmd.append("-grayscale")
        else:
            cmd += ["-sample", flag]
        cmd += ["-outfile", str(out), str(ppm)]
        if not _sh(cmd):
            return False
        return _finish_jpeg(out, src, grey)

    return run


def _jpeg_lossless(src: Source, knob: int, out: Path, work: Path) -> bool:
    """Re-pack the existing entropy data: same pixels, fewer bytes.

    `-copy all` keeps every marker and the strip afterwards decides what stays,
    rather than letting jpegtran drop the Adobe marker on our behalf. mozjpeg's
    jpegtran already emits progressive, so there is no knob to turn here.
    """
    tmp = work / "lossless.jpg"
    args = ["mozjpegtran", "-copy", "all", "-optimize"]
    if not _sh(args + ["-outfile", str(tmp), str(src.data_path)]):
        return False
    out.write_bytes(jpeg_strip(tmp.read_bytes(), src.icc,
                               minimal_exif(src.orientation) or None))
    return True


# --- WebP -----------------------------------------------------------------


# `-mt` on every cwebp below: measured byte-identical on every path — lossy,
# lossy with alpha, lossless -z 9, near-lossless, VP8L sources — and worth
# 1.85x of wall clock on exactly the lossless-machinery probes that dominate
# a webp search's tail. avifenc's `-j` was measured the same day and its
# output differs, so it stays pinned at 1: the licence is byte-identity,
# per encoder, never an assumption about threading in general.


def _webp(sharp: bool, alpha_q: int = 100, extra: tuple[str, ...] = (),
          effort: bool = True):
    def run(src: Source, knob: int, out: Path, work: Path) -> bool:
        cmd = ["cwebp", "-quiet", "-mt", "-q", str(knob)]
        if effort:
            cmd += ["-m", "6", "-pass", "10", "-af"]
        if sharp:
            cmd.append("-sharp_yuv")
        if src.has_alpha:
            cmd += ["-alpha_q", str(alpha_q)]
            if effort:
                cmd += ["-alpha_filter", "best"]
        cmd += list(extra)
        cmd += [str(src.reference), "-o", str(out)]
        if not _sh(cmd):
            return False
        webp_with_profile(out, src.icc)
        return True

    return run


def _webp_native(alpha_q: int = 100, effort: bool = True):
    """Re-encode a WebP from the WebP, not from a decoded copy of it.

    cwebp reads WebP directly and keeps the YUV planes as they are. Going out
    to RGB and back resamples the chroma a second time and the loss is real:
    measured on a lossy source at quality 85, the native path was 1.2% smaller
    *and* 1.4 SSIMULACRA 2 points better.
    """
    def run(src: Source, knob: int, out: Path, work: Path) -> bool:
        cmd = ["cwebp", "-quiet", "-mt", "-q", str(knob)]
        if effort:
            cmd += ["-m", "6", "-pass", "10", "-af"]
        if src.has_alpha:
            cmd += ["-alpha_q", str(alpha_q)]
            if effort:
                cmd += ["-alpha_filter", "best"]
        cmd += [str(src.data_path), "-o", str(out)]
        if not _sh(cmd):
            return False
        webp_with_profile(out, src.icc)
        return True

    return run


def _webp_near_lossless(src: Source, knob: int, out: Path, work: Path) -> bool:
    # No `-m` next to `-z`: see `_webp_lossless`. `-mt` does not touch the
    # preset — measured byte-identical to the single-threaded encode.
    if not _sh(["cwebp", "-quiet", "-mt", "-near_lossless", str(knob), "-z", "9",
                str(src.reference), "-o", str(out)]):
        return False
    webp_with_profile(out, src.icc)
    return True


def _webp_lossless(src: Source, knob: int, out: Path, work: Path) -> bool:
    """`-z 9` alone. It is a preset, and an explicit `-q` or `-m` anywhere on
    the command line makes cwebp silently discard it — so the `-m 6` this used
    to pass, redundant on its face (`-z 9` already means method 6), actually
    cancelled the preset and both lossless entries had been encoding at cwebp's
    defaults the whole time. Measured on a corpus VP8L: 28554 bytes flat for
    every `-z` with `-m 6` present, walking 42094 -> 27730 without it.
    (`-exact` does not touch the preset — the walk above was measured with it —
    and neither does `-mt`: byte-identical output at every measured path, at
    roughly half the clock.)

    No `-exact`: it spends bytes preserving RGB under fully transparent pixels,
    which no viewer can see — the same invisible colour `_oxipng`'s `-a` clears
    from every PNG. Dropping it was measured on all nine alpha WebPs in the
    corpus: 0.03% to 33.5% smaller (median 0.95%), with the alpha channel and
    every visible pixel bit-identical to the reference and the metric reading
    exactly 100.0 on each. On images without alpha the output is byte-identical
    either way. `exact=True` stays because what the flag promises the search —
    always clears the floor — is kept: the visible pixels are the reference's.
    """
    if not _sh(["cwebp", "-quiet", "-mt", "-lossless", "-z", str(knob),
                str(src.reference), "-o", str(out)]):
        return False
    webp_with_profile(out, src.icc)
    return True


def _webp_lossless_rungs(src: Source) -> tuple[int, ...]:
    """`(9,)` where lossless recompression can win; a z4 sentinel ahead of
    it everywhere else.

    On a VP8L source the z9 encode is a live candidate — six of six corpus
    lossless sources land it under the input's own size — so it is paid
    straight, alone. On a lossy-coded source the lane is a formality: 16 of
    16 corpus lossy webps put even the z4 encode over the input's size, z9
    with it, so the walk's stop rule retires the ladder at the z4 price —
    seconds, against z9's minutes on a large photograph. The stop rule's
    standing assumption, that the rungs above the break are no smaller, is
    false on this ladder by design — z9 undercut z4 on 21 of the 22 webps
    censused — and what that inversion could bury is a z9 that slips under
    a bound z4 missed. The
    census says it buries nothing on any webp in the corpus (2026-08-17),
    and the six images where z9 does slip under are the six VP8L sources,
    which is why the coding, not the corpus, draws the line.
    """
    return (9,) if webp_vp8l(src.data) else (4, 9)


# --- AVIF -----------------------------------------------------------------


def _avif_quantizer(knob: int) -> int:
    """libavif's own quality-to-quantizer mapping, verbatim.

    `avifenc -q` accepts 0-100 but AV1 has 64 quantizer steps, so adjacent
    knobs regularly encode identically — this is `((100-q)*63+50)/100` in
    libavif's integer arithmetic, and it is how the search knows which interior
    knobs can possibly buy anything.
    """
    return ((100 - knob) * 63 + 50) // 100


def _avif_input(src: Source, work: Path, keep_depth: bool = False) -> Path | None:
    """The reference, in a form this libavif reads at the right scale.

    avifenc mis-reads deep single-channel PNG twice over. Fed directly, a
    16-bit grey reference comes out a sub-kilobyte file scoring around -530
    to -770 at every knob and every flag combination — plausible on disk,
    `ok` to the harness, caught only by the metric. Converted to 16-bit
    truecolour it reads correctly (91.9 where the direct feed scored -771.8)
    until `-r limited` re-enters and crushes the same encode to 40.4. An
    8-bit grey copy dodges both — byte-identical output to the truecolour
    feed, flags or no flags — and the only lossy entries that ever see a
    grey reference write 8-bit anyway, so the shallow feed gives up nothing.
    The lossless entry does write above 8 bits, so it takes the truecolour
    copy instead, and it passes no range flag to begin with.

    The boundary is the PNG's own header — colour type 0 at bit depth 16 —
    measured on both 12-bit monochrome AVIFs in the corpus. A 16-bit RGB
    reference of grey *content* (the gainmap base) was never affected, and
    the 8-bit monochrome image rides the direct path it always did.
    """
    # 26 bytes answer the question; a decoded reference can run to hundreds of
    # megabytes, and `read_bytes()[:26]` was paying for all of them per probe.
    with open(src.reference, "rb") as f:
        head = f.read(26)
    if not (len(head) >= 26 and head[24] == 16 and head[25] == 0):
        return src.reference
    if keep_depth:
        fixed, args = work / "grey_as_rgb16.png", ["-type", "TrueColor",
                                                   "-define", "png:color-type=2"]
    else:
        fixed, args = work / "grey_as_8bit.png", ["-depth", "8"]
    if fixed.exists():
        return fixed
    if not _sh(["magick", str(src.reference), "-quiet", *args, str(fixed)]):
        return None
    return fixed


def avif_speed(src: Source) -> int:
    """How hard avifenc is allowed to look, as a function of image size.

    Slower search is a pure frontier gain — roughly 3% fewer bytes at equal
    quality per notch — so the only reason not to buy every notch is wall clock,
    and this is the whole of that budget in one place.

    It is the one decision in the tool still made by assertion rather than by
    measurement: the search never gets to compare a speed against another, so it
    cannot discover that a slower encode would have paid. The sweep now records
    enough to settle it.
    """
    if src.pixels <= 1_000_000:
        return 2
    if src.pixels <= 8_000_000:
        return 4
    return 6


def _avif(yuv: str, depth: int, tune: str, exact_alpha: bool = False,
          speed: int | None = None):
    def run(src: Source, knob: int, out: Path, work: Path) -> bool:
        cmd = ["avifenc", "-q", str(knob),
               "-s", str(avif_speed(src) if speed is None else speed), "-j", "1",
               "-y", yuv, "-d", str(depth), "-a", f"color:tune={tune}",
               "--ignore-exif", "--ignore-xmp"]
        # Alpha follows colour quality unless asked otherwise. Pinning it to
        # lossless is a trap: on a 320x240 image it cost 10,948 of 17,695 bytes
        # — 62% of the file — to protect a channel nothing was looking at.
        if src.has_alpha and exact_alpha:
            cmd += ["--qalpha", "100"]
        if src.icc:
            icc = work / "profile.icc"
            if not icc.exists():
                icc.write_bytes(src.icc)
            cmd += ["--icc", str(icc)]
        source_png = _avif_input(src, work)
        if source_png is None:
            return False
        cmd += _transform_args(src) + _colour_args(src)
        cmd += [str(source_png), str(out)]
        return _sh(cmd)

    return run


def _colour_args(src: Source) -> list[str]:
    """Primaries, transfer and matrix. Re-encoding without them shifts colour."""
    if not src.cicp:
        return []
    p, t, m = src.cicp
    args = ["--cicp", f"{p}/{t}/{m}"]
    if not src.full_range:
        args += ["-r", "limited"]
    return args


def _transform_args(src: Source) -> list[str]:
    """Carry the container's geometry forward, or the output displays wrong."""
    args: list[str] = []
    t = src.transforms
    if "clap" in t:
        args += ["--clap", ",".join(str(n) for n in t["clap"])]
    if "irot" in t:
        args += ["--irot", str(t["irot"])]
    if "imir" in t:
        args += ["--imir", str(t["imir"])]
    return args


def _avif_native(tune: str, speed: int | None = None):
    """Re-encode an AVIF through raw YUV rather than through RGB.

    Same reasoning as the WebP native path and a larger effect: at matched
    quality the y4m route came out about 7% smaller. The subsampling and depth
    are whatever the source had — y4m carries them and avifenc keeps them —
    so this competes alongside, not instead of, the RGB configurations that can
    change them. y4m has no alpha channel, so images with one keep to RGB.
    """
    def run(src: Source, knob: int, out: Path, work: Path) -> bool:
        y4m = work / "native.y4m"
        if not y4m.exists():
            if not _sh(["avifdec", "-j", "1", str(src.data_path), str(y4m)]):
                return False
        cmd = ["avifenc", "-q", str(knob),
               "-s", str(avif_speed(src) if speed is None else speed), "-j", "1",
               "-a", f"color:tune={tune}", "--ignore-exif", "--ignore-xmp"]
        if src.icc:
            icc = work / "profile.icc"
            if not icc.exists():
                icc.write_bytes(src.icc)
            cmd += ["--icc", str(icc)]
        cmd += _transform_args(src) + _colour_args(src) + [str(y4m), str(out)]
        return _sh(cmd)

    return run


def _avif_repack(src: Source, knob: int, out: Path, work: Path) -> bool:
    """Drop the container's padding. Same coded pixels, fewer bytes.

    Verified by decoding both files and comparing, so a container we rewrote
    wrongly is thrown away rather than shipped.
    """
    packed = isobmff.unpad(src.data)
    if packed is None or len(packed) >= len(src.data):
        return False
    out.write_bytes(packed)
    before, after = work / "verify_a.png", work / "verify_b.png"
    for path, dest in ((src.data_path, before), (out, after)):
        if dest.exists():
            dest.unlink()
        if not _sh(["avifdec", "--png-compress", "0", "-j", "1", str(path), str(dest)]):
            return False
    if before.read_bytes() != after.read_bytes():
        return False
    return True


def _avif_lossless(src: Source, knob: int, out: Path, work: Path) -> bool:
    """Knob is the bit depth: a 10-bit source does not round-trip through 8.

    Nor, measured, through anything else this can write: AVIF stops at 12 bits,
    a 16-bit reference has nowhere faithful to go, and 37 of this entry's 88
    swept rungs land below q=100 — which is why it is not flagged `exact`
    despite the name. The name stays because `--lossless` is what it asks of
    avifenc; whether that promise was kept is the metric's to say, like anyone
    else's.
    """
    cmd = ["avifenc", "--lossless", "-s", "4", "-j", "1", "-d", str(knob),
           "--ignore-exif", "--ignore-xmp"]
    if src.icc:
        icc = work / "profile.icc"
        if not icc.exists():
            icc.write_bytes(src.icc)
        cmd += ["--icc", str(icc)]
    # No `--cicp` here: lossless requires an identity colour matrix, and
    # passing the source's own signalling alongside it makes avifenc give up
    # without a word.
    source_png = _avif_input(src, work, keep_depth=True)
    if source_png is None:
        return False
    cmd += _transform_args(src) + [str(source_png), str(out)]
    return _sh(cmd)


# --- PNG ------------------------------------------------------------------


def _oxipng(path: Path, level: str = "max", scale16: bool = False) -> bool:
    # `-a` clears the colour hidden under fully transparent pixels and `-i 0`
    # undoes Adam7 interlacing. Neither changes a single visible pixel; both
    # are pure size. Interlacing is a loading behaviour, not image content.
    cmd = ["oxipng", "-o", level, "--strip", "safe", "-a", "-i", "0", "-q"]
    if scale16:
        cmd.append("--scale16")
    return _sh(cmd + [str(path)])


def _png_quantised(dither: float, posterize: int):
    def run(src: Source, knob: int, out: Path, work: Path) -> bool:
        cmd = ["pngquant", f"--floyd={dither}" if dither > 0 else "--nofs",
               "--speed", "1", "--strip", "--force", "--output", str(out)]
        if posterize:
            cmd += [f"--posterize={posterize}"]
        cmd += [str(knob), "--", str(src.reference)]
        if not _sh(cmd):
            return False
        _oxipng(out)
        png_restore_colour(out, src)
        return True

    return run


def _png_lossless(scale16: bool):
    def run(src: Source, knob: int, out: Path, work: Path) -> bool:
        out.write_bytes(src.reference.read_bytes())
        if not _oxipng(out, {0: "2", 1: "4", 2: "max"}[knob], scale16):
            return False
        png_restore_colour(out, src)
        return True

    return run


def _png_posterised(dither: str):
    """Truecolour PNG with fewer distinct levels per channel.

    The alternative to a palette when an image has more than 256 colours worth
    keeping: drop precision instead of dropping colours.

    Dithering is a genuine axis, not a refinement. Floyd-Steinberg trades
    banding for broadband noise, and noise is the one thing deflate cannot
    model, so the dithered file is systematically larger at the same measured
    quality once the level count is high enough for banding to be faint.
    Measured over 20 corpus PNGs at matched quality against the whole registry,
    turning it off is worth -7.4% at 75, -11.3% at 80, -13.5% at 85 and -15.7%
    at 90, and nothing at 70 or 95 — the dithered entry still wins at the
    bottom, which is why both are here. Riemersma came out byte-identical to no
    dither on 56 of 96 rungs and never better, so two settings cover the axis.
    Butteraugli agrees with the metric on the flat wins rather than merely
    tolerating them.
    """
    def run(src: Source, knob: int, out: Path, work: Path) -> bool:
        tmp = work / "post.png"
        if not _sh(["magick", str(src.reference), "-depth", "8",
                    "-dither", dither, "-posterize", str(knob), str(tmp)]):
            return False
        out.write_bytes(tmp.read_bytes())
        if not _oxipng(out):
            return False
        png_restore_colour(out, src)
        return True

    return run


def _png_smoothed(src: Source, knob: int, out: Path, work: Path) -> bool:
    """A 256-colour dithered quantisation whose index map deflate can read.

    pngquant chooses each pixel's entry by colour alone; `palette.smooth`
    then lets flat regions settle onto runs, under the guards and with the
    receipts that module's docstring carries. The knob is `rel`, the error a
    swap may add in `palette._distance` units — walked large to small, since
    more smoothing means fewer bytes and less quality, like any quality dial
    read backwards. The base quantisation and the decoded reference are paid
    once per search and shared by every rung.
    """
    base = work / "base.png"
    if not base.exists():
        if not _sh(["pngquant", "--floyd=1.0", "--speed", "1", "--strip",
                    "--force", "--output", str(base), "256", "--",
                    str(src.reference)]):
            return False
    got = palette.read(base)
    if got is None:
        return False
    index, rgb, alpha = got
    ref = work / "reference.npy"
    if ref.exists():
        raster = np.load(ref)
    else:
        raster = palette.magick_rgba(src.reference,
                                      (index.shape[1], index.shape[0]))
        if raster is None:
            return False
        np.save(ref, raster)
    smoothed = palette.smooth(index, rgb, alpha, raster, knob)
    palette.write(smoothed, rgb, alpha, out)
    if not _oxipng(out):
        return False
    png_restore_colour(out, src)
    return True


def png_pack(path: Path, work: Path) -> bool:
    """One ECT pass over the PNG that is about to ship. Kept three-ways safe:
    only if it is smaller, only if ImageMagick decodes both files to the very
    same RGBA raster, and only if every rendering chunk (and pHYs) survived —
    the file is the winner already, so failing any test just keeps it as is.

    Runs once per image, on the settled winner alone: the archive priced a
    zopfli-class pass on every rung at 4.1× the rung cost for −0.13% and
    declined it; the winner-only pass keeps the gain a search can bank
    (−1.3% to −3.9% on the probe files) without buying every rung a slower
    clock.

    `-9` and nothing else. ECT's joint palette-order search (`--pal_sort`)
    reads like the flag for this job and is not: measured against `-9` alone
    it bought 354 bytes of 307,136 on the screenshot — 0.1% — for three
    times the clock, and on a 690 KB line drawing it had not finished in
    300 seconds. `-9` by itself is affordable at any size the corpus holds
    (17.9 s at 8.8 MP, 93.9 s at 67.4 MP) and is where the bytes actually
    are, up to 5.27% on the largest of them. So there is no size tier here
    and no file too big to offer: cost tracks pixels, `-9` tracks pixels
    gently, and the encoder line is a net that measurement says will not be
    reached rather than a budget the pass is expected to spend.

    A pass that does hit that line is not an error and must never become
    one: this runs after the winner is chosen, so the only honest answer to
    running out of clock is to ship the winner unpacked. `compress` promises
    it does not raise, and a `Timeout` escaping here broke that promise on
    three corpus PNGs before it was caught.
    """
    if shutil.which("ect") is None:
        return False
    size = path.stat().st_size
    before = path.read_bytes()
    head = palette.ihdr(before)
    if head is None:
        return False
    work.mkdir(parents=True, exist_ok=True)
    packed = work / "packed.png"
    packed.write_bytes(before)
    try:
        if not _sh(["ect", "-9", str(packed)]):
            return False
    except Timeout:
        return False
    if packed.stat().st_size >= size:
        return False
    # ECT drops ancillary chunks it does not know (observed: sBIT). Its gain
    # is all in the image data, so the dropped chunks go straight back —
    # except tRNS, which is pixels: if that went missing, the raster check
    # below is the one that must say so.
    keep = frozenset(RENDERING_CHUNKS) | {"pHYs"}
    lost = [k for k in _png_kinds(before)
            if k in keep and k not in _png_kinds(packed.read_bytes())]
    if lost:
        packed.write_bytes(png_insert_chunks(
            packed.read_bytes(), _png_take(before, lost)))
    if packed.stat().st_size >= size:
        return False
    after = packed.read_bytes()
    kinds = lambda data: sorted(k for k in _png_kinds(data)
                                if k in keep or k == "tRNS")
    if kinds(before) != kinds(after):
        return False
    a = palette.magick_rgba(path, (head[0], head[1]))
    b = palette.magick_rgba(packed, (head[0], head[1]))
    if a is None or b is None or not (a == b).all():
        return False
    path.write_bytes(after)
    return True


def _png_kinds(data: bytes) -> list[str]:
    """Chunk kinds in order, IDAT and after excluded."""
    out = []
    i = 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8].decode("latin1", "replace")
        if kind == "IDAT":
            break
        out.append(kind)
        i += 12 + length
    return out


def _png_take(data: bytes, wanted: list[str]) -> bytes:
    """The named pre-IDAT chunks, raw and in their original order."""
    out = bytearray()
    i = 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8].decode("latin1", "replace")
        if kind == "IDAT":
            break
        if kind in wanted:
            out += data[i : i + 12 + length]
        i += 12 + length
    return bytes(out)


# --- what each codec needs of an image ------------------------------------
#
# One predicate per requirement, named for the requirement rather than for the
# codec, because several codecs share one. These are the only conditions in the
# file, and each is a fact about an encoder rather than a decision about an
# image: no branch below chooses anything, they only report what is possible.


def _jpeg_colour(src: Source) -> bool:
    """Has real chroma to spend bytes on."""
    return not src.is_cmyk and src.components > 1


def _jpeg_grey(src: Source) -> bool:
    """One component, or three that carry the same thing.

    Worth having because plenty of greyscale photographs are stored as three
    identical colour components, and dropping two of them is close to free.
    """
    return not src.is_cmyk and (src.components == 1 or src.is_grey)


def _jpeg_already(sub: str):
    """Was written with this chroma sampling, so re-using it costs nothing."""
    return lambda src: _jpeg_colour(src) and src.subsampling == sub


def _mono(src: Source) -> bool:
    """Grey the whole way through, so the chroma planes carry nothing at all."""
    return src.is_grey and not src.has_alpha


def _chroma(src: Source) -> bool:
    return not _mono(src)


def _has_alpha(src: Source) -> bool:
    return src.has_alpha


def _no_alpha(src: Source) -> bool:
    return not src.has_alpha


def _deep(src: Source) -> bool:
    """More than eight bits a channel, which almost nothing actually needs."""
    return src.depth > 8


# --- the registry ---------------------------------------------------------
#
# A flat list. Every entry is one way an image could be written, and an entry
# earns its place by winning on some image, never by being reached through a
# condition. Adding one is adding a line here.

#: Palette sizes worth trying. Doubling looks too coarse at the bottom — two of
#: the corpus's worst overshoots, 27% on a line drawing and 19% on a greyscale
#: scan, are the single step from 2 colours to 4 — but filling it in is worth
#: 0.12% of the corpus and costs a win, so it stays as it is. Priced the same
#: way `QUALITY` was, and the answer came back different.
COLOURS = (2, 4, 8, 16, 32, 48, 64, 96, 128, 176, 224, 256)

REGISTRY: tuple[Codec, ...] = (
    # --- JPEG. Four-component JPEG has no faithful RGB round trip, so for CMYK
    # every entry here drops out and only the repack is left, which is the one
    # honest move on a file we cannot render.
    Codec("jpeg/jpegli/grey", "jpeg", _jpegli("444", grey=True),
          QUALITY, applies=_jpeg_grey, rises=True),
    Codec("jpeg/mozjpeg/grey", "jpeg", _mozjpeg("444", grey=True),
          QUALITY, applies=_jpeg_grey, rises=True),
    Codec("jpeg/jpegli/420", "jpeg", _jpegli("420"), QUALITY,
          applies=_jpeg_colour, rises=True),
    Codec("jpeg/mozjpeg/420", "jpeg", _mozjpeg("420"), QUALITY,
          applies=_jpeg_colour, rises=True),
    Codec("jpeg/jpegli/422", "jpeg", _jpegli("422"), QUALITY,
          applies=_jpeg_already("422"), rises=True),
    Codec("jpeg/mozjpeg/422", "jpeg", _mozjpeg("422"), QUALITY,
          applies=_jpeg_already("422"), rises=True),
    Codec("jpeg/jpegli/444", "jpeg", _jpegli("444"), QUALITY,
          applies=_jpeg_colour, rises=True),
    Codec("jpeg/mozjpeg/444", "jpeg", _mozjpeg("444"), QUALITY,
          applies=_jpeg_colour, rises=True),
    Codec("jpeg/repack", "jpeg", _jpeg_lossless, (0,), exact=True),

    # --- WebP
    Codec("webp/lossy", "webp", _webp(False), QUALITY, rises=True,
          scout=_webp(False, effort=False)),
    Codec("webp/lossy-sharp", "webp", _webp(True), QUALITY, rises=True,
          scout=_webp(True, effort=False)),
    # `setting`: libwebp quantises the near-lossless level to steps of twenty
    # — knobs 0-19 measured byte-identical, likewise each bucket up to 99 —
    # so the refinement's interior knobs cannot buy a new encoding and are
    # skipped rather than paid for, at up to minutes an encode.
    # No `rises` licence, though quality does rise: on a lossy-coded source
    # this ladder is usually dead — 14 of 22 corpus webps put even the k0
    # encode over the input's own size — and there the linear climb stops at
    # one rung while a quality-steered bisection, blind to size, pays the
    # middle of the ladder to learn nothing. Replayed over the cached corpus
    # the licence costs 676 seconds net across five rungs; the decisions are
    # identical either way, so the cheaper walk keeps the same answers.
    Codec("webp/near-lossless", "webp", _webp_near_lossless,
          (0, 20, 40, 60, 80), setting=lambda knob: knob // 20),
    Codec("webp/lossless", "webp", _webp_lossless, _webp_lossless_rungs,
          exact=True),
    Codec("webp/lossy-native", "webp", _webp_native(), QUALITY, rises=True,
          scout=_webp_native(effort=False)),
    Codec("webp/lossy-soft-alpha", "webp", _webp(False, alpha_q=60),
          QUALITY, applies=_has_alpha, rises=True,
          scout=_webp(False, alpha_q=60, effort=False)),
    Codec("webp/lossy-native-soft-alpha", "webp", _webp_native(alpha_q=60),
          QUALITY, applies=_has_alpha, rises=True,
          scout=_webp_native(alpha_q=60, effort=False)),

    # --- AVIF. The scouts ride avifenc's own speed dial, pinned at 8: the
    # slow speeds are where the encode's 24-35x-the-metric cost lives.
    Codec("avif/iq/444/8b", "avif", _avif("444", 8, "iq"), QUALITY,
          applies=_chroma, setting=_avif_quantizer, rises=True,
          scout=_avif("444", 8, "iq", speed=8)),
    Codec("avif/ssimulacra2/444/8b", "avif", _avif("444", 8, "ssimulacra2"),
          QUALITY, applies=_chroma, setting=_avif_quantizer, rises=True,
          scout=_avif("444", 8, "ssimulacra2", speed=8)),
    Codec("avif/iq/444/10b", "avif", _avif("444", 10, "iq"), QUALITY,
          applies=_chroma, setting=_avif_quantizer, rises=True,
          scout=_avif("444", 10, "iq", speed=8)),
    # The ssimulacra2 tune at 10 bits, competing beside the iq siblings the
    # way the 8-bit pair already does. Not metric-gaming, same as the 8-bit
    # finding: at matched size butteraugli agrees on 22 of 24 points across
    # the six biggest movers, and at matched butteraugli it still needs 1.3%
    # fewer bytes — both judges, same direction, half the magnitude on the
    # second. Head-to-head at T=75 it is smaller on 31 of 32 (image, chroma)
    # pairs, median -1.8%; above T=85 the two tunes converge (byte-identical
    # at every knob >= 77), so the gain lives exactly where the floor does.
    Codec("avif/ssimulacra2/444/10b", "avif", _avif("444", 10, "ssimulacra2"),
          QUALITY, applies=_chroma, setting=_avif_quantizer, rises=True,
          scout=_avif("444", 10, "ssimulacra2", speed=8)),
    Codec("avif/iq/420/8b", "avif", _avif("420", 8, "iq"), QUALITY,
          applies=_chroma, setting=_avif_quantizer, rises=True,
          scout=_avif("420", 8, "iq", speed=8)),
    Codec("avif/ssimulacra2/420/8b", "avif", _avif("420", 8, "ssimulacra2"),
          QUALITY, applies=_chroma, setting=_avif_quantizer, rises=True,
          scout=_avif("420", 8, "ssimulacra2", speed=8)),
    Codec("avif/iq/420/10b", "avif", _avif("420", 10, "iq"), QUALITY,
          applies=_chroma, setting=_avif_quantizer, rises=True,
          scout=_avif("420", 10, "iq", speed=8)),
    Codec("avif/ssimulacra2/420/10b", "avif", _avif("420", 10, "ssimulacra2"),
          QUALITY, applies=_chroma, setting=_avif_quantizer, rises=True,
          scout=_avif("420", 10, "ssimulacra2", speed=8)),
    # No 10-bit monochrome: it decodes back at the wrong scale in this libavif,
    # scoring around -120 where the 8-bit entry scores 93. Deep monochrome
    # *input* is misread too — `_avif_input` is the measured repair.
    Codec("avif/iq/400/8b", "avif", _avif("400", 8, "iq"), QUALITY,
          applies=_mono, setting=_avif_quantizer, rises=True,
          scout=_avif("400", 8, "iq", speed=8)),
    Codec("avif/ssimulacra2/400/8b", "avif", _avif("400", 8, "ssimulacra2"),
          QUALITY, applies=_mono, setting=_avif_quantizer, rises=True,
          scout=_avif("400", 8, "ssimulacra2", speed=8)),
    Codec("avif/native/iq", "avif", _avif_native("iq"), QUALITY,
          applies=_no_alpha, setting=_avif_quantizer, rises=True,
          scout=_avif_native("iq", speed=8)),
    Codec("avif/native/ssimulacra2", "avif", _avif_native("ssimulacra2"),
          QUALITY, applies=_no_alpha, setting=_avif_quantizer, rises=True,
          scout=_avif_native("ssimulacra2", speed=8)),
    # A competitor rather than a default: some images really are a hard-edged
    # mask where the alpha channel is the content.
    Codec("avif/iq/444/8b/exact-alpha", "avif",
          _avif("444", 8, "iq", exact_alpha=True), QUALITY,
          applies=_has_alpha, setting=_avif_quantizer, rises=True,
          scout=_avif("444", 8, "iq", exact_alpha=True, speed=8)),
    # Not `exact`, deliberately: a deep reference does not round-trip through
    # any depth AVIF can write — 37 of 88 swept rungs land below q=100 — and
    # the flag's only effect is to run a codec ahead of the search on the
    # promise that it always clears the floor, which this one does not keep.
    # `refine=False` because the knob is the bit depth itself.
    Codec("avif/lossless", "avif", _avif_lossless,
          lambda src: (8, 10, 12) if _deep(src) else (8,), refine=False),
    Codec("avif/repack", "avif", _avif_repack, (0,), exact=True),

    # --- PNG
    Codec("png/palette/dither", "png", _png_quantised(1.0, 0), COLOURS,
          rises=True),
    Codec("png/palette/half-dither", "png", _png_quantised(0.5, 0), COLOURS,
          rises=True),
    Codec("png/palette/flat", "png", _png_quantised(0.0, 0), COLOURS,
          rises=True),
    Codec("png/palette/dither-post", "png", _png_quantised(1.0, 4), COLOURS,
          rises=True),
    # The 256-colour quantisation with its index map re-drawn for deflate —
    # the receipts are `palette`'s docstring. The knob is the error a swap
    # may add, walked large to small: more smoothing is fewer bytes at less
    # quality, so the ladder ascends like any other. `refine` is off because
    # the knob's interior is uncensused, and the family is not declared
    # `rises` for the same reason.
    Codec("png/palette/smooth", "png", _png_smoothed, (6, 4, 2), refine=False),
    Codec("png/posterise", "png", _png_posterised("FloydSteinberg"),
          (4, 6, 8, 12, 16, 24, 32, 48, 64)),
    # Rungs 96 and 128 only here: without dither the high levels still beat
    # the ladder below them (they moved T=85 from -10.1% to -12.3% of the
    # probe set), where the dithered entry's noise has long since flattened
    # its curve.
    Codec("png/posterise-flat", "png", _png_posterised("None"),
          (4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128)),
    Codec("png/lossless", "png", _png_lossless(False), (0, 1, 2), exact=True,
          animates=True),
    # A 16-bit source almost never needs 16 bits; halving the depth is invisible
    # far more often than not, and the metric is what decides.
    Codec("png/lossless/8bit", "png", _png_lossless(True), (0, 1, 2),
          applies=_deep),
)


def codecs_for(src: Source) -> list[Codec]:
    """Every way this particular image could reasonably be written."""
    fit = [c for c in REGISTRY if c.fmt == src.fmt and c.applies(src)]
    if src.playback is not None:
        fit = [c for c in fit if c.animates]
    return fit
