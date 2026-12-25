# mpk-base

Four small helpers for tools that write files other tools read: a 128-bit content digest, settings from the environment, versioned
file headers, and exit codes. For Rust programs that want no dependencies: std only, no build script.

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. The other crates there build on it (layer L0).

```rust
use mpk_base::{digest::digest, env::Settings, filehdr};

assert_eq!(digest(b"abc").hex(), "3393659aa7a09c205fb9cc9b7cc3f805");

// The prefix is yours: this reads MYAPP_LEVEL, and the file named by MYAPP_ENV_FILE.
let settings = Settings::from_env_prefix("MYAPP");
let _level = settings.get_u64("LEVEL").unwrap_or(0);

// A reader takes the versions it knows and refuses a newer one.
let header = filehdr::encode(*b"DEMO", 2);
assert_eq!(filehdr::check(&header, *b"DEMO", 2).unwrap(), 2);
assert!(filehdr::check(&header, *b"DEMO", 1).is_err());
```

## What it owns

- `digest`: the 128-bit non-cryptographic content digest (one algorithm for the whole repository; vectors in
  [docs/formats.md](https://github.com/fxd0h/metalportkit/blob/main/docs/formats.md)). `probejack` records lane `a`, `framediff` stores the full 32 hex digits.
- `env`: `Settings::from_env_prefix(prefix)` / `from_lookup(prefix, f)`, key `<PREFIX>_<KEY>`, and the env-file
  parser (`<PREFIX>_ENV_FILE`; the environment wins over the file).
- `filehdr`: 4-byte magic + `u32` version (binary) and `# <comp>.<kind> <N>` (text) helpers; readers refuse a newer
  version.
- `exit`: the exit-code constants of ARCHITECTURE.md 3.4.

## What it does not do

The digest finds changes; it is not cryptographic. The crate does not know any component, decide I/O policy, or grow into a utility drawer: a new item needs a second user first.

## Settings

None of its own; `env` serves the settings of other crates (default prefix of each crate: `MPK_<COMP>`).

## Formats

The digest and the header layouts above; see [docs/formats.md](https://github.com/fxd0h/metalportkit/blob/main/docs/formats.md).

## Exit codes

Defines them: `exit::OK` 0, `NEGATIVE` 1, `USAGE` 2, `INPUT` 3, `ENVIRONMENT` 4, `BUSY` 75, `REFUSED` 78,
`TIMEOUT` 124, `WRAPPER_FAILED` 125, `signal(n)` 128+n.
