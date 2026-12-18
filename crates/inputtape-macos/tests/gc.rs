#![cfg(all(target_os = "macos", feature = "gamecontroller"))]
// These run without a controller attached: they check that the wrapper links, calls the framework and returns an empty or valid answer.
#[test]
fn listing_and_reading_do_not_crash_and_agree() {
    inputtape_macos::gc::monitor_background(false);
    let list = inputtape_macos::gc::controllers();
    let active = inputtape_macos::gc::active();
    assert_eq!(list.is_empty(), active.is_none());
    if let Some((info, pad)) = inputtape_macos::gc::read_active() {
        assert_eq!(Some(info.clone()), active);
        assert!(pad.left_trigger >= 0.0 && pad.left_trigger <= 1.0 && pad.left_x.abs() <= 1.0);
    }
}
