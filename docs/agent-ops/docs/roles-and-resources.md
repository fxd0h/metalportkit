# Roles and resources

## Agents own a layer, not a symptom (observed)

Agents assigned to a symptom ("the picture is dark") each chased it through a different layer and fixed different things. After two or three errors from one layer we stopped and looked for the common pathology: one auditor with counters on that layer found what several symptom agents had not.

So: **an agent owns a layer** (build and trains; host-side memory and synchronisation; replay and event tooling; reverse engineering; the timing machine). The integrator does not debug. At most five long-lived agents; one-off agents only for read-only research.

## One owner per scarce resource (observed)

A scarce resource is anything two agents can break by using it together: the timing machine, the build slot, a shared cache, a remote analysis server, a disk.

- Exactly **one owner**. Others file a request line and continue with other work.
- A `claims` file: one line each (time, role, resource, expected duration), edited to `done` when finished. If the resource is claimed, do something else and say so in the report.
- **A shared analysis server holds one open target for everyone connected to it.** Two investigations on one server replaced each other's open binary and stopped the more important one. Give each target its own server or say in the brief which agent may touch it.
- Timed runs are exclusive. Background builds wait while a timing run is active, so speed numbers stay clean.
- Writes go under the agent's own directory; shared caches are cloned (copy-on-write) per job, never copied by hand and never edited in place.
- Check capacity before assigning: free memory, GPU load, disk space. Measure resources on every run.

## Machines (opinion, from our setup)

- A development machine for builds and unit tests (cheap, can be loaded).
- A timing machine, used by one queue.
- A big-RAM box for heavy analysis, reached over ssh.
- Idle machines get their next task diagnosed and assigned. Leaving them idle wastes time, but "use it" does not mean "run anything": filler work is non-timing work (builds, tests, digest-only replays).

## Who does what

| Role | Owns | Does not |
|---|---|---|
| Coordinator | Briefs, the train, the batch composition, status to the user | Debug, run ad-hoc tests |
| Lane (timing) | The timing machine and its queue | Write features |
| Build | Trains, caches, binaries kept by commit | Run timing batches |
| Layer owners | Their layer: tests, benches, branches | Touch other layers' directories |
| Reverse engineering | The analysis server and the findings database | Anything else |

## Status cadence

Every two hours a short status to the human: done with proof, in progress, blocked, next. No running commentary. A regression found after landing is reverted at once, then investigated.
