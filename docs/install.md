# Installing metalportkit

It needs `git`, `curl`, `zstd`, Python 3.9+ with `venv`, and Rust; the script checks all of it and offers rustup when Rust is missing.

```sh
./install.sh                                    # from a clone
curl -fsSL https://raw.githubusercontent.com/fxd0h/metalportkit/main/install.sh | sh -s -- --yes   # without a clone: fetches the sources with git
```

Nothing needs sudo and nothing is installed system-wide. Everything lives under one prefix (default `~/.local`) plus
the settings directory `~/.metalportkit`.

## What it does

| step | detail |
|---|---|
| platform | macOS arm64 (the target) or Linux (platform-neutral crates and the tools; no Metal) |
| sources | uses the clone it runs from, else `git clone --depth 1` into `<prefix>/share/metalportkit/src`; a re-run updates it |
| system tools | checks Xcode command line tools and the Metal compiler (macOS), a C compiler (Linux), `zstd`, `git`, `curl`; for what only a package manager can give it prints the exact command (`xcode-select --install`, `brew install zstd`, `apt install zstd`) |
| Rust | needs `rust-version` of the workspace `Cargo.toml` (read from there). When missing or older it offers `rustup` (minimal profile, toolchain `stable`, into `~/.cargo`); `--yes` accepts, with no terminal and no `--yes` it stops and says how |
| Python | any `python3` >= 3.9 with `venv`; creates `<prefix>/share/metalportkit/venv` and installs `tools/requirements.txt` (numpy, pinned) into it. No system-wide pip, ever |
| Rust commands | `cargo install --locked` with `--root <prefix>`, from `crates/ringtrace-tools` (`ringtrace-collect`, `ringtrace-bench`) and `crates/cachekey-tools` (`cachekey-gate`) |
| tools | bash tools are symlinks into the sources; Python tools get a small wrapper that runs them with the venv interpreter (`<prefix>/bin`) |
| config | writes `~/.metalportkit/metalportkit.toml` (from `tools/metalportkit/metalportkit.default.toml`) only if no config exists |
| checks | `metalportkit doctor`, then `tools/selftest.sh` |

Re-running skips finished steps: the venv is rebuilt only when `requirements.txt` changed, the Rust commands only when
the sources or the compiler changed, the config is never overwritten.

## Which macOS

GPU work submitted by metalportkit is Metal 4 only; there is no Metal 3 path (`tools/selftest.sh` fails when a Metal 3 queue comes into the tree).

| piece | macOS 26 with Metal 4 | older macOS, or a GPU without Metal 4 (virtual machines, CI runners) |
|---|---|---|
| the pure crates (`metalbits` `deps`, `clock`, `retire`, `encdedup`; framediff), runkit, labfarm, the Python tools | works | works |
| `metalbits::metal`, `framediff-metal` | works | not supported: check `supportsFamily(MTLGPUFamily::Metal4)` first. Their tests and sample print `SKIPPED` |
| `dcap` capture and replay | works | not supported (the build needs the macOS 26 SDK) |
| `runkit-gpucap` | works; its test captures a Metal 4 program | the tool is as before; its test prints `SKIPPED` |

## Options

`--prefix DIR`, `--yes` (accept offers), `--dry-run` (print every step, change nothing), `--no-selftest`,
`--uninstall`, `--repo URL` and `--ref REF` (for the no-clone form; also `MPK_INSTALL_REPO`, `MPK_INSTALL_REF`),
`--toolchain T` (rustup toolchain). `MPK_PREFIX` sets the default prefix.

## Doctor

`metalportkit doctor [--json] [--prefix DIR]` checks platform, Python and the venv, numpy, zstd, Rust against the
workspace `rust-version`, Xcode tools and the Metal compiler (it compiles a three-line kernel: the `metal` file exists even when its toolchain component does not), git, the installed commands, `PATH`, the config file and
(optional) REA. Each problem prints a `fix:` line. The last line is `DOCTOR verdict=PASS|WARN|FAIL ok=N warn=N fail=N`;
exit 1 only on FAIL (a required piece is missing). REA is optional: only `revfacts import-rea` uses it.

## Uninstall

`./install.sh --uninstall [--prefix DIR]` removes the commands, the venv, the cargo binaries and a source copy it
fetched itself. It keeps `~/.metalportkit` (your config and state). Use `--dry-run` to see the list first.

## Troubleshooting

- `cannot continue, missing: ...`: the listed commands are the fix; run the script again.
- `bin is not on PATH`: add `export PATH="<prefix>/bin:$PATH"` to your shell profile (the installer does not edit it).
- Homebrew tools are not found over ssh or in `curl | sh`: the installer and doctor look in `/opt/homebrew/bin` and `/usr/local/bin` last.
- Linux: the build of the Rust commands is verified (x86_64); a failure there is still only a warning and the Python and bash tools are installed.

## Tested

| case | result |
|---|---|
| macOS arm64, Homebrew Rust present, own venv (numpy 1.26.4), system Python 3.9 | ok: install, doctor, selftests, uninstall |
| macOS arm64, no Rust on PATH, clean `HOME`, `CARGO_HOME`, `RUSTUP_HOME` (rustup branch, `MPK_NO_PATH_PROBE=1`) | ok: rustup installed a toolchain there, build, doctor, selftests |
| Linux x86_64, no Rust, clean `HOME` (rustup branch), Python 3.14, numpy 2.5 | ok: whole install; the Rust commands build; doctor WARN only for the optional REA (no Metal checks) |
| uninstall (both systems) | removes only the commands, venv, cargo binaries and cargo's empty bookkeeping it created; foreign files in `bin/`, `~/.metalportkit` and the rustup toolchain are kept; works when the recorded sources have moved |

Notes: `MPK_NO_PATH_PROBE=1` turns off the Homebrew directory probe (for testing the no-Rust branch where Homebrew has Rust).
The rustup installer edits shell profiles (`~/.profile`, `~/.zshenv`) unless told not to; this installer does not
change that, and `--uninstall` does not remove Rust. Not exercised: the Homebrew offer for `zstd`.
