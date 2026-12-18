//! Deprecated variable names (`RINGTRACE_*`), read only here (ARCHITECTURE.md 3.2). The current names are
//! `MPK_RINGTRACE_*`. The old ones still work, with one warning on stderr, and are removed in the next minor release.

/// The default prefix of [`crate::init_from_env`].
pub(crate) const PREFIX: &str = "MPK_RINGTRACE";
const LEGACY: &str = "RINGTRACE";

fn warn(key: &str) {
    use std::sync::Once;
    static W: Once = Once::new();
    W.call_once(|| eprintln!("ringtrace: {LEGACY}_{key} is deprecated, use {PREFIX}_{key} (the old name is removed in the next release)"));
}

/// The prefix `init_from_env` uses: the current one, or the old one when only the old `_SHM` variable is set.
pub(crate) fn default_prefix() -> &'static str {
    if std::env::var_os(format!("{PREFIX}_SHM")).is_none() && std::env::var_os(format!("{LEGACY}_SHM")).is_some() {
        warn("SHM");
        return LEGACY;
    }
    PREFIX
}

/// `<PREFIX>_<key>`, else the old name.
pub(crate) fn var_os(key: &str) -> Option<std::ffi::OsString> {
    std::env::var_os(format!("{PREFIX}_{key}")).or_else(|| {
        let v = std::env::var_os(format!("{LEGACY}_{key}"));
        if v.is_some() {
            warn(key);
        }
        v
    })
}
