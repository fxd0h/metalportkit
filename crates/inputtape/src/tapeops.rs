//! Cut and trim: make a shorter tape from a longer one. Pure functions on [`Tape`].

use crate::format::Line;
use crate::replay::{Align, Tape};
use crate::types::{KeyState, MouseState, PadState, Stamp};
use std::collections::BTreeMap;
use std::fmt;

/// What part of the tape to keep: the records whose position is in `[from, to)`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CutSpec {
    /// Which clock `from` and `to` are on.
    pub align: Align,
    /// If set, positions are counted from the start of this phase and only records of that phase are kept.
    /// If not set, they are absolute frames (or microseconds) on the tape.
    pub phase: Option<String>,
    pub from: u64,
    /// `None` keeps everything from `from` to the end.
    pub to: Option<u64>,
}

#[derive(Debug, PartialEq, Eq)]
pub enum CutError {
    UnknownPhase(String),
    EmptyRange,
}

impl fmt::Display for CutError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            CutError::UnknownPhase(p) => write!(f, "the tape has no phase called {p:?}"),
            CutError::EmptyRange => write!(f, "`to` must be larger than `from`"),
        }
    }
}
impl std::error::Error for CutError {}

fn pos(s: &Stamp, align: Align, phase: Option<u32>) -> Option<u64> {
    match (phase, align) {
        (None, Align::Frame) => Some(s.frame),
        (None, Align::Wall) => Some(s.wall_us),
        (Some(p), Align::Frame) => (s.phase == p).then_some(s.phase_frame),
        (Some(p), Align::Wall) => (s.phase == p).then_some(s.phase_wall_us),
    }
}

/// Cut a tape. The result starts at the cut point:
///
/// * frames and microseconds are rebased to 0 at `from`;
/// * the phase that is active at `from` restarts its own clocks at `from` (and keeps its name), so replaying
///   the cut tape from the start of that phase gives the same input as the original did from `from`;
/// * the state that was held at `from` (every pad, the keys, the mouse) is written at position 0,
///   so the cut does not start from a neutral pad when the original was holding a button.
///
/// When the two clocks disagree about where `from` is (a cut on frames, but the tape also has wall times),
/// the other clock is taken from the last record before the cut. So it is exact on the clock you choose and
/// at most one idle gap off on the other.
pub fn cut(tape: &Tape, spec: &CutSpec) -> Result<Tape, CutError> {
    if let Some(to) = spec.to {
        if to <= spec.from {
            return Err(CutError::EmptyRange);
        }
    }
    let phase_id = match &spec.phase {
        Some(name) => Some(tape.phase_id(name).ok_or_else(|| CutError::UnknownPhase(name.clone()))?),
        None => None,
    };
    let lines = &tape.lines;
    let in_range = |l: &Line| match pos(l.stamp(), spec.align, phase_id) {
        Some(p) => p >= spec.from,
        None => false,
    };
    let start = lines.iter().position(in_range).unwrap_or(lines.len());
    // End: the first record at or after `start` that is past `to`, or (for a phase cut) in another phase.
    let end = (start..lines.len())
        .find(|&i| match pos(lines[i].stamp(), spec.align, phase_id) {
            Some(p) => spec.to.is_some_and(|to| p >= to),
            None => phase_id.is_some(),
        })
        .unwrap_or(lines.len());

    // Held state before `start`.
    let mut pads: BTreeMap<u8, PadState> = BTreeMap::new();
    let mut keys: Option<Vec<KeyState>> = None;
    let mut mouse: Option<MouseState> = None;
    for l in &lines[..start] {
        match l {
            Line::Pad(_, i, p) => {
                pads.insert(*i, *p);
            }
            Line::Keys(_, k) => keys = Some(k.clone()),
            Line::Mouse(_, m) => mouse = Some(*m),
            _ => {}
        }
    }

    // Boundary stamp and the active phase at the cut.
    let prev = start.checked_sub(1).map(|i| *lines[i].stamp());
    let first = lines.get(start).map(|l| *l.stamp());
    let active_phase = phase_id.or(prev.map(|s| s.phase)).or(first.map(|s| s.phase)).unwrap_or(0);
    let base = prev.or(first).unwrap_or_default();
    // Start of the active phase on the absolute clocks, from any record of that phase.
    let ref_stamp = [first, prev].into_iter().flatten().find(|s| s.phase == active_phase);
    let (ps_f, ps_t) = ref_stamp.map_or((0, 0), |s| (s.frame - s.phase_frame, s.wall_us - s.phase_wall_us));
    let (f0, t0) = match (phase_id, spec.align) {
        (None, Align::Frame) => (spec.from, base.wall_us),
        (None, Align::Wall) => (base.frame, spec.from),
        (Some(_), Align::Frame) => (ps_f + spec.from, base.wall_us),
        (Some(_), Align::Wall) => (base.frame, ps_t + spec.from),
    };
    let (f0, t0) = (f0.min(first.map_or(f0, |s| s.frame)), t0.min(first.map_or(t0, |s| s.wall_us)));
    let pf0 = f0.saturating_sub(ps_f);
    let pt0 = t0.saturating_sub(ps_t);

    let origin = Stamp { frame: 0, phase: active_phase, phase_frame: 0, wall_us: 0, phase_wall_us: 0 };
    let mut out: Vec<Line> = Vec::new();
    if active_phase != 0 {
        let name = tape.phase_names().into_iter().find(|(i, _)| *i == active_phase).map(|(_, n)| n).unwrap_or_else(|| "_".into());
        out.push(Line::Phase(origin, name));
    }
    let selected: Vec<Line> = lines[start..end]
        .iter()
        .filter(|l| !(matches!(l, Line::Phase(s, _) if s.phase == active_phase)))
        .map(|l| {
            let mut l = l.clone();
            let s = l.stamp_mut();
            s.frame = s.frame.saturating_sub(f0);
            s.wall_us = s.wall_us.saturating_sub(t0);
            if s.phase == active_phase {
                s.phase_frame = s.phase_frame.saturating_sub(pf0);
                s.phase_wall_us = s.phase_wall_us.saturating_sub(pt0);
            }
            l
        })
        .collect();
    let covered = |kind: &Line| selected.iter().any(|l| {
        l.stamp() == &origin
            && match (l, kind) {
                (Line::Pad(_, a, _), Line::Pad(_, b, _)) => a == b,
                (Line::Keys(..), Line::Keys(..)) | (Line::Mouse(..), Line::Mouse(..)) => true,
                _ => false,
            }
    });
    let mut held: Vec<Line> = pads.into_iter().map(|(i, p)| Line::Pad(origin, i, p)).collect();
    if let Some(k) = keys {
        held.push(Line::Keys(origin, k));
    }
    if let Some(m) = mouse {
        held.push(Line::Mouse(origin, m));
    }
    out.extend(held.into_iter().filter(|h| !covered(h)));
    out.extend(selected);
    Ok(Tape { lines: out })
}

/// Drop the idle start: cut from `margin` frames before the first record where something is pressed
/// (a pad button, trigger or stick off centre, a key, a mouse button). A tape has no end marker, so
/// there is no idle end to remove.
pub fn trim(tape: &Tape, margin: u64) -> Tape {
    let active = tape.lines.iter().find(|l| match l {
        Line::Pad(_, _, p) => !p.is_neutral(),
        Line::Keys(_, k) => !k.is_empty(),
        Line::Mouse(_, m) => !m.is_neutral(),
        _ => false,
    });
    match active {
        None => tape.clone(),
        Some(l) => {
            let from = l.stamp().frame.saturating_sub(margin);
            let spec = CutSpec { align: Align::Frame, phase: None, from, to: None };
            cut(tape, &spec).expect("range is open-ended")
        }
    }
}

/// A summary of a tape, for `tape info`.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Info {
    pub records: usize,
    pub pads: BTreeMap<u8, usize>,
    pub key_records: usize,
    pub mouse_records: usize,
    /// Event name to highest count seen.
    pub events: BTreeMap<String, u64>,
    /// Phase number, name, frame and microsecond at which it began (phase 0 begins at the first record).
    pub phases: Vec<(u32, String, u64, u64)>,
    pub last_frame: u64,
    pub last_wall_us: u64,
}

pub fn info(tape: &Tape) -> Info {
    let mut i = Info { phases: vec![(0, "start".into(), 0, 0)], ..Default::default() };
    for l in &tape.lines {
        i.records += 1;
        let s = l.stamp();
        i.last_frame = i.last_frame.max(s.frame);
        i.last_wall_us = i.last_wall_us.max(s.wall_us);
        match l {
            Line::Pad(_, n, _) => *i.pads.entry(*n).or_default() += 1,
            Line::Keys(..) => i.key_records += 1,
            Line::Mouse(..) => i.mouse_records += 1,
            Line::Event(_, name, n) => {
                let e = i.events.entry(name.clone()).or_default();
                *e = (*e).max(*n);
            }
            Line::Phase(s, name) => i.phases.push((s.phase, name.clone(), s.frame, s.wall_us)),
        }
    }
    i
}

impl fmt::Display for Info {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        writeln!(f, "records     {}", self.records)?;
        writeln!(f, "length      {} frames, {:.3} s wall", self.last_frame, self.last_wall_us as f64 / 1e6)?;
        for (n, c) in &self.pads {
            writeln!(f, "pad {n}       {c} records")?;
        }
        writeln!(f, "keyboard    {} records", self.key_records)?;
        writeln!(f, "mouse       {} records", self.mouse_records)?;
        for (id, name, fr, us) in &self.phases {
            writeln!(f, "phase {id:<4}  {name}  from frame {fr}, {:.3} s", *us as f64 / 1e6)?;
        }
        for (name, n) in &self.events {
            writeln!(f, "event       {name}: {n}")?;
        }
        Ok(())
    }
}
