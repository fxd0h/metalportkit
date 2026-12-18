//! A small pool that spreads `for i in 0..n { f(i) }` over worker threads at a chosen QoS, optionally in a workgroup.
//!
//! The calling thread works too. Workers spin for a short window after a job before they sleep, because
//! a job that arrives every few hundred microseconds (a frame's command encoding) should not pay a condition-variable wake each time.

use crate::qos::{self, Class};
use crate::workgroup::Workgroup;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering::*};
use std::sync::{Arc, Condvar, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

struct Job {
    /// `&dyn Fn(usize)` with its lifetime erased. Valid until `done == len`, which `run` waits for.
    f: *const (dyn Fn(usize) + Sync),
    len: usize,
    next: AtomicUsize,
    done: AtomicUsize,
    panicked: AtomicBool,
}
// SAFETY: `f` is only called while `Pool::run` is blocked waiting for the job, and it points to a `Sync` closure.
unsafe impl Send for Job {}
unsafe impl Sync for Job {}

impl Job {
    /// Claim and run items until none are left. Returns how many this thread ran.
    fn work(&self) -> usize {
        let mut ran = 0;
        loop {
            let i = self.next.fetch_add(1, Relaxed);
            if i >= self.len {
                return ran;
            }
            // SAFETY: i < len means the job is not finished, so `run` has not returned and `f` is alive.
            let f = unsafe { &*self.f };
            if catch_unwind(AssertUnwindSafe(|| f(i))).is_err() {
                self.panicked.store(true, Relaxed);
            }
            ran += 1;
            self.done.fetch_add(1, Release);
        }
    }
}

struct Shared {
    slot: Mutex<(Option<Arc<Job>>, bool)>, // current job, shutdown
    wake: Condvar,
    generation: AtomicU64,
    stop: AtomicBool,
    spin: Duration,
}

pub struct Pool {
    shared: Arc<Shared>,
    threads: Vec<JoinHandle<()>>,
}

pub struct Builder {
    workers: usize,
    class: Class,
    relative: i32,
    group: Option<Arc<Workgroup>>,
    spin: Duration,
    name: String,
}

impl Builder {
    /// Worker threads besides the caller.
    pub fn workers(mut self, n: usize) -> Self { self.workers = n; self }
    pub fn qos(mut self, class: Class, relative: i32) -> Self { self.class = class; self.relative = relative; self }
    /// Every worker joins this workgroup for its whole life.
    pub fn workgroup(mut self, g: Arc<Workgroup>) -> Self { self.group = Some(g); self }
    /// How long an idle worker spins before it sleeps (default 200 microseconds; zero sleeps at once).
    pub fn spin(mut self, d: Duration) -> Self { self.spin = d; self }
    pub fn name(mut self, n: &str) -> Self { self.name = n.into(); self }

    pub fn build(self) -> std::io::Result<Pool> {
        let shared = Arc::new(Shared { slot: Mutex::new((None, false)), wake: Condvar::new(), generation: AtomicU64::new(0), stop: AtomicBool::new(false), spin: self.spin });
        let mut threads = Vec::new();
        for k in 0..self.workers {
            let sh = shared.clone();
            let (class, rel, group) = (self.class, self.relative, self.group.clone());
            threads.push(std::thread::Builder::new().name(format!("{}-{k}", self.name)).spawn(move || {
                let _ = qos::set(class, rel);
                let _joined = group.as_deref().and_then(|g| g.join().ok());
                worker(&sh);
            })?);
        }
        Ok(Pool { shared, threads })
    }
}

fn worker(sh: &Shared) {
    let mut seen = 0u64;
    loop {
        // Spin for a short window, then sleep.
        let t0 = Instant::now();
        while sh.generation.load(Acquire) == seen && !sh.stop.load(Relaxed) && t0.elapsed() < sh.spin {
            std::hint::spin_loop();
        }
        let job = {
            let mut g = sh.slot.lock().unwrap_or_else(|e| e.into_inner());
            while sh.generation.load(Acquire) == seen && !g.1 {
                g = sh.wake.wait(g).unwrap_or_else(|e| e.into_inner());
            }
            if g.1 {
                return;
            }
            seen = sh.generation.load(Acquire);
            g.0.clone()
        };
        if let Some(job) = job {
            job.work();
        }
    }
}

impl Pool {
    pub fn builder() -> Builder {
        Builder { workers: 1, class: Class::UserInitiated, relative: 0, group: None, spin: Duration::from_micros(200), name: "siltune".into() }
    }

    /// A pool sized to the fast cores of this machine, one less than their count because the caller works too.
    pub fn on_fast_cores() -> std::io::Result<Pool> {
        let n = crate::Profile::current().map_or(2, |p| p.fast_cores() as usize).saturating_sub(1).max(1);
        Pool::builder().workers(n).build()
    }

    pub fn workers(&self) -> usize {
        self.threads.len()
    }

    /// Run `f(0)..f(n-1)` across the pool and the calling thread; return when all have finished.
    /// If any call panicked, this panics after all calls are done.
    pub fn run(&self, n: usize, f: &(dyn Fn(usize) + Sync)) {
        if n == 0 {
            return;
        }
        // SAFETY: erase the lifetime; this function does not return until `done == n`, and after that no one calls `f`.
        let fp: *const (dyn Fn(usize) + Sync) = unsafe { std::mem::transmute(f as *const (dyn Fn(usize) + Sync + '_)) };
        let job = Arc::new(Job { f: fp, len: n, next: AtomicUsize::new(0), done: AtomicUsize::new(0), panicked: AtomicBool::new(false) });
        if n > 1 {
            let mut g = self.shared.slot.lock().unwrap_or_else(|e| e.into_inner());
            g.0 = Some(job.clone());
            self.shared.generation.fetch_add(1, Release);
            drop(g);
            self.shared.wake.notify_all();
        }
        job.work();
        while job.done.load(Acquire) < n {
            std::hint::spin_loop();
        }
        if job.panicked.load(Relaxed) {
            panic!("a siltune::fanout task panicked");
        }
    }
}

impl Drop for Pool {
    fn drop(&mut self) {
        self.shared.stop.store(true, Relaxed);
        self.shared.slot.lock().unwrap_or_else(|e| e.into_inner()).1 = true;
        self.shared.wake.notify_all();
        for t in self.threads.drain(..) {
            let _ = t.join();
        }
    }
}
