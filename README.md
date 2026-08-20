# forja

`forja.compress(bytes) -> bytes`. Same format in, same format out — smaller,
and the loss is not worth noticing.

Give it a PNG, JPEG, WebP or AVIF. It searches real encoders — mozjpeg,
cjpegli, libwebp, aom, oxipng, pngquant, ect — for the smallest bytes that
still clear a fixed quality floor, judged by SSIMULACRA 2 through a
colour-managed pipeline. No quality knobs, nothing to tune. The result is
never larger and never below the floor, and when nothing wins the image
comes back untouched — an animation it cannot rewrite faithfully says so
and comes back whole. It runs entirely on your machine; no image leaves it.

![one image, forged](docs/assets/single.png)

![a batch on the bench](docs/assets/bench.png)

These screenshots are forja's own work: 158 KB and 156 KB of PNG, shipped
above at 6 KB and 36 KB.

## The receipt

437 images, 541.54 MB; [tinify](https://tinypng.com)'s output and forja's
judged by the same colour-managed SSIMULACRA 2, against the same original:

|                              |        forja |      tinify |
| ---------------------------- | -----------: | ----------: |
| corpus shipped at            |    **26.0%** |       28.4% |
| median quality               |     **75.4** |        75.2 |
| shipped below the floor (75) | **0** of 409 | 196 of 396 |

140.74 MB against their 153.67 MB. Half of what tinify ships here is below
the floor forja keeps; forja is under it on nothing.

Two images are excluded from both sides — libavif renders neither to RGB, so
neither tool can be judged on them. 39 more of tinify's outputs cannot be
judged at all, almost every one under 8×8, which SSIMULACRA 2 refuses; they
stay in the byte totals and out of the quality rows.

Measured on the image this release tags, with the search's own score and an
independent judge agreeing on 392 of 392 files at a median of +0.000. The
run, its harness and its receipts are in [`runs/v0.2.1-board/`](runs/v0.2.1-board/).

## Try it

```
docker compose --profile web up
```

Open http://localhost:8080 and drop images — each comes back smaller, with
the receipt. The search is exhaustive and a real photo takes minutes, so
the bench shows the work as it happens — every probe paid, the best result
proven so far — and that best is yours to take at any moment, fully judged
and above the floor. Close the tab, sleep the laptop, lose the Wi-Fi: the
forge keeps working, and the page picks its jobs back up when you return.
The first build compiles every encoder from pinned source and takes a
while; it happens once. `docker compose pull` skips it entirely from a
release, fetching the images CI published after they proved they still
compress.

The other doors, each opt-in:

```
docker compose --profile api up                       # HTTP — POST an image to :8000/
docker compose --profile mcp up                       # MCP over HTTP at :8001/mcp
docker compose run --rm -T core < in.jpg > out.jpg    # the CLI, one shot
```

## Config

No setting changes any result by a byte — what you govern is how much of
the machine the forge may hold: `FORJA_JOBS` (searches at once — the RAM
lever), `FORJA_CPUS`, `FORJA_BIND`. The measured reasoning is in
[docs/config.md](docs/config.md).

<details>
<summary>the short version</summary>

Each image in flight costs ~180 bytes of RAM per pixel (a 12-megapixel
photo peaks near 2.2 GB), so budget `FORJA_JOBS × your biggest images`
against your RAM. `FORJA_CPUS` caps CPU. Ports bind to loopback until
`FORJA_BIND` says otherwise. There is no RAM-cap knob and no GPU knob, for
measured reasons the doc states plainly.

</details>

## API

POST the image to `/`, the smaller image comes back, the receipt rides in
`Forja-*` headers. POST it to `/jobs` instead and the answer survives the
wire: watch the search, take the best so far, or come back for the settled
result. Batch is parallelism, not a second endpoint. The contract is one
page: [docs/api.md](docs/api.md).

<details>
<summary>the short version</summary>

```sh
curl --data-binary @photo.jpg -o smaller.jpg -D - http://localhost:8000/

ls *.jpg | xargs -P 8 -I {} \
  curl -s --retry 20 --retry-max-time 7200 \
       --data-binary @{} -o smaller/{} http://localhost:8000/
```

`GET /` describes the server; over the 64 MiB or 64-megapixel line the
answer is `413` and the CLI; when every slot is busy, `503 Retry-After`.

</details>

## MCP

One tool, `compress(path, output?)`, so an agent hands over a path instead
of pushing megabytes through its context. One served door carries a whole
fleet of agents — or several people pointed at one host. Both transports
and the path rules: [docs/mcp.md](docs/mcp.md).

<details>
<summary>the short version</summary>

```sh
docker compose --profile mcp up      # http://localhost:8001/mcp
```

```json
{ "mcpServers": { "forja": { "url": "http://localhost:8001/mcp" } } }
```

The server works on its own files: `compress("/work/photo.png")` means
`$FORJA_WORK/photo.png` on the host (default: the compose directory).
Clients that run their own get the stdio form; agents with no shared
files at all get the API, where the bytes travel instead.

</details>

---

More quality *and* less size, or it does not count — the doctrine is
[docs/FORGE.md](docs/FORGE.md), and every number above traces to a measured
result in the project archive.
