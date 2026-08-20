# Runs

Every number in the README and in the source's docstrings traces to one of
these. A claim here is a number, the command that produced it, and the images
it was measured on — so the results and the harnesses live in the repository
rather than on the machine that ran them.

| | what it answers |
| --- | --- |
| [`v0.2.1-board/`](v0.2.1-board/) | the shipped receipt: 437 pairs, 541.54 MB, the whole board |
| [`v0.2.0-149/`](v0.2.0-149/) | the receipt this release replaced: the archive's 149 |
| [`aim-20260820/`](aim-20260820/) | whether any aim rule beats a fixed floor — it does not |

## What is not here

The corpora are not in this repository and are not ours to publish: 541.54 MB
of originals and their tinify pairs for the board, and the archive's own 149.
Nor is the archive's cached rung sweep, which `aim-20260820/aim.py` replays
policies over — point `FORJA_SWEEP` at a copy and it runs; without one it says
so and stops. So the `.jsonl` receipts read and re-report on their own —
`report149.py`, `bar.py` — while the harnesses that produced them,
`run149.py` and `aim.py`, need inputs a clone does not carry.

Each run's own README names the corpus root it was pointed at and the exact
command. Given the same corpus at that path, they replay.

## The instrument, every time

Before any run is believed, the search's own score is checked against an
independent judge over the same files. The board agreed on 392 of 392 at a
median of +0.000; the 149 on 143 of 143 at the same. A run whose control
drifts is void, and it says so rather than being quietly reported.
