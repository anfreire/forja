"""Proof that the shipped image still compresses, run inside it.

    docker run --rm -v "$PWD/test:/test:ro" \
        --entrypoint /opt/forja/bin/python forja /test/smoke.py

Not a corpus measurement — that is hours, needs the corpus, and belongs on a
workstation. This asks the one question a build cannot: does the product still
work. It exists because it would have caught the bug it was written after — a
frame parser that grew a third return value left every JPEG coming back
unchanged, with the reason buried in a note. The build was green throughout.

So the assertions are shaped against that failure rather than against crashes:
an image that should compress must come back *changed*, because "unchanged" is
what a dead format looks like from outside. Where unchanged is the right
answer — an animation this cannot rewrite, a depth it cannot read — the note
must say so in the words the refusal actually uses.

Every input is synthesized here from ImageMagick and the encoders already in
the image, so the repository carries no binary fixtures and no image whose
licence someone would have to chase. The two refusals are made by patching a
real file in place, never by fabricating one: a byte of precision in a JPEG's
frame header, a brand in an AVIF's `ftyp`. Both keep every other byte and
offset intact, so what is being tested is a true file that declares something
the tool declines to touch.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

from forja import search, source

FLOOR = search.FLOOR
failures: list[str] = []
checks = 0


def check(ok: bool, what: str, detail: str = "") -> bool:
    global checks
    checks += 1
    if ok:
        print(f"  ok    {what}")
        return True
    failures.append(f"{what}: {detail}")
    print(f"  FAIL  {what}: {detail}")
    return False


def magick(*args: str) -> None:
    r = subprocess.run(["magick", *args], capture_output=True)
    if r.returncode != 0:
        raise SystemExit(f"fixture build failed: magick {args}: {r.stderr[:200]!r}")


def built(ok: bool, what: str) -> None:
    """A fixture has to be what it claims before it can test anything.

    Prove the instrument first: a fixture that quietly stopped being what it
    was built to be does not fail, it passes vacuously. This caught its own
    first case — ImageMagick folds two identical frames into one image, so
    the animated WebP was a still one, and the refusal it was written to
    check was never reached.
    """
    if not ok:
        raise SystemExit(f"fixture build failed: {what}")


def compresses(name: str, path: Path, fmt: str) -> None:
    """An image with room in it must come back smaller, in its own format,
    at or above the floor. This is the assertion the JPEG bug would have
    tripped: it came back unchanged and called that a success."""
    data = path.read_bytes()
    result = search.best(data)
    print(f"\n{name}: {len(data)} -> {result.size} bytes"
          f" · {result.codec} · quality {result.quality:.1f}"
          + (f" · {result.note}" if result.note else ""))
    if not check(result.changed, f"{name} compresses", f"unchanged ({result.note})"):
        return
    check(result.size < len(data), f"{name} is smaller",
          f"{result.size} >= {len(data)}")
    check(source.sniff(result.data) == fmt, f"{name} keeps its format",
          f"came back as {source.sniff(result.data)}")
    check(result.quality >= FLOOR, f"{name} clears the floor",
          f"{result.quality:.2f} < {FLOOR}")


def refuses(name: str, path: Path, expect: str) -> None:
    """A file the tool cannot faithfully rewrite comes back byte for byte,
    saying why in its own words."""
    data = path.read_bytes()
    result = search.best(data)
    print(f"\n{name}: unchanged? {not result.changed} · note {result.note!r}")
    check(not result.changed, f"{name} is refused", f"rewritten as {result.codec}")
    check(result.data == data, f"{name} comes back byte for byte", "bytes differ")
    check(expect in result.note, f"{name} says why",
          f"{result.note!r} does not mention {expect!r}")


def apng(base: Path, out: Path) -> None:
    """A two-frame APNG built from a still one: `acTL` and a leading `fcTL`
    make the existing `IDAT` the first frame, and a second frame repeats it
    through `fdAT`. Assembled here because ImageMagick delegates APNG writing
    to ffmpeg, which this image does not carry."""
    data = base.read_bytes()
    chunks, i = [], 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        chunks.append((data[i + 4 : i + 8], data[i + 8 : i + 8 + length]))
        i += 12 + length

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (len(payload).to_bytes(4, "big") + kind + payload
                + zlib.crc32(kind + payload).to_bytes(4, "big"))

    ihdr = next(payload for kind, payload in chunks if kind == b"IHDR")
    width, height = ihdr[:4], ihdr[4:8]
    idat = b"".join(payload for kind, payload in chunks if kind == b"IDAT")

    def fctl(seq: int) -> bytes:
        return chunk(b"fcTL", seq.to_bytes(4, "big") + width + height
                     + (0).to_bytes(8, "big")          # x and y offset
                     + (1).to_bytes(2, "big") + (10).to_bytes(2, "big")  # delay
                     + bytes([0, 0]))                  # dispose, blend

    out.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"acTL", (2).to_bytes(4, "big") + (0).to_bytes(4, "big"))
        + fctl(0)
        + chunk(b"IDAT", idat)
        + fctl(1)
        + chunk(b"fdAT", (2).to_bytes(4, "big") + idat)
        + chunk(b"IEND", b""))


def deepen_jpeg(path: Path, out: Path) -> None:
    """The same JPEG, its frame header declaring twelve bits a sample. One
    byte moves; nothing else in the file does."""
    data = bytearray(path.read_bytes())
    i = 2
    while i < len(data) - 1:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xD8 or marker == 0x01 or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        length = int.from_bytes(data[i + 2 : i + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            data[i + 4] = 12            # sample precision
            out.write_bytes(bytes(data))
            return
        i += 2 + length
    raise SystemExit("fixture build failed: no start-of-frame in the JPEG")


def sequence_avif(path: Path, out: Path) -> None:
    """The same AVIF, declaring the `avis` brand a sequence carries. A brand
    is four bytes wide, so one is overwritten rather than added: every later
    offset in the container stays where `iloc` says it is."""
    data = bytearray(path.read_bytes())
    size = int.from_bytes(data[:4], "big")
    for at in range(16, size, 4):            # past major brand and version
        if bytes(data[at : at + 4]) not in (b"avif", b"mif1"):
            data[at : at + 4] = b"avis"
            out.write_bytes(bytes(data))
            return
    raise SystemExit("fixture build failed: no spare brand in ftyp")


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="smoke-"))
    print(f"building fixtures in {work}")

    # Plasma rather than a gradient: a flat ramp is already near-minimal in
    # every format, and an input with no room in it cannot show that the
    # search still works. Seeded, so the same bytes are built every run.
    magick("-size", "320x240", "-seed", "7", "plasma:fractal",
           "-depth", "8", str(work / "in.png"))
    magick(str(work / "in.png"), "-quality", "98", str(work / "in.jpg"))
    magick(str(work / "in.png"), "-quality", "95", str(work / "in.webp"))
    r = subprocess.run(["avifenc", "-q", "90", "-s", "8",
                        str(work / "in.png"), str(work / "in.avif")],
                       capture_output=True)
    if r.returncode != 0:
        raise SystemExit(f"fixture build failed: avifenc: {r.stderr[:200]!r}")
    # Two different frames, or ImageMagick folds them into one still image.
    magick("-delay", "10",
           "(", "-size", "48x48", "-seed", "7", "plasma:fractal", ")",
           "(", "-size", "48x48", "-seed", "9", "plasma:fractal", ")",
           str(work / "anim.webp"))
    magick("-size", "48x48", "-seed", "7", "plasma:fractal", str(work / "small.png"))
    apng(work / "small.png", work / "anim.png")
    deepen_jpeg(work / "in.jpg", work / "deep.jpg")
    sequence_avif(work / "in.avif", work / "seq.avif")

    built(source.webp_animated((work / "anim.webp").read_bytes()),
          "the animated WebP came out still")
    built(source.avif_animated((work / "seq.avif").read_bytes()),
          "the AVIF does not declare a sequence")
    built(source.jpeg_frame((work / "deep.jpg").read_bytes())[2] == 12,
          "the JPEG does not declare twelve bits")
    built(source.png_playback((work / "anim.png").read_bytes()) is not None,
          "the APNG carries no playback")

    print("\n=== every format still compresses ===")
    compresses("png", work / "in.png", "png")
    compresses("jpeg", work / "in.jpg", "jpeg")
    compresses("webp", work / "in.webp", "webp")
    compresses("avif", work / "in.avif", "avif")

    print("\n=== what cannot be rewritten faithfully is handed back ===")
    refuses("animated webp", work / "anim.webp", "animated WebP")
    refuses("avif sequence", work / "seq.avif", "animated AVIF")
    refuses("12-bit jpeg", work / "deep.jpg", "12-bit JPEG")

    print("\n=== an animation keeps its playback ===")
    data = (work / "anim.png").read_bytes()
    result = search.best(data)
    before = source.png_playback(data)
    print(f"\napng: {len(data)} -> {result.size} bytes · {result.codec}"
          + (f" · {result.note}" if result.note else ""))
    check(before is not None, "the fixture is an animation", "no playback read")
    check(source.png_playback(result.data) == before,
          "apng keeps every frame", "playback signature changed")
    check(result.size <= len(data), "apng is never larger",
          f"{result.size} > {len(data)}")

    print("\n=== the shipped entry point answers ===")
    r = subprocess.run(["/opt/forja/bin/forja", str(work / "in.png"),
                        "-o", str(work / "cli.png")], capture_output=True)
    check(r.returncode == 0, "the CLI runs", r.stderr.decode()[:200])
    check((work / "cli.png").exists()
          and (work / "cli.png").stat().st_size < (work / "in.png").stat().st_size,
          "the CLI writes something smaller", "no smaller file written")

    print(f"\n{checks - len(failures)}/{checks} checks passed")
    for line in failures:
        print(f"  FAILED  {line}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
