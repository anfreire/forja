# The HTTP API

One endpoint, because the tool has one capability.

## POST /

The request body is the image (PNG, JPEG, WebP, AVIF — up to 64 MiB and 64
megapixels); the response body is the answer, in the same format, never
larger. The receipt travels in headers, where it cannot contaminate the
bytes:

| header          | when                | carrying                          |
| --------------- | ------------------- | --------------------------------- |
| `Forja-Codec`   | always              | what won, or `unchanged`          |
| `Forja-Quality` | when re-encoded     | delivered SSIMULACRA 2 score      |
| `Forja-Note`    | when unchanged      | why, when the reason deserves it  |

```sh
curl --data-binary @photo.jpg -o smaller.jpg -D - http://localhost:8000/
```

Errors are one plain line of text. The lines are fixed, not knobs — past
either, the answer is `413` and the CLI, which has no lines. When every
slot is busy the answer is `503` with `Retry-After`: nothing waits holding
a thread and a body.

## GET /

Discovery, not configuration — what a client needs to pace itself:

```json
{"forja": "0.1.0", "jobs": 2, "byte_line": 67108864, "pixel_line": 64000000}
```

## Batch is parallelism

There is no batch endpoint; independent requests compose, retry
independently, and carry their own receipts. `curl --retry` already honors
the busy answer:

```sh
ls *.jpg | xargs -P 8 -I {} \
  curl --silent --retry 20 --retry-max-time 7200 \
       --data-binary @{} -o smaller/{} http://localhost:8000/
```

Fan out as wide as you like — the server admits `FORJA_JOBS` at a time and
turns the rest away politely.

## Time

The API sends nothing until the search is done, and a real photo takes
minutes (the corpus's slowest measured search: 3285 s). Direct requests
are not time-limited; through the composed web proxy the line is two
hours.
