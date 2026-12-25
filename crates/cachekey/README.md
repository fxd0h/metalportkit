# cachekey

Cache keys without guessing, for programs whose caches depend on environment variables: which cache does this run need, and is it
complete?

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. It works without the rest. The program that decides a launch from it is `cachekey-gate`, in
[cachekey-tools](https://github.com/fxd0h/metalportkit/tree/main/crates/cachekey-tools).

```rust
use cachekey::{classify, OwnedRules, Stamp};

let rules = OwnedRules::parse("# cachekey.rules 1\nprefix\tAPP_\nswitch\tAPP_FAST\nvolatile-suffix\t_DIR\n").unwrap();
let views = rules.views();
let env = |fast: &str, dir: &str| vec![("APP_FAST".to_string(), fast.to_string()), ("APP_OUT_DIR".to_string(), dir.to_string())];

let a = classify(&views.rules(), "build-1", env("1", "/a"));
let b = classify(&views.rules(), "build-1", env("1", "/b"));    // only a place changed
let c = classify(&views.rules(), "build-1", env("0", "/a"));    // a switch changed
assert_eq!(a.fingerprint, b.fingerprint);
assert_ne!(a.fingerprint, c.fingerprint);

// A check that counted nothing proves nothing.
assert_eq!(Stamp::default().percent(), 0.0);
```

A project describes its environment variables once
(a prefix, which names are per-entry switches, which are places or probes) and every script asks the project's binary,
which calls this crate, instead of guessing a key.

- `Rules` + `classify`: sort an environment into `switches` (keyed per cache entry by the entries that read them),
  `other` (behaviour a script cannot classify: part of the fingerprint), `ignored` (places, probes: no key).
- `Report::fingerprint`: the whole environment as one 16-hex name. An index, never the entry key.
- `Stamp`, `write_stamp`, `read_stamps`: a check that was made with exactly this environment writes `have/need` for the
  list it checked; stamps of several lists add up.

Generic: no project names. The host project keeps its prefix and lists in one adapter file.

## Fail-closed rules (11 Dec review)

- One derivation: the program, the prebake and every checker classify with the same rules file
  (`# cachekey.rules 1`, one `KIND<TAB>VALUE` per line: `prefix`, `switch`, `folder`, `volatile`, `volatile-suffix`,
  `affecting`, `not-affecting`). The program embeds it with `include_str!`; tools read it (`OwnedRules::parse`).
- Names on no list are `Report::unknown`: counted in the fingerprint and reported, never hashed silently. Adding a
  name to the `affecting` list does not change any fingerprint; `not-affecting` (per-run knobs) drops it.
- `Stamp::percent` is 0 when `need == 0`: a check that counted nothing proved nothing.
- Stamp format `# cachekey.stamp 2`: `have`, `need`, `how`, `list` (digest of the checked list), `host`,
  `cache_path` (canonical), `build`. Version-1 stamps (no header) still parse, with `version = 1`; the gate refuses them.
- The launch decision is not here: it is `cachekey-gate` (crate `cachekey-tools`, L4).
