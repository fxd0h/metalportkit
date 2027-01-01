# What was tested where

Two sources: the last full check by hand, on 12 Dec 2026, and [CI](https://github.com/fxd0h/metalportkit/actions/workflows/ci.yml), which runs on each pull
request and on each push to `main`. On 1 Jan 2027, before 0.5.0, the suites, the installer from a clone and the README's examples were also run on an M5 Pro Mac with 24 GB (macOS 27.3); `tools/runkit/test/test_gpuprofile.sh`, which no suite starts, fails there (an open point).
No count of tests is repeated here; each suite prints its own on its last line, and CI collects those lines in the
summary of the run.

"ok" means run and passed on that machine, "-" not run or not applicable.

| what | macOS arm64 (Apple Silicon, Python 3.9, numpy 1.26 and 2.0) | Linux x86_64 (Python 3.14, numpy 2.5) | in CI |
|---|---|---|---|
| `cargo test --workspace --release` | ok | ok (the macOS code is left out) | macOS and Linux |
| `tools/runkit/test/selftest.sh` | ok (on a loaded machine the checks of the idle guard can fail by timing, and pass alone) | ok | macOS |
| `tools/labfarm/test/selftest.sh` | - | - | macOS |
| `tools/selftest.sh` (framediff pictures, ringtrace readers, installer) | ok, with numpy 2.0.2 and in the private venv (1.26.4) | ok (inside the installer) | macOS |
| `tools/arch-check/arch-check` | - | - | macOS and Linux |
| probejack's C example (`crates/probejack/tests/c_example.sh`) | ok, with the system Python (numpy 2.0.2) and the venv | - | - |
| `install.sh` with Rust already there | ok | - | - |
| `install.sh` without Rust (rustup, clean `HOME`) | ok | ok | - |
| `install.sh` from a release, without git, C compiler, Python, Homebrew, Rust (`tools/test-clean-machine.sh`) | ok | - | macOS; both in the release workflow |
| `metalportkit setup` with stand-ins for the four agents (`tools/metalportkit/tests/test_setup.py`) | ok | - | macOS |
| `install.sh --uninstall` | ok: removes only what it installed, keeps other files and `~/.metalportkit` | ok | - |
| Metal shaders and GPU timing (`metalbits`, `framediff-metal`) | ok | - | only where the runner has a Metal 4 GPU, else they print `SKIPPED` |

CI also builds with Rust 1.85, the oldest version the workspace allows.
