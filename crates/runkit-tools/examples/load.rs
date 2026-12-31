//! Loads of a known size, for the tests of the recorder and for the proof that it does not disturb what it watches.
//!
//!   load gpu  [--seconds S | --batches N] [--sleep-ms M]     Metal 4 compute (macOS); M ms of rest between two batches
//!   load cpu  [--seconds S | --batches N] [--threads T]      integer work on T threads
//!   load paced [--threads T] [--fps F] [--rounds N]          T threads do N rounds each, F times a second; a stats line a frame.
//!                                                            A file `ctl.in` in the current folder (`APP_EXTRA=2 APP_SIDE=1`) changes
//!                                                            the work by so many per cent, answered in `ctl.ack` (runkit-experiment)
//!   load disk [--seconds S] --file F                         writes past the file cache, about 64 MB a second
//!
//! With --batches the work is fixed, and the time is the answer: one line `gpu<TAB>milliseconds`, the input of
//! `runkit-speed-gate`. For the GPU it is the time the GPU itself reports for all batches, and a second line has the wall time.

use std::time::{Duration, Instant};

#[cfg(target_os = "macos")]
pub mod gpu {
    use objc2::rc::Retained;
    use objc2::runtime::ProtocolObject;
    use objc2_foundation::NSString;
    use objc2_metal::*;
    use std::ptr::NonNull;

    #[link(name = "CoreGraphics", kind = "framework")]
    extern "C" {}

    const SRC: &str = "#include <metal_stdlib>\nusing namespace metal;\n\
        kernel void burn(device uint* o [[buffer(0)]], uint i [[thread_position_in_grid]]) \
        { uint v = o[i] + i; for (uint r = 0; r < 4096u; r++) { v = v * 1664525u + 1013904223u; v ^= v >> 13; } o[i] = v; }\n";
    const N: usize = 1 << 19;

    pub struct Gpu {
        queue: Retained<ProtocolObject<dyn MTL4CommandQueue>>,
        alloc: Retained<ProtocolObject<dyn MTL4CommandAllocator>>,
        cb: Retained<ProtocolObject<dyn MTL4CommandBuffer>>,
        pso: Retained<ProtocolObject<dyn MTLComputePipelineState>>,
        args: Retained<ProtocolObject<dyn MTL4ArgumentTable>>,
        _buf: Retained<ProtocolObject<dyn MTLBuffer>>,
    }

    impl Gpu {
        /// None without a device that does Metal 4.
        pub fn new() -> Option<Gpu> {
            let dev = MTLCreateSystemDefaultDevice().filter(|d| d.supportsFamily(MTLGPUFamily::Metal4))?;
            let lib = dev.newLibraryWithSource_options_error(&NSString::from_str(SRC), None).ok()?;
            let burn = lib.newFunctionWithName(&NSString::from_str("burn"))?;
            let pso = dev.newComputePipelineStateWithFunction_error(&burn).ok()?;
            let buf = dev.newBufferWithLength_options(N * 4, MTLResourceOptions::StorageModePrivate)?;
            let set = dev.newResidencySetWithDescriptor_error(&MTLResidencySetDescriptor::new()).ok()?;
            set.addAllocation(ProtocolObject::from_ref(&*buf));
            set.commit();
            let queue = dev.newMTL4CommandQueue()?;
            queue.addResidencySet(&set);
            let d = MTL4ArgumentTableDescriptor::new();
            d.setMaxBufferBindCount(1);
            let args = dev.newArgumentTableWithDescriptor_error(&d).ok()?;
            unsafe { args.setAddress_atIndex(buf.gpuAddress(), 0) };
            Some(Gpu { queue, alloc: dev.newCommandAllocator()?, cb: dev.newCommandBuffer()?, pso, args, _buf: buf })
        }

        /// One batch, and the time the GPU says it took, in ms.
        pub fn batch(&self) -> f64 {
            self.alloc.reset();
            self.cb.beginCommandBufferWithAllocator(&self.alloc);
            let enc = self.cb.computeCommandEncoder().expect("encoder");
            enc.setComputePipelineState(&self.pso);
            enc.setArgumentTable(Some(&self.args));
            enc.dispatchThreads_threadsPerThreadgroup(MTLSize { width: N, height: 1, depth: 1 }, MTLSize { width: 256, height: 1, depth: 1 });
            enc.endEncoding();
            self.cb.endCommandBuffer();
            let (tx, rx) = std::sync::mpsc::channel();
            let done = block2::RcBlock::new(move |f: NonNull<ProtocolObject<dyn MTL4CommitFeedback>>| {
                let f = unsafe { f.as_ref() };
                let _ = tx.send((f.error().is_some(), (f.GPUEndTime() - f.GPUStartTime()) * 1e3));
            });
            let options = MTL4CommitOptions::new();
            unsafe {
                options.addFeedbackHandler(block2::RcBlock::as_ptr(&done));
                let mut cbs = [NonNull::from(&*self.cb)];
                self.queue.commit_count_options(NonNull::new(cbs.as_mut_ptr()).unwrap(), 1, &options);
            }
            let (failed, ms) = rx.recv_timeout(std::time::Duration::from_secs(30)).expect("the GPU gave no answer");
            assert!(!failed, "GPU error");
            ms
        }
    }
}

pub fn spin(rounds: u64) -> u64 {
    let mut v = rounds | 1;
    for _ in 0..rounds {
        v = std::hint::black_box(v.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407));
    }
    v
}

/// Write past the file cache until `end`, about 64 MB a second.
pub fn write_disk(file: &std::path::Path, end: Instant) {
    use std::io::{Seek, Write};
    let mut f = std::fs::File::create(file).expect("create");
    let block: Vec<u8> = (0..8 << 20).map(|i: u32| (i.wrapping_mul(2654435761) >> 13) as u8).collect();
    while Instant::now() < end {
        let t = Instant::now();
        f.rewind().unwrap();
        f.write_all(&block).unwrap();
        f.sync_all().unwrap();
        std::thread::sleep(Duration::from_millis(125).saturating_sub(t.elapsed()));
    }
}

/// A program of fixed work a frame, for runkit-experiment's turns inside a run: it never ends by itself before `end`.
#[allow(dead_code)]
pub fn paced(threads: usize, fps: f64, rounds: u64, end: Instant) {
    use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
    let env = |k: &str| std::env::var(k).ok().and_then(|v| v.parse::<u64>().ok()).unwrap_or(0);
    let (start, period) = (Instant::now(), Duration::from_secs_f64(1.0 / fps));
    let work = AtomicU64::new(rounds * (100 + env("APP_EXTRA")) / 100);
    let mut side = env("APP_SIDE");
    let next = |k: u32| std::thread::sleep((start + period * k).saturating_duration_since(Instant::now()));
    std::thread::scope(|s| {
        for _ in 0..threads {
            s.spawn(|| {
                let mut k = 1;
                while Instant::now() < end {
                    std::hint::black_box(spin(work.load(Relaxed)));
                    next(k);
                    k += 1;
                }
            });
        }
        let (mut k, mut hits, mut last) = (1u32, 0u64, start);
        while Instant::now() < end {
            next(k);
            k += 1;
            if let Ok(asked) = std::fs::read_to_string("ctl.in") {
                let _ = std::fs::remove_file("ctl.in");
                for (name, v) in asked.split_whitespace().filter_map(|x| x.split_once('=')) {
                    match (name, v.parse::<u64>()) {
                        ("APP_EXTRA", Ok(v)) => work.store(rounds * (100 + v) / 100, Relaxed),
                        ("APP_SIDE", Ok(v)) => side = v,
                        _ => {}
                    }
                }
                let _ = std::fs::write("ctl.ack.tmp", format!("ok {}\n", asked.trim()));
                let _ = std::fs::rename("ctl.ack.tmp", "ctl.ack");
            }
            hits += (side > 0) as u64;
            let now = Instant::now();
            println!("stats t={:.4} frame_ms={:.3} frame={k} world={} side_hits={hits} rounds={}", (now - start).as_secs_f64(), (now - last).as_secs_f64() * 1e3, (k as f64 > fps) as u8, work.load(Relaxed));
            last = now;
        }
    });
}

#[allow(dead_code)]
fn main() {
    let a: Vec<String> = std::env::args().collect();
    let get = |k: &str| a.iter().position(|x| x == k).and_then(|i| a.get(i + 1)).cloned();
    let num = |k: &str| get(k).map(|v| v.parse::<f64>().expect("a number"));
    let end = Instant::now() + Duration::from_secs_f64(num("--seconds").unwrap_or(1e6));
    let batches = num("--batches").map_or(u64::MAX, |n| n as u64);
    match a.get(1).map(|s| s.as_str()) {
        #[cfg(target_os = "macos")]
        Some("gpu") => {
            let Some(g) = gpu::Gpu::new() else {
                eprintln!("load: no Metal 4 device");
                std::process::exit(4);
            };
            let rest = Duration::from_secs_f64(num("--sleep-ms").unwrap_or(0.0) / 1e3);
            let (t, mut ms, mut n) = (Instant::now(), 0.0, 0);
            while n < batches && Instant::now() < end {
                ms += g.batch();
                n += 1;
                std::thread::sleep(rest);
            }
            println!("gpu\t{ms:.4}\ngpu_wall\t{:.4}", t.elapsed().as_secs_f64() * 1e3);
        }
        Some("cpu") => {
            let threads = num("--threads").unwrap_or(1.0) as usize;
            let t = Instant::now();
            std::thread::scope(|s| {
                for _ in 0..threads {
                    s.spawn(|| {
                        let mut n = 0;
                        while n < batches && Instant::now() < end {
                            std::hint::black_box(spin(1 << 22));
                            n += 1;
                        }
                    });
                }
            });
            println!("cpu\t{:.4}", t.elapsed().as_secs_f64() * 1e3);
        }
        Some("paced") => paced(num("--threads").unwrap_or(8.0) as usize, num("--fps").unwrap_or(30.0), num("--rounds").unwrap_or(4e6) as u64, end),
        Some("disk") => write_disk(std::path::Path::new(&get("--file").expect("--file")), end),
        _ => {
            eprintln!("load gpu|cpu|paced|disk (see the head of examples/load.rs)");
            std::process::exit(2);
        }
    }
}
