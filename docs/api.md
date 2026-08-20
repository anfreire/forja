# The HTTP API

One capability, two grips on it: `POST /` for the whole answer in one
breath, `POST /jobs` for a job the wire cannot kill.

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

## POST /jobs

The same image, answered at once with a job instead of held on the wire —
because a search runs for minutes and a socket does not owe anyone minutes
of silence:

```sh
curl --data-binary @photo.jpg http://localhost:8000/jobs
# {"job": "…", "status": "/jobs/…", "events": "/jobs/…/events", "result": "/jobs/…/result"}
```

A job answers at three addresses, and a dropped connection costs the
reconnect and nothing else:

| address              | answering                                          |
| -------------------- | -------------------------------------------------- |
| `/jobs/<id>`         | a JSON snapshot: state, probes paid, best so far   |
| `/jobs/<id>/events`  | the same snapshot as server-sent events, streamed  |
| `/jobs/<id>/result`  | the best bytes proven so far — or the settled answer |

`result` carries the usual `Forja-*` receipt plus `Forja-State`: `forging`
means the search is still running and these are the smallest bytes proven
so far — fully judged, floor-clearing, never larger than the input — and
`settled` means the search is done. `204` means nothing smaller has been
proven yet. `DELETE /jobs/<id>` stops the search and forgets the job;
fetching the result and then deleting is how "take it now" is spelled.

Jobs queue for free — the body waits on disk, not on a thread — so there
is no `503` here until the bench itself is full. A settled answer waits an
hour to be collected, then the sweep reclaims it.

## GET /

Discovery, not configuration — what a client needs to pace itself:

```json
{"forja": "0.2.1", "jobs": 2, "byte_line": 67108864, "pixel_line": 64000000,
 "doors": ["/", "/jobs"]}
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

A search takes minutes on a real photo (the corpus's slowest measured
search: 3285 s). `POST /` sends nothing until it is done — direct requests
are not time-limited; through the composed web proxy the line is two
hours. A job owes the wire nothing: watch it, leave, come back.
