//! Settings lookup and the deprecated names (`PROBEJACK_*`, `PROBEJACK_CONFIG`), read only here (ARCHITECTURE.md 3.2).
//! The current names are `MPK_PROBEJACK_<KEY>` (the level is `MPK_PROBEJACK_LEVEL`, was `PROBEJACK`). An env file is
//! named by `MPK_PROBEJACK_ENV_FILE` and parsed by `mpk-base`; the old `PROBEJACK_CONFIG` file still works for one
//! release, with one warning on stderr, and is removed in the next minor release.

use mpk_base::env::{parse_env_file, Settings};
use std::collections::HashMap;
use std::sync::OnceLock;

pub(crate) const PREFIX: &str = "MPK_PROBEJACK";

fn warn(old: &str, new: &str) {
    use std::sync::Once;
    static W: Once = Once::new();
    W.call_once(|| eprintln!("probejack: {old} is deprecated, use {new} (old names are removed in the next release)"));
}

/// `MPK_PROBEJACK_LEVEL` -> `PROBEJACK`, `MPK_PROBEJACK_X` -> `PROBEJACK_X`.
fn legacy_name(full: &str) -> String {
    if full == "MPK_PROBEJACK_LEVEL" {
        "PROBEJACK".to_string()
    } else {
        full.strip_prefix("MPK_").unwrap_or(full).to_string()
    }
}

fn legacy_file() -> &'static HashMap<String, String> {
    static F: OnceLock<HashMap<String, String>> = OnceLock::new();
    F.get_or_init(|| {
        let mut m = HashMap::new();
        if let Some(Ok(text)) = std::env::var_os("PROBEJACK_CONFIG").map(std::fs::read_to_string) {
            warn("PROBEJACK_CONFIG", "MPK_PROBEJACK_ENV_FILE");
            m.extend(parse_env_file(&text));
        }
        m
    })
}

fn lookup(full: &str) -> Option<String> {
    if let Ok(v) = std::env::var(full) {
        return Some(v);
    }
    let old = legacy_name(full);
    if let Ok(v) = std::env::var(&old) {
        warn(&old, full);
        return Some(v);
    }
    legacy_file().get(&old).cloned()
}

/// A setting by key (`SHM`, `OUT`, `LEVEL`...): the environment, then the env file, then the old names.
pub(crate) fn setting(key: &str) -> Option<String> {
    static S: OnceLock<Settings> = OnceLock::new();
    S.get_or_init(|| Settings::from_lookup(PREFIX, lookup)).get(key)
}
