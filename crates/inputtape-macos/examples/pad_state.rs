// cargo run --release --features gamecontroller --example pad_state
// Prints the connected controllers and the active one's state for three seconds. Runs the main run loop so that the framework can report controllers.
use inputtape_macos::gc;
fn main() {
    gc::monitor_background(true);
    for _ in 0..30 {
        std::thread::sleep(std::time::Duration::from_millis(100));
        // SAFETY-free: the run loop is pumped through the C API.
        unsafe extern "C" { fn CFRunLoopRunInMode(mode: *const std::ffi::c_void, secs: f64, ret: u8) -> i32; static kCFRunLoopDefaultMode: *const std::ffi::c_void; }
        unsafe { CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.0, 1) };
    }
    println!("controllers: {:?}", gc::controllers());
    match gc::read_active() {
        Some((i, p)) => println!("active: {} ({:?})  buttons={:#x} lt={} rt={} left=({}, {})", i.product_category, i.family, p.buttons, p.left_trigger, p.right_trigger, p.left_x, p.left_y),
        None => println!("no controller connected"),
    }
}
