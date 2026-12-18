# cachekey-tools

`cachekey-gate`: the launch decision over [`cachekey`](../cachekey) completeness stamps (layer L4: a process, never
linked into the program under test). The library computes the fingerprint and reads and writes stamps; this tool
decides.

## What it owns

- `check`: refuse (exit 78) unless the stamps of this environment's fingerprint prove the cache complete. Fail closed:
  no stamp, an unreadable or old (version 1) stamp, `need=0` in any stamp, a build, host, canonical cache path or list
  digest that differs from the run's, a required list without a stamp, or a total below `--require` (default 100) is
  refused. `--dry` reports only, exits 0 and says so on stderr.
- `fingerprint`: the fingerprint of an environment, computed by `cachekey::classify` with the project's rules file:
  the same function the program and the prebake call. Names on no list are printed (counted, never silent).
- `stamp`: write the stamp of one checked list, with host, canonical cache directory, build id and list digest.

## What it does not do

Build or fill a cache, schedule prebakes (that is `labfarm`), know a project's variable names (they are in the
project's rules file, format `# cachekey.rules 1`, see the `cachekey` README).

## Settings

Flags only (see `cachekey-gate --help`). The environment checked is the process environment (names with the rules'
prefix) plus `--env-file` files; `--no-process-env` uses only the files.

## Formats

Reads `cachekey.rules 1` and `cachekey.stamp 2` (both documented in `crates/cachekey/README.md`). Summary line:
`CACHEKEY verdict=COMPLETE|REFUSED|REPORT-ONLY|STAMPED|FINGERPRINT fingerprint=.. have=.. need=.. unknown=..`.

## Exit codes

0 complete (or `--dry`), 78 refused, 2 usage, 3 rules or env file unreadable, 4 cache directory not writable (stamp).

## Stamp reuse between equivalent environments (`cachekey-gate reuse`)

A program names its stamps by the fingerprint of its own rules. When the rules later mark a name `not-affecting`
(a per-run knob), environments that differ only by it share one fingerprint under the current rules. `reuse`
records `program fp -> current fp` in `DIR/stamps-allow.tsv` and, when the program fp has no stamp, copies the
stamps of an indexed equivalent fp (same current fp, same rules digest, >= `--require`) under the program fp
(`how` gains `alias-of=`; list, host, cache path and build kept, so `check` still matches them). A cache switch
gives another current fingerprint: `NEED` (exit 78), run the check. Library: `cachekey::{record_equivalence,
find_equivalent, alias_stamps, stamps_percent}`.
