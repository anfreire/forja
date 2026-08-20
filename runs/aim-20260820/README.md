# The aim question, answered: no competitor-free rule reaches it

Replayed over the archive's cached rung sweep — 14,672 measured encodings
across 148 of the 149 corpus images — against what v0.2.0 actually shipped.

    python3 aim.py

Nothing is encoded here. A policy is a function from one image's measured
points to the point it would ship, so the shape of the choice is the only
thing that differs between rows. `aim.py` reads
`.forja/corpus/results/sweep.jsonl` and `../v0.2.0-149/run149.jsonl` and
writes nothing.

## The instrument

Replayed floor-only against what the shipped build emitted, 139 images:
byte-and-score exact on 73, median 1.0000x bytes and +0.000 quality, p90
1.099x and +1.93. The spread is `refine`, which the sweep predates — it
lands between rungs, so the replay reads slightly bigger and slightly
better than what ships. The bias has one sign and it is the conservative
one for every question below.

One trap paid for here. An early version of this file picked with `min()`
over plain tuples, which breaks a byte tie toward the *lower* quality
candidate — the opposite of `search._chosen`, which prefers the pixel-exact
codec at equal bytes. It manufactured three free wins that do not exist. The
pick key is now `(bytes, not exact, registry order)`, the product's own.

## The decomposition

Of 143 judged images, what an oracle that could see tinify would reach
picking only from rungs our encoders already measured:

| | images | |
| --- | ---: | --- |
| meets the bar at or above the floor | 88 | 62% |
| meets it only by shipping under 75 | 39 | 27% |
| no measured rung meets it at all | 16 | 11% |

The shipped build takes 51 of the 88. The other **37 are aim**: our own
encoders hold a winning answer and the search does not pick it. Closing one
costs a median 1.209x its bytes (p25 1.148x, p75 1.280x) at a median shipped
quality of 82.55. Only 1 of the 37 is free at ≤1.02x; 7 are cheap at ≤1.10x;
12 cost more than 1.25x.

## Why no rule gets them

Every policy that spends bytes on quality spends them on every image,
including the 46 where we are already the bigger one. Measured, the two
failure classes trade about one for one:

| policy | corpus | median q | on the bar |
| --- | ---: | ---: | ---: |
| floor 75 (today) | 29.63% | 76.03 | **51**/143 |
| uniform floor 78 | 33.02% | 78.85 | 36/143 |
| uniform floor 82 | 39.74% | 82.90 | 30/143 |
| best quality within +5% bytes | 30.06% | 76.77 | 47/143 |
| best quality within +20% bytes | 32.96% | 79.68 | 43/143 |
| knee, climb while cheap, 0.012 | 29.66% | 76.16 | 53/143 |
| knee 0.036 | 30.68% | 76.31 | 54/143 |

The best of them, `knee 0.036`, buys three images and pushes the corpus from
29.63% to 30.68% — from under tinify's 30.2% to over it. That is not a trade
worth taking.

The reason it cannot be tuned out: **the image's own frontier carries no
information about where the rival lands.** Eight competitor-free features,
143 images, r² against tinify's delivered SSIMULACRA 2 and against the gap a
climb rule would have to guess:

| feature | r² vs their quality | r² vs the gap |
| --- | ---: | ---: |
| marginal price at the floor | 0.000 | 0.001 |
| price of the 75→85 span | 0.003 | 0.004 |
| our bytes / source bytes | 0.025 | 0.001 |
| log source bytes | 0.045 | 0.010 |
| quality of our cheapest rung | 0.007 | 0.024 |
| ceiling our rungs reach | 0.056 | 0.023 |
| rungs clearing the floor | 0.002 | 0.002 |
| an intact rung exists | 0.099 | 0.052 |

The marginal price at the floor is the feature a knee rule reads, and it is
the worst of the eight. Asked to separate the images that want a climb from
the ones that want to hold — 43 and 42 of the 122 whose frontier defines the
feature at all — its best single threshold is right 48 of 85 times: 56%,
against 51% for guessing the larger class every time.

This is a property of the data, not a survey of rules that happened to fail.
Any rule reading only our own measurements is guessing, and the corpus says
the guess is a coin.

## The floor is already where it should be

The one constant the tool has, swept both ways against the bar:

| floor | corpus | median q | on the bar | smaller-worse | bigger-better | shipped under 75 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 70 | 24.23% | 71.12 | 46/143 | 74 | 21 | 119 |
| 73 | 27.12% | 74.12 | 49/143 | 58 | 35 | 95 |
| 74 | 28.51% | 75.04 | **52**/143 | 49 | 40 | 69 |
| **75** | **29.63%** | **76.03** | **51**/143 | 44 | 46 | **0** |
| 76 | 30.57% | 76.78 | 42/143 | 42 | 57 | 0 |
| 80 | 36.14% | 80.89 | 31/143 | 25 | 85 | 0 |

The peak is 74, one image above where the tool already stands, bought by
dropping 69 of 143 images below the quality the tool promises. Lowering the
floor does not win the 39 either: at 70 the tool takes 25 of the
bigger-better back and loses 30 smaller-worse, and the bar reads 46. The two
failure classes trade against each other on this dial exactly as they do on
every other, and 75 sits at the only setting where nothing ships degraded.

## What is left, and it is not aim

**39 images are winnable only below the floor**, and the dial above shows
that is not a route to them either — only a way to trade the other 44 away.
tinify shipped those 39 degraded (76 of their 144 outputs score under 75),
and matching a competitor at 67 means shipping at 67.

**16 images no rung of ours reaches**, listed in full by `aim.py`. These are
real capability gaps and the only honest engineering left on this scoreboard.
Four are PNG with alpha or flat regions where tinify delivers 87–97 and we
cannot get there under their bytes: `alpha_hard_binary_edges_qr_code`,
`alpha_soft_antialiased_edges`, `map_flat_regions_dense_labels`,
`tiny_medical_scan_grayscale_content`. Two are small icons. Four are images
where tinify is itself under the floor, so they belong to the 39 in spirit —
including `cmyk_ycck_four_component_with_557kb_icc`, which they ship at 17.35.

## The one rule that is a gain rather than a trade

Among the policies tested, only one moves quality without moving bytes:
prefer a pixel-exact candidate when it costs a small premium over the
cheapest floor-clearing one. `_chosen` already does this at *equal* bytes;
extending "equal" to "+5%" costs **1.00017x the corpus bytes** and ships two
more images intact instead of damaged, one of which flips to a win
(`png/palette_indexed_8bit_pixel_art`, 141,630@89.34 today against
146,821@100.00 available, with tinify at 149,093@100.00).

It is a trade and it is priced as one. It is also two images out of 143.

## What this says to do next

Aim is settled and it is a dead end: the tool's one constant is already at
its best setting, and no rule reading only our own measurements can do
better than a coin. The scoreboard against tinify saturates near 51 of 143
for any single-aim policy this tool is allowed to contain.

The only thing that moves it is better encoders — the 16, and whatever the
437-pair board turns up that these 149 do not.
