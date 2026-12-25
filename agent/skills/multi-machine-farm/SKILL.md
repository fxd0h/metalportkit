---
name: multi-machine-farm
description: Use when work is spread over several machines (a timing machine, build machines, an analysis box) and agents. Defines roles, claims, the timing guard, and the rule that analysis never runs on the timing machine. Built around labfarm and runkit.
---

# Multi-machine farm

With the metalportkit MCP server attached: `list_machines`, then `run_job`, `check_job`, `list_jobs` and `is_machine_quiet` with
`machine: NAME`. Do not start jobs with plain `ssh`: the queue of that machine cannot see them. By hand: `labfarm runkit NAME -- queue`.
To be told when something stands still, keep one watch over all machines in the background: `runkit wait --report --host NAME --host NAME2`.
It ends at the first queue that stands still, newly lost job or machine that does not answer; look at it, then start the watch again.

## Roles (one machine can hold several, but a job asks for one)
- timing: runs measured jobs. Nothing else touches its CPU or GPU while a measured run is active.
- build: compiles and tests. Heavy, parallel, loud.
- analysis: reads logs, decodes traces, runs oracles and scripts on finished data.
- reverse: hosts the reverse-engineering tool; owned by one agent.
Keep the role-to-machine table in the farm config (`labfarm hosts`), not in prompts.

## Rules
1. Never analyse on the timing machine. Decoding a trace, compressing, or grepping big logs there spoils the next
   measurement and the one running now. Copy the data off, or run the analysis where the data already is and the
   machine is not timing.
2. One owner per resource. Before using a machine or lock: `labfarm claims list`; take it with `labfarm claims take
   --role R --resource X --for 40m`; release when done. A claimed resource means do other work and say so.
3. Check capacity before assigning: memory, load, disk floor, free slots (`labfarm status`, `labfarm pick KIND`).
   Do not move work to a machine that is full.
4. The timing guard: `runkit-timing hold -- CMD` takes the timing lock around a measured job; `runkit-timing guard` pauses
   other jobs while it is held and resumes them after. A heavy job that finds the lock held waits or refuses.
5. Idle machines get their next task from a prepared list (`labfarm tasks`, `labfarm idle`); a free machine is a
   diagnosed task away from being useful. Idle time may be filled with non-timing work only (builds, tests, digest
   replays, decoding).
6. Disk floors: check free space before writing large files; large traces go to the machine and disk meant for
   them, never to the system disk.
7. Wait on queued remote jobs by writing down the job id, the output path and how to read it, then end your turn
   with that note. The coordinator reads the output when the job ends. Do not keep an agent alive polling.

## Mistakes and the rule each left
- Mistake: a build started on the timing machine while a measured run was in progress; the run was void. Rule:
  builds there only through the heavy queue, which waits for measured runs.
- Mistake: two agents both started a job on the same machine, each assuming it was free. Rule: claims, written
  before the work and closed after.
- Mistake: a run on a loaded machine reported as a result. Rule: the result carries CONTENDED yes or no, and a
  contended run is void.
- Mistake: a build shared over the network onto a slow disk, with silent fallbacks to the system disk. Rule: build
  on local disk of the build machine; check mounts before long jobs.
- Mistake: an idle machine for hours because nobody had prepared the next task. Rule: every task in progress has its
  next step written; `labfarm idle` hands it out.
