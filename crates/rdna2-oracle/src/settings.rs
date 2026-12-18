//! Settings of the oracle (ARCHITECTURE.md 3.2): `MPK_RDNA2_<KEY>` through `mpk-base`, read in this module only.
//! `TRACE`, `CUBELOG` (debug prints), `BIAS_ULPS`, `INTERVAL`, `FILTER_BITS`, `F16FILTER`, `CL_MIN_LOD`,
//! `LDS_FACE_EXEMPT`. A harness that wants no environment reads uses the setters (`set_bias`, `set_f16_unrounded`).

use mpk_base::env::Settings;
use std::sync::OnceLock;

pub(crate) fn get(key: &str) -> Option<String> {
    static S: OnceLock<Settings> = OnceLock::new();
    S.get_or_init(|| Settings::from_env_prefix("MPK_RDNA2")).get(key)
}

pub(crate) fn trace_set() -> bool {
    static T: OnceLock<bool> = OnceLock::new();
    *T.get_or_init(|| get("TRACE").is_some())
}

pub(crate) fn cubelog_set() -> bool {
    static T: OnceLock<bool> = OnceLock::new();
    *T.get_or_init(|| get("CUBELOG").is_some())
}
