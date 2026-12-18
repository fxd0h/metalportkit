# tools

Bash and Python tools. Each has its own folder and README.

| tool | what | docs |
|---|---|---|
| runkit | run a measured job, compare runs with a noise model, speed and freshness gates, one heavy-job queue | [runkit/README.md](runkit/README.md) |
| labfarm | machine inventory, remote run, staged pipeline, timing guard, branch-head CI, claims and batch queue for a multi-machine, multi-agent farm | [labfarm/README.md](labfarm/README.md) |
| metalportkit | the umbrella command: `metalportkit doctor` checks every dependency, version and installed tool and says how to fix what is missing | [../docs/install.md](../docs/install.md) |
| arch-check | CI check of the architecture rules (layers, dependency direction, naming, settings names, personal data); not installed | [../ARCHITECTURE.md](../ARCHITECTURE.md), `arch-check -h` |
| dcap | capture one compute dispatch of an MSC-style Metal backend into a bundle (dcap.h), replay it, diff a candidate kernel in ulp, time both | [dcap/README.md](dcap/README.md) |
| lib/ | shared Python and shell modules for the tools (`mpk_compat`: deprecated settings names) | ARCHITECTURE.md 3.2 |
| ringtrace-read.py | reader for ringtrace `.rtr.zst` files | [../crates/ringtrace/README.md](../crates/ringtrace/README.md) |

Full install (Rust, venv, tools, config, doctor, selftests): `../install.sh`, see [../docs/install.md](../docs/install.md). The tools step alone: `tools/install.sh` (`--prefix DIR`, `--python PATH` for venv wrappers, `--dry-run`, `--uninstall`). Check: `tools/selftest.sh`.
