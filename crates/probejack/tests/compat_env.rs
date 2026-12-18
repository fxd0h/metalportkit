//! The old variable names (`PROBEJACK_*`, `PROBEJACK_CONFIG`) still work for one release (ARCHITECTURE.md 3.2).
#[test]
fn old_names_and_old_config_file_still_work() {
    let pid = std::process::id();
    let base = std::env::var_os("MPK_TEST_DIR").map(std::path::PathBuf::from).unwrap_or_else(|| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../target/mpk-test"));
    std::fs::create_dir_all(&base).unwrap();
    let cfg = base.join(format!("pj-compat-{pid}.env"));
    let shm = format!("pj-compat-{pid}");
    std::fs::write(&cfg, format!("PROBEJACK_SHM={shm}\nPROBEJACK_CAP_LOG2=9\n")).unwrap();
    for k in ["MPK_PROBEJACK_LEVEL", "MPK_PROBEJACK_SHM", "MPK_PROBEJACK_CAP_LOG2", "MPK_PROBEJACK_OUT", "MPK_PROBEJACK_ENV_FILE"] {
        std::env::remove_var(k);
    }
    std::env::set_var("PROBEJACK", "frames");
    std::env::set_var("PROBEJACK_CONFIG", &cfg);
    assert_eq!(probejack::init_from_env(), probejack::level::FRAMES);
    let m = ringtrace::attach(&shm).expect("ring named by the old config file");
    assert_eq!(m.header().cap_log2, 9);
    probejack::shutdown();
    ringtrace::unlink(&shm);
}
