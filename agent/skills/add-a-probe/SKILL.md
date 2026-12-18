---
name: add-a-probe
description: Use whenever you are about to add a probe, counter, trace or diagnostic log to a host, emulator, port or any running program to see what a function does at run time (every call, its arguments, result, caller, frame), and before reading such a probe's results. Replaces periodic log lines and hand-packed trace words with one typed ringtrace event per call and an offline query (filter, box, group by caller).
---

# Add a probe: one typed event per call, query afterwards

## Do this
1. One call per site, typed fields, no packing by hand:
   - Rust: `ringtrace::event!(ID, "name", obj: u32 = o, x: f32 = p[0], y: f32 = p[1], z: f32 = p[2], ret: u32 = r, caller: ringtrace::Addr = ra, frame: u64 = f);`
     (with probejack: `probejack::pj_record!(...)`, same fields).
   - C/C++: a packed struct + `PJ_RECORD(ID, "name|obj:u32,x:f32,...,caller:addr,frame:u64", rec);`
   - At init: `ringtrace::declare_event!(ID, "name", obj: u32, ...)` so a probe that never fires shows `events=0`.
2. Run with `ringtrace-collect --shm NAME --out run.rtr.zst &` and the program's ring variable
   (`MPK_RINGTRACE_SHM=NAME`, `MPK_PROBEJACK_SHM=NAME`, or the program's own prefix).
3. Ask the question offline: `ringtrace-query.py run.rtr.zst --describe`, then
   `-e name -w 'ret==0' --box X0,Y0,Z0:X1,Y1,Z1 --group caller --agg min:z,max:z,nan:out`.
   MCP: `ringtrace.query` with the same arguments.

Full page with the field types and the wire format: `docs/add-a-probe.md`.

## Rules
- No log lines as a probe (`println!`, `eprintln!`, `info!`, a summary printed every N seconds). A log line per call
  is too slow for a hot function; a periodic summary loses the calls you needed and answers only the questions you
  thought of before the run.
- Ids: `>= 0x1000` when probejack is linked, `>= 0x100` with ringtrace alone. One id per event kind; the schema
  carries the field names, so no separate id table is needed.
- The probe's cost is known before it is used: `ringtrace-bench typed` (ns per call). A run more than 5 percent slower
  with the probe on than off is void.
- `--describe` must show `ring_drops=0` and `incomplete=0`, or the report says how many events are missing.
- A probe at 0 proves nothing until a positive control (a case where the function must run) showed events > 0.

## Mistakes and the rule each left
- Mistake: a probe on a hot function was written as a line printed every 5 s with the last call and the top 8 callers;
  the question that mattered (which callers get "no result" inside one area) could not be answered from it, and a
  probe that never fired left no line at all. Rule: one typed event per call, a declared schema, the question asked
  offline with `ringtrace-query.py`.
- Mistake: fields were packed by hand into the two 64-bit words of a plain record (`caller | fn << 32 | ret << 40`,
  two floats per word), split over two ids, and the reader needed a new flag to print floats. Rule: `event!` /
  `pj_record!` / `PJ_RECORD` with named, typed fields; if the macro cannot express a field, fix the macro in MPK.
