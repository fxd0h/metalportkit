/// What the host tells the library about "now". Both fields are the host's own numbers.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Clock {
    /// Frames (or ticks) since the host started counting. Any monotonic counter works.
    pub frame: u64,
    /// Wall time in microseconds since an arbitrary start. Monotonic.
    pub wall_us: u64,
}

/// Where a record sits on the tape: absolute clocks, plus the same clocks since the current phase began.
/// Phase 0 is the implicit phase "start": it begins with the tape.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Stamp {
    pub frame: u64,
    pub phase: u32,
    pub phase_frame: u64,
    pub wall_us: u64,
    pub phase_wall_us: u64,
}

/// One gamepad: a button bitmask (bit meaning is the host's), two triggers (0..1) and four stick axes (-1..1).
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct PadState {
    pub buttons: u32,
    pub left_trigger: f32,
    pub right_trigger: f32,
    pub left_x: f32,
    pub left_y: f32,
    pub right_x: f32,
    pub right_y: f32,
}

impl PadState {
    /// Nothing pressed, sticks and triggers at rest.
    pub fn is_neutral(&self) -> bool {
        *self == PadState::default()
    }
}

/// One key that is currently down. `code` and `scan` are whatever the host uses; `ch` is the text it produces
/// (a Unicode scalar value, 0 for none).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, PartialOrd, Ord)]
pub struct KeyState {
    pub code: u32,
    pub scan: u32,
    pub ch: u32,
    pub dead: bool,
}

/// Mouse state: buttons, position in the host's units and the wheel as a running total.
/// (A running total, not a delta, so that "hold the last state" is correct when frames are skipped.
/// The consumer subtracts the previous sample to get movement.)
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct MouseState {
    pub buttons: u32,
    pub x: f32,
    pub y: f32,
    pub wheel_x: f32,
    pub wheel_y: f32,
}

impl MouseState {
    pub fn is_neutral(&self) -> bool {
        self.buttons == 0
    }
}
