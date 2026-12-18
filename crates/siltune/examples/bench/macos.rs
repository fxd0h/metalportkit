//! Micro bench: cost of one `run` of 8 items of about 5-10 us each, pool (spin 200us) against pool (no spin) against spawning scoped threads.
use siltune::fanout::Pool;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::time::{Duration, Instant};

fn med(mut v: Vec<f64>) -> f64 { v.sort_by(|a, b| a.partial_cmp(b).unwrap()); v[v.len() / 2] }

pub fn main() {
    let p = siltune::Profile::current();
    println!("machine: {}", p.map_or("?".into(), |p| p.to_string()));
    let sink = AtomicUsize::new(0);
    let work = |_: usize| { let mut x = 0u64; for k in 0..20000 { x = std::hint::black_box(x.wrapping_add(k * k)); } sink.fetch_add((x & 1) as usize, Relaxed); };
    for (label, spin) in [("pool spin 200us, 1 job per 50us", 200u64), ("pool no spin,    1 job per 50us", 0)] {
        let pool = Pool::builder().workers(7).spin(Duration::from_micros(spin)).build().unwrap();
        let mut samples = Vec::new();
        for _ in 0..3000 {
            let t = Instant::now();
            pool.run(8, &work);
            samples.push(t.elapsed().as_secs_f64() * 1e6);
            let end = Instant::now() + Duration::from_micros(50);
            while Instant::now() < end { std::hint::spin_loop(); }
        }
        println!("{label}: median {:.1} us per run of 8 items", med(samples));
    }
    let mut samples = Vec::new();
    for _ in 0..300 {
        let t = Instant::now();
        std::thread::scope(|s| { for i in 0..8 { let w = &work; s.spawn(move || w(i)); } });
        samples.push(t.elapsed().as_secs_f64() * 1e6);
    }
    println!("scoped threads spawned per run:      median {:.1} us per run of 8 items", med(samples));
    let mut samples = Vec::new();
    for _ in 0..300 { let t = Instant::now(); for i in 0..8 { work(i); } samples.push(t.elapsed().as_secs_f64() * 1e6); }
    println!("serial 8 items on one thread:        median {:.1} us per run of 8 items", med(samples));
}
