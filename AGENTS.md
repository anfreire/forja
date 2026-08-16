# forja

`forja.compress(bytes) -> bytes`. Same format in, same format out — smaller,
and the loss must not be worth noticing.

This is the product repo. The proven work — the measured core, the bench, the
corpus and every number it ever produced — is archived intact at
`~/Documents/Projects/.forja`. The archive is evidence: read it, cite it,
never edit it.

## The bar

More quality *and* less size, or it is not a gain — anything that buys one
with the other is a trade, and a trade is stated as one. tinify is the
reference to beat: beaten on the scoreboard, never calibrated against. The
standing doctrine is `docs/FORGE.md`; it does not change with sessions.

## Verifying claims

Every number written in this repo — README, docs, site — traces to a measured
result in the archive. Never re-type from memory, never invent. Where to
look, all paths inside the archive:

- `corpus/results/*.jsonl` — the measured corpus, 149 images; replays in
  milliseconds.
- `.work/NEXT.md` — the archive's final state and scoreboard.
- `.work/RESEARCH.md` — the measured findings: each a number, the command
  that produced it, and the images it was measured on.
- `src/forja/` — the verified core; the reasoning is in the docstrings.

New numbers are produced under `docs/FORGE.md`'s doctrine or not at all.

## House rules

- Nothing session-scarred enters the repo: no scratch files, no logs, no
  half-work.
- Minimal, graceful, elegant. When in doubt, leave it out.
- Conventional Commits; no AI trailers.
