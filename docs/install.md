# Installing metalportkit

```sh
curl -fsSL https://raw.githubusercontent.com/fxd0h/metalportkit/main/install.sh | sh                 # asks before it fetches or changes something
curl -fsSL https://raw.githubusercontent.com/fxd0h/metalportkit/main/install.sh | sh -s -- --yes     # asks nothing
./install.sh                                                                                         # from a clone, as it is
```

Nothing needs sudo and nothing is installed system-wide; no shell profile is changed. Everything lives under one prefix (default `~/.local`), the settings
directory `~/.metalportkit`, and the settings of your coding agents.

## What is needed for what

| piece | needed for | when it is missing |
|---|---|---|
| `curl` | fetching | the script stops (macOS has it) |
| Python 3.9+ with `venv` | the tools, the MCP server, the hooks | a private one is fetched into `<prefix>/share/metalportkit/python` |
| numpy | trace and picture tools | installed into the private venv, never system-wide |
| `zstd` | reading and writing traces | a private one: from the release, else built from its official sources |
| Rust | building `ringtrace-collect`, `ringtrace-bench` and `cachekey-gate`, only when no prebuilt ones fit | a private one is fetched into `<prefix>/share/metalportkit/rust`; a Rust of yours that is too old stays as it is |
| Xcode command line tools | building (Rust, `zstd`); git for `runkit-fresh-gate` and `runkit-switches` on a repository, `runkit-sharedbuild` and `labfarm ci` | with prebuilt commands the install works without them and doctor says what does not. To build, they are required: only Apple's own dialog installs them, so the script opens it (`xcode-select --install`) and stops |
| the full Xcode | recordings with `runkit-critpath record` | from the App Store |
| the Metal compiler | nothing here: the installer, doctor and `tools/selftest.sh` pass without it. You need it for Metal shaders of your own | `xcodebuild -downloadComponent MetalToolchain` |

A needed piece that cannot be had, or that you decline, ends the script with exit 1 and the exact command. It does not go on with a warning.

## What it does

| step | detail |
|---|---|
| sources | from a clone: the clone. Else the last release: its `install.sh` has the version and the SHA-256 sums of its files inside. With `--ref` or `--repo`: git |
| Python, `zstd` | see above |
| venv | `<prefix>/share/metalportkit/venv` with `tools/requirements.txt`, pinned with hashes |
| Rust commands | the prebuilt ones of the release (macOS arm64, Linux x86_64), but only when the release recorded exactly the sources being installed: the git tree of `crates/`, `Cargo.toml` and `Cargo.lock` (`tools/release/crates-tree.py` computes it from the files). One edited line, and they are built here. A clone asks for the release of its own version |
| tools | small wrappers or links in `<prefix>/bin`. On a machine without its own `python3`, the wrappers put the private one on the `PATH` of the command they start |
| config | `~/.metalportkit/metalportkit.toml`, only if there is none |
| coding agents | `metalportkit setup`, see below |
| checks | `metalportkit doctor`, then `tools/selftest.sh` |

Run it again at any time: finished steps are skipped, a newer release replaces the older one, your config stays.

Every download is over https, at a version pinned in `install.sh`, with its SHA-256 checked before use: uv (which fetches Python and checks it against its own list),
rustup (which checks Rust against the signed manifest of the version), the `zstd` sources, the wheels of numpy, the files of the release. The first script itself, and for a clone the
list of sums of the release, are trusted because they come over https from the repository on GitHub.

## Coding agents

```sh
metalportkit setup [--client claude|codex|agy|opencode]... [--all-detected] [--yes] [--dry-run] [--allow-jobs]
metalportkit setup --remove
```

| | Claude Code | Codex | Antigravity (`agy`) | OpenCode 2 |
|---|---|---|---|---|
| skills, as links | `~/.claude/skills` | `~/.agents/skills` | `~/.gemini/config/skills` | `~/.config/opencode/skills` |
| MCP server | `claude mcp add --scope user` | `codex mcp add` | `~/.gemini/config/mcp_config.json` | `opencode.jsonc` or `opencode.json` |
| hooks | `~/.claude/settings.json` | `~/.codex/hooks.json` | `~/.gemini/config/hooks.json` | a plugin, `plugins/metalportkit.js` |
| a guard can ask you | yes | no: it refuses, and the agent asks | yes | no: it refuses, and the agent asks |
| left for you | - | type `/hooks` in Codex and trust the two hooks: it skips new hooks until then | - | - |

- It asks before each change (`--yes` does not), and shows all of them with `--dry-run`. A second run changes nothing.
- Your entries, comments and their order stay. A file that cannot be read is left alone and setup fails. A skill of yours with the same name is left alone.
- An entry for this server that was there keeps its environment variables; only the program changes. `--remove` puts it back.
- Each file is copied to `~/.metalportkit/setup/backups/DATE/` first, readable by you only. `--remove` gives a file its old bytes back when nobody changed it since,
  else it takes out exactly what `~/.metalportkit/setup/state.json` says setup put in.
- The server's entry has absolute paths: the Python of the venv, and the server's file.
- `--allow-jobs` lets `run_job` start jobs. Without it that tool only says what it would do.
- The hooks do nothing to your commands until you configure a guard: [agent/hooks/README.md](../agent/hooks/README.md).
- Restart the agent afterwards.

How this was checked, December 2026, with a private `HOME`: Claude Code 2.1, Codex 0.180 and OpenCode 2.4 connected to the server by their own `mcp list` or settings, and in a session with a stand-in
for the model they passed on the notice and did not run a blocked `rm` (Codex with its flag that skips the trust question). Antigravity 1.6 lists the server; its skills and hooks follow
its documentation and were run by hand, not inside a session, because that needs an account. The tests of the repository use stand-ins for all four.

## Which macOS

GPU work submitted by metalportkit is Metal 4 only; there is no Metal 3 path (`tools/selftest.sh` fails when a Metal 3 queue comes into the tree).

| piece | macOS 26 with Metal 4 | older macOS, or a GPU without Metal 4 (virtual machines, CI runners) |
|---|---|---|
| the pure crates (`metalbits` `deps`, `clock`, `retire`, `encdedup`; framediff), runkit, labfarm, the Python tools | works | works |
| `metalbits::metal`, `framediff-metal` | works | not supported: check `supportsFamily(MTLGPUFamily::Metal4)` first. Their tests and sample print `SKIPPED` |
| `dcap` capture and replay | works | not supported (the build needs the macOS 26 SDK) |
| `runkit-gpucap` | works; its test captures a Metal 4 program | the tool is as before; its test prints `SKIPPED` |

## Options

`--prefix DIR`, `--yes`, `--dry-run`, `--client X`, `--no-setup` (connect no agent), `--no-selftest`, `--build` (build the Rust commands even when prebuilt ones fit), `--toolchain T` (the Rust
version to fetch), `--repo URL` and `--ref REF` (sources with git; also `MPK_INSTALL_REPO`, `MPK_INSTALL_REF`), `--uninstall`. `MPK_PREFIX` sets the default prefix,
`MPK_INSTALL_BASE` another place for the release files (tests, a mirror).

## Doctor

`metalportkit doctor [--json] [--prefix DIR] [--client X]` checks platform, Python and the venv, numpy, zstd, the Rust commands (they are started), Xcode tools and the
Metal compiler (it compiles a three-line kernel: the `metal` file exists even when its toolchain component does not), git, the installed commands, `PATH`, the config file,
(optional) REA, and each coding agent it finds:

- skills: all there, and no link to nothing
- server: registered, not switched off, and it answers `initialize` and lists its tools when started as the agent starts it
- hooks: in place, and both run

It names the project where Claude Code has the server in `enabledMcpjsonServers` and in `disabledMcpjsonServers`: disabled wins, and the tools are missing without a word. An agent that
is not connected is a warning; with `--client X` it is a failure. Each problem prints a `fix:` line. The last line is
`DOCTOR verdict=PASS|WARN|FAIL ok=N warn=N fail=N`; exit 1 only on FAIL. REA is optional: only `revfacts import-rea` uses it.

## Uninstall

`./install.sh --uninstall [--prefix DIR]` (in an install without a clone: `sh ~/.local/share/metalportkit/src/install.sh --uninstall`) runs `metalportkit setup --remove`, then removes the commands, the venv, the
private Python, zstd and Rust, and a source copy it fetched itself. When an agent's settings cannot be restored it stops before it removes anything else. It keeps `~/.metalportkit`
(your config, state and the copies of the agents' files). Use `--dry-run` to see the list first.

## Troubleshooting

- `needed and not here`: run again with `--yes`, or install the named pieces yourself.
- `is not the pinned file`: the download is not what was released. Nothing of it was used; try again, and report it if it stays.
- `bin is not on PATH`: add `export PATH="<prefix>/bin:$PATH"` to your shell profile (the installer does not edit it).
- Homebrew tools are not found over ssh or in `curl | sh`: the installer and doctor look in `/opt/homebrew/bin` and `/usr/local/bin` last.

## Tested

| case | result |
|---|---|
| `curl \| sh` from a release on a clean Mac: empty `HOME`, no git, C compiler, Python, Homebrew or Rust in reach (`tools/test-clean-machine.sh`, in CI) | ok: install, doctor, selftests, agents, second run, uninstall; a changed archive is refused |
| macOS arm64, command line tools there, no Rust, no zstd, system Python 3.9, `--build` | ok: private Rust and zstd, commands built |
| Linux x86_64, from the release files (`tools/test-clean-machine.sh`, in the release workflow) | see the last run of the release workflow |
| uninstall | leaves only `~/.metalportkit`; the agents' files have their old bytes back |

## Making a release

Push the tag `vX.Y.Z`. `.github/workflows/release.yml` builds the archives, runs the clean-machine test on them and puts `install.sh`, `SHA256SUMS`, the sources and the archives on a draft
release. Write its text and publish it; from then on the one command installs it. Started by hand (`workflow_dispatch`), the workflow builds and tests and publishes nothing.
A new version of a pinned download goes into the head of `install.sh`, with its SHA-256.
