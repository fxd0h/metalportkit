---
name: shader-translation-oracle
description: Use when checking a shader translator or compiler (source ISA or bytecode to MSL or another target) against a reference interpreter or oracle, and when claiming a translation fix works. The oracle must run on the live translation path, and you must prove the switch changed the program actually used.
---

# Shader translation oracle

An oracle is a reference interpreter that runs the source program on given inputs and compares the result with the
translated program on the same inputs. It answers: is the lowering right, given these inputs?

## Rules
1. Run the oracle on the LIVE translation path: the same function the running program calls, with the same
   options. A snapshot oracle (a separate copy of the translator, or a cached translation from before the change)
   can silently test the old code and report a match.
2. Prove the switch changed the program. Before reading a verdict, show that the translated text or its hash with
   the switch on differs from the one with the switch off (diff of the output, or a different cache key). No
   difference means the oracle did not test the change.
3. Use real inputs: values captured from the real path (buffers, descriptors, constants), not synthetic ones that
   avoid the edge cases. Synthetic inputs are for finding crashes, not for a verdict.
4. Read the verdict as: MATCH means this lowering is right for these inputs, so look at the inputs next (walk back one
   stage). MISMATCH means find the first differing instruction. Float comparisons state their tolerance, and the
   flush-to-zero and rounding modes of both sides.
5. A program that the translator refuses is a result too. Keep a "refused" list and count it; a verdict on the
   accepted programs says nothing about the refused ones.
6. Do not use the oracle on programs whose behaviour depends on data from other passes you cannot supply; say so
   and use a replay instead.

## Mistakes and the rule each left
- Mistake: a fix reported as verified by an oracle that loaded a translation cached before the fix. Rule: key the
  oracle's cache by the translator build, or bypass the cache, and show the diff from rule 2.
- Mistake: the oracle and the translator shared a helper, so a bug in the helper made both agree. Rule: the oracle
  must not call the translator's lowering code; share only the decoder, and test the decoder separately.
- Mistake: an oracle run on skin or other data-dependent programs gave noise for a day. Rule: pick programs whose
  inputs you can capture completely; for the others use whole-pass digest comparison.
- Mistake: "MSL is slower" concluded from a benchmark of a form the program does not take at run time. Rule: measure
  the form actually selected on the live path.

## Done when
Switch off and switch on give different translated programs, both are run through the live-path oracle on real
inputs, and the verdicts are written with the input source and the tolerance.
