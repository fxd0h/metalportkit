//! Micro bench for ringtrace (real threads, one process per configuration).
//!
//!   lat      --threads T --secs S [--rate R] [--drain] [--cap-log2 C] [--burst 256] [--sample N] [--max-events E]
//!   off      [--iters N]         cost of `trace!` with tracing OFF vs an empty loop
//!   ticks                        cost of the tick counter vs the OS clock calls
//!   demo     --shm NAME [--frames F] [--per-frame N] [--threads T]   emit a known stream (for the collector test)
//!   demo-typed --shm NAME [--events N]   typed events (`event!`, 3 records each) with known values (query test)
//!   typed    [--events N]        ns per `event!` call with 7 fields (3 records), store path, no consumer
//!   all                          the standard set (each row in its own process), one line per row
//!
//! `lat` times bursts of `burst` back-to-back events with the tick counter (24 MHz on Apple Silicon = 41.7 ns per
//! tick, so one event is far below its resolution) and reports per-event ns = burst time / burst, as p50/p99/max
//! over bursts. `--rate R` paces each thread to R events per second (the ring never fills, the producer path is
//! measured); without it the thread emits as fast as it can and the ring saturates (drops are counted and the drop
//! path is part of the number). `--drain` runs an in-process drain thread that discards what it reads.
//! `--max-events E` stops each thread after E events: with a ring larger than E and no drainer that is the pure
//! store path into pre-faulted memory, with no consumer touching the lines.
use ringtrace as rt;
use std::hint::black_box;
use std::sync::atomic::{AtomicBool, Ordering::*};
use std::sync::{Arc, Barrier};

fn arg<T: std::str::FromStr>(v: &[String], k: &str, d: T) -> T {
    v.iter().position(|x| x == k).and_then(|i| v.get(i + 1)).and_then(|s| s.parse().ok()).unwrap_or(d)
}
fn has(v: &[String], k: &str) -> bool {
    v.iter().any(|x| x == k)
}

#[inline(never)]
fn off_probe(i: u64) {
    rt::trace!(rt::id::USER, i, 0);
}

fn main() {
    let v: Vec<String> = std::env::args().skip(1).collect();
    match v.first().map(|s| s.as_str()) {
        Some("lat") => lat(&v),
        Some("off") => off(arg(&v, "--iters", 1_000_000_000u64)),
        Some("ticks") => ticks_cost(),
        Some("all") => all(),
        Some("demo") => demo(&v),
        Some("demo-typed") => demo_typed(&v),
        Some("typed") => typed(arg(&v, "--events", 50_000u64)),
        m => {
            let known = "modes: lat | off | ticks | typed | all | demo --shm NAME | demo-typed --shm NAME";
            if matches!(m, Some("-h" | "--help")) {
                println!("{known}");
            } else {
                eprintln!("{known}");
                std::process::exit(2);
            }
        }
    }
}

fn lat(v: &[String]) {
    let threads: usize = arg(v, "--threads", 1);
    let secs: f64 = arg(v, "--secs", 3.0);
    let rate: f64 = arg(v, "--rate", 0.0);
    let cap: u32 = arg(v, "--cap-log2", 16);
    let burst: u64 = arg(v, "--burst", 256);
    let sample: u32 = arg(v, "--sample", 0);
    let max_events: u64 = arg(v, "--max-events", u64::MAX);
    let drain = has(v, "--drain");
    let name: String = arg(v, "--shm", format!("rt-bench-{}", std::process::id()));
    rt::init(&name, cap).expect("init shm");
    let freq = rt::tick_freq();
    let stop = Arc::new(AtomicBool::new(false));
    let drainer = drain.then(|| {
        let (stop, name) = (stop.clone(), name.clone());
        std::thread::spawn(move || {
            let m = rt::attach(&name).unwrap();
            let mut buf = Vec::with_capacity(1 << 22);
            let mut n = 0u64;
            while !stop.load(Acquire) {
                let mut any = false;
                for r in 0..m.rings() {
                    buf.clear();
                    let k = rt::drain(&m, r, &mut buf, 1 << 15, false);
                    n += k;
                    any |= k > 0;
                }
                if !any {
                    std::thread::yield_now();
                }
            }
            n
        })
    });
    let bar = Arc::new(Barrier::new(threads));
    let hs: Vec<_> = (0..threads)
        .map(|_| {
            let bar = bar.clone();
            std::thread::spawn(move || {
                let mut lats: Vec<u32> = Vec::with_capacity(1 << 20);
                let mut seq = 0u64;
                let end_ticks = (secs * freq as f64) as u64;
                let period = if rate > 0.0 { (burst as f64 / rate * freq as f64) as u64 } else { 0 };
                bar.wait();
                let start = rt::ticks();
                let mut next = start;
                loop {
                    let t0 = rt::ticks();
                    if t0 - start > end_ticks || seq >= max_events {
                        break;
                    }
                    if sample > 0 {
                        for k in 0..burst {
                            seq += 1;
                            rt::trace_sampled!((k & 7) as u32 + rt::id::USER, seq, 0, sample);
                        }
                    } else {
                        for k in 0..burst {
                            seq += 1;
                            rt::emit((k & 7) as u32 + rt::id::USER, seq, seq.wrapping_mul(2654435761) & 0xffff);
                        }
                    }
                    let t1 = rt::ticks();
                    if lats.len() < (1 << 22) {
                        lats.push((t1 - t0) as u32);
                    }
                    if period > 0 {
                        next += period;
                        while rt::ticks() < next {
                            std::hint::spin_loop();
                        }
                    }
                }
                (seq, lats)
            })
        })
        .collect();
    let t0 = std::time::Instant::now();
    let mut all: Vec<u32> = vec![];
    let mut total = 0u64;
    for h in hs {
        let (n, l) = h.join().unwrap();
        total += n;
        all.extend(l);
    }
    let _wall = t0.elapsed().as_secs_f64();
    all.sort_unstable();
    let ns = |t: u32| t as f64 * 1e9 / freq as f64 / burst as f64;
    let pct = |p: f64| ns(all[((all.len() - 1) as f64 * p) as usize]);
    let drops = rt::drops_total();
    stop.store(true, Release);
    let drained = drainer.map(|d| d.join().unwrap()).unwrap_or(0);
    rt::shutdown();
    rt::unlink(&name);
    println!(
        "threads={threads} rate_per_thread={rate} drain={drain} sample={sample} cap_log2={cap} burst={burst} calls={total} drops={drops} drained={drained} ns_per_event_p50={:.2} p99={:.2} p999={:.2} max={:.2} bursts={}",
        pct(0.5),
        pct(0.99),
        pct(0.999),
        ns(*all.last().unwrap()),
        all.len()
    );
}

/// A known stream: each thread emits `frames` frames of `per_frame` events (id USER+1, a = frame, b = index) and a frame mark.
fn demo(v: &[String]) {
    let name: String = arg(v, "--shm", String::new());
    let frames: u64 = arg(v, "--frames", 50);
    let per: u64 = arg(v, "--per-frame", 1000);
    let threads: usize = arg(v, "--threads", 2);
    rt::init(&name, 14).expect("init shm");
    rt::meta("names", &format!("{}:DEMO_EVENT", rt::id::USER + 1));
    let hs: Vec<_> = (0..threads)
        .map(|_| {
            std::thread::spawn(move || {
                for f in 0..frames {
                    for i in 0..per {
                        rt::trace!(rt::id::USER + 1, f, i);
                        if i % 500 == 499 {
                            std::thread::sleep(std::time::Duration::from_micros(300)); // let the collector keep up
                        }
                    }
                    rt::frame_mark(f);
                }
            })
        })
        .collect();
    for h in hs {
        h.join().unwrap();
    }
    println!("emitted={} drops={}", threads as u64 * frames * (per + 1), rt::drops_total());
    rt::shutdown();
}

/// Event i: obj = i, (x, y, z) = (i % 10, i % 7, i % 5) as f32, ret = i % 3 == 0, caller = 0x1000 + (i % 4) * 0x10,
/// frame = i / 100. Frame marks every 100 events.
fn demo_typed(v: &[String]) {
    let name: String = arg(v, "--shm", String::new());
    let n: u64 = arg(v, "--events", 1000);
    rt::init(&name, 14).expect("init shm");
    for i in 0..n {
        let (x, y, z) = ((i % 10) as f32, (i % 7) as f32, (i % 5) as f32);
        rt::event!(rt::id::USER + 0x10, "demo_call", obj: u32 = i as u32, x: f32 = x, y: f32 = y, z: f32 = z,
                   ret: u8 = (i % 3 == 0) as u8, caller: rt::Addr = 0x1000 + (i % 4) * 0x10, frame: u64 = i / 100);
        if i % 100 == 99 {
            rt::frame_mark(i / 100);
            std::thread::sleep(std::time::Duration::from_micros(200));
        }
    }
    println!("emitted={n} drops={}", rt::drops_total());
    rt::shutdown();
}

#[inline(never)]
fn typed_site(i: u64) {
    let f = i as f32;
    rt::event!(rt::id::USER + 0x11, "bench_call", obj: u32 = i as u32, x: f32 = f, y: f32 = f, z: f32 = f,
               ret: u8 = (i & 1) as u8, caller: rt::Addr = i, frame: u64 = i);
}

fn typed(n: u64) {
    let name = format!("rt-typed-bench-{}", std::process::id());
    rt::init(&name, 20).expect("init shm"); // 1M records (32 MiB): 5 runs x n x 3 records must fit (no consumer)
    let mut ns = Vec::new();
    for _ in 0..5 {
        let t = std::time::Instant::now();
        for i in 0..n {
            typed_site(black_box(i));
        }
        ns.push(t.elapsed().as_secs_f64() * 1e9 / n as f64);
    }
    let drops = rt::drops_total();
    rt::shutdown();
    rt::unlink(&name);
    println!("typed event (7 fields, 41 bytes, 3 records): p50 {:.2} ns per call over 5 runs of {n}, drops={drops}", med(&mut ns));
}

fn med(v: &mut [f64]) -> f64 {
    v.sort_by(|a, b| a.partial_cmp(b).unwrap());
    v[v.len() / 2]
}

fn off(iters: u64) {
    let (mut base, mut with, mut call) = (vec![], vec![], vec![]);
    for _ in 0..5 {
        let t = std::time::Instant::now();
        let mut s = 0u64;
        for i in 0..iters {
            s = s.wrapping_add(black_box(i));
        }
        black_box(s);
        base.push(t.elapsed().as_secs_f64() * 1e9 / iters as f64);
        let t = std::time::Instant::now();
        let mut s = 0u64;
        for i in 0..iters {
            s = s.wrapping_add(black_box(i));
            rt::trace!(rt::id::USER, i, s);
        }
        black_box(s);
        with.push(t.elapsed().as_secs_f64() * 1e9 / iters as f64);
        let t = std::time::Instant::now();
        let mut s = 0u64;
        for i in 0..iters {
            s = s.wrapping_add(black_box(i));
            off_probe(i);
        }
        black_box(s);
        call.push(t.elapsed().as_secs_f64() * 1e9 / iters as f64);
    }
    let b = med(&mut base);
    println!(
        "off iters={iters} loop_ns={b:.4} trace_off_added_ns={:.4} noinline_probe_added_ns={:.4} (medians of 5, wall clock over all iterations)",
        med(&mut with) - b,
        med(&mut call) - b
    );
}

fn ticks_cost() {
    let n = 50_000_000u64;
    let t = std::time::Instant::now();
    let mut s = 0u64;
    for _ in 0..n {
        s = s.wrapping_add(rt::ticks());
    }
    black_box(s);
    println!("ticks_ns={:.2} freq={}", t.elapsed().as_secs_f64() * 1e9 / n as f64, rt::tick_freq());
    // Check the advertised frequency against the wall clock (the resolution of every timing below depends on it).
    let (c0, w0) = (rt::ticks(), std::time::Instant::now());
    std::thread::sleep(std::time::Duration::from_millis(500));
    let (c1, w1) = (rt::ticks(), w0.elapsed().as_secs_f64());
    println!("measured_ticks_per_s={:.0}", (c1 - c0) as f64 / w1);
    #[cfg(target_os = "macos")]
    #[allow(deprecated)]
    {
        let t = std::time::Instant::now();
        for _ in 0..n {
            // SAFETY: plain libc call.
            s = s.wrapping_add(unsafe { libc::mach_absolute_time() });
        }
        black_box(s);
        println!("mach_absolute_time_ns={:.2}", t.elapsed().as_secs_f64() * 1e9 / n as f64);
    }
    let t = std::time::Instant::now();
    for _ in 0..n / 5 {
        s = s.wrapping_add(std::time::Instant::now().elapsed().as_nanos() as u64);
    }
    black_box(s);
    println!("instant_now_plus_elapsed_ns={:.2}", t.elapsed().as_secs_f64() * 1e9 / (n / 5) as f64);
}

fn all() {
    let exe = std::env::current_exe().unwrap();
    let run = |args: &[&str]| {
        let o = std::process::Command::new(&exe).args(args).output().expect("spawn bench");
        print!("{}", String::from_utf8_lossy(&o.stdout));
    };
    run(&["ticks"]);
    run(&["off"]);
    // pure store path: ring larger than the run, no consumer
    run(&["lat", "--threads", "1", "--secs", "5", "--cap-log2", "19", "--max-events", "400000"]);
    // paced: the ring never fills, this is the producer path
    for t in ["1", "4", "8"] {
        run(&["lat", "--threads", t, "--secs", "3", "--rate", "2000000", "--drain"]);
    }
    // saturated: as fast as possible, drops are part of the number
    run(&["lat", "--threads", "1", "--secs", "3", "--drain"]);
    run(&["lat", "--threads", "1", "--secs", "3"]);
    // sampled site, paced and unpaced
    for n in ["16", "64"] {
        run(&["lat", "--threads", "1", "--secs", "3", "--sample", n, "--drain"]);
    }
}
