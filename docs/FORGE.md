# FORGE

The standing doctrine of forja: the bar, how a claim earns belief, and how to
measure without fooling yourself. Distilled from the archive at
`~/Documents/Projects/.forja`; `§` references are to its `.work/RESEARCH.md`.
Every rule here was paid for — each one closed a real bug or killed a false
headline.

## The bar

The purpose is to beat every other image compressor: more quality, less size,
on as many images as possible. More quality *and* less size is the only thing
that counts as a gain; anything that buys one with the other is a trade, not a
gain — a trade can be taken, but it is stated as one and priced. No branch
that chooses, nothing calibrated against a competitor, nothing that does not
carry its weight.

## The claim standard

Every bug this project ever had was silent plausible output: nothing failed,
and every number looked reasonable. So a claim is not an impression, a recall
or a rounding — it is **a number, the command that produced it, and the
images it was measured on**. A number that cannot be replayed does not exist,
and a number in a document is re-read from the measured result, never
re-typed from memory.

## The measurement doctrine

**First, prove the instrument.** Re-measure one cached sweep row and demand
byte-exact, score-exact agreement before believing anything new. One session
ran 389 such controls and all 389 reproduced the cache (§11). If the control
fails, the environment has drifted and every fresh number is void.

**The five traps.** Each produced a plausible wrong number before it produced
a rule (§11):

1. **Fresh work directory per image.** Cached intermediates keyed by filename
   once made three different images measure identical to three decimals —
   with no error anywhere.
2. **Interpolate both sides or neither.** An asymmetric protocol manufactured
   a −4.91% "gain" out of an encoder that was never changed.
3. **An accepted, inert flag looks exactly like a null result.** 5 of 13
   accepted aom keys did nothing. Check output hashes against the control
   before believing "no effect" — the danger is not typos, it is defaults you
   already have.
4. **Control against the whole registry, not the codec being varied.** A
   −9.95% per-codec "win" was +7.60% worse than what another entry already
   held at matched quality.
5. **Distinguish rung landing from frontier movement.** An entry landing
   nearer the floor moves the shipped bytes without moving the curve.
   Interpolate both sides to exactly the target to tell them apart.

**The second opinion (§8).** SSIMULACRA 2 and butteraugli disagree at a rate
that is a clean function of margin, and one SSIMULACRA 2 point costs ~4% of
bytes in the 70–85 band. A claimed gain under **~4% of bytes at matched
quality** must survive a butteraugli re-measure before it is called a gain —
20–30% of such claims do not. Over 12% needs no second opinion; a margin over
10 points has never lost one.

## The lessons

- The failure mode is never a crash. It is output that is wrong and looks
  fine — verify against ground truth (bytes, hashes, a cached row) before a
  conclusion is spent.
- A gain is a corpus number, measured on the shipped whole — not on the image
  that inspired it.
- What the archive settled stays settled: read it before re-deriving, and its
  recorded negative results (§5) are not paid for twice.
