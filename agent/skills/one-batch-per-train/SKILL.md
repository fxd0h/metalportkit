---
name: one-batch-per-train
description: Use when several agents or branches each want a test run on the shared timing machine. Agents hand over their arms; the coordinator merges everything proven into one build, warms one cache and runs one batch. Prevents stale runs and repeated cold caches.
---

# One batch per train

A "train" is one build containing every branch that is ready. A "batch" is the single set of runs on that build.

## Agent side
An agent finishes with: branch, commit, a micro test and a micro bench that pass (see `agent-briefs`), and the arms
it needs, one line each: label, switches, what to read. Append the lines to the shared arms file
(`labfarm batch add ...` or a TSV the project keeps) and end with result PENDING. The agent does not queue its own
runs on its own binary, and does not wait for the machine.

## Coordinator side
1. Merge every ready branch into the train. Every change is behind a switch, default off, off = old path.
2. Build once. Warm one cache for that build (translate once, compile once, copy to the timing machine).
3. Before the batch starts, re-read each queued arm against the results since it was queued: wrong binary,
   superseded switch or already answered means rewrite or drop it.
4. Run one batch: all switches off, then one arm per switch, then all on. n=1 each unless a gap is under 3 percent.
5. Whatever passes the gates (smoke, speed gate, picture check) is switched on in the default config the same day.

## Mistakes and the rule each left
- Mistake: each agent ran its own test on its own binary. Each changed the cache key, so each paid a cold cache of
  about an hour, and the results were on binaries that did not contain each other's fixes. Rule: one build, one
  cache, one batch.
- Mistake: a request queued in the morning ran in the evening against a binary two fixes behind. Rule: re-check
  every queued arm when its turn comes.
- Mistake: two switches turned on after a check, on a binary that had been checked without them. Rule: nothing enters
  the default config unless every step passed on the final binary.
- Mistake: a switch whose off state was not the old path made the all-off arm differ from the old build. Rule: a
  switch has a registry row, off = old path, no effect on another switch; the batch has an all-off arm to prove it.
- Mistake: a regression found after a default change stayed in while it was investigated. Rule: revert first to the
  last good state, then investigate.
