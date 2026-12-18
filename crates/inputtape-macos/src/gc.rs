//! A small wrapper over Apple's GameController framework (through the `objc2-game-controller` bindings): which controllers
//! are connected, which one was used last, what family it is, and its state as a [`Pad`].
//!
//! Polling, not callbacks: call [`read_active`] once per frame. The framework fills its controller list from the main
//! run loop, so on a program that never runs one (a command-line tool) the list can stay empty.
use crate::family::{classify, Family};
use crate::virtual_pad::{button, Pad};
use objc2::rc::Retained;
use objc2_game_controller::{GCController, GCDevice};

/// What the system says about one controller.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ControllerInfo {
    pub product_category: String,
    pub vendor_name: String,
    pub family: Family,
}

fn info(c: &GCController) -> ControllerInfo {
    // SAFETY: plain property getters on a live controller.
    let (cat, vendor) = unsafe { (c.productCategory().to_string(), c.vendorName().map(|v| v.to_string()).unwrap_or_default()) };
    let family = classify(&cat, &vendor);
    ControllerInfo { product_category: cat, vendor_name: vendor, family }
}

/// Keep receiving input while the application is not frontmost.
pub fn monitor_background(on: bool) {
    // SAFETY: a class property setter.
    unsafe { GCController::setShouldMonitorBackgroundEvents(on) };
}

/// Every connected controller.
pub fn controllers() -> Vec<ControllerInfo> {
    // SAFETY: class method returning an array of live controllers.
    let list = unsafe { GCController::controllers() };
    list.iter().map(|c| info(&c)).collect()
}

fn active_controller() -> Option<Retained<GCController>> {
    // SAFETY: `current` is the controller the user touched last, if any.
    unsafe { GCController::current() }.or_else(|| unsafe { GCController::controllers() }.firstObject())
}

/// The controller used last, or the first one if none has been used.
pub fn active() -> Option<ControllerInfo> {
    active_controller().map(|c| info(&c))
}

/// The state of the active controller in the same shape the virtual keyboard-and-mouse pad produces,
/// so a host can merge the two. Y is up, as the pad convention (and the virtual pad) has it.
pub fn read_active() -> Option<(ControllerInfo, Pad)> {
    let c = active_controller()?;
    let i = info(&c);
    // SAFETY: getters on a live profile; the profile is read on the calling thread.
    let pad = unsafe {
        let g = c.extendedGamepad()?;
        let mut p = Pad::default();
        let mut set = |down: bool, bit: u32| if down { p.buttons |= bit };
        set(g.buttonA().isPressed(), button::A);
        set(g.buttonB().isPressed(), button::B);
        set(g.buttonX().isPressed(), button::X);
        set(g.buttonY().isPressed(), button::Y);
        let d = g.dpad();
        set(d.up().isPressed(), button::UP);
        set(d.down().isPressed(), button::DOWN);
        set(d.left().isPressed(), button::LEFT);
        set(d.right().isPressed(), button::RIGHT);
        set(g.leftShoulder().isPressed(), button::LB);
        set(g.rightShoulder().isPressed(), button::RB);
        set(g.leftThumbstickButton().is_some_and(|b| b.isPressed()), button::LS);
        set(g.rightThumbstickButton().is_some_and(|b| b.isPressed()), button::RS);
        set(g.buttonMenu().isPressed(), button::MENU);
        set(g.buttonOptions().is_some_and(|b| b.isPressed()), button::VIEW);
        p.left_trigger = g.leftTrigger().value();
        p.right_trigger = g.rightTrigger().value();
        p.left_x = g.leftThumbstick().xAxis().value();
        p.left_y = g.leftThumbstick().yAxis().value();
        p.right_x = g.rightThumbstick().xAxis().value();
        p.right_y = g.rightThumbstick().yAxis().value();
        p
    };
    Some((i, pad))
}
