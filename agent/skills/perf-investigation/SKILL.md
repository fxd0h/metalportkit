---
name: perf-investigation
description: Use before starting any investigation of low frame rate, stutter or a slow pass in a ported graphics program, and before launching an agent on one. Finds the biggest measured term first, requires the accounting to cover at least 85 percent of the slow frames, and separates what live runs show from what a replay shows.
---

# Performance investigation: biggest measured term first

## Order of work
1. Split the data into slow and fast frames. A median over all frames hides the slow ones; define the metric
   (fast-frame median, p90, all-frame mean) once and keep that definition for every later comparison.
2. Account for the time. The named terms (CPU thread sections, GPU busy time, gaps with no command buffer, waits)
   must add up to at least 85 percent of a slow frame. Below that, you are guessing about the rest: add counters
   until the sum reaches 85 percent, then continue.
3. Take the biggest term. Name it with a counter (per-call detail: skill `add-a-probe`) and find the code site (per-site counters, not a guess from a
   profile shape).
4. Fix it behind a switch (see `one-batch-per-train`). Measure before and after with `measure-honestly`.
5. Re-account. The next biggest term is now a different one; repeat.

## Live versus replay
- A replay (re-running recorded commands) is faithful for host cost and for GPU time of recorded work. It is not
  faithful for anything that depends on timing, on data the program streams in later, or on state not in the capture.
- Check fidelity first: compare the replay's own counters with the capture's. Do not trust a replay result before
  that check.
- Live runs without a fixed scene vary by tens of percent between identical runs. Measure speed levers in replay
  first (host cost: per-section times without the GPU; GPU levers: GPU ms per frame, alternating arms). Use the live
  program only to confirm at a fixed scene.

## Mistakes and the rule each left
- Mistake: a per-pass time table from a mode that inflates passes (serialised, one encoder per pass) was read as
  shares of the real frame. Rule: shares only from the production path; inflated modes are for ordering, not
  for sizing.
- Mistake: a probe that logged every event slowed the program by more than the effect being measured. Rule: a probe
  has a measured cost per event before it is used; a run with a probe more than 5 percent slower than the same run
  without it is void.
- Mistake: "the GPU is the bottleneck" was said while the GPU was idle a third of the frame, waiting for the CPU.
  Rule: log GPU duty cycle (union of command-buffer start and end intervals divided by frame time) in the same run
  as the gap with no command buffer. Over 90 percent: GPU-bound. Under 70 percent with an empty queue: CPU-bound.
- Mistake: an overlap or pipelining change was expected to remove work. Rule: overlap removes idle time, not work;
  estimate the idle time first and cap the expected gain by it.
- Mistake: a day of effort on a term that was 2 percent of the frame. Rule: write the term's size in the ticket
  before the work and stop when the size is below the noise floor.
- Mistake: a claim "no effect" from one run each. Rule: see `measure-honestly` for noise.

## Ticket line (before any change)
hypothesis | measured term and size (ms, percent of slow frame) | our file and line | what counter or number moves, by
how much | how it is proven offline | owner.

## Done when
The accounting covers at least 85 percent, the biggest term is named with its counter and site, and either a fix
shows a before and after outside the noise or the term is shown to be below the noise floor.
