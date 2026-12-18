//! A tool changes the level of a running program through the control block; no relink, no call-site cost.
use probejack::{Ctl, CtlWord};

#[test]
fn tool_toggles_level() {
    let pid = std::process::id();
    let ctl = format!("pj-ctl-{pid}");
    let shm = format!("pj-cs-{pid}");
    std::env::set_var("MPK_PROBEJACK_LEVEL", "off");
    std::env::set_var("MPK_PROBEJACK_CTL", &ctl);
    std::env::set_var("MPK_PROBEJACK_SHM", &shm);
    std::env::set_var("MPK_PROBEJACK_CAP_LOG2", "9");
    assert_eq!(probejack::init_from_env(), 0);
    assert_eq!(probejack::level(), 0);

    let tool = Ctl::open(&ctl, false).expect("tool attaches");
    assert_eq!(tool.get(CtlWord::Pid), pid);
    assert!(tool.request(probejack::level::FRAMES | probejack::level::COUNTERS, 2000), "program acknowledges");
    assert_eq!(probejack::level(), 10);
    assert_eq!(tool.get(CtlWord::Level), 10);
    probejack::pj_counter!("c", 5);
    assert_eq!(probejack::counter_value("c"), 5);
    assert!(tool.request(0, 2000));
    probejack::pj_counter!("c", 5);
    assert_eq!(probejack::counter_value("c"), 5, "off again: nothing counted");
    assert!(tool.get(CtlWord::Heartbeat) > 0);
    probejack::shutdown();
    ringtrace::unlink(&shm);
    ringtrace::unlink(&ctl);
}
