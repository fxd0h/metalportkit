//! The capture sink of a `probejack` program (ARCHITECTURE.md 2.1). A program that calls `pj_target!` (or `PJ_TARGET`)
//! needs no framediff call sites: with `MPK_PROBEJACK_CAPTURE=<dir>` set, [`install`] registers a sink that writes a
//! framediff run into `<dir>`. Frame numbers and pass names come from `probejack`, so a ring trace and the run line up.
//!
//! | variable | meaning |
//! |---|---|
//! | `MPK_PROBEJACK_CAPTURE` | the run directory; unset means "do not capture" |
//! | `MPK_PROBEJACK_CAPTURE_FRAMES` | which frames to keep: `all` (default) or a list such as `3,10-20,100` |
//!
//! Targets are copied until the end of their frame, then written. GPU times are description only.

use crate::{Format, Run};
use mpk_base::env::Settings;
use probejack::capture::{set_sink, CaptureSink, Target};
use std::io;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::Mutex;

struct TargetRec {
    name: String,
    format: Format,
    width: u32,
    height: u32,
    row_bytes: usize,
    data: Vec<u8>,
}

struct PassRec {
    name: String,
    gpu_ms: Option<f64>,
    targets: Vec<TargetRec>,
}

struct Cur {
    n: u64,
    passes: Vec<PassRec>,
    open: Option<usize>,
    last: Option<usize>,
}

struct Inner {
    run: Option<Run>,
    cur: Option<Cur>,
}

/// Parses `all`, an empty string, or `3,10-20,100` into inclusive ranges (`None` means every frame).
pub fn parse_frames(s: &str) -> Option<Vec<(u64, u64)>> {
    let s = s.trim();
    if s.is_empty() || s.eq_ignore_ascii_case("all") {
        return None;
    }
    let mut v = Vec::new();
    for t in s.split(',').map(str::trim).filter(|t| !t.is_empty()) {
        let (a, b) = t.split_once('-').unwrap_or((t, t));
        if let (Ok(a), Ok(b)) = (a.trim().parse::<u64>(), b.trim().parse::<u64>()) {
            v.push((a, b));
        }
    }
    Some(v)
}

pub struct Sink {
    inner: Mutex<Inner>,
    frames: Option<Vec<(u64, u64)>>,
    errors: AtomicU64,
    written: AtomicU64,
}

impl Sink {
    pub fn new(run: Run, frames: Option<Vec<(u64, u64)>>) -> Sink {
        Sink { inner: Mutex::new(Inner { run: Some(run), cur: None }), frames, errors: AtomicU64::new(0), written: AtomicU64::new(0) }
    }
    fn wanted(&self, n: u64) -> bool {
        self.frames.as_ref().is_none_or(|v| v.iter().any(|&(a, b)| n >= a && n <= b))
    }
    /// Number of write or format errors so far (a frame is never half written: a failing frame is dropped).
    pub fn errors(&self) -> u64 {
        self.errors.load(Relaxed)
    }
    pub fn frames_written(&self) -> u64 {
        self.written.load(Relaxed)
    }
}

impl CaptureSink for Sink {
    fn frame_begin(&self, n: u64) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        g.cur = self.wanted(n).then(|| Cur { n, passes: Vec::new(), open: None, last: None });
    }

    fn pass(&self, begin: bool, name: &str) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let Some(c) = g.cur.as_mut() else { return };
        if begin {
            c.passes.push(PassRec { name: name.to_string(), gpu_ms: None, targets: Vec::new() });
            c.open = Some(c.passes.len() - 1);
            c.last = c.open;
        } else {
            c.open = None;
        }
    }

    fn gpu_time(&self, pass: &str, ns: u64) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let Some(c) = g.cur.as_mut() else { return };
        let ms = ns as f64 / 1.0e6;
        match c.passes.iter_mut().rev().find(|p| p.name == pass) {
            Some(p) => p.gpu_ms = Some(ms),
            None => c.passes.push(PassRec { name: pass.to_string(), gpu_ms: Some(ms), targets: Vec::new() }),
        }
    }

    fn target(&self, t: &Target<'_>) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let Some(c) = g.cur.as_mut() else { return };
        let Some(format) = Format::from_name(t.format) else {
            self.errors.fetch_add(1, Relaxed);
            return;
        };
        let need = t.row_bytes * t.height as usize;
        if t.row_bytes < t.width as usize * format.bytes_per_pixel() || t.data.len() < need {
            self.errors.fetch_add(1, Relaxed);
            return;
        }
        if c.passes.is_empty() {
            c.passes.push(PassRec { name: "frame".to_string(), gpu_ms: None, targets: Vec::new() });
            c.last = Some(0);
        }
        let i = c.open.or(c.last).unwrap_or(0);
        c.passes[i].targets.push(TargetRec { name: t.name.to_string(), format, width: t.width, height: t.height, row_bytes: t.row_bytes, data: t.data[..need].to_vec() });
    }

    fn frame_end(&self, n: u64) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let Some(c) = g.cur.take() else { return };
        if c.n != n {
            return;
        }
        let Some(run) = g.run.as_mut() else { return };
        let res: io::Result<()> = (|| {
            let mut fw = run.frame(n)?;
            for p in &c.passes {
                let mut pw = fw.pass(&p.name);
                if let Some(ms) = p.gpu_ms {
                    pw.gpu_ms(ms);
                }
                for t in &p.targets {
                    pw.target(&t.name, t.format, t.width, t.height, t.row_bytes, &t.data)?;
                }
                pw.end();
            }
            fw.finish()
        })();
        match res {
            Ok(()) => {
                self.written.fetch_add(1, Relaxed);
            }
            Err(_) => {
                self.errors.fetch_add(1, Relaxed);
            }
        }
    }

    fn finish(&self) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(run) = g.run.take() {
            if run.finish().is_err() {
                self.errors.fetch_add(1, Relaxed);
            }
        }
    }
}

/// Register a sink that writes a run into `dir` for the frames in `frames` (`all` or `3,10-20`).
pub fn install_to(dir: &str, frames: &str, producer: &str) -> io::Result<()> {
    let run = Run::create(dir, producer)?;
    set_sink(Box::new(Sink::new(run, parse_frames(frames))));
    Ok(())
}

/// Register the sink when `MPK_PROBEJACK_CAPTURE` names a directory. Returns whether a sink was installed. Call it
/// after `probejack::init_from_env()`, once. The run is finished by `probejack::shutdown()`.
pub fn install() -> io::Result<bool> {
    let s = Settings::from_env_prefix("MPK_PROBEJACK");
    let Some(dir) = s.get("CAPTURE") else { return Ok(false) };
    let frames = s.get("CAPTURE_FRAMES").unwrap_or_default();
    install_to(&dir, &frames, "probejack capture")?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::parse_frames;

    #[test]
    fn frame_lists() {
        assert_eq!(parse_frames(""), None);
        assert_eq!(parse_frames("ALL"), None);
        assert_eq!(parse_frames("3, 10-12,100"), Some(vec![(3, 3), (10, 12), (100, 100)]));
        assert_eq!(parse_frames("x"), Some(vec![]));
    }
}
