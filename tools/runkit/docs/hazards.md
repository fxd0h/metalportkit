# runkit-hazards: GPU resource hazards from an event trace

Metal 4 does not track hazards for you: ordering between passes needs your barriers, fences or events, and a resource must be in a
committed residency set before the command buffer that reads it is committed. When a texture or buffer shows wrong content
(stale, half written, not resident), the cause is one of a few hazard classes. `runkit-hazards` replays the application's own event
trace and names them per resource, from data.

    runkit-hazards <adapter> <run> [--json F] [--text F] [--queue-order serial|none] [--examples N] [--top N] [--opt K=V]
    runkit-hazards --list-schema        # the event schema and the hazard definitions
    python3 tools/runkit/test/test_hazards.py

An adapter is a python file with `events(run, opts)` yielding `runkit_hazards.Event` (the schema is in `lib/runkit_hazards.py`), and
optionally `NOTES` (text printed in the report), `LIMITS` ({hazard: reason}: the trace carries the event kinds but cannot support the
check, e.g. reads have no command buffer) and `CAVEATS` ({hazard: text}). The built-in adapter `jsonl` reads one JSON event per line
(`<run>/events.jsonl`).

Rules the report follows: a hazard whose input events are absent says NOT CHECKABLE and names them (zero is only printed for what was
observed); every example has a timestamp, resource, command buffer and program; a probe label from the producer (`read.bad`) is kept
as its own source. Completion is observed on the CPU, so WRITE_WHILE_IN_FLIGHT can over-report by the completion-callback latency;
`--queue-order none` drops the assumption that a later commit on the same queue is ordered after an earlier one.

## Upload decisions, backing and GPU overwrites (classes added after a real trace misled)

* **STALE_READ vs NO_UPLOAD_DECISION.** A *write notice* (`write` with `wkind=cpu_replace`: the producer noticed that the source memory of a
  resource was written) is not by itself a stale GPU copy: the producer often skips the upload on purpose because the content did not change.
  The producer says what it did with `upload_decided res gen decision` at **every** exit of its upload decision:
  `uploaded`, `skipped_unchanged`, `kept_old_copy`, `deferred`. STALE_READ fires for a read of a resource that has a notice decided
  `kept_old_copy` / `deferred` and not repaired since (a later `uploaded` / `skipped_unchanged` decision, or a newer upload / GPU copy write, repairs it).
  A read of a resource with a notice that has **no decision yet** is NO_UPLOAD_DECISION: a missing emitter, or a notice the producer has not
  reconciled. A decision covers every undecided notice of the resource with generation <= its `gen`.
  A trace with no `upload_decided` event at all keeps the old generation model for notices (STALE_READ carries the caveat) and
  NO_UPLOAD_DECISION says `NOT CHECKABLE (no upload_decided events: the producer's emitter is missing)`.
* **Backing.** `resource_create backing=shared|copied`. `copied`: the producer copies the source into its own GPU object, so a `cpu_replace` of the
  source while a CB reads the copy is not WRITE_WHILE_IN_FLIGHT; it is counted under `info: source_write_during_use`. An `upload` write
  into the resource itself still counts. No backing attribute = shared, and the WRITE_WHILE_IN_FLIGHT coverage line says so while any `cpu_replace` exists.
* **GPU_OVERWRITE_IN_FLIGHT.** A `gpu_copy` / `gpu_detile` write in a CB on queue Q2 that starts (scheduled, else committed) while a CB on another queue
  that read the same resource, and was committed before, has not completed, with no `event_wait` / `fence_wait` in the writer CB (or, with
  `--queue-order serial`, in an earlier CB of the writer's queue) that a signal of the reader CB (or a later CB of the reader's queue) satisfies.
  Same-queue pairs, unknown queues and readers committed after the write started are counted under `info:` (`gpu_overwrite_same_queue`,
  `gpu_overwrite_queue_unknown`, `gpu_overwrite_reader_not_started`); `gpu_overwrite_pairs_checked` is the number of pairs the class looked at.
  Completion is the CPU-seen completion time, so a reader that finished on the GPU but whose handler ran late is over-reported by that latency.
* The text report ends with `info (counted, not hazards): ...` (`write_notices`, `notices_decided`, `notices_undecided`, `decisions_*`, ...).
