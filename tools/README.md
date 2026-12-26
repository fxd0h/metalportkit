# tools

Bash and Python tools. Most have a README of their own; `metalportkit commands [WORD]` lists every command with one line.

| tool | what | docs |
|---|---|---|
| runkit | run a measured job, compare runs with a noise model, speed and freshness gates, one heavy-job queue | [runkit/README.md](runkit/README.md) |
| labfarm | machine inventory, remote run, staged pipeline, timing guard, branch-head CI, claims and batch queue for a multi-machine, multi-agent farm | [labfarm/README.md](labfarm/README.md) |
| metalportkit | the umbrella command: `metalportkit doctor` checks every dependency, version and installed tool and says how to fix what is missing | [../docs/install.md](../docs/install.md) |
| arch-check | CI check of the architecture rules (layers, dependency direction, naming, settings names, personal data); not installed | [../ARCHITECTURE.md](../ARCHITECTURE.md), `arch-check -h` |
| doc-check | CI check that the commands, options, settings, paths and links named in the documents exist, and that the version is the same everywhere; not installed | `doc-check -h` |
| dcap | capture one compute dispatch of an MSC-style Metal backend into a bundle (dcap.h), replay it, diff a candidate kernel in ulp, time both | [dcap/README.md](dcap/README.md) |
| lib/ | shared Python and shell modules for the tools (settings, exit codes, digest, verdicts, override tokens, hiding of secrets, old settings names) | ARCHITECTURE.md 3.2 |
| framediff | compare what two runs drew: pictures, buffers, times; `judge` lets `runkit-compare` decide what is noise | [../crates/framediff/README.md](../crates/framediff/README.md) |
| revfacts | a store of findings about a binary, with their sources, also of what was searched and not found | [revfacts/README.md](revfacts/README.md) |
| ringtrace | `ringtrace-query.py` (typed events by field name), `ringtrace-read.py` (plain records), `ringtrace-lifecycle.py` (objects that never completed), `ringtrace-frames.py` (frames that come in pairs: which step is uneven) | [../docs/add-a-probe.md](../docs/add-a-probe.md), [../crates/ringtrace/README.md](../crates/ringtrace/README.md) |
| probejack | `ids.tsv`: the names of probejack's record ids, for `ringtrace-read.py --names` | [../docs/probejack/schema.md](../docs/probejack/schema.md) |
| rdna2 | scripts that regenerate the decoder's tables and test data from `llvm-mc`; not installed | [../crates/rdna2-oracle/README.md](../crates/rdna2-oracle/README.md) |

Full install (Rust, venv, tools, config, doctor, selftests): `../install.sh`, see [../docs/install.md](../docs/install.md). The tools step alone: `tools/install.sh` (`--prefix DIR`, `--python PATH` for venv wrappers, `--dry-run`, `--uninstall`). Check: `tools/selftest.sh`.
