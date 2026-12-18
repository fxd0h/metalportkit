//! Everything off (init never called): call sites do nothing and do not evaluate their arguments.
use probejack::{pj_counter, pj_digest, pj_event, pj_gpu_time, pj_pass_begin};
use std::cell::Cell;

#[test]
fn off_is_inert() {
    let evaluated = Cell::new(0u32);
    let touch = || {
        evaluated.set(evaluated.get() + 1);
        1u64
    };
    assert_eq!(probejack::level(), 0);
    for _ in 0..1000 {
        pj_event!(0x1000, touch(), touch());
        pj_pass_begin!("never");
        pj_gpu_time!("never", touch());
        pj_digest!("never", { touch(); &[0u8; 4][..] });
        pj_counter!("never", touch());
        probejack::frame_begin(1);
        probejack::frame_end(1);
    }
    assert_eq!(evaluated.get(), 0, "arguments must not be evaluated when off");
    assert_eq!(probejack::counter_value("never"), 0);
    assert!(probejack::name_of(probejack::kind::PASS, 0).is_none(), "off call sites must not even intern names");
}

#[test]
fn init_with_nothing_set_stays_off_and_writes_nothing() {
    for k in ["MPK_PROBEJACK_LEVEL", "MPK_PROBEJACK_SHM", "MPK_PROBEJACK_OUT", "MPK_PROBEJACK_CTL", "MPK_PROBEJACK_ENV_FILE"] {
        std::env::remove_var(k);
    }
    assert_eq!(probejack::init_from_env(), 0);
    assert_eq!(probejack::level(), 0);
}
