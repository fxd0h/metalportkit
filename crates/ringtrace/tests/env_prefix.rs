//! `init_from_env_prefix`: a program with its own variable names (`<PREFIX>_SHM`, `_CAP_LOG2`, `_PREFAULT`).
use ringtrace::{attach, drain, unlink, REC};

#[test]
fn custom_prefix_starts_tracing_with_its_own_names() {
    let name = format!("rt-pf-{}", std::process::id());
    assert!(!ringtrace::init_from_env_prefix("RT_TEST_PFX"), "unset: tracing stays off");
    std::env::set_var("RT_TEST_PFX_SHM", &name);
    std::env::set_var("RT_TEST_PFX_CAP_LOG2", "9");
    std::env::set_var("RT_TEST_PFX_PREFAULT", "0");
    assert!(ringtrace::init_from_env_prefix("RT_TEST_PFX"));
    assert!(ringtrace::enabled());
    let m = attach(&name).unwrap();
    assert_eq!(m.header().cap_log2, 9);
    for i in 0..100u64 {
        ringtrace::emit(0x200, i, 0);
    }
    let mut v = Vec::new();
    assert_eq!(drain(&m, 0, &mut v, u64::MAX, true), 100);
    assert_eq!(v.len(), 100 * REC);
    ringtrace::shutdown();
    unlink(&name);
}
