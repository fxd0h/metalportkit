//! The table a sample fills: a column has a key, a unit and a group; a value is there or it is not. A value that could not
//! be read is never written as 0: the cell stays empty and the column says why.

use std::fmt::{self, Write};

/// What is read together, with one cost and one interval.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
#[repr(usize)]
pub enum Group {
    Cpu,
    Gpu,
    GpuPower,
    GpuProcs,
    Power,
    Run,
    Threads,
    Procs,
    Disk,
    Mem,
    Fans,
    Temps,
    State,
    Space,
}

pub const GROUPS: [Group; 14] = [
    Group::Cpu,
    Group::Gpu,
    Group::GpuPower,
    Group::GpuProcs,
    Group::Power,
    Group::Run,
    Group::Threads,
    Group::Procs,
    Group::Disk,
    Group::Mem,
    Group::Fans,
    Group::Temps,
    Group::State,
    Group::Space,
];

impl Group {
    pub fn name(self) -> &'static str {
        match self {
            Group::Cpu => "cpu",
            Group::Gpu => "gpu",
            Group::GpuPower => "gpu-power",
            Group::Power => "power",
            Group::GpuProcs => "gpu-procs",
            Group::Run => "run",
            Group::Threads => "threads",
            Group::Procs => "procs",
            Group::Disk => "disk",
            Group::Mem => "mem",
            Group::Fans => "fans",
            Group::Temps => "temps",
            Group::State => "state",
            Group::Space => "space",
        }
    }
    pub fn what(self) -> &'static str {
        match self {
            Group::Cpu => "CPU busy by core kind, load",
            Group::GpuPower => "GPU power, clock, residency",
            Group::Power => "CPU power, clocks, residency",
            Group::Gpu => "GPU counters and memory",
            Group::GpuProcs => "GPU time by process",
            Group::Run => "instructions of the run",
            Group::Threads => "instructions by thread",
            Group::Procs => "CPU and disk by process",
            Group::Disk => "disk counters",
            Group::Mem => "memory and swap",
            Group::Fans => "fans, system power",
            Group::Temps => "temperatures",
            Group::State => "power source, mode, pressure",
            Group::Space => "free space",
        }
    }
    /// Seconds between two readings unless `--period` says otherwise; 0 = every sample. The dear or slow-moving ones have a longer interval of their own.
    pub fn period(self) -> f64 {
        match self {
            Group::GpuPower | Group::Fans => 10.0,
            Group::Procs | Group::Threads | Group::Power | Group::Temps => 30.0,
            Group::State | Group::Space => 60.0,
            _ => 0.0,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Debug, Default)]
pub enum Val {
    #[default]
    No,
    Num(f64),
    Word(&'static str),
}

impl From<Option<f64>> for Val {
    fn from(x: Option<f64>) -> Val {
        match x {
            Some(v) if v.is_finite() => Val::Num(v),
            _ => Val::No,
        }
    }
}

pub struct Col {
    pub key: String,
    pub unit: &'static str,
    pub group: Group,
    pub dec: u8,
    /// The worst value is the smallest one (free memory, free space).
    pub low_is_bad: bool,
    /// Where the number comes from, when the key alone does not say it.
    pub note: String,
    /// Why this machine cannot give it.
    pub why: Option<String>,
}

#[derive(Default)]
pub struct Cols {
    pub cols: Vec<Col>,
}

impl Cols {
    pub fn add(&mut self, group: Group, key: impl Into<String>, unit: &'static str, dec: u8, note: impl Into<String>) -> usize {
        self.cols.push(Col { key: key.into(), unit, group, dec, low_is_bad: false, note: note.into(), why: None });
        self.cols.len() - 1
    }
    pub fn low_is_bad(&mut self, i: usize) {
        self.cols[i].low_is_bad = true;
    }
    pub fn missing(&mut self, i: usize, why: impl Into<String>) {
        self.cols[i].why = Some(why.into());
    }
    /// A column that this machine cannot fill.
    pub fn none(&mut self, group: Group, key: &str, unit: &'static str, why: impl Into<String>) -> usize {
        let i = self.add(group, key, unit, 0, "");
        self.missing(i, why);
        i
    }
}

/// A fixed buffer that text is formatted into: it never grows, so writing a row allocates nothing.
pub struct Buf {
    b: Vec<u8>,
    cap: usize,
    /// Text that did not fit since the last `clear` (then the row is not complete, and the caller says so).
    pub cut: bool,
}

impl Buf {
    pub fn new(cap: usize) -> Buf {
        Buf { b: Vec::with_capacity(cap), cap, cut: false }
    }
    pub fn bytes(&self) -> &[u8] {
        &self.b
    }
    pub fn left(&self) -> usize {
        self.cap - self.b.len()
    }
    pub fn clear(&mut self) {
        self.b.clear();
        self.cut = false;
    }
    pub fn val(&mut self, v: Val, dec: u8) {
        let _ = match v {
            Val::No => Ok(()),
            Val::Num(x) => write!(self, "{:.*}", dec as usize, x),
            Val::Word(w) => self.write_str(w),
        };
    }
}

impl fmt::Write for Buf {
    fn write_str(&mut self, s: &str) -> fmt::Result {
        if s.len() > self.left() {
            self.cut = true;
            return Err(fmt::Error);
        }
        self.b.extend_from_slice(s.as_bytes());
        Ok(())
    }
}

/// A short name in place: process names are cut at 47 bytes, and tabs and control characters become spaces.
#[derive(Clone, Copy)]
pub struct Name {
    b: [u8; 47],
    n: u8,
}

impl Default for Name {
    fn default() -> Self {
        Name { b: [0; 47], n: 0 }
    }
}

impl Name {
    pub fn new(raw: &[u8]) -> Name {
        let mut r = Name::default();
        for &c in raw.iter().take_while(|&&c| c != 0).take(47) {
            r.b[r.n as usize] = if c < 32 || c == 127 { b' ' } else { c };
            r.n += 1;
        }
        // a name cut in the middle of a character: drop the broken end
        if let Err(e) = std::str::from_utf8(&r.b[..r.n as usize]) {
            r.n = e.valid_up_to() as u8;
        }
        r
    }
    pub fn str(&self) -> &str {
        std::str::from_utf8(&self.b[..self.n as usize]).unwrap_or("")
    }
    pub fn is_empty(&self) -> bool {
        self.n == 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_missing_value_is_an_empty_cell_and_never_a_zero() {
        let mut b = Buf::new(64);
        b.val(Val::No, 2);
        assert_eq!(b.bytes(), b"");
        b.val(Val::from(Some(f64::NAN)), 2);
        assert_eq!(b.bytes(), b"");
        b.val(Val::Num(0.0), 1);
        assert_eq!(b.bytes(), b"0.0");
    }

    #[test]
    fn a_full_buffer_says_so_and_keeps_its_size() {
        let mut b = Buf::new(4);
        let _ = b.write_str("abc");
        let _ = b.write_str("de");
        assert!(b.cut);
        assert_eq!(b.bytes(), b"abc");
        b.clear();
        assert!(!b.cut && b.left() == 4);
    }

    #[test]
    fn names_are_safe_in_a_table() {
        assert_eq!(Name::new(b"a\tb\nc\0rest").str(), "a b c");
        let long = "é".repeat(40);
        assert_eq!(Name::new(long.as_bytes()).str(), "é".repeat(23));
        assert!(Name::new(b"").is_empty());
    }
}
