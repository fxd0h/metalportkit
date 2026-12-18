use crate::format::{parse_line, Line, ParseError, HEADER};
use crate::types::{Clock, KeyState, MouseState, PadState, Stamp};
use std::collections::BTreeMap;

/// Which clock a replay follows.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Align {
    /// Frames: the same place in the tape arrives at the same frame at any frame rate. The default.
    Frame,
    /// Microseconds of wall time.
    Wall,
}

/// `(phase, count)`: the phase number and the frames (or microseconds) since that phase began.
pub type Cursor = (u32, u64);

impl Stamp {
    pub fn cursor(&self, align: Align) -> Cursor {
        match align {
            Align::Frame => (self.phase, self.phase_frame),
            Align::Wall => (self.phase, self.phase_wall_us),
        }
    }
}

/// What the input was at one cursor.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Snapshot {
    /// Pad index to state. A pad that has no record yet is absent.
    pub pads: BTreeMap<u8, PadState>,
    pub keys: Vec<KeyState>,
    pub mouse: Option<MouseState>,
}

/// A parsed tape. Lines are kept in file order, which is chronological.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Tape {
    pub lines: Vec<Line>,
}

impl Tape {
    pub fn parse(text: &str) -> Result<Tape, ParseError> {
        let mut lines = Vec::new();
        for (n, l) in text.lines().enumerate() {
            if let Some(line) = parse_line(l, n + 1)? {
                lines.push(line);
            }
        }
        Ok(Tape { lines })
    }

    pub fn to_text(&self) -> String {
        let mut s = String::from(HEADER);
        s.push('\n');
        for l in &self.lines {
            s.push_str(&l.to_string());
            s.push('\n');
        }
        s
    }

    /// Phase names in order of appearance: index 0 is the implicit phase "start", then one per marker.
    pub fn phase_names(&self) -> Vec<(u32, String)> {
        let mut v = vec![(0, "start".to_string())];
        for l in &self.lines {
            if let Line::Phase(s, name) = l {
                v.push((s.phase, name.clone()));
            }
        }
        v
    }

    /// The phase number a name refers to. If the name appears more than once, the first one.
    pub fn phase_id(&self, name: &str) -> Option<u32> {
        self.phase_names().into_iter().find(|(_, n)| n == name).map(|(i, _)| i)
    }

    /// The input at `cursor`: for every kind, the last record at or before it (held state).
    pub fn at(&self, align: Align, cursor: Cursor) -> Snapshot {
        let mut snap = Snapshot::default();
        // Cursors are non-decreasing along the file, so the first record after `cursor` ends the scan.
        for l in &self.lines {
            if l.stamp().cursor(align) > cursor {
                break;
            }
            match l {
                Line::Pad(_, i, p) => {
                    snap.pads.insert(*i, *p);
                }
                Line::Keys(_, k) => snap.keys = k.clone(),
                Line::Mouse(_, m) => snap.mouse = Some(*m),
                Line::Phase(..) | Line::Event(..) => {}
            }
        }
        snap
    }

    /// Faster than `at` for a replay that moves forward: see [`Replayer`].
    pub fn last_stamp(&self) -> Option<Stamp> {
        self.lines.last().map(|l| *l.stamp())
    }
}

/// Turns the host's clock into a cursor. The host calls [`Replayer::begin_phase`] when it reaches a place
/// it names (the same names it used when recording), then [`Replayer::step`] once per frame.
///
/// Forward movement is O(new lines) per step; going backwards (a smaller clock) restarts the scan.
pub struct Replayer {
    tape: Tape,
    align: Align,
    phase: u32,
    start: Clock,
    next: usize,
    snap: Snapshot,
    last_cursor: Cursor,
}

impl Replayer {
    /// `start` is the host clock at which phase 0 ("start") begins.
    pub fn new(tape: Tape, align: Align, start: Clock) -> Replayer {
        Replayer { tape, align, phase: 0, start, next: 0, snap: Snapshot::default(), last_cursor: (0, 0) }
    }

    /// Enter the phase `name` at host clock `now`. Returns false (and changes nothing) if the tape has no such phase.
    pub fn begin_phase(&mut self, name: &str, now: Clock) -> bool {
        match self.tape.phase_id(name) {
            Some(id) => {
                self.phase = id;
                self.start = now;
                true
            }
            None => false,
        }
    }

    pub fn phase(&self) -> u32 {
        self.phase
    }

    pub fn tape(&self) -> &Tape {
        &self.tape
    }

    /// The input at host clock `now`. When the replay is in a phase that the tape has not reached,
    /// this holds the last state of the previous phase on the tape.
    pub fn step(&mut self, now: Clock) -> &Snapshot {
        let n = match self.align {
            Align::Frame => now.frame.saturating_sub(self.start.frame),
            Align::Wall => now.wall_us.saturating_sub(self.start.wall_us),
        };
        let cur = (self.phase, n);
        if cur < self.last_cursor {
            self.next = 0;
            self.snap = Snapshot::default();
        }
        self.last_cursor = cur;
        while let Some(l) = self.tape.lines.get(self.next) {
            if l.stamp().cursor(self.align) > cur {
                break;
            }
            match l {
                Line::Pad(_, i, p) => {
                    self.snap.pads.insert(*i, *p);
                }
                Line::Keys(_, k) => self.snap.keys = k.clone(),
                Line::Mouse(_, m) => self.snap.mouse = Some(*m),
                Line::Phase(..) | Line::Event(..) => {}
            }
            self.next += 1;
        }
        &self.snap
    }
}
