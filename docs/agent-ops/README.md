# agent-ops-playbook

Notes on running many AI coding agents on one performance-engineering project without wasting their time or your money. It is written from one long project (porting and speeding up a large GPU application across several machines), with the project's own details removed. It describes what we did, what went wrong, and the rule each mistake left behind.

![One change: ticket, micro proof, ready branch; then all ready branches go into one train, one build, a freshness gate, one batch, and landing](docs/pipeline.svg)

## How to read the claims

This is experience from **one project**, not a study. Every rule carries one of these marks:

- **Observed**: we saw the cost, and the rule is the fix we adopted. The page names the observation (with its sample size) when we have one.
- **Opinion**: we believe it, we did not measure it.

If a number appears it comes with where it was measured. Nothing here has been tested on another team.

## Contents

| Page | What is in it |
|---|---|
| [docs/principles.md](docs/principles.md) | Micro proof first; evidence before claims; numbers need provenance; hypotheses stay hypotheses |
| [docs/roles-and-resources.md](docs/roles-and-resources.md) | Agents own a layer, not a symptom; one owner per scarce resource; claims file; machines |
| [docs/pipeline.md](docs/pipeline.md) | One batch per train; freshness gate; switch discipline; valid-run check; offline before online |
| [docs/briefs-and-reports.md](docs/briefs-and-reports.md) | How to write a brief an agent can finish; compact reports; waiting rules |
| [docs/cost-and-models.md](docs/cost-and-models.md) | Model per task, when to restart an agent, what burns tokens |
| [docs/mistakes.md](docs/mistakes.md) | Mistakes we made, and the rule each left |
| [templates/](templates/) | Brief, ticket, report, claims file, switch ledger |

## The short version

1. **Micro first.** A change is not done until a small test and a small bench on real objects fail before and pass after, in seconds.
2. **Evidence before claims.** A cause is stated only with something read (code, disassembly, a repository) or measured. Otherwise it is a hypothesis and is labelled one.
3. **One batch per train.** Agents finish with a branch and a request. One person merges everything that is ready, builds once, and runs one batch that covers all of it.
4. **Never test on a stale base.** A freshness gate refuses old binaries, caches and environment variables before any measurement.
5. **A run that cannot verify is void.** Check validity after every run; a void run's numbers are not reported.
6. **Switches are independent.** Default off, off means the old path, each one in a ledger, tested off, one at a time, and all on.
7. **Own a layer, own a resource.** Few long-lived agents with a clear layer; scarce machines have exactly one owner.
8. **Cheap tokens.** Short briefs that point to files, short reports, the cheapest model that can do the task, no agents waiting awake.

## Licence

GPL-3.0-or-later (the repository root), the same as the rest of this repository.
