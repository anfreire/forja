"""What we were handed, and the parts of it that must survive.

A `Source` is the input reduced to the facts an encoder needs: its format, its
pixels as a canonical PNG every encoder can read, and the metadata that changes
how the image *renders* (colour profile, orientation) as opposed to metadata
that merely describes it.
"""

from __future__ import annotations

import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

#: The space colour is compared in. One definition, used by the metric the
#: search steers by and the judge the benchmark scores with, because two
#: would eventually differ and the difference would be invisible.
SRGB = Path("/usr/share/color/icc/colord/sRGB.icc")

FORMATS = ("png", "jpeg", "webp", "avif")

EXTENSION = {"png": ".png", "jpeg": ".jpg", "webp": ".webp", "avif": ".avif"}


class Undecodable(Exception):
    """We cannot faithfully render this file, so we will not rewrite it."""


def sniff(data: bytes) -> str | None:
    """Identify a container from its bytes. Never trust a file extension."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:8] == b"ftyp":
        # Major brand plus the compatible-brand list: AVIF files in the wild
        # are commonly major-brand `mif1` with `avif` further down.
        size = int.from_bytes(data[:4], "big")
        brands = data[8:12] + data[16 : max(16, min(size, 64))]
        if b"avif" in brands or b"avis" in brands:
            return "avif"
    return None


# --- JPEG segment surgery -------------------------------------------------
#
# JPEG is the one format where the metadata we want to drop and the profile we
# want to keep live in the same place, so it needs its own reader and writer.

_ICC_TAG = b"ICC_PROFILE\x00"


def jpeg_segments(data: bytes):
    """Yield (marker, payload_with_length, offset) up to the start of scan."""
    i = 2
    while i < len(data) - 1:
        if data[i] != 0xFF:
            return
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xDA:  # start of scan; entropy data follows
            return
        length = int.from_bytes(data[i + 2 : i + 4], "big")
        yield marker, data[i + 4 : i + 2 + length], i
        i += 2 + length


def jpeg_icc(data: bytes) -> bytes | None:
    """Reassemble a possibly multi-chunk ICC profile from APP2 segments."""
    chunks: dict[int, bytes] = {}
    for marker, payload, _ in jpeg_segments(data):
        if marker == 0xE2 and payload.startswith(_ICC_TAG):
            seq = payload[len(_ICC_TAG)]
            chunks[seq] = payload[len(_ICC_TAG) + 2 :]
    if not chunks:
        return None
    return b"".join(chunks[k] for k in sorted(chunks))


def jpeg_exif(data: bytes) -> bytes | None:
    for marker, payload, _ in jpeg_segments(data):
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            return payload
    return None


def jpeg_orientation(data: bytes) -> int:
    """EXIF orientation, or 1. Dropping this silently rotates the image."""
    exif = jpeg_exif(data)
    if not exif:
        return 1
    tiff = exif[6:]
    if len(tiff) < 8:
        return 1
    endian = "<" if tiff[:2] == b"II" else ">"
    try:
        offset = struct.unpack(endian + "I", tiff[4:8])[0]
        count = struct.unpack(endian + "H", tiff[offset : offset + 2])[0]
        for n in range(count):
            entry = offset + 2 + n * 12
            tag, typ, _cnt = struct.unpack(endian + "HHI", tiff[entry : entry + 8])
            if tag == 0x0112:
                return struct.unpack(endian + "H", tiff[entry + 8 : entry + 10])[0]
    except (struct.error, IndexError):
        pass
    return 1


def jpeg_frame(data: bytes) -> tuple[int, str, int]:
    """(component count, chroma sampling, sample precision) from the
    start-of-frame header.

    Walked segment by segment: scanning for a 0xFFCn byte pair finds matches
    inside EXIF payloads and entropy data, which is how you end up believing a
    photograph has 159 colour components.

    The precision is the frame's first byte, and it matters because nothing
    here decodes more than 8 bits of JPEG: a 12-bit file used to die in the
    decoder with its stack trace for a receipt, when the header had already
    said all there was to know.
    """
    i = 2
    while i < len(data) - 1:
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xDA:
            break
        length = int.from_bytes(data[i + 2 : i + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            frame = data[i + 4 : i + 2 + length]
            precision = frame[0]
            ncomp = frame[5]
            if ncomp == 1:
                return 1, "400", precision
            if ncomp != 3:
                return ncomp, "other", precision
            h0, v0 = frame[7] >> 4, frame[7] & 15
            return 3, {(1, 1): "444", (2, 1): "422", (1, 2): "440",
                       (2, 2): "420"}.get((h0, v0), "other"), precision
        i += 2 + length
    return 3, "other", 8


def jpeg_strip(data: bytes, keep_icc: bytes | None, keep_exif: bytes | None) -> bytes:
    """Rewrite a JPEG carrying only the metadata we chose to keep.

    Everything up to the first non-APP segment is replaced wholesale; the
    entropy-coded data is untouched, so this is pixel-exact.
    """
    out = bytearray(b"\xff\xd8")
    # The Adobe APP14 marker says how the components are to be interpreted —
    # YCbCr, YCCK or neither. It is fourteen bytes and it is not description:
    # drop it from a four-component file and the image decodes as raw CMYK,
    # which is not a degraded picture but a different one.
    adobe = next((p for m, p, _ in jpeg_segments(data)
                  if m == 0xEE and p.startswith(b"Adobe")), None)
    if adobe:
        out += b"\xff\xee" + (len(adobe) + 2).to_bytes(2, "big") + adobe
    if keep_exif:
        out += b"\xff\xe1" + (len(keep_exif) + 2).to_bytes(2, "big") + keep_exif
    if keep_icc:
        # APP2 payloads cap at 65533 bytes including the tag and 2 sequence bytes.
        room = 65533 - len(_ICC_TAG) - 2
        parts = [keep_icc[i : i + room] for i in range(0, len(keep_icc), room)]
        for n, part in enumerate(parts, 1):
            payload = _ICC_TAG + bytes([n, len(parts)]) + part
            out += b"\xff\xe2" + (len(payload) + 2).to_bytes(2, "big") + payload
    i = 2
    while i < len(data) - 1:
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        if marker == 0xDA:
            break
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        length = int.from_bytes(data[i + 2 : i + 4], "big")
        if not (0xE0 <= marker <= 0xEF) and marker != 0xFE:  # not APPn, not COM
            out += data[i : i + 2 + length]
        i += 2 + length
    out += data[i:]
    return bytes(out)


# --- AVIF container transforms --------------------------------------------
#
# libavif decodes to the *stored* pixels and leaves irot/imir/clap to the
# renderer. That is not a bug to work around: it means the transforms are ours
# to carry forward, and re-applying them on encode is correct rather than a
# double application.


def avif_animated(data: bytes) -> bool:
    """Whether an AVIF is an image sequence: the `avis` brand declared as an
    exact token of `ftyp`, or a top-level `moov` box — a sequence is a track,
    and a track needs one. Read with the box parser rather than a byte scan,
    because four letters prove nothing about where they sit.

    Everything downstream decodes exactly one frame — avifdec is invoked
    without `--index`, every lane encodes one PNG, the repack corrects `iloc`
    and not the track tables — so a sequence that went any further would ship
    with its animation gone, and did: nine corpus sequences re-encoded to
    their first frame before this check existed.
    """
    from . import isobmff

    for off, header, size, kind in isobmff._boxes(data):
        if kind == b"moov":
            return True
        if kind == b"ftyp":
            payload = data[off + header : off + size]
            brands = [payload[i : i + 4] for i in range(8, len(payload) - 3, 4)]
            if payload[:4] == b"avis" or b"avis" in brands:
                return True
    return False


def _avif_describe(path: Path) -> str:
    """One `avifdec -i` printout, shared by every question asked of it.

    The transforms and the colour signalling live in the same listing and
    `load` needs both, so parsing one run twice spares a process launch on
    every AVIF loaded. The metric's view of a candidate asks only for the
    transforms and pays what it always paid: one launch.
    """
    return subprocess.run(["avifdec", "-i", str(path)],
                          capture_output=True, text=True).stdout


def avif_transforms(path: Path) -> dict:
    """Read irot / imir / clap back out of an AVIF, via libavif's own parser.

    `crop` is libavif's own derived pixel rectangle for the clap, kept
    alongside the raw fractions because the two have different jobs: the
    fractions are what an encoder must be handed to carry the box forward,
    the rectangle is what a renderer actually cuts. Deriving the rectangle
    ourselves would be a second implementation of the one calculation the
    spec makes subtle enough to get wrong.
    """
    return _parse_transforms(_avif_describe(path))


def _parse_transforms(info: str) -> dict:
    out: dict = {}
    for line in info.splitlines():
        line = line.strip()
        if line.startswith("* irot"):
            out["irot"] = int(line.split(":")[1].strip())
        elif line.startswith("* imir"):
            out["imir"] = int(line.split(":")[1].strip().split()[0])
        elif line.startswith("* clap"):
            nums = []
            for part in line.split(":", 1)[1].split(","):
                token = part.split(":")[-1].strip().split()[0]
                if "/" in token:
                    n, d = token.split("/")
                    nums += [int(n), int(d)]
            if len(nums) == 8:
                out["clap"] = nums
        elif "derived crop rect:" in line:
            vals: dict[str, int] = {}
            for token in line.split("derived crop rect:", 1)[1].split(","):
                if ":" in token:
                    k, v = token.split(":", 1)
                    try:
                        vals[k.strip()] = int(v.strip().split()[0])
                    except ValueError:
                        pass
            if {"X", "Y", "W", "H"} <= vals.keys():
                out["crop"] = (vals["X"], vals["Y"], vals["W"], vals["H"])
    return out


def display_geometry(png: Path, transforms: dict, workdir: Path,
                     name: str) -> Path:
    """Apply a container's displayed geometry — clap crop, irot, imir — to a
    decoded PNG, in the order the AVIF spec renders them.

    The crop is the part that matters: it changes which pixels are graded at
    all, and a cinema frame's letterbox bars are flat black that any encoder
    keeps perfectly, so grading the full stored frame read 75.17 on an image a
    viewer sees at 74.94 — below the floor, invisible from inside. The
    rotation and mirror change no pixel's difficulty, but the metric is not
    exactly symmetric under them (0.2 points on the corpus's mirrored AVIF),
    and the judge grades the rendered orientation — so the same geometry is
    applied here, on both sides, and the two readings cannot drift apart on
    geometry again.
    """
    args: list[str] = []
    if "crop" in transforms:
        x, y, w, h = transforms["crop"]
        args += ["-crop", f"{w}x{h}+{x}+{y}", "+repage"]
    if transforms.get("irot"):
        args += ["-rotate", str(-90 * transforms["irot"])]
    if "imir" in transforms:
        args.append("-flip" if transforms["imir"] == 0 else "-flop")
    if not args:
        return png
    out = workdir / name
    r = subprocess.run(["magick", str(png), "-quiet", *args, str(out)],
                       capture_output=True)
    if r.returncode != 0 or not out.exists():
        raise Undecodable(f"cannot apply displayed geometry: {r.stderr[:160]!r}")
    return out


def avif_colour(path: Path) -> tuple[tuple[int, int, int] | None, bool]:
    """CICP triple and range. Re-encoding without these changes the colours.

    First match wins, never last: a gainmap AVIF prints two sets of colour
    properties, the base image's and then the gain map's, and taking the last
    meant re-encoding base pixels under the *alternate* image's signalling —
    one corpus file shipped PQ pixels labelled as sRGB and another sRGB pixels
    labelled as PQ, invisible while the metric ignored CICP and caught the
    moment it stopped.
    """
    return _parse_colour(_avif_describe(path))


def _parse_colour(info: str) -> tuple[tuple[int, int, int] | None, bool]:
    got: dict[str, int] = {}
    full: bool | None = None
    for line in info.splitlines():
        line = line.strip()
        for label, key in (("* Color Primaries", "p"), ("* Transfer Char.", "t"),
                           ("* Matrix Coeffs.", "m")):
            if line.startswith(label) and key not in got:
                try:
                    got[key] = int(line.split(":")[1].strip())
                except (ValueError, IndexError):
                    pass
        if line.startswith("* Range") and full is None:
            full = "full" in line.lower()
    if {"p", "t", "m"} <= got.keys():
        return (got["p"], got["t"], got["m"]), full if full is not None else True
    return None, full if full is not None else True


# --- PNG chunk surgery ----------------------------------------------------

# Colour signalling is stripped from everything before it is graded, on both
# sides, so the comparison is of pixels rather than of interpretations. We can
# do that safely because forja always gives the output the *same* profile the
# input had, so it cancels. (Comparing against a tool that drops the profile is
# a different question, and the benchmark answers it separately and explicitly.)
COLOUR_CHUNKS = frozenset({"iCCP", "cICP", "sRGB", "gAMA", "cHRM", "eXIf", "mDCv", "cLLi"})


def strip_png_chunks(data: bytes, drop: frozenset[str] = COLOUR_CHUNKS) -> bytes:
    out = bytearray(data[:8])
    i = 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8].decode("latin1", "replace")
        if kind not in drop:
            out += data[i : i + 12 + length]
        i += 12 + length
    return bytes(out)


#: Colour chunks that must be carried to the output. An ICC profile is the
#: obvious one, but `gAMA`/`cHRM`/`sRGB` describe the colour just as bindingly
#: and seven of the twenty-eight PNGs in the corpus carry those and no profile.
RENDERING_CHUNKS = frozenset({"iCCP", "sRGB", "gAMA", "cHRM", "cICP", "sBIT"})


def png_playback(data: bytes) -> bytes | None:
    """An APNG's playback, as one comparable value. None for a still PNG.

    The metric grades what a still viewer sees, and for an animation that is
    one frame of many: a candidate that dropped the other hundred and one
    scored 84 here and shipped — a 102-frame boot animation delivered as 434
    static bytes, measured on the corpus before this function existed. So an
    animated source carries its playback as a fact, and the search refuses any
    candidate whose playback is not identical.

    The signature is everything a player acts on, read at chunk boundaries:
    the canvas, `acTL`'s frame and loop counts, whether the default image is a
    frame of the animation, and every `fcTL`'s geometry, delays, dispose and
    blend — in order. It deliberately omits what an optimiser may rewrite
    without touching playback: sequence numbers, which oxipng renumbers, and
    the split of frame data into `fdAT`/`IDAT` chunks, which it merges the
    same way it merges any IDAT.

    Animation chunks arranged in a way this cannot vouch for — an `acTL`
    after `IDAT`, a control chunk of the wrong length — raise `Undecodable`:
    what cannot be read faithfully is passed through, never rewritten.
    """
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    sig = bytearray()
    fctls: list[bytes] = []
    frames = idat_at = fctl_before_idat = 0
    seen_actl = False
    i = 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8]
        payload = data[i + 8 : i + 8 + length]
        if kind == b"IHDR":
            sig += payload[:8]  # canvas width and height
        elif kind == b"acTL":
            if seen_actl or idat_at or length != 8:
                raise Undecodable("malformed APNG animation; not rewritten")
            seen_actl = True
            frames = int.from_bytes(payload[:4], "big")
            sig += payload  # frame count and loop count
        elif kind == b"fcTL":
            if not seen_actl or length != 26:
                raise Undecodable("malformed APNG animation; not rewritten")
            if not idat_at:
                fctl_before_idat = 1
            fctls.append(payload[4:])  # all but the sequence number
        elif kind == b"fdAT":
            if not seen_actl or length < 4:
                raise Undecodable("malformed APNG animation; not rewritten")
        elif kind == b"IDAT" and not idat_at:
            idat_at = i
        i += 12 + length
    if not seen_actl:
        return None
    if not frames or len(fctls) != frames:
        raise Undecodable("malformed APNG animation; not rewritten")
    sig += bytes([fctl_before_idat])
    for fctl in fctls:
        sig += fctl
    return bytes(sig)


def png_cicp(data: bytes) -> tuple[int, int] | None:
    """(primaries, transfer) out of a PNG's `cICP` chunk, if it has one.

    This is how CICP-signalled colour is read for the same reason `png_icc` is
    how profiles are read: the decoder that rendered the file into the PNG is
    the one that says what its code values mean, and libavif writes the chunk
    for exactly the image it decoded. The chunk's other two bytes are already
    spent by then — the matrix by the YUV→RGB conversion, the range flag by the
    range expansion — so only the two that describe the *RGB* survive to matter.
    """
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    i = 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8]
        if kind == b"cICP" and length >= 2:
            payload = data[i + 8 : i + 8 + length]
            return payload[0], payload[1]
        if kind == b"IDAT":
            return None
        i += 12 + length
    return None


#: sRGB linear-light from Display-P3 linear-light and from BT.2020
#: linear-light: each is (709 primaries from XYZ) @ (XYZ from the source
#: primaries), both D65, no adaptation needed. The rows sum to 1, so grey
#: stays grey. Spelled out as data rather than derived at runtime because
#: ImageMagick's own `DisplayP3` conversion was measured 11.9/255 away from
#: this matrix on a corpus image — whatever it does, it is not this — and a
#: matrix that lives here can be checked against the derivation by a probe.
_P3_TO_709 = ("1.22494019,-0.22494018,0.00000002,"
              "-0.04205697,1.04205695,-0.00000001,"
              "-0.01963755,-0.07863605,1.09827360")
_2020_TO_709 = ("1.66049101,-0.58764115,-0.07284985,"
                "-0.12455048,1.13289990,-0.00834942,"
                "-0.01815076,-0.10057890,1.11872966")

#: PQ code values to displayed brightness — extended Reinhard over reference
#: white 203 to the 10000-nit PQ endpoint — as a 4096-entry 16-bit curve
#: `bench/pq_lut.py` generates, and whose docstring is the policy. Committed
#: rather than built at import because a generated file can be byte-compared
#: against its generator, and a silently different curve cannot.
PQ_LUT = Path(__file__).resolve().parent / "pq10000.png"


def cicp_srgb_args(cicp: tuple[int, int] | None) -> list[str] | None:
    """ImageMagick arguments rendering CICP-signalled code values to sRGB.

    `None` when there is nothing to do — no signalling, or signalling that
    already means sRGB. BT.709 primaries are sRGB's primaries and transfer 13
    is sRGB's transfer, so `1/13` converts to nothing; `2/*` is explicitly
    "unspecified", and grading it as sRGB is the only defensible reading.
    Combinations this cannot faithfully render (HLG, for one) also return
    `None`: both sides of every comparison get the identical treatment, so an
    unconverted pair stays self-consistent — the exact behaviour every CICP
    image had before the material ones were measured and fixed.

    The two conversions it does know are the corpus's two material classes:

      * Display-P3 (`12/13`): decode the sRGB transfer to linear, one 3×3 into
        709 primaries, clamp what P3 can say and sRGB cannot, re-encode.
      * PQ (`9/16` and, for single-channel images, `1/16`): the committed
        `PQ_LUT` maps PQ code to displayed brightness — the sRGB assumption
        read those code values as *display* brightness, grading a 75 that
        displays around 60 — then the primaries matrix where the signalling
        says BT.2020. Under 709 primaries the matrix is identity and is
        skipped, not approximated.

    `-clamp` is load-bearing: the matrices emit negative linear light for
    colours outside the destination gamut, and Q16-HDRI faithfully keeps
    negatives for the sRGB re-encode to mangle. The lookup and the clamp are
    pinned to the colour channels so an alpha channel can never ride through
    the tone curve, and the interpolation is pinned rather than inherited.
    `-set colorspace RGB` before `-colorspace sRGB` is the OETF applied to
    linear values — measured against the exact arithmetic at half a code
    value on P3 and 0.06/255 on PQ, which is output quantisation, not
    disagreement.
    """
    if cicp is None:
        return None
    primaries, transfer = cicp
    if (primaries, transfer) == (12, 13):
        return ["-set", "colorspace", "sRGB", "-colorspace", "RGB",
                "-color-matrix", _P3_TO_709,
                "-channel", "RGB", "-clamp", "+channel",
                "-set", "colorspace", "RGB", "-colorspace", "sRGB"]
    if transfer == 16 and primaries in (9, 1):
        matrix = (["-color-matrix", _2020_TO_709] if primaries == 9 else [])
        return ["-interpolate", "Bilinear", str(PQ_LUT),
                "-channel", "RGB", "-clut", "+channel", *matrix,
                "-channel", "RGB", "-clamp", "+channel",
                "-set", "colorspace", "RGB", "-colorspace", "sRGB"]
    return None


def png_icc(data: bytes) -> bytes | None:
    """The ICC profile of a PNG, decompressed out of its `iCCP` chunk.

    This is how the profile of *every* non-JPEG input is read, because the
    reference PNG is written by the same decoder that defines what the file
    means — libavif for an AVIF, ImageMagick for a WebP — and each of them
    carries the profile across faithfully. Asking a second library to re-open
    the original container instead is a second thing that can be wrong, and was:
    it had no AVIF support here, so it reported no profile on all six AVIFs in
    the corpus that have one and forja re-encoded them without.
    """
    i = 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8]
        if kind == b"iCCP":
            payload = data[i + 8 : i + 8 + length]
            name_end = payload.find(b"\x00")
            if name_end == -1:
                return None
            try:
                import zlib

                return zlib.decompress(payload[name_end + 2 :]) or None
            except zlib.error:
                return None
        if kind == b"IDAT":
            return None
        i += 12 + length
    return None


def png_colour_chunks(data: bytes) -> bytes:
    """The raw colour-describing chunks of a PNG, in their original order."""
    out = bytearray()
    i = 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8].decode("latin1", "replace")
        if kind in RENDERING_CHUNKS:
            out += data[i : i + 12 + length]
        if kind == "IDAT":
            break
        i += 12 + length
    return bytes(out)


def webp_icc(data: bytes) -> bytes | None:
    """The ICC profile out of a WebP's `ICCP` chunk, if it has one.

    Needed because `dwebp` is the one decoder here that does not carry the
    profile into the PNG it writes, so a colour-managed WebP would otherwise
    arrive at the metric with nothing to say what its code values mean — and
    look exactly like a file that had nothing to say.
    """
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    at, end = 12, min(len(data), 8 + int.from_bytes(data[4:8], "little"))
    while at + 8 <= end:
        size = int.from_bytes(data[at + 4 : at + 8], "little")
        if data[at : at + 4] == b"ICCP":
            return data[at + 8 : at + 8 + size] or None
        at += 8 + size + (size & 1)
    return None


def webp_vp8l(data: bytes) -> bool:
    """Whether a WebP's pixels are coded losslessly — a `VP8L` bitstream,
    bare or as a chunk inside the extended `VP8X` container."""
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return False
    at, end = 12, min(len(data), 8 + int.from_bytes(data[4:8], "little"))
    while at + 8 <= end:
        if data[at : at + 4] == b"VP8L":
            return True
        size = int.from_bytes(data[at + 4 : at + 8], "little")
        at += 8 + size + (size & 1)
    return False


def webp_animated(data: bytes) -> bool:
    """Whether a WebP is an animation: the `VP8X` animation flag, or an
    `ANIM`/`ANMF` chunk at a real chunk boundary. Any of the three answers
    yes — a flag and its chunks disagreeing is not a file to rewrite either.
    Walked as chunks, never searched as bytes: the four letters of `ANIM`
    occur happily inside an ICC profile."""
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return False
    at, end = 12, min(len(data), 8 + int.from_bytes(data[4:8], "little"))
    while at + 8 <= end:
        kind = data[at : at + 4]
        size = int.from_bytes(data[at + 4 : at + 8], "little")
        if kind in (b"ANIM", b"ANMF"):
            return True
        if kind == b"VP8X" and size >= 1 and data[at + 8] & 0x02:
            return True
        at += 8 + size + (size & 1)
    return False


def png_insert_chunks(data: bytes, chunks: bytes) -> bytes:
    """Put colour chunks back, ahead of PLTE and IDAT as the spec requires."""
    if not chunks:
        return data
    present = set()
    i = 8
    anchor = len(data)
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8].decode("latin1", "replace")
        if kind in RENDERING_CHUNKS:
            present.add(kind)
        if kind in ("PLTE", "IDAT"):
            anchor = min(anchor, i)
            if kind == "IDAT":
                break
        i += 12 + length

    keep = bytearray()
    j = 0
    while j + 8 <= len(chunks):
        length = int.from_bytes(chunks[j : j + 4], "big")
        kind = chunks[j + 4 : j + 8].decode("latin1", "replace")
        if kind not in present:
            keep += chunks[j : j + 12 + length]
        j += 12 + length
    return data[:anchor] + bytes(keep) + data[anchor:]


# --- the source itself ----------------------------------------------------


@dataclass
class Source:
    data: bytes
    data_path: Path  # the file as given; some tools must read it directly
    fmt: str
    width: int
    height: int
    has_alpha: bool
    depth: int
    icc: bytes | None
    exif: bytes | None
    orientation: int
    subsampling: str
    components: int
    is_grey: bool
    reference: Path  # canonical PNG in the source's own space: what encoders read
    display: Path    # the same pixels rendered to sRGB: what the metric grades
    transforms: dict = field(default_factory=dict)  # AVIF irot/imir/clap
    colour_chunks: bytes = b""          # PNG: iCCP/sRGB/gAMA/cHRM to carry over
    cicp: tuple[int, int, int] | None = None   # AVIF: colour signalling
    full_range: bool = True
    #: The APNG playback signature, `png_playback`'s value. None for a still
    #: image — which is every non-PNG here, because an animated WebP or AVIF
    #: never becomes a Source at all. When set, only codecs that carry
    #: animation run, and the search holds every candidate to this signature.
    playback: bytes | None = None

    @property
    def pixels(self) -> int:
        return self.width * self.height

    @property
    def bytes_per_pixel(self) -> float:
        return len(self.data) / max(1, self.pixels)

    @property
    def is_cmyk(self) -> bool:
        return self.fmt == "jpeg" and self.components == 4


def _identify(path: Path) -> dict:
    # `%[channels]` expands to something like "srgb  3.0" — two whitespace
    # separated tokens — so the fields need an explicit delimiter between them.
    out = subprocess.run(
        ["magick", "identify", "-quiet", "-format",
         "%w|%h|%[bit-depth]|%[channels]|%[type]", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.split("|")
    # The colourspace token carries alpha as a trailing "a" — srgba, graya —
    # so it has to be tested as a token. Searching the whole string for "a"
    # finds the one in "gray" and invents an alpha channel for every
    # greyscale image.
    space = out[3].split()[0].strip().lower() if out[3].split() else "srgb"
    return {"w": int(out[0]), "h": int(out[1]), "depth": int(out[2] or 8),
            "channels": out[3], "type": out[4], "alpha": space.endswith("a")}


def display_reference(decoded: Path, workdir: Path) -> Path | None:
    """The reference as a viewer would see it: converted through its own profile.

    `None` when the decode carries no profile — which is most images — so
    nothing downstream pays for colour management it does not need, and their
    numbers are exactly the numbers they always were.

    Takes the profile off the decode rather than being handed one, for the same
    reason `png_icc` does: the decoder that renders the file is the one that
    says what colour it is in. Handing it `Source.icc` instead would assign a
    CMYK profile to the RGB pixels ImageMagick had already rendered a YCCK JPEG
    into — a profile describing a different number of channels than the image
    has, which is not a worse comparison but a meaningless one.

    An image we cannot render into the comparison space is one we cannot check
    we did no harm to, so this raises rather than quietly comparing wide-gamut
    code values as though they were sRGB.

    A PNG can describe its colour without a profile, through `gAMA` and `cHRM`,
    and those are not honoured here — nor by the judge, so `report.agreement`
    cannot see the difference and this is worth having counted rather than
    assumed. Of the corpus's 28 PNGs, nine describe colour without an ICC and
    six of those carry an explicit `sRGB` chunk saying they are already in the
    comparison space. Two more carry only `sBIT`, which is precision and not
    colour. That leaves one image, with a bare `gAMA` and no primaries.

    `cICP` *is* honoured, because it was measured to matter: twelve AVIFs
    signal Display-P3 or PQ through it with no profile at all, and grading
    their code values as sRGB read up to a point high on P3 and ten on PQ —
    the same optimistic direction as the 11.89-point stored-space error, for
    the same reason. The profile branch keeps precedence: no corpus image
    carries both, and a profile is the more explicit statement.
    """
    data = decoded.read_bytes()
    out = workdir / "display.png"
    if png_icc(data) is None:
        cicp = cicp_srgb_args(png_cicp(data))
        if cicp is None:
            return None
        # `-strip` for the same reason as below: what comes out is sRGB, and
        # the `cICP` chunk left behind would claim otherwise — to the one PNG
        # reader here (libjxl's) that refuses the chunk outright.
        r = subprocess.run(["magick", str(decoded), "-quiet",
                            *cicp, "-strip", str(out)], capture_output=True)
        if r.returncode != 0 or not out.exists():
            raise Undecodable(f"cannot render the signalled CICP: {r.stderr[:160]!r}")
        return out
    if not SRGB.exists():
        raise Undecodable(f"no sRGB profile at {SRGB}; cannot render a profiled image")
    # `-strip` after the conversion, never instead of it: what comes out *is*
    # sRGB, so the tag is redundant — and an RGB-class profile left on a
    # greyscale PNG is a file libpng refuses to open at all, which is how a
    # single-channel source found this.
    r = subprocess.run(["magick", str(decoded), "-quiet",
                        "-profile", str(SRGB), "-strip", str(out)],
                       capture_output=True)
    if r.returncode != 0 or not out.exists():
        raise Undecodable(f"cannot render through the embedded profile: {r.stderr[:160]!r}")
    return out


def load(path: str | Path, workdir: Path) -> Source:
    """Read an image and decode it once into the form everything else uses."""
    path = Path(path)
    data = path.read_bytes()
    fmt = sniff(data)
    if fmt is None:
        raise ValueError(f"{path}: not a PNG, JPEG, WebP or AVIF")

    workdir.mkdir(parents=True, exist_ok=True)
    reference = workdir / "reference.png"

    # An animation is not a harder image, it is a different thing: every
    # decoder and encoder here handles exactly one frame, so past this point a
    # sequence would quietly become its first frame — and the metric, grading
    # that frame, would approve. A PNG animation is the one kind something
    # here can faithfully rewrite, so it loads, carrying its playback.
    if fmt == "webp" and webp_animated(data):
        raise Undecodable("animated WebP; not rewritten")
    if fmt == "avif" and avif_animated(data):
        raise Undecodable("animated AVIF sequence; not rewritten")
    playback = png_playback(data) if fmt == "png" else None
    # Nothing here decodes more than eight bits of JPEG, and the frame header
    # says so before any decoder is asked: refused here, the file passes
    # through with its reason; refused by the decoder, it is a stack trace.
    frame = jpeg_frame(data) if fmt == "jpeg" else None
    if frame is not None and frame[2] > 8:
        raise Undecodable(f"{frame[2]}-bit JPEG; not rewritten")

    if fmt == "avif":
        # ImageMagick has no AVIF delegate here; libavif's own decoder is also
        # the one that defines what the file means.
        r = subprocess.run(
            ["avifdec", "--png-compress", "1", "-j", "1", str(path), str(reference)],
            capture_output=True,
        )
        if r.returncode != 0 or not reference.exists():
            # Some AVIFs have no faithful RGB rendering at all (BT.2020
            # constant-luminance, for one). We will not guess at what they look
            # like; such a file is passed through untouched.
            raise Undecodable(f"{path.name}: libavif cannot render this to RGB")
    elif fmt == "png":
        reference.write_bytes(data)
    else:
        subprocess.run(["magick", str(path), "-quiet", str(reference)],
                       capture_output=True, check=True)

    decoded = reference.read_bytes()
    info = _identify(reference)
    # Built before the strip, while the decode still carries the profile that
    # says what its code values mean.
    display = display_reference(reference, workdir) or reference
    reference.write_bytes(strip_png_chunks(decoded))
    exif = None
    orientation, subsampling, components = 1, "", 3

    # JPEG keeps its profile in a marker segment that survives no decode, so it
    # is read from the container. Everything else is read from the decode, which
    # is both simpler and more truthful: the decoder that renders the file is
    # the one that says what colour it is in.
    icc = png_icc(decoded)
    if fmt == "jpeg":
        icc = jpeg_icc(data)
        exif = jpeg_exif(data)
        orientation = jpeg_orientation(data)
        components, subsampling, _ = frame

    described = _avif_describe(path) if fmt == "avif" else ""
    transforms = _parse_transforms(described) if fmt == "avif" else {}
    if transforms:
        # The metric grades what a viewer sees, and a viewer sees the clean
        # aperture in its rendered orientation. The reference stays the full
        # stored frame — that is what gets re-encoded, with the boxes carried
        # forward — but the display side is cut and turned exactly as the
        # judge cuts and turns it. `metric._viewable` does the same to every
        # candidate, off the candidate's own boxes, so a codec that dropped
        # them shows up as a geometry mismatch instead of a wrong score.
        display = display_geometry(display, transforms, workdir,
                                   "display_geometry.png")
    colour_chunks = png_colour_chunks(data) if fmt == "png" else b""
    cicp, full_range = (_parse_colour(described) if fmt == "avif" else (None, True))

    return Source(
        transforms=transforms, colour_chunks=colour_chunks,
        cicp=cicp, full_range=full_range, playback=playback,
        data=data, data_path=path, fmt=fmt, width=info["w"], height=info["h"],
        has_alpha=info["alpha"], depth=info["depth"],
        is_grey=info["type"].lower().startswith("grayscale")
                or info["type"].lower().startswith("bilevel"),
        icc=icc, exif=exif, orientation=orientation,
        subsampling=subsampling, components=components,
        reference=reference,
        display=display,
    )
