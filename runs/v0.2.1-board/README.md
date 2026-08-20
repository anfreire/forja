# forja over the 437-pair board

The first run of this product against the full board — 437 tinify pairs,
541.54 MB, 117 PNGs. Everything before this rested on the archive's 149,
which holds 28 PNGs and whose sweep cache predates both `png/palette/smooth`
and the ECT repack. This corpus can see them.

    docker run -d --name forja-board \
      -v /mnt/Data/Projects/forja:/corpus:ro \
      -v "$PWD:/out" -v "$PWD/run149.py:/run149.py:ro" \
      -v /mnt/Data/forja-scratch:/scratch \
      -e RUN_WORKERS=4 -e TMPDIR=/scratch \
      --entrypoint /opt/forja/bin/python forja /run149.py

    python3 report149.py run149.jsonl     # the corpus receipt
    python3 bar.py       run149.jsonl     # the per-file scoreboard

`run149.py` is byte-identical to the one that measured the 149 (md5
`06efdc13a08089846d4abbb967be5715`); it takes any corpus root holding
`original/` and `tinify/`. Measured 2026-08-20 on the image built from
`cc45f48` plus the `SLACK` change, 2 h 50 m wall at 4 workers, 11.04 h of
summed clock, median 35.3 s an image.

**The control passed.** The search's own score and the independent judge
agreed on 392 of 392, median +0.000, worst +0.000.

Four workers rather than more: the per-encoder line is 900 s and the slowest
image on this board sums to 2894 s across its lanes, so heavy oversubscription
could push a single encode over the line and change which candidates exist.
Load-dependent output is not a measurement.

## The corpus

| | forja | tinify |
| --- | ---: | ---: |
| corpus shipped at | **26.0%** | 28.4% |
| bytes | 140.74 MB | 153.67 MB |
| median quality | 75.37 | 75.19 |
| below the floor (75) | **0 of 409** | 196 of 396 |

Better than the 149 read (28.1% against 30.2%). Half of everything tinify
ships on this board is under the floor forja keeps.

Two images error: `avif/missing_alpha_ispe` and
`avif/hdr_clli_mdcv_mastering_metadata` cannot be rendered to RGB by libavif,
so neither side can be judged. 39 more are unjudgeable on the rival's side,
almost all of them under 8×8, which ssimulacra2 refuses.

## The bar

Win one axis, same or better on the other. 394 judged:

| | | |
| --- | ---: | --- |
| acceptable | **117** | 29.7% |
| smaller-worse | 149 | 37.8% |
| bigger-better | 113 | 28.7% |
| dominated | 15 | 3.8% |

108 of the 113 bigger-better are the rival shipping under 75.

| fmt | n | acceptable | sw | bb | ours | theirs | median q ours/theirs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| png | 113 | 28 (25%) | **78** | 6 | 26.7% | 37.7% | 76.23 / **88.38** |
| jpg | 106 | 34 (32%) | 19 | 53 | 21.5% | 21.4% | 75.24 / 70.33 |
| webp | 81 | 7 (9%) | 39 | 31 | 41.6% | 35.6% | 75.29 / 75.65 |
| avif | 94 | 48 (51%) | 13 | 23 | 31.3% | 33.5% | 75.38 / 71.91 |

## What the board says that the 149 could not

**The two failure classes are not in opposition inside PNG.** Corpus-wide they
trade about one for one, which is what killed every aim rule
(`../aim-20260820/`). PNG is 78 smaller-worse against 6 bigger-better. The
rival ships PNG at a median 88.38 and JPEG at 70.33; forja ships both at 75.
One floor is why PNG is lost and JPEG is won.

**On 36 of those 78, our own top rung already wins.** Re-encoding each at 256
colours, flat and dithered, and judging against the same original
(`topcheck/top.jsonl`, `topcheck` in this directory):

| | |
| --- | ---: |
| our 256-colour rung beats them on both axes | **36** of 78 |
| it does not | 42 of 78 |

Taking those 36 costs a median 1.451x the bytes that shipped, at a median
quality of 87.94 against the 75.40 that shipped. Over just those images:
14.02 MB today, 20.79 MB if taken — against the 22.88 MB the rival spends on
them. Smaller *and* better, on our own measured rungs, not picked.

No ECT pass ran in that check, so its byte counts are pessimistic by the
1.3–3.9% the winner-only repack buys; that can only understate a "would have
won".

**The smooth lane works and its reach is small.** `png/palette/smooth` won 3
images of 113 and all 3 are acceptable, including the case it was built for:
`ui_screenshot_dark_ubuntu_23_10` ships **92,385 B at 88.00** against the
rival's 242,038 at 87.48 — 2.6x smaller and better, chosen at floor 75 with
no rule anywhere. That is the mechanism working exactly as intended.

It is also pinned to 256 colours: its three rungs are smoothing strength, not
colour count, so on most images `png/palette/flat` at a low colour count is
simply cheaper and wins the floor before smooth is considered. Probed at
matched colour counts on six of the images flat loses (32/64/128/256, rel=6),
smoothing moves bytes by 1–2% and quality by about as much — inert. The 3.5x
it buys on the dark UI screenshot is a property of large flat panels, not of
PNG.

So the frontier-moving mechanism is real, narrow, and already applied where it
pays. What is left on PNG is 36 images of aim and 42 of capability.
