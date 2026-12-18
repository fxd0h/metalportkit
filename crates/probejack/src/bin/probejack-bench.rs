//! probejack-bench: nanoseconds per call site with everything off and with everything on (ring drained by a thread).
use probejack::{pj_counter, pj_digest, pj_event, pj_gpu_time, pj_pass_begin};
use std::hint::black_box;
use std::time::Instant;

/// The 4-lane digest probejack used before the shared digest; kept here only to measure the cost of the change.
/// 64-bit digest of a byte buffer. Four independent lanes over 32-byte blocks, then a finaliser.
/// Same bytes give the same value on every platform (little-endian reads). Not cryptographic.
fn legacy_hash64(data: &[u8]) -> u64 {
    const K: [u64; 4] = [0x9E37_79B9_7F4A_7C15, 0xC2B2_AE3D_27D4_EB4F, 0x1656_67B1_9E37_79F9, 0x85EB_CA77_C2B2_AE63];
    let mut l = [K[0] ^ data.len() as u64, K[1], K[2], K[3]];
    let mut it = data.chunks_exact(32);
    for c in &mut it {
        for i in 0..4 {
            let w = u64::from_le_bytes(c[i * 8..i * 8 + 8].try_into().unwrap());
            l[i] = (l[i] ^ w).wrapping_mul(K[i]).rotate_left(31);
        }
    }
    let mut rest = it.remainder().chunks_exact(8);
    let mut i = 0;
    for c in &mut rest {
        let w = u64::from_le_bytes(c.try_into().unwrap());
        l[i & 3] = (l[i & 3] ^ w).wrapping_mul(K[i & 3]).rotate_left(31);
        i += 1;
    }
    let tail = rest.remainder();
    if !tail.is_empty() {
        let mut b = [0u8; 8];
        b[..tail.len()].copy_from_slice(tail);
        l[i & 3] = (l[i & 3] ^ u64::from_le_bytes(b)).wrapping_mul(K[i & 3]).rotate_left(31);
    }
    let mut h = l[0] ^ l[1].rotate_left(17) ^ l[2].rotate_left(34) ^ l[3].rotate_left(51);
    h ^= h >> 32;
    h = h.wrapping_mul(0xD6E8_FEB8_6659_FD93);
    h ^= h >> 32;
    h = h.wrapping_mul(0xD6E8_FEB8_6659_FD93);
    h ^ (h >> 32)
}


static N: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(20_000_000);
fn n() -> u64 { N.load(std::sync::atomic::Ordering::Relaxed) }

fn time<F: FnMut(u64)>(label: &str, n: u64, mut f: F) -> f64 {
    let reps = if probejack::level() == 0 { 5 } else { 3 };
    for i in 0..n / 20 {
        f(i);
    }
    let best = (0..reps)
        .map(|_| {
            let t = Instant::now();
            for i in 0..n {
                f(black_box(i));
            }
            t.elapsed().as_nanos() as f64 / n as f64
        })
        .fold(f64::MAX, f64::min);
    println!("  {label:<34} {best:7.2} ns");
    best
}

fn suite(tag: &str) {
    println!("{tag}");
    let buf = vec![3u8; 4096];
    time("pj_event!", n(), |i| pj_event!(0x1000, i, 7));
    time("pj_counter!", n(), |i| pj_counter!("bench.c", i & 1));
    time("pj_pass_begin!", n(), |_| pj_pass_begin!("bench.pass"));
    time("pj_gpu_time!", n(), |i| pj_gpu_time!("bench.pass", i));
    time("frame_begin + frame_end", n() / 10, |i| {
        probejack::frame_begin(i);
        probejack::frame_end(i);
    });
    let ns = time("pj_digest! 4 KiB", n() / 100, |_| pj_digest!("bench.t", &buf[..]));
    if probejack::level() != 0 {
        println!("    -> {:.1} GB/s hashed", 4096.0 / ns);
    }
}

fn digest_cost() {
    let buf = vec![3u8; 4096];
    println!("digest of 4 KiB (ns per call, best of 5)");
    let old = time("legacy 4-lane hash64", 200_000, |_| {
        black_box(legacy_hash64(black_box(&buf)));
    });
    let new = time("mpk-base digest lane a", 200_000, |_| {
        black_box(mpk_base::digest::lane_a(black_box(&buf)));
    });
    let full = time("mpk-base digest (both lanes)", 200_000, |_| {
        black_box(mpk_base::digest::digest(black_box(&buf)));
    });
    println!("  lane a vs legacy: {:+.1} % (rule: above +10 % needs a report); both lanes: {:+.1} %", (new / old - 1.0) * 100.0, (full / old - 1.0) * 100.0);
}

/// Every hazard event kind: ns per event and events per second, off then on (ring drained by a thread), then sampled 1/8.
fn hz_suite() {
    use probejack::hz::{self, Reason, ResKind, Write};
    type F = fn(u64);
    let kinds: Vec<(&str, F)> = vec![
        ("cb_encode", |i| hz::cb_encode(i, 1)),
        ("cb_commit", |i| hz::cb_commit(i, 1)),
        ("cb_scheduled", |i| hz::cb_scheduled(i, 1)),
        ("cb_completed", |i| hz::cb_completed(i, 1)),
        ("barrier", |i| hz::barrier(i, 3)),
        ("fence_signal (2 rec)", |i| hz::fence_signal(i, 9, 1, 1)),
        ("event_wait (2 rec)", |i| hz::event_wait(i, 9, i, 1)),
        ("residency_add", |i| hz::residency_add(1, i)),
        ("residency_commit", |_| hz::residency_commit(1, 1)),
        ("residency_attach", |_| hz::residency_attach(1, 1)),
        ("residency_use", |i| hz::residency_use(1, i)),
        ("table_bind", |i| hz::table_bind(1, i)),
        ("table_update (2 rec)", |i| hz::table_update(1, i & 63, i)),
        ("resource_create (2 rec)", |i| hz::resource_create(i, ResKind::Buffer, 4096, false, hz::NONE)),
        ("resource_destroy", |i| hz::resource_destroy(i, Reason::Destroyed)),
        ("read (2 rec)", |i| hz::read(i, i, 3, 1)),
        ("gpu_write (2 rec)", |i| hz::gpu_write(i, i, Write::Copy, 1)),
        ("cpu_write (2 rec)", |i| hz::cpu_write(i, 1, 0, 64)),
    ];
    let run = |tag: &str| {
        println!("{tag}");
        for (name, f) in &kinds {
            let ns = time(&format!("hz::{name}"), n(), |i| f(i));
            println!("    -> {:.1} M events/s", 1e3 / ns);
        }
    };
    run("hazards off (level 0): one relaxed load and a branch per call");
    let name = format!("pj-bench-hz-{}", std::process::id());
    std::env::set_var("MPK_PROBEJACK_LEVEL", "hazards");
    std::env::set_var("MPK_PROBEJACK_SHM", &name);
    std::env::set_var("MPK_PROBEJACK_CAP_LOG2", "22");
    N.store(1_000_000, std::sync::atomic::Ordering::Relaxed);
    probejack::init_from_env();
    let m = ringtrace::attach(&name).unwrap();
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let s2 = stop.clone();
    let h = std::thread::spawn(move || {
        let mut v = Vec::new();
        while !s2.load(std::sync::atomic::Ordering::Relaxed) {
            for i in 0..m.rings() {
                v.clear();
                ringtrace::drain(&m, i, &mut v, 1 << 20, true);
            }
            std::thread::yield_now();
        }
    });
    run("hazards on (1M calls per measurement, ring drained by a thread, no sampling)");
    let kept = hz::coverage().iter().map(|c| c.dropped + c.lost_no_ring).sum::<u64>();
    println!("events dropped or lost while on: {kept} (0 means every call wrote its records)");
    meter_overhead();
    hz::set_sample("read", 8);
    hz::set_sample("gpu_write", 8);
    hz::set_sample("cpu_write", 8);
    println!("sampled 1/8 (per thread; skipped calls are counted exactly)");
    time("hz::read sampled 1/8", n(), |i| hz::read(i, i, 3, 1));
    let rd = hz::coverage().into_iter().find(|c| c.kind == "read").unwrap();
    println!("    -> read: written {} skipped {} rate 1/{}", rd.emitted, rd.skipped, rd.rate);
    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    h.join().unwrap();
    probejack::shutdown();
    ringtrace::unlink(&name);
}

/// What the self-cost meter adds to an emit: the metered call vs the same call without the per-call counter, interleaved, best of 7.
fn meter_overhead() {
    use probejack::hz;
    let n = 1_000_000u64;
    let run = |f: &dyn Fn(u64)| {
        let t = std::time::Instant::now();
        for i in 0..n {
            f(std::hint::black_box(i));
        }
        t.elapsed().as_nanos() as f64 / n as f64
    };
    // interleaved best of 15, so machine drift hits both the same
    let pair = |a: &dyn Fn(u64), b: &dyn Fn(u64)| {
        let (mut ba, mut bb) = (f64::MAX, f64::MAX);
        for _ in 0..15 {
            ba = ba.min(run(a));
            bb = bb.min(run(b));
        }
        (ba, bb)
    };
    for (name, (metered, bare)) in [
        ("barrier", pair(&|i| hz::barrier(i, 3), &|i| hz::bench_unmetered_barrier(i, 3))),
        ("table_update", pair(&|i| hz::table_update(1, i & 63, i), &|i| hz::bench_unmetered_table_update(1, i & 63, i))),
    ] {
        println!("meter overhead {name}: metered {metered:.2} ns, unmetered {bare:.2} ns, +{:.1} %", (metered / bare - 1.0) * 100.0);
    }
}

fn main() {
    if std::env::args().nth(1).as_deref() == Some("hazards") {
        N.store(1_000_000, std::sync::atomic::Ordering::Relaxed);
        hz_suite();
        return;
    }
    digest_cost();
    if std::env::args().nth(1).as_deref() == Some("digest") {
        return;
    }
    suite("off (init never called, level 0)");
    let name = format!("pj-bench-{}", std::process::id());
    std::env::set_var("MPK_PROBEJACK_LEVEL", "all");
    std::env::set_var("MPK_PROBEJACK_SHM", &name);
    // 2^22 records per thread and 1M calls per measurement: the ring never fills, so the numbers are the write path.
    std::env::set_var("MPK_PROBEJACK_CAP_LOG2", "22");
    N.store(1_000_000, std::sync::atomic::Ordering::Relaxed);
    probejack::init_from_env();
    let m = ringtrace::attach(&name).unwrap();
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let s2 = stop.clone();
    let h = std::thread::spawn(move || {
        let mut v = Vec::new();
        while !s2.load(std::sync::atomic::Ordering::Relaxed) {
            for i in 0..m.rings() {
                v.clear();
                ringtrace::drain(&m, i, &mut v, 1 << 20, true);
            }
            std::thread::yield_now();
        }
    });
    suite("on (all categories, 1M calls per measurement, ring drained by a thread)");
    println!("ring drops while on: {} (0 means every call wrote a record)", ringtrace::drops_total());
    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    h.join().unwrap();
    probejack::shutdown();
    ringtrace::unlink(&name);
}
