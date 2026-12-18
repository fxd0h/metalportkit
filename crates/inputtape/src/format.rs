//! Text format, version 2. One record per line, written only when the state changed:
//!
//! ```text
//! # inputtape 2
//! M <stamp> <name>                              phase marker; the phase number is in the stamp
//! P <stamp> <pad> <buttons hex> <lt> <rt> <lx> <ly> <rx> <ry>
//! K <stamp> <code>/<scan>/<char>/<dead 0|1>,...   keys down, or "-" for none
//! S <stamp> <buttons hex> <x> <y> <wheel x> <wheel y>
//! E <stamp> <name> <count>                      a host event, for finding a phase marker in a real session
//! ```
//! `<stamp>` is five numbers: `frame phase phase_frame wall_us phase_wall_us`. Floats use Rust's shortest
//! round-trip text, so values come back bit-exact.

use crate::types::{KeyState, MouseState, PadState, Stamp};
use std::fmt;

pub const HEADER: &str = "# inputtape 2";

#[derive(Clone, Debug, PartialEq)]
pub enum Line {
    Phase(Stamp, String),
    Pad(Stamp, u8, PadState),
    Keys(Stamp, Vec<KeyState>),
    Mouse(Stamp, MouseState),
    Event(Stamp, String, u64),
}

impl Line {
    pub fn stamp(&self) -> &Stamp {
        match self {
            Line::Phase(s, _) | Line::Pad(s, ..) | Line::Keys(s, _) | Line::Mouse(s, _) | Line::Event(s, ..) => s,
        }
    }
    pub fn stamp_mut(&mut self) -> &mut Stamp {
        match self {
            Line::Phase(s, _) | Line::Pad(s, ..) | Line::Keys(s, _) | Line::Mouse(s, _) | Line::Event(s, ..) => s,
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct ParseError {
    pub line: usize,
    pub text: String,
    pub why: &'static str,
}

impl fmt::Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "line {}: {} in {:?}", self.line, self.why, self.text)
    }
}
impl std::error::Error for ParseError {}

/// Names must be one word. Whitespace becomes `_`; an empty name becomes `_`.
pub fn clean_name(name: &str) -> String {
    let s: String = name.chars().map(|c| if c.is_whitespace() { '_' } else { c }).collect();
    if s.is_empty() { "_".into() } else { s }
}

fn stamp_text(s: &Stamp) -> String {
    format!("{} {} {} {} {}", s.frame, s.phase, s.phase_frame, s.wall_us, s.phase_wall_us)
}

impl fmt::Display for Line {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Line::Phase(s, name) => write!(f, "M {} {}", stamp_text(s), clean_name(name)),
            Line::Pad(s, i, p) => write!(
                f,
                "P {} {} {:x} {} {} {} {} {} {}",
                stamp_text(s), i, p.buttons, p.left_trigger, p.right_trigger, p.left_x, p.left_y, p.right_x, p.right_y
            ),
            Line::Keys(s, keys) => {
                write!(f, "K {} ", stamp_text(s))?;
                if keys.is_empty() {
                    return write!(f, "-");
                }
                for (n, k) in keys.iter().enumerate() {
                    if n > 0 {
                        write!(f, ",")?;
                    }
                    write!(f, "{}/{}/{}/{}", k.code, k.scan, k.ch, u8::from(k.dead))?;
                }
                Ok(())
            }
            Line::Mouse(s, m) => write!(f, "S {} {:x} {} {} {} {}", stamp_text(s), m.buttons, m.x, m.y, m.wheel_x, m.wheel_y),
            Line::Event(s, name, n) => write!(f, "E {} {} {}", stamp_text(s), clean_name(name), n),
        }
    }
}

/// Parse one line. `Ok(None)` for blank lines and comments.
pub fn parse_line(text: &str, line_no: usize) -> Result<Option<Line>, ParseError> {
    let t = text.trim();
    if t.is_empty() || t.starts_with('#') {
        return Ok(None);
    }
    let err = |why| ParseError { line: line_no, text: t.to_string(), why };
    let mut it = t.split_ascii_whitespace();
    let kind = it.next().ok_or_else(|| err("empty"))?;
    macro_rules! num {
        ($ty:ty) => {
            it.next().ok_or_else(|| err("missing field"))?.parse::<$ty>().map_err(|_| err("bad number"))?
        };
    }
    let stamp = Stamp { frame: num!(u64), phase: num!(u32), phase_frame: num!(u64), wall_us: num!(u64), phase_wall_us: num!(u64) };
    let hex = |s: Option<&str>| -> Result<u32, ParseError> {
        u32::from_str_radix(s.ok_or_else(|| err("missing field"))?, 16).map_err(|_| err("bad hex"))
    };
    let line = match kind {
        "M" => Line::Phase(stamp, it.next().ok_or_else(|| err("missing name"))?.to_string()),
        "P" => {
            let pad = num!(u8);
            let buttons = hex(it.next())?;
            let (lt, rt, lx, ly, rx, ry) = (num!(f32), num!(f32), num!(f32), num!(f32), num!(f32), num!(f32));
            Line::Pad(stamp, pad, PadState { buttons, left_trigger: lt, right_trigger: rt, left_x: lx, left_y: ly, right_x: rx, right_y: ry })
        }
        "K" => {
            let list = it.next().ok_or_else(|| err("missing keys"))?;
            let mut keys = Vec::new();
            if list != "-" {
                for k in list.split(',') {
                    let mut p = k.split('/');
                    let mut n = || -> Result<u32, ParseError> { p.next().ok_or_else(|| err("short key"))?.parse().map_err(|_| err("bad key number")) };
                    keys.push(KeyState { code: n()?, scan: n()?, ch: n()?, dead: n()? != 0 });
                }
            }
            Line::Keys(stamp, keys)
        }
        "S" => {
            let buttons = hex(it.next())?;
            Line::Mouse(stamp, MouseState { buttons, x: num!(f32), y: num!(f32), wheel_x: num!(f32), wheel_y: num!(f32) })
        }
        "E" => {
            let name = it.next().ok_or_else(|| err("missing name"))?.to_string();
            Line::Event(stamp, name, num!(u64))
        }
        _ => return Err(err("unknown record kind")),
    };
    Ok(Some(line))
}
