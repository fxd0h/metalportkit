use crate::format::{Line, HEADER};
use crate::replay::Align;
use crate::types::{Clock, KeyState, MouseState, PadState, Stamp};
use std::collections::BTreeMap;
use std::io::{self, Write};
use std::path::PathBuf;

/// Writes a tape. A record is written only when its state differs from the last one written for that
/// device, so a recording of a idle controller is a few lines long.
pub struct Recorder<W: Write> {
    out: W,
    phase: u32,
    phase_start: Clock,
    pads: BTreeMap<u8, PadState>,
    keys: Option<Vec<KeyState>>,
    mouse: Option<MouseState>,
}

impl<W: Write> Recorder<W> {
    /// `start` is the host clock at which phase 0 ("start") begins; the header is written now.
    pub fn new(mut out: W, start: Clock) -> io::Result<Self> {
        writeln!(out, "{HEADER}")?;
        Ok(Recorder { out, phase: 0, phase_start: start, pads: BTreeMap::new(), keys: None, mouse: None })
    }

    fn stamp(&self, now: Clock) -> Stamp {
        Stamp {
            frame: now.frame,
            phase: self.phase,
            phase_frame: now.frame.saturating_sub(self.phase_start.frame),
            wall_us: now.wall_us,
            phase_wall_us: now.wall_us.saturating_sub(self.phase_start.wall_us),
        }
    }

    fn put(&mut self, line: Line) -> io::Result<()> {
        writeln!(self.out, "{line}")
    }

    /// Start a new phase called `name` (one word; whitespace is replaced). The phase clocks restart from `now`.
    /// Phase numbers count up from 1 in the order of the calls.
    pub fn phase(&mut self, now: Clock, name: &str) -> io::Result<u32> {
        self.phase += 1;
        self.phase_start = now;
        let s = self.stamp(now);
        self.put(Line::Phase(s, name.to_string()))?;
        Ok(self.phase)
    }

    /// Record the state of gamepad `index`. Returns whether a line was written.
    pub fn pad(&mut self, now: Clock, index: u8, state: &PadState) -> io::Result<bool> {
        if self.pads.get(&index) == Some(state) {
            return Ok(false);
        }
        self.pads.insert(index, *state);
        let s = self.stamp(now);
        self.put(Line::Pad(s, index, *state)).map(|_| true)
    }

    /// Record the set of keys that are down. The order does not matter.
    pub fn keys(&mut self, now: Clock, down: &[KeyState]) -> io::Result<bool> {
        let mut v = down.to_vec();
        v.sort();
        if self.keys.as_deref().map_or(v.is_empty(), |k| k == v.as_slice()) {
            return Ok(false);
        }
        self.keys = Some(v.clone());
        let s = self.stamp(now);
        self.put(Line::Keys(s, v)).map(|_| true)
    }

    pub fn mouse(&mut self, now: Clock, state: &MouseState) -> io::Result<bool> {
        if self.mouse.as_ref() == Some(state) {
            return Ok(false);
        }
        self.mouse = Some(*state);
        let s = self.stamp(now);
        self.put(Line::Mouse(s, *state)).map(|_| true)
    }

    /// A host event (for example "save" or "level-loaded") with a running count. Always written; throttle in the host.
    /// Events are not input: the replayer ignores them. They help you choose where to put a phase marker.
    pub fn event(&mut self, now: Clock, name: &str, count: u64) -> io::Result<()> {
        let s = self.stamp(now);
        self.put(Line::Event(s, name.to_string(), count))
    }

    pub fn flush(&mut self) -> io::Result<()> {
        self.out.flush()
    }

    pub fn into_inner(self) -> W {
        self.out
    }
}

/// Where a host wants to record or replay, read from environment variables with a prefix the host picks:
/// `<PREFIX>_RECORD=<file>`, `<PREFIX>_REPLAY=<file>`, `<PREFIX>_ALIGN=frame|wall`.
#[derive(Clone, Debug, PartialEq)]
pub struct Config {
    pub record: Option<PathBuf>,
    pub replay: Option<PathBuf>,
    pub align: Align,
}

impl Config {
    pub fn from_env(prefix: &str) -> Config {
        Config::from_lookup(prefix, |k| std::env::var(k).ok())
    }

    /// Same, with your own source of variables (tests, a config file).
    pub fn from_lookup(prefix: &str, get: impl Fn(&str) -> Option<String>) -> Config {
        let var = |s: &str| get(&format!("{prefix}_{s}")).filter(|v| !v.is_empty());
        Config {
            record: var("RECORD").map(PathBuf::from),
            replay: var("REPLAY").map(PathBuf::from),
            align: match var("ALIGN").as_deref() {
                Some("wall") => Align::Wall,
                _ => Align::Frame,
            },
        }
    }
}
