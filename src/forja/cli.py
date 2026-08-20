"""forja on the command line: image bytes in, smaller image bytes out.

A thin skin over `forja.compress` and nothing more — no flags the core has no
use for, because the core has exactly one decision and makes it itself. Input
is a path or stdin, output is `-o` or stdout, and a one-line receipt goes to
stderr where it cannot contaminate the bytes.

The other skins (`forja.api`, `forja.mcp`) borrow the receipt and the binary
check from here, so that what forja needs and how it answers are each written
once.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from .search import Result, best

#: Every binary the search may shell out to, checked up front and all at once.
#: This has to be loud because the search itself never is: a failed encode is
#: indistinguishable from a candidate that lost, so a missing encoder would not
#: crash — it would quietly ship worse results — and a missing metric would
#: fail every lossy candidate and ship the input back untouched. Both are
#: silent plausible output, which is the one failure this tool does not permit.
BINARIES = ("magick", "cjpegli", "mozcjpeg", "mozjpegtran", "cwebp", "dwebp",
            "avifenc", "avifdec", "oxipng", "pngquant", "ect", "ssimulacra2")


def missing() -> list[str]:
    """Every name in BINARIES not on PATH, in declaration order."""
    return [name for name in BINARIES if shutil.which(name) is None]


def receipt(result: Result) -> str:
    """One line saying what happened — for eyes, never for the bytes."""
    if result.changed:
        return (f"{result.original_size} -> {result.size} bytes "
                f"({result.ratio:.1%}) · {result.codec} · "
                f"quality {result.quality:.1f}")
    return f"{result.size} bytes, unchanged ({result.note})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="forja",
        description="Compress an image: same format in, same format out, "
                    "smaller, and the loss is not worth noticing.")
    parser.add_argument("image", nargs="?",
                        help="input image (PNG, JPEG, WebP or AVIF); "
                             "stdin when omitted")
    parser.add_argument("-o", "--output", metavar="OUT",
                        help="where to write the result; stdout when omitted")
    args = parser.parse_args(argv)

    absent = missing()
    if absent:
        print(f"forja: missing encoder binaries: {', '.join(absent)}\n"
              "forja: install them, or run the docker image, which carries "
              "them all", file=sys.stderr)
        return 2

    if args.image:
        try:
            data = Path(args.image).read_bytes()
        except OSError as exc:
            print(f"forja: cannot read {args.image}: {exc.strerror}",
                  file=sys.stderr)
            return 1
    elif sys.stdin.isatty():
        parser.error("no input: name an image or pipe one in")
    else:
        data = sys.stdin.buffer.read()

    if not data:
        print("forja: the input is empty", file=sys.stderr)
        return 1
    if args.output is None and sys.stdout.isatty():
        print("forja: refusing to write image bytes to a terminal; "
              "pass -o or redirect stdout", file=sys.stderr)
        return 2

    result = best(data)

    if args.output is None:
        sys.stdout.buffer.write(result.data)
        sys.stdout.buffer.flush()
    else:
        try:
            Path(args.output).write_bytes(result.data)
        except OSError as exc:
            print(f"forja: cannot write {args.output}: {exc.strerror}",
                  file=sys.stderr)
            return 1

    print(f"forja: {receipt(result)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
