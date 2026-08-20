# forja

`forja.compress(bytes) -> bytes`. Same format in, same format out — smaller,
and the loss is not worth noticing.

Give it a PNG, JPEG, WebP or AVIF. It searches real encoders — mozjpeg,
cjpegli, libwebp, aom, oxipng, pngquant — for the smallest bytes that still
clear a fixed quality floor, judged by SSIMULACRA 2 through a colour-managed
pipeline. No quality knobs, nothing to tune. The result is never larger and
never below the floor, and when nothing wins the image comes back untouched.
It runs entirely on your machine; no image leaves it.

![one image, forged](docs/assets/single.png)

![a batch on the bench](docs/assets/bench.png)

These screenshots are forja's own work: 158 KB and 156 KB of PNG, shipped
above at 6 KB and 36 KB.

## The receipt

149 images; [tinify](https://tinypng.com)'s output and forja's judged by
the same colour-managed SSIMULACRA 2:

|                              |        forja |     tinify |
| ---------------------------- | -----------: | ---------: |
| corpus shipped at            |    **28.1%** |      30.2% |
| median quality               |     **75.3** |       74.6 |
| shipped below the floor (75) | **0** of 149 |  76 of 145 |

The four tinify outputs missing from its count could not be judged at
all: three came back with mismatched geometry, one undecodable. At
matched quality, forja's files are **87.7%** of tinify's bytes (median
image 91.0%).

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
while; it happens once.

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
