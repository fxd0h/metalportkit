# mpk-base

The shared base of metalportkit: layer L0, std only, no build script. Four small modules.

## What it owns

- `digest`: the 128-bit non-cryptographic content digest (one algorithm for the whole repository; vectors in
  [docs/formats.md](../../docs/formats.md)). `probejack` records lane `a`, `framediff` stores the full 32 hex digits.
- `env`: `Settings::from_env_prefix(prefix)` / `from_lookup(prefix, f)`, key `<PREFIX>_<KEY>`, and the env-file
  parser (`<PREFIX>_ENV_FILE`; the environment wins over the file).
- `filehdr`: 4-byte magic + `u32` version (binary) and `# <comp>.<kind> <N>` (text) helpers; readers refuse a newer
  version.
- `exit`: the exit-code constants of ARCHITECTURE.md 3.4.

## What it does not do

Know any component, decide I/O policy, or grow into a utility drawer: a new item needs a second user first.

## Settings

None of its own; `env` serves the settings of other crates (default prefix of each crate: `MPK_<COMP>`).

## Formats

The digest and the header layouts above; see [docs/formats.md](../../docs/formats.md).

## Exit codes

Defines them: `exit::OK` 0, `NEGATIVE` 1, `USAGE` 2, `INPUT` 3, `ENVIRONMENT` 4, `BUSY` 75, `REFUSED` 78,
`TIMEOUT` 124, `WRAPPER_FAILED` 125, `signal(n)` 128+n.
