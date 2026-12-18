//! Keyboard and mouse as a virtual gamepad: keys and mouse buttons are bound to pad targets (WASD to the left stick,
//! the mouse to the right stick, buttons, triggers with a ramp). Pure and deterministic: the host feeds events and a time
//! step, [`State::step`] returns the pad ([`Pad`]); nothing here reads a clock or the operating system.
//!
//! A host merges the result into a physical pad only when [`Pad::is_neutral`] is false, so the controller path is unchanged while
//! no key or mouse input is in use.
//!
//! Key codes are macOS virtual key codes (the `keyCode` of an `NSEvent`). The settings file is text; see [`Config::to_text`].

/// A pad button bit in [`Pad::buttons`].
pub mod button {
    pub const A: u32 = 1;
    pub const B: u32 = 1 << 1;
    pub const X: u32 = 1 << 2;
    pub const Y: u32 = 1 << 3;
    pub const UP: u32 = 1 << 4;
    pub const DOWN: u32 = 1 << 5;
    pub const LEFT: u32 = 1 << 6;
    pub const RIGHT: u32 = 1 << 7;
    pub const LB: u32 = 1 << 8;
    pub const RB: u32 = 1 << 9;
    pub const LS: u32 = 1 << 10;
    pub const RS: u32 = 1 << 11;
    pub const MENU: u32 = 1 << 12;
    pub const VIEW: u32 = 1 << 13;
}

/// What an input can be bound to.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Target {
    LsUp,
    LsDown,
    LsLeft,
    LsRight,
    RsUp,
    RsDown,
    RsLeft,
    RsRight,
    A,
    B,
    X,
    Y,
    DUp,
    DDown,
    DLeft,
    DRight,
    Lb,
    Rb,
    Ls,
    Rs,
    Menu,
    View,
    Lt,
    Rt,
}

impl Target {
    pub const ALL: [Target; 24] = [
        Target::LsUp, Target::LsDown, Target::LsLeft, Target::LsRight,
        Target::RsUp, Target::RsDown, Target::RsLeft, Target::RsRight,
        Target::A, Target::B, Target::X, Target::Y,
        Target::DUp, Target::DDown, Target::DLeft, Target::DRight,
        Target::Lb, Target::Rb, Target::Ls, Target::Rs,
        Target::Menu, Target::View, Target::Lt, Target::Rt,
    ];

    /// The stable name used in the settings file.
    pub fn name(self) -> &'static str {
        match self {
            Target::LsUp => "ls_up",
            Target::LsDown => "ls_down",
            Target::LsLeft => "ls_left",
            Target::LsRight => "ls_right",
            Target::RsUp => "rs_up",
            Target::RsDown => "rs_down",
            Target::RsLeft => "rs_left",
            Target::RsRight => "rs_right",
            Target::A => "a",
            Target::B => "b",
            Target::X => "x",
            Target::Y => "y",
            Target::DUp => "dpad_up",
            Target::DDown => "dpad_down",
            Target::DLeft => "dpad_left",
            Target::DRight => "dpad_right",
            Target::Lb => "lb",
            Target::Rb => "rb",
            Target::Ls => "ls_click",
            Target::Rs => "rs_click",
            Target::Menu => "menu",
            Target::View => "view",
            Target::Lt => "lt",
            Target::Rt => "rt",
        }
    }

    /// The label the menu shows.
    pub fn label(self) -> &'static str {
        match self {
            Target::LsUp => "Move forward",
            Target::LsDown => "Move back",
            Target::LsLeft => "Move left",
            Target::LsRight => "Move right",
            Target::RsUp => "Look up (keys)",
            Target::RsDown => "Look down (keys)",
            Target::RsLeft => "Look left (keys)",
            Target::RsRight => "Look right (keys)",
            Target::A => "A button",
            Target::B => "B button",
            Target::X => "X button",
            Target::Y => "Y button",
            Target::DUp => "D-pad up",
            Target::DDown => "D-pad down",
            Target::DLeft => "D-pad left",
            Target::DRight => "D-pad right",
            Target::Lb => "Left bumper",
            Target::Rb => "Right bumper",
            Target::Ls => "Left stick click",
            Target::Rs => "Right stick click",
            Target::Menu => "Menu",
            Target::View => "View",
            Target::Lt => "Left trigger",
            Target::Rt => "Right trigger",
        }
    }

    pub fn from_name(s: &str) -> Option<Target> {
        Target::ALL.into_iter().find(|t| t.name() == s)
    }
}

/// A keyboard key (macOS virtual key code), a mouse button or a wheel direction.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Input {
    Key(u16),
    Mouse(u8),
    WheelUp,
    WheelDown,
}

impl Input {
    /// `K13`, `M0`, `WU`, `WD`.
    pub fn encode(self) -> String {
        match self {
            Input::Key(k) => format!("K{k}"),
            Input::Mouse(b) => format!("M{b}"),
            Input::WheelUp => "WU".into(),
            Input::WheelDown => "WD".into(),
        }
    }

    pub fn decode(s: &str) -> Option<Input> {
        match s {
            "WU" => Some(Input::WheelUp),
            "WD" => Some(Input::WheelDown),
            _ => match s.split_at_checked(1)? {
                ("K", n) => n.parse().ok().map(Input::Key),
                ("M", n) => n.parse().ok().map(Input::Mouse),
                _ => None,
            },
        }
    }

    /// A short name for the rebinding screen.
    pub fn name(self) -> String {
        match self {
            Input::Mouse(0) => "Left click".into(),
            Input::Mouse(1) => "Right click".into(),
            Input::Mouse(2) => "Middle click".into(),
            Input::Mouse(n) => format!("Mouse {}", n + 1),
            Input::WheelUp => "Wheel up".into(),
            Input::WheelDown => "Wheel down".into(),
            Input::Key(k) => key_name(k).map_or_else(|| format!("Key {k}"), str::to_string),
        }
    }
}

/// The name of a macOS virtual key code.
pub fn key_name(code: u16) -> Option<&'static str> {
    Some(match code {
        0 => "A", 11 => "B", 8 => "C", 2 => "D", 14 => "E", 3 => "F", 5 => "G", 4 => "H", 34 => "I",
        38 => "J", 40 => "K", 37 => "L", 46 => "M", 45 => "N", 31 => "O", 35 => "P", 12 => "Q",
        15 => "R", 1 => "S", 17 => "T", 32 => "U", 9 => "V", 13 => "W", 7 => "X", 16 => "Y", 6 => "Z",
        18 => "1", 19 => "2", 20 => "3", 21 => "4", 23 => "5", 22 => "6", 26 => "7", 28 => "8",
        25 => "9", 29 => "0",
        49 => "Space", 36 => "Return", 48 => "Tab", 51 => "Delete", 53 => "Esc", 117 => "Fwd Delete",
        123 => "Left", 124 => "Right", 125 => "Down", 126 => "Up",
        56 => "Left Shift", 60 => "Right Shift", 59 => "Left Ctrl", 62 => "Right Ctrl",
        58 => "Left Opt", 61 => "Right Opt", 55 => "Left Cmd", 54 => "Right Cmd", 57 => "Caps Lock",
        27 => "-", 24 => "=", 33 => "[", 30 => "]", 41 => ";", 39 => "'", 43 => ",", 47 => ".",
        44 => "/", 42 => "\\", 50 => "`",
        122 => "F1", 120 => "F2", 99 => "F3", 118 => "F4", 96 => "F5", 97 => "F6", 98 => "F7",
        100 => "F8", 101 => "F9", 109 => "F10", 103 => "F11", 111 => "F12",
        _ => return None,
    })
}

/// The default layout: what a PC shooter does.
pub fn shooter_binds() -> Vec<(Input, Target)> {
    use Input::{Key, Mouse, WheelDown, WheelUp};
    vec![
        (Key(13), Target::LsUp),    // W
        (Key(1), Target::LsDown),   // S
        (Key(0), Target::LsLeft),   // A
        (Key(2), Target::LsRight),  // D
        (Key(49), Target::A),       // Space
        (Key(8), Target::B),        // C
        (Key(15), Target::X),       // R
        (Key(14), Target::Y),       // E
        (Key(12), Target::Lb),      // Q
        (Key(3), Target::Rb),       // F
        (Key(56), Target::Ls),      // Left Shift (sprint)
        (Mouse(2), Target::Rs),     // middle click
        (Mouse(0), Target::Rt),     // fire
        (Mouse(1), Target::Lt),     // aim
        (Key(48), Target::View),    // Tab
        (Key(36), Target::Menu),    // Return
        (Key(126), Target::DUp),
        (Key(125), Target::DDown),
        (Key(123), Target::DLeft),
        (Key(124), Target::DRight),
        (WheelUp, Target::DUp),
        (WheelDown, Target::DDown),
    ]
}

/// The driving preset: W / S are the triggers (accelerate, brake and reverse), A / D steer, Space is the handbrake button (RB).
/// The trigger and bumper roles follow the usual console driving layout.
pub fn driving_binds() -> Vec<(Input, Target)> {
    use Input::{Key, Mouse, WheelDown, WheelUp};
    vec![
        (Key(13), Target::Rt),      // W accelerate
        (Key(1), Target::Lt),       // S brake / reverse
        (Key(0), Target::LsLeft),   // A steer left
        (Key(2), Target::LsRight),  // D steer right
        (Key(49), Target::Rb),      // Space handbrake
        (Key(8), Target::B),        // C
        (Key(15), Target::X),       // R
        (Key(14), Target::Y),       // E
        (Key(12), Target::Lb),      // Q
        (Key(3), Target::A),        // F enter / exit
        (Key(56), Target::Ls),      // Left Shift
        (Mouse(2), Target::Rs),     // middle click
        (Mouse(0), Target::Rt),     // left click
        (Mouse(1), Target::Lt),     // right click
        (Key(48), Target::View),    // Tab
        (Key(36), Target::Menu),    // Return
        (Key(126), Target::DUp),
        (Key(125), Target::DDown),
        (Key(123), Target::DLeft),
        (Key(124), Target::DRight),
        (WheelUp, Target::DUp),
        (WheelDown, Target::DDown),
    ]
}

/// The tuning and the bindings.
#[derive(Clone, Debug, PartialEq)]
pub struct Config {
    pub enabled: bool,
    /// Mouse sensitivity, 1.0 = a 1600 counts/s sweep is full deflection.
    pub sens: f32,
    pub invert_y: bool,
    /// Smoothing time constant of the mouse, ms (0 = none).
    pub smooth_ms: f32,
    /// Inner dead zone to skip, 0 to 0.5: a moving mouse starts the stick this far out.
    pub anti_dz: f32,
    /// Time a trigger key takes from 0 to 1, ms (0 = instant).
    pub ramp_ms: f32,
    pub binds: Vec<(Input, Target)>,
}

impl Default for Config {
    fn default() -> Self {
        Config { enabled: true, sens: 1.0, invert_y: false, smooth_ms: 15.0, anti_dz: 0.1, ramp_ms: 60.0, binds: shooter_binds() }
    }
}

impl Config {
    /// The target `input` is bound to (the first), if any.
    pub fn target_of(&self, input: Input) -> Option<Target> {
        self.binds.iter().find(|(i, _)| *i == input).map(|(_, t)| *t)
    }

    /// Whether `input` is bound.
    pub fn binds_input(&self, input: Input) -> bool {
        self.enabled && self.target_of(input).is_some()
    }

    /// Binds `input` to `target` alone: other targets lose the input, and `target` loses its other
    /// inputs (one input a target, as the rebinding screen shows).
    pub fn rebind(&mut self, target: Target, input: Input) {
        self.binds.retain(|(i, t)| *i != input && *t != target);
        self.binds.push((input, target));
    }

    /// The other target that already has `input`, if it is not `target`.
    pub fn conflict(&self, target: Target, input: Input) -> Option<Target> {
        self.target_of(input).filter(|t| *t != target)
    }

    /// Gives `input` to `target` and hands `target`'s inputs to the target that had `input` (a swap). With no conflict it is a rebind.
    pub fn swap(&mut self, target: Target, input: Input) {
        let Some(other) = self.target_of(input).filter(|t| *t != target) else {
            self.rebind(target, input);
            return;
        };
        let mine: Vec<Input> = self.binds.iter().filter(|(_, t)| *t == target).map(|(i, _)| *i).collect();
        self.binds.retain(|(i, t)| *i != input && *t != target && !(*t == other && *i == input));
        self.binds.push((input, target));
        for i in mine {
            self.binds.retain(|(x, _)| *x != i);
            self.binds.push((i, other));
        }
    }

    /// Puts `target` back to its default inputs in `defaults` (a preset): they are taken from whoever has them.
    pub fn reset_target(&mut self, target: Target, defaults: &[(Input, Target)]) {
        let want: Vec<Input> = defaults.iter().filter(|(_, t)| *t == target).map(|(i, _)| *i).collect();
        self.binds.retain(|(i, t)| *t != target && !want.contains(i));
        for i in want {
            self.binds.push((i, target));
        }
    }

    /// Whether the bindings are exactly `preset`'s (order ignored).
    pub fn is_preset(&self, preset: &[(Input, Target)]) -> bool {
        self.binds.len() == preset.len() && preset.iter().all(|p| self.binds.contains(p))
    }

    /// Removes every input of `target`.
    pub fn clear(&mut self, target: Target) {
        self.binds.retain(|(_, t)| *t != target);
    }

    /// The inputs bound to `target`, as one label (`W`, `Up / Wheel up`, `Unbound`).
    pub fn label_of(&self, target: Target) -> String {
        let v: Vec<String> = self.binds.iter().filter(|(_, t)| *t == target).map(|(i, _)| i.name()).collect();
        if v.is_empty() { "Unbound".into() } else { v.join(" / ") }
    }
}

/// The virtual pad: the state type of `inputtape` (this crate defines no pad state of its own).
pub use inputtape::PadState as Pad;

/// Mouse counts per second that make a full deflection at sensitivity 1.
const FULL_SWEEP: f32 = 1600.0;
/// How long a wheel notch counts as pressed, seconds.
const WHEEL_PULSE: f32 = 0.08;

/// The running state: what is held, the mouse since the last step, the smoothing and the ramps.
#[derive(Clone, Debug, Default)]
pub struct State {
    held: Vec<Input>,
    /// Wheel inputs and the seconds left of their pulse.
    pulses: Vec<(Input, f32)>,
    dx: f32,
    dy: f32,
    sx: f32,
    sy: f32,
    lt: f32,
    rt: f32,
}

impl State {
    /// An empty state (const, for statics).
    pub const fn new() -> State {
        State { held: Vec::new(), pulses: Vec::new(), dx: 0.0, dy: 0.0, sx: 0.0, sy: 0.0, lt: 0.0, rt: 0.0 }
    }

    pub fn press(&mut self, input: Input, down: bool) {
        self.held.retain(|i| *i != input);
        if down {
            self.held.push(input);
        }
    }

    /// Mouse motion since the last call (screen pixels, y down).
    pub fn mouse_move(&mut self, dx: f32, dy: f32) {
        self.dx += dx;
        self.dy += dy;
    }

    /// A wheel notch (`dy` > 0 up).
    pub fn wheel(&mut self, dy: f32) {
        let i = if dy > 0.0 { Input::WheelUp } else { Input::WheelDown };
        self.pulses.retain(|(p, _)| *p != i);
        self.pulses.push((i, WHEEL_PULSE));
    }

    /// Releases everything (focus lost, menu opened).
    pub fn release_all(&mut self) {
        *self = State::default();
    }

    fn is_down(&self, i: Input) -> bool {
        self.held.contains(&i) || self.pulses.iter().any(|(p, _)| *p == i)
    }

    /// Advances `dt` seconds and returns the pad.
    pub fn step(&mut self, cfg: &Config, dt: f32) -> Pad {
        let dt = dt.max(1e-4);
        let mut pad = Pad::default();
        if !cfg.enabled {
            self.release_all();
            return pad;
        }
        let (mut lx, mut ly, mut rx, mut ry) = (0.0f32, 0.0f32, 0.0f32, 0.0f32);
        let (mut lt_t, mut rt_t) = (0.0f32, 0.0f32);
        for &(input, target) in &cfg.binds {
            if !self.is_down(input) {
                continue;
            }
            match target {
                Target::LsUp => ly += 1.0,
                Target::LsDown => ly -= 1.0,
                Target::LsLeft => lx -= 1.0,
                Target::LsRight => lx += 1.0,
                Target::RsUp => ry += 1.0,
                Target::RsDown => ry -= 1.0,
                Target::RsLeft => rx -= 1.0,
                Target::RsRight => rx += 1.0,
                Target::A => pad.buttons |= button::A,
                Target::B => pad.buttons |= button::B,
                Target::X => pad.buttons |= button::X,
                Target::Y => pad.buttons |= button::Y,
                Target::DUp => pad.buttons |= button::UP,
                Target::DDown => pad.buttons |= button::DOWN,
                Target::DLeft => pad.buttons |= button::LEFT,
                Target::DRight => pad.buttons |= button::RIGHT,
                Target::Lb => pad.buttons |= button::LB,
                Target::Rb => pad.buttons |= button::RB,
                Target::Ls => pad.buttons |= button::LS,
                Target::Rs => pad.buttons |= button::RS,
                Target::Menu => pad.buttons |= button::MENU,
                Target::View => pad.buttons |= button::VIEW,
                Target::Lt => lt_t = 1.0,
                Target::Rt => rt_t = 1.0,
            }
        }
        self.pulses.retain_mut(|(_, left)| {
            *left -= dt;
            *left > 0.0
        });
        // Keys on a stick make a circle, not a square.
        let len = (lx * lx + ly * ly).sqrt();
        if len > 1.0 {
            lx /= len;
            ly /= len;
        }
        // The mouse: counts per second, smoothed, then out of the dead zone.
        let (tx, ty) = (self.dx / dt / FULL_SWEEP * cfg.sens, -self.dy / dt / FULL_SWEEP * cfg.sens * if cfg.invert_y { -1.0 } else { 1.0 });
        self.dx = 0.0;
        self.dy = 0.0;
        let a = if cfg.smooth_ms <= 0.0 { 1.0 } else { 1.0 - (-dt * 1000.0 / cfg.smooth_ms).exp() };
        self.sx += (tx - self.sx) * a;
        self.sy += (ty - self.sy) * a;
        let out = |v: f32| -> f32 {
            let m = v.abs().min(1.0);
            if m < 0.002 { 0.0 } else { v.signum() * (cfg.anti_dz + (1.0 - cfg.anti_dz) * m) }
        };
        rx = (rx + out(self.sx)).clamp(-1.0, 1.0);
        ry = (ry + out(self.sy)).clamp(-1.0, 1.0);
        // Triggers ramp.
        let ramp = |cur: f32, target: f32| -> f32 {
            if cfg.ramp_ms <= 0.0 {
                return target;
            }
            let step = dt * 1000.0 / cfg.ramp_ms;
            if target > cur { (cur + step).min(target) } else { (cur - step).max(target) }
        };
        self.lt = ramp(self.lt, lt_t);
        self.rt = ramp(self.rt, rt_t);
        pad.left_trigger = self.lt;
        pad.right_trigger = self.rt;
        pad.left_x = lx;
        pad.left_y = ly;
        pad.right_x = rx;
        pad.right_y = ry;
        pad
    }
}


/// Format of the settings text, one `key=value` per line; `#` starts a comment.
pub const SETTINGS_HEADER: &str = "# inputtape-macos.settings 1";

impl Config {
    /// The settings as text. Every field is written, so the file shows what can be changed. Bindings are
    /// `bind=<input>:<target>` with inputs `K<code>`, `M<button>`, `WU`, `WD` and the target names of [`Target::name`].
    pub fn to_text(&self) -> String {
        let mut s = format!("{SETTINGS_HEADER}\n");
        s += &format!("enabled={}\nsens={}\ninvert_y={}\nsmooth_ms={}\nanti_dz={}\nramp_ms={}\n", u8::from(self.enabled), self.sens, u8::from(self.invert_y), self.smooth_ms, self.anti_dz, self.ramp_ms);
        for (i, t) in &self.binds {
            s += &format!("bind={}:{}\n", i.encode(), t.name());
        }
        s
    }

    /// Read settings text. A missing key keeps its default; an unknown key is ignored (a newer file still loads); a malformed
    /// value or bind is an error that names the line. If the text has no `bind=` line at all the default layout is kept;
    /// to have no bindings write `binds=none`.
    pub fn from_text(text: &str) -> Result<Config, String> {
        let mut c = Config::default();
        let mut binds = Vec::new();
        let mut saw_binds = false;
        for (n, line) in text.lines().enumerate() {
            let l = line.trim();
            if l.is_empty() || l.starts_with('#') {
                continue;
            }
            let err = |what: &str| format!("line {}: {what}: {l:?}", n + 1);
            let (k, v) = l.split_once('=').ok_or_else(|| err("expected key=value"))?;
            let (k, v) = (k.trim(), v.trim());
            let f = |v: &str| v.parse::<f32>().ok().filter(|x| x.is_finite()).ok_or_else(|| err("not a number"));
            let b = |v: &str| match v { "1" | "true" => Ok(true), "0" | "false" => Ok(false), _ => Err(err("expected 0 or 1")) };
            match k {
                "enabled" => c.enabled = b(v)?,
                "invert_y" => c.invert_y = b(v)?,
                "sens" => c.sens = f(v)?.clamp(0.05, 20.0),
                "smooth_ms" => c.smooth_ms = f(v)?.clamp(0.0, 500.0),
                "anti_dz" => c.anti_dz = f(v)?.clamp(0.0, 0.5),
                "ramp_ms" => c.ramp_ms = f(v)?.clamp(0.0, 2000.0),
                "binds" if v == "none" => saw_binds = true,
                "bind" => {
                    saw_binds = true;
                    let (i, t) = v.split_once(':').ok_or_else(|| err("expected input:target"))?;
                    let input = Input::decode(i).ok_or_else(|| err("unknown input"))?;
                    let target = Target::from_name(t).ok_or_else(|| err("unknown target"))?;
                    binds.push((input, target));
                }
                _ => {}
            }
        }
        if saw_binds {
            c.binds = binds;
        }
        Ok(c)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const DT: f32 = 0.01;

    fn run(cfg: &Config, s: &mut State, steps: usize) -> Pad {
        let mut p = Pad::default();
        for _ in 0..steps {
            p = s.step(cfg, DT);
        }
        p
    }

    #[test]
    fn wasd_makes_the_left_stick_and_diagonals_stay_on_the_circle() {
        let cfg = Config::default();
        let mut s = State::default();
        s.press(Input::Key(13), true);
        let p = run(&cfg, &mut s, 1);
        assert_eq!((p.left_x, p.left_y), (0.0, 1.0));
        s.press(Input::Key(2), true);
        let p = run(&cfg, &mut s, 1);
        assert!((p.left_x - 0.7071).abs() < 1e-3 && (p.left_y - 0.7071).abs() < 1e-3);
        s.press(Input::Key(1), true); // W and S cancel
        let p = run(&cfg, &mut s, 1);
        assert_eq!((p.left_x, p.left_y), (1.0, 0.0));
        s.release_all();
        assert!(run(&cfg, &mut s, 1).is_neutral());
    }

    #[test]
    fn buttons_and_defaults() {
        let cfg = Config::default();
        let mut s = State::default();
        s.press(Input::Key(49), true);
        s.press(Input::Key(56), true);
        s.press(Input::Key(48), true);
        let p = run(&cfg, &mut s, 1);
        assert_eq!(p.buttons, button::A | button::LS | button::VIEW);
        s.press(Input::Key(49), false);
        assert_eq!(run(&cfg, &mut s, 1).buttons, button::LS | button::VIEW);
        // Unbound keys do nothing.
        s.release_all();
        s.press(Input::Key(99), true);
        assert!(run(&cfg, &mut s, 1).is_neutral());
    }

    #[test]
    fn mouse_drives_the_right_stick_with_sensitivity_invert_and_smoothing() {
        let mut cfg = Config { smooth_ms: 0.0, anti_dz: 0.0, ..Config::default() };
        let mut s = State::default();
        // 8 counts in 10 ms = 800 counts/s = half a sweep; moving right.
        s.mouse_move(8.0, 0.0);
        let p = s.step(&cfg, DT);
        assert!((p.right_x - 0.5).abs() < 1e-4 && p.right_y == 0.0);
        // Nothing moves: back to zero at once with no smoothing.
        assert_eq!(s.step(&cfg, DT).right_x, 0.0);
        // Moving the mouse up (dy < 0) looks up; invert flips it.
        s.mouse_move(0.0, -8.0);
        assert!(s.step(&cfg, DT).right_y > 0.4);
        cfg.invert_y = true;
        s.mouse_move(0.0, -8.0);
        assert!(s.step(&cfg, DT).right_y < -0.4);
        // Sensitivity doubles it and clamps at 1.
        cfg.invert_y = false;
        cfg.sens = 2.0;
        s.mouse_move(8.0, 0.0);
        assert_eq!(s.step(&cfg, DT).right_x, 1.0);
        s.mouse_move(100.0, 0.0);
        assert_eq!(s.step(&cfg, DT).right_x, 1.0);
        // Smoothing: the stick rises over several steps and falls back.
        let cfg = Config { smooth_ms: 50.0, anti_dz: 0.0, ..Config::default() };
        let mut s = State::default();
        s.mouse_move(8.0, 0.0);
        let first = s.step(&cfg, DT).right_x;
        assert!(first > 0.0 && first < 0.5, "{first}");
        let mut prev = first;
        for _ in 0..5 {
            let v = s.step(&cfg, DT).right_x;
            assert!(v < prev && v > 0.0, "{v} {prev}");
            prev = v;
        }
    }

    #[test]
    fn anti_deadzone_skips_the_inner_zone_only_while_moving() {
        let cfg = Config { smooth_ms: 0.0, anti_dz: 0.2, ..Config::default() };
        let mut s = State::default();
        s.mouse_move(0.16, 0.0); // 16 counts/s: a hundredth of a sweep
        let p = s.step(&cfg, DT);
        assert!((p.right_x - (0.2 + 0.8 * 0.01)).abs() < 1e-4, "{}", p.right_x);
        assert_eq!(s.step(&cfg, DT).right_x, 0.0);
    }

    #[test]
    fn triggers_ramp_up_and_down_or_jump_when_the_ramp_is_zero() {
        let mut cfg = Config { ramp_ms: 100.0, ..Config::default() };
        let mut s = State::default();
        s.press(Input::Mouse(0), true);
        let p = run(&cfg, &mut s, 5);
        assert!((p.right_trigger - 0.5).abs() < 1e-4);
        assert_eq!(run(&cfg, &mut s, 10).right_trigger, 1.0);
        s.press(Input::Mouse(0), false);
        assert!((run(&cfg, &mut s, 5).right_trigger - 0.5).abs() < 1e-4);
        cfg.ramp_ms = 0.0;
        s.press(Input::Mouse(1), true);
        assert_eq!(run(&cfg, &mut s, 1).left_trigger, 1.0);
    }

    #[test]
    fn the_wheel_pulses_a_button_and_rebinding_is_one_input_a_target() {
        let mut cfg = Config::default();
        let mut s = State::default();
        s.wheel(1.0);
        assert_eq!(s.step(&cfg, DT).buttons & button::UP, button::UP);
        let p = run(&cfg, &mut s, 10);
        assert_eq!(p.buttons & button::UP, 0);
        // Rebind jump to the wheel: Space becomes free, the wheel leaves D-pad up.
        cfg.rebind(Target::A, Input::WheelUp);
        assert_eq!(cfg.target_of(Input::WheelUp), Some(Target::A));
        assert_eq!(cfg.target_of(Input::Key(49)), None);
        assert_eq!(cfg.label_of(Target::A), "Wheel up");
        cfg.clear(Target::A);
        assert_eq!(cfg.label_of(Target::A), "Unbound");
        assert_eq!(cfg.label_of(Target::LsUp), "W");
    }

    #[test]
    fn disabled_means_neutral_and_inputs_encode_round_trip() {
        let cfg = Config { enabled: false, ..Config::default() };
        let mut s = State::default();
        s.press(Input::Key(13), true);
        s.mouse_move(50.0, 50.0);
        assert!(s.step(&cfg, DT).is_neutral());
        for i in [Input::Key(122), Input::Mouse(3), Input::WheelUp, Input::WheelDown] {
            assert_eq!(Input::decode(&i.encode()), Some(i));
        }
        assert_eq!(Input::decode("Q9"), None);
        for t in Target::ALL {
            assert_eq!(Target::from_name(t.name()), Some(t));
        }
    }

    #[test]
    fn swap_hands_each_target_the_others_inputs() {
        let mut c = Config::default();
        // W is Move forward, Space is A: swap them.
        c.swap(Target::A, Input::Key(13));
        assert_eq!(c.target_of(Input::Key(13)), Some(Target::A));
        assert_eq!(c.target_of(Input::Key(49)), Some(Target::LsUp));
        assert_eq!(c.conflict(Target::A, Input::Key(13)), None);
        assert_eq!(c.conflict(Target::B, Input::Key(13)), Some(Target::A));
        // Without a conflict it is a plain rebind.
        c.swap(Target::B, Input::Key(5));
        assert_eq!(c.target_of(Input::Key(5)), Some(Target::B));
        assert_eq!(c.target_of(Input::Key(8)), None);
    }

    #[test]
    fn the_driving_layout_is_complete_and_differs_from_the_shooter() {
        let d = driving_binds();
        assert!(d.iter().any(|(i, t)| *i == Input::Key(13) && *t == Target::Rt));
        // every input is used once
        for (n, (i, _)) in d.iter().enumerate() {
            assert!(d[n + 1..].iter().all(|(j, _)| j != i), "{i:?} twice");
        }
        let mut c = Config::default();
        c.binds = d.clone();
        assert!(c.is_preset(&d) && !c.is_preset(&shooter_binds()));
        c.reset_target(Target::Rt, &shooter_binds());
        assert_eq!(c.target_of(Input::Mouse(0)), Some(Target::Rt));
    }
}

#[cfg(test)]
mod settings_tests {
    use super::*;

    #[test]
    fn settings_round_trip_exactly() {
        let mut c = Config { sens: 1.75, invert_y: true, smooth_ms: 22.5, anti_dz: 0.15, ramp_ms: 0.0, ..Config::default() };
        c.rebind(Target::A, Input::Key(5));
        c.clear(Target::Y);
        assert_eq!(Config::from_text(&c.to_text()).unwrap(), c);
        let d = Config::default();
        assert_eq!(Config::from_text(&d.to_text()).unwrap(), d);
    }

    #[test]
    fn missing_keys_default_unknown_keys_ignored_values_clamped() {
        let c = Config::from_text("# x\nfuture_key=7\nsens=100\n").unwrap();
        assert_eq!(c.sens, 20.0);
        assert_eq!(c.binds, shooter_binds());
        assert_eq!(Config::from_text("binds=none\n").unwrap().binds, vec![]);
    }

    #[test]
    fn bad_lines_are_reported_with_their_number() {
        for (text, n) in [("sens=abc", 1), ("\n\nbind=K13", 3), ("bind=Q1:a", 1), ("bind=K1:nope", 1), ("enabled=2", 1), ("justtext", 1), ("sens=nan", 1)] {
            let e = Config::from_text(text).unwrap_err();
            assert!(e.starts_with(&format!("line {n}:")), "{text}: {e}");
        }
    }
}
