# forja 0.2.0 over the archive's 149-image corpus

The receipt in the product README, re-measured on the shipped image so the
numbers describe the build people can pull rather than the one they were
first taken on.

    docker run --rm \
      -v /home/anfreire/Documents/Projects/forja-corpus/ImageCompression:/corpus:ro \
      -v "$PWD:/out" -v "$PWD/run149.py:/run149.py:ro" -e RUN_WORKERS=3 \
      --entrypoint /opt/forja/bin/python ghcr.io/anfreire/forja:latest /run149.py

    python3 report149.py run149.jsonl

Both sides judged by forja's own colour-managed, geometry-aware metric
against the same original, called exactly as the search calls it. The
control: the search's own score and this independent judge agreed on
143 of 143 judged files, median +0.000, worst +0.000.

Measured 2026-08-20, image built from commit 426b0c8 plus the png_pack
fix below. 3.84 h of measured time, median 53 s an image.

| | forja | tinify |
| --- | ---: | ---: |
| corpus shipped at | 28.1% | 30.2% |
| median quality | 75.34 | 74.51 |
| below the floor (75) | 0 of 149 | 76 of 144 |

Corpus source 191.93 MB; forja 53.84 MB, tinify 57.95 MB.

Five tinify outputs are unjudgeable: three AVIFs and one JPEG render at
dimensions the original does not, and `hdr_clli_mdcv_mastering_metadata`
has no faithful RGB rendering at all. forja passes that last one back
untouched, so it scores 100 by identity and stays in our count.

What this run found, beyond the numbers: `png_pack` handed ECT
`--pal_sort=120`, which timed out on three PNGs and let the `Timeout`
escape `compress`, which promises it does not raise. Measured, the flag
buys 0.1% for three times the clock, while plain `-9` is affordable at
every size the corpus holds (17.9 s at 8.8 MP, 93.9 s at 67.4 MP) and is
worth up to 5.27%. The flag is gone and a timeout can no longer escape.

The matched-quality row in the product README is **not** from this run:
it comes from the archive's sweep cache, which records every rung rather
than the shipped result, and refreshing it means re-sweeping.
