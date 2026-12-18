//! The old variable names (`RINGTRACE_*`) still start tracing for one release (ARCHITECTURE.md 3.2).
use ringtrace::{attach, unlink};

#[test]
fn old_names_still_work_through_init_from_env() {
    let name = format!("rt-compat-{}", std::process::id());
    std::env::remove_var("MPK_RINGTRACE_SHM");
    std::env::set_var("RINGTRACE_SHM", &name);
    std::env::set_var("RINGTRACE_CAP_LOG2", "9");
    assert!(ringtrace::init_from_env());
    let m = attach(&name).unwrap();
    assert_eq!(m.header().cap_log2, 9);
    ringtrace::shutdown();
    unlink(&name);
}
