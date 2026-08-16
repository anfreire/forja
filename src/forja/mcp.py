"""forja over MCP: the same single capability, offered to an agent.

The tool takes a path rather than the bytes: a tool call's arguments travel
through the model's context, and megabytes of base64 copied faithfully in
both directions is the opposite of compression. An agent holding an image
holds a path to it.

It compresses in place unless `output` says otherwise, and in place is safe:
the input is one of the search's own candidates, so the result is never
larger and never below the quality floor — overwriting is at worst a no-op.

Run in docker, the server sees the container's filesystem, not the host's:
hand it the working directory as a volume and speak its paths —
`docker run -i --rm -v "$PWD":/work forja-api forja-mcp` makes
`/work/photo.png` mean `./photo.png`. Without a volume there is nothing for
a path to reach.

`FORJA_JOBS` (default 2) bounds how many compressions run at once across
tool calls — the same bound the HTTP door keeps, for the same reason: each
image in flight holds working memory at the metric's ~180 bytes per pixel.
An agent fanning out calls waits its turn instead of multiplying gigabyte
working sets.

The transport is stdio unless `--http` asks for the network form on
0.0.0.0:8000 (endpoint `/mcp`), which is how the composed stack runs it. The
SDK is the one Python dependency in the product, so it stays an opt-in
extra: `pip install 'forja[mcp]'`.
"""

from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

from .api import jobs
from .cli import missing, receipt
from .search import best


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="forja-mcp",
        description="Serve forja's one capability to MCP clients.")
    parser.add_argument("--http", action="store_true",
                        help="listen on 0.0.0.0:8000 instead of stdio")
    args = parser.parse_args(argv)

    absent = missing()
    if absent:
        print(f"forja: missing encoder binaries: {', '.join(absent)}\n"
              "forja: refusing to serve — every image would pass through "
              "untouched; run the docker image, which carries them all",
              file=sys.stderr)
        return 2
    try:
        from mcp.server import MCPServer
    except ImportError:
        print("forja: the MCP server needs its one dependency: "
              "pip install 'forja[mcp]'", file=sys.stderr)
        return 2

    throttle = threading.BoundedSemaphore(jobs())
    server = MCPServer("forja")

    @server.tool()
    def compress(path: str, output: str | None = None) -> str:
        """Compress an image file in place: same format in, same format out,
        smaller, and the loss is not worth noticing. PNG, JPEG, WebP or AVIF.
        The result is never larger and never visibly worse, so overwriting is
        safe; pass `output` to write somewhere else instead. Returns a
        one-line receipt of what happened."""
        data = Path(path).read_bytes()
        with throttle:
            result = best(data)
        Path(output or path).write_bytes(result.data)
        return receipt(result)

    if args.http:
        server.run(transport="streamable-http", host="0.0.0.0", port=8000)
    else:
        server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
