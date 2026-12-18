# Pipeline

## One pipeline per change (observed)

ticket -> branch -> unit tests -> train build -> picture or output gate -> speed gate -> one live batch -> land -> config. No step is skipped, and nothing enters the default config without all of them on the **final** binary. Two switches were once turned on after a check of an earlier build and misbehaved in the real thing.

Every change has a **ticket line before work**: the hypothesis (F or H), the original's behaviour with a pointer, our file:line, the expected counter, picture and speed effect, the proof, the owner. Results are reported against that expectation.

## One batch per train (observed)

Agents do not queue their own runs on their own binaries. An agent finishes with: a branch and commit, its micro test and bench, and a request line (arm label, switches, what to read). Then it ends as PENDING.

The coordinator merges every ready branch into one **train**, builds **once**, warms the caches **once**, and runs **one batch**: all switches off, one arm per switch, all on. n=1 per arm by default, n=3 only when the gap is under about 3 %.

Why: each change to the translation layer produced a new cache key, and a cold cache took about an hour to rebuild on the timing machine (one project, one machine). Runs queued by agents on their own binaries were out of date by the time the machine was free ("no tests that went stale relative to what we have learned").

When the machine frees up, re-check every queued run against the results log since it was queued: wrong binary, superseded flag, already answered: rewrite or drop.

## Freshness gate (observed)

Before any measurement, a script refuses to continue if the binary, the caches, the generated data or an environment variable is older or different than required. A required-fixes list names fixes the binary must contain. We lost batches to old binaries, caches built for other flags, and variables left in a shell. The gate is one command, and nothing tested on a base that failed it counts.

## Valid-run check (observed)

After every arm, a validity script checks that the base works for what the arm measures (a feature under test really ran; the scene repeated; the caches were hit). **Invalid means the arm proves nothing**: its numbers and pictures are not reported. Today's example of a void arm: a flag set to "enabled" that left the feature doing nothing, found only by a counter that stayed at zero.

A run contract line printed in the first 20 seconds states binary, flags, scene, cache state; the run is aborted if the effect of a switch is not visible there.

## Switch discipline (observed)

- Every switch: default **off**, off means the **old path** exactly, a row in a ledger (name, default, evidence, effects), no effect on any other switch.
- Tests: all off, each one alone, all on. A pair of switches that fight is rejected by a checker, not by memory.
- Proven switches are turned on in the config the same day. A daily diff of the ledger against the config catches proven-but-off items.

## Offline first (observed)

Prove with micro tests, replays of recorded inputs, the oracle, the findings database and existing analyses. Live runs are for landing (smoke plus speed gate) and a confirmation the coordinator orders. A lane request is rejected unless its expected effect was first shown offline through the real path.

## Clean timing (observed)

Nothing else runs beside a timed run. Every before/after pair is measured on the same machine; a number says which machine. Results gathered while a build ran are marked contended and not compared.

## Resource guard (opinion)

A guard script aborts a run on low free memory, high swap or GPU memory near the limit, and refuses to start under thresholds. Do not set a force flag to get past a refusal; read the line it printed.
