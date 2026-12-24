//! Tests on a real Metal 4 device (macOS 26; without one each prints a SKIPPED line). No Metal 3 queue.
//! Run: cargo test --release --test metal_live -- --nocapture --test-threads=1
#![cfg(all(target_os = "macos", feature = "metal"))]

use metalbits::clock::{mask, Clock};
use metalbits::deps::{self, Access};
use metalbits::metal::{track, ArgumentDedup, ComputeDedup, RenderDedup};
use metalbits::retire::{Moved, Retire};
use objc2::rc::Retained;
use objc2::runtime::ProtocolObject;
use objc2_foundation::NSString;
use objc2_metal::*;
use std::ptr::NonNull;
use std::time::{Duration, Instant};

type Dev = Retained<ProtocolObject<dyn MTLDevice>>;

/// A device that does Metal 4, or None with a SKIPPED line. The line goes to the process's stderr itself: libtest hides
/// what a passing test prints with `eprintln!`.
fn device(test: &str) -> Option<Dev> {
    let d = MTLCreateSystemDefaultDevice().filter(|d| d.supportsFamily(MTLGPUFamily::Metal4));
    if d.is_none() {
        let _ = std::io::Write::write_all(&mut std::io::stderr(), format!("SKIPPED metal_live::{test}: no Metal 4 device\n").as_bytes());
    }
    d
}

struct M4 {
    queue: Retained<ProtocolObject<dyn MTL4CommandQueue>>,
    alloc: Retained<ProtocolObject<dyn MTL4CommandAllocator>>,
    cb: Retained<ProtocolObject<dyn MTL4CommandBuffer>>,
}

/// A queue and a begun command buffer with `resident` in its residency set.
fn begin(dev: &Dev, resident: &[&ProtocolObject<dyn MTLAllocation>]) -> M4 {
    let queue = dev.newMTL4CommandQueue().expect("Metal 4 queue");
    let alloc = dev.newCommandAllocator().unwrap();
    let cb = dev.newCommandBuffer().unwrap();
    let set = dev.newResidencySetWithDescriptor_error(&MTLResidencySetDescriptor::new()).unwrap();
    for a in resident {
        set.addAllocation(a);
    }
    set.commit();
    queue.addResidencySet(&set);
    cb.beginCommandBufferWithAllocator(&alloc);
    M4 { queue, alloc, cb }
}

/// Commits and waits for the feedback; panics on a GPU error.
fn commit(m: &M4, options: &MTL4CommitOptions) {
    let (tx, rx) = std::sync::mpsc::channel();
    let block = block2::RcBlock::new(move |f: NonNull<ProtocolObject<dyn MTL4CommitFeedback>>| {
        // SAFETY: Metal hands a live feedback object to the handler.
        let f = unsafe { f.as_ref() };
        tx.send(f.error().map(|e| e.localizedDescription().to_string())).unwrap();
    });
    unsafe { options.addFeedbackHandler(block2::RcBlock::as_ptr(&block)) };
    m.cb.endCommandBuffer();
    let mut cbs = [NonNull::from(&*m.cb)];
    unsafe { m.queue.commit_count_options(NonNull::new(cbs.as_mut_ptr()).unwrap(), 1, options) };
    assert_eq!(rx.recv_timeout(Duration::from_secs(30)).expect("no feedback"), None);
    let _ = &m.alloc; // alive until the GPU is done
}

fn table(dev: &Dev) -> Retained<ProtocolObject<dyn MTL4ArgumentTable>> {
    let d = MTL4ArgumentTableDescriptor::new();
    d.setMaxBufferBindCount(3);
    dev.newArgumentTableWithDescriptor_error(&d).unwrap()
}

fn alloc_of(b: &ProtocolObject<dyn MTLBuffer>) -> &ProtocolObject<dyn MTLAllocation> {
    ProtocolObject::from_ref(b)
}

fn library(dev: &Dev, src: &str) -> Retained<ProtocolObject<dyn MTLLibrary>> {
    dev.newLibraryWithSource_options_error(&NSString::from_str(src), None).expect("MSL compile")
}

fn compute(dev: &Dev, src: &str, name: &str) -> Retained<ProtocolObject<dyn MTLComputePipelineState>> {
    let f = library(dev, src).newFunctionWithName(&NSString::from_str(name)).unwrap();
    dev.newComputePipelineStateWithFunction_error(&f).expect("pipeline")
}

fn buffer(dev: &Dev, words: &[u32]) -> Retained<ProtocolObject<dyn MTLBuffer>> {
    unsafe {
        dev.newBufferWithBytes_length_options(NonNull::new(words.as_ptr() as *mut _).unwrap(), words.len() * 4, MTLResourceOptions::StorageModeShared).unwrap()
    }
}

fn read(b: &ProtocolObject<dyn MTLBuffer>, n: usize) -> Vec<u32> {
    unsafe { std::slice::from_raw_parts(b.contents().as_ptr() as *const u32, n).to_vec() }
}

const STEP: &str = "#include <metal_stdlib>\nusing namespace metal;\n\
    kernel void step(device const uint* a [[buffer(0)]], device uint* o [[buffer(1)]], constant uint& k [[buffer(2)]], uint i [[thread_position_in_grid]]) \
    { uint v = a[(i + 1u) & 4095u]; for (uint r = 0; r < 32u; r++) { v = v * 1664525u + 1013904223u + k; } o[i] = v; }\n";

fn cpu_step(a: &[u32], k: u32) -> Vec<u32> {
    (0..4096)
        .map(|i| {
            let mut v = a[(i + 1) & 4095];
            for _ in 0..32 {
                v = v.wrapping_mul(1664525).wrapping_add(1013904223).wrapping_add(k);
            }
            v
        })
        .collect()
}

#[test]
fn a_retired_buffer_is_freed_only_after_its_command_buffer_landed() {
    let Some(dev) = device("retire") else { return };
    let clock = Clock::new(1);
    let owner = Retire::new(clock.clone());
    let pso = compute(&dev, STEP, "step");
    let (a, o) = (buffer(&dev, &vec![1u32; 4096]), buffer(&dev, &vec![0u32; 4096]));
    let k = buffer(&dev, &[3u32]);
    let m = begin(&dev, &[alloc_of(&a), alloc_of(&o), alloc_of(&k)]);
    let t = table(&dev);
    let options = MTL4CommitOptions::new();
    let sub = clock.begin(0);
    track(&sub, &options);
    let enc = m.cb.computeCommandEncoder().unwrap();
    enc.setComputePipelineState(&pso);
    unsafe {
        t.setAddress_atIndex(a.gpuAddress(), 0);
        t.setAddress_atIndex(o.gpuAddress(), 1);
        t.setAddress_atIndex(k.gpuAddress(), 2);
    }
    enc.setArgumentTable(Some(&t));
    enc.dispatchThreads_threadsPerThreadgroup(MTLSize { width: 4096, height: 1, depth: 1 }, MTLSize { width: 64, height: 1, depth: 1 });
    enc.endEncoding();
    // The host is done with `a` now, but the GPU has not started: retire it.
    let bytes = 4096 * 4;
    // SAFETY: Metal objects may be released from any thread.
    owner.retire(0, mask(0), bytes, Box::new(unsafe { Moved::new(a) }));
    assert_eq!(owner.reap(), 0, "encoding and not committed: covered");
    drop(sub); // the encoding thread is done; the commit options still hold the number
    assert_eq!(owner.reap(), 0, "not committed yet, but the landing token is held");
    commit(&m, &options);
    let t0 = Instant::now();
    while owner.reap() == 0 {
        assert!(t0.elapsed() < Duration::from_secs(5), "the completion handler never landed");
        std::thread::yield_now();
    }
    assert_eq!(read(&o, 4096), cpu_step(&vec![1u32; 4096], 3));
    assert_eq!(owner.pending_bytes(), 0);
}

#[test]
fn compute_dedup_gives_the_same_words_and_drops_the_repeats() {
    let Some(dev) = device("compute_dedup") else { return };
    let pso = compute(&dev, STEP, "step");
    let init: Vec<u32> = (0..4096u32).map(|i| i.wrapping_mul(2654435761)).collect();
    let run = |dedup: bool| -> (Vec<u32>, u64) {
        let (x, y) = (buffer(&dev, &init), buffer(&dev, &vec![0u32; 4096]));
        let (k3, k5) = (buffer(&dev, &[3u32]), buffer(&dev, &[5u32]));
        let m = begin(&dev, &[alloc_of(&x), alloc_of(&y), alloc_of(&k3), alloc_of(&k5)]);
        let t = table(&dev);
        let enc = m.cb.computeCommandEncoder().unwrap();
        let (d, args) = (ComputeDedup::new(&enc), ArgumentDedup::new(&t));
        enc.setArgumentTable(Some(&t));
        let sz = (MTLSize { width: 4096, height: 1, depth: 1 }, MTLSize { width: 64, height: 1, depth: 1 });
        // 8 passes ping-ponging x <-> y, with the same program and constant repeated and the constant changed halfway.
        for r in 0..8u32 {
            let (from, to) = if r % 2 == 0 { (&x, &y) } else { (&y, &x) };
            let k = if r < 4 { &k3 } else { &k5 };
            if dedup {
                d.set_pipeline(&pso);
                unsafe {
                    args.set_address(from.gpuAddress(), 0);
                    args.set_address(to.gpuAddress(), 1);
                    args.set_address(k.gpuAddress(), 2);
                }
            } else {
                enc.setComputePipelineState(&pso);
                unsafe {
                    t.setAddress_atIndex(from.gpuAddress(), 0);
                    t.setAddress_atIndex(to.gpuAddress(), 1);
                    t.setAddress_atIndex(k.gpuAddress(), 2);
                }
            }
            enc.dispatchThreads_threadsPerThreadgroup(sz.0, sz.1);
            enc.barrierAfterEncoderStages_beforeEncoderStages_visibilityOptions(MTLStages::Dispatch, MTLStages::Dispatch, MTL4VisibilityOptions::Device);
        }
        enc.endEncoding();
        commit(&m, &MTL4CommitOptions::new());
        let (c, a) = (d.counts(), args.counts());
        (read(&x, 4096), (0..4).map(|k| c.0[k][1] + a.0[k][1]).sum())
    };
    let (plain, d0) = run(false);
    let (filtered, dropped) = run(true);
    assert_eq!(d0, 0);
    assert_eq!(plain, filtered, "same words with the filter");
    // 8 passes: the pipeline repeats 7 times, the constant's address 6 (it changes at r=4), x and y never (ping-pong).
    assert_eq!(dropped, 7 + 6, "the pipeline 7 times and the constant 6 times");
    // The filter must not have swallowed the one real change.
    let mut v = init.clone();
    for r in 0..8u32 {
        v = cpu_step(&v, if r < 4 { 3 } else { 5 });
    }
    assert_eq!(filtered, v);
}

const DRAW: &str = "#include <metal_stdlib>\nusing namespace metal;\n\
    struct V { float4 p [[position]]; };\n\
    vertex V vs(uint id [[vertex_id]], constant float2& off [[buffer(0)]]) { float2 q[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)}; V v; v.p = float4(q[id] + off, 0, 1); return v; }\n\
    fragment float4 fs(V v [[stage_in]], constant float4& col [[buffer(0)]]) { return col; }\n";

#[test]
fn render_dedup_gives_the_same_pixels() {
    let Some(dev) = device("render_dedup") else { return };
    let lib = library(&dev, DRAW);
    let desc = MTLRenderPipelineDescriptor::new();
    desc.setVertexFunction(lib.newFunctionWithName(&NSString::from_str("vs")).as_deref());
    desc.setFragmentFunction(lib.newFunctionWithName(&NSString::from_str("fs")).as_deref());
    unsafe { desc.colorAttachments().objectAtIndexedSubscript(0).setPixelFormat(MTLPixelFormat::RGBA8Unorm) };
    let pso = dev.newRenderPipelineStateWithDescriptor_error(&desc).unwrap();
    const W: usize = 16;
    let run = |dedup: bool| -> (Vec<u8>, u64) {
        let td = unsafe { MTLTextureDescriptor::texture2DDescriptorWithPixelFormat_width_height_mipmapped(MTLPixelFormat::RGBA8Unorm, W, W, false) };
        td.setUsage(MTLTextureUsage::RenderTarget);
        td.setStorageMode(MTLStorageMode::Shared);
        let tex = dev.newTextureWithDescriptor(&td).unwrap();
        let rp = MTL4RenderPassDescriptor::new();
        let ca = unsafe { rp.colorAttachments().objectAtIndexedSubscript(0) };
        ca.setTexture(Some(&tex));
        ca.setLoadAction(MTLLoadAction::Clear);
        ca.setClearColor(MTLClearColor { red: 0.0, green: 0.0, blue: 0.0, alpha: 1.0 });
        ca.setStoreAction(MTLStoreAction::Store);
        let floats = |v: &[f32]| buffer(&dev, &v.iter().map(|f| f.to_bits()).collect::<Vec<u32>>());
        let off = floats(&[0.0, 0.0]);
        let (red, green, blue) = (floats(&[1.0, 0.0, 0.0, 1.0]), floats(&[0.0, 1.0, 0.0, 1.0]), floats(&[0.0, 0.0, 1.0, 1.0]));
        let m = begin(&dev, &[alloc_of(&off), alloc_of(&red), alloc_of(&green), alloc_of(&blue), ProtocolObject::from_ref(&*tex)]);
        let (vt, ft) = (table(&dev), table(&dev));
        let enc = m.cb.renderCommandEncoderWithDescriptor(&rp).unwrap();
        let d = RenderDedup::new(&enc);
        let (va, fa) = (ArgumentDedup::new(&vt), ArgumentDedup::new(&ft));
        enc.setArgumentTable_atStages(&vt, MTLRenderStages::Vertex);
        enc.setArgumentTable_atStages(&ft, MTLRenderStages::Fragment);
        // Draws: red full, red again (all repeats), green left half (scissor + colour change), green again, blue on the right.
        let left = MTLScissorRect { x: 0, y: 0, width: W / 2, height: W };
        let full = MTLScissorRect { x: 0, y: 0, width: W, height: W };
        let right = MTLScissorRect { x: W / 2, y: 0, width: W / 2, height: W };
        for (sc, col) in [(full, &red), (full, &red), (left, &green), (left, &green), (right, &blue)] {
            if dedup {
                d.set_pipeline(&pso);
                d.set_cull_mode(MTLCullMode::None);
                d.set_scissor(sc);
                unsafe {
                    va.set_address(off.gpuAddress(), 0);
                    fa.set_address(col.gpuAddress(), 0);
                }
            } else {
                enc.setRenderPipelineState(&pso);
                enc.setCullMode(MTLCullMode::None);
                enc.setScissorRect(sc);
                unsafe {
                    vt.setAddress_atIndex(off.gpuAddress(), 0);
                    ft.setAddress_atIndex(col.gpuAddress(), 0);
                }
            }
            unsafe { enc.drawPrimitives_vertexStart_vertexCount(MTLPrimitiveType::Triangle, 0, 3) };
        }
        enc.endEncoding();
        commit(&m, &MTL4CommitOptions::new());
        let mut px = vec![0u8; W * W * 4];
        unsafe { tex.getBytes_bytesPerRow_fromRegion_mipmapLevel(NonNull::new(px.as_mut_ptr().cast()).unwrap(), W * 4, MTLRegion { origin: MTLOrigin { x: 0, y: 0, z: 0 }, size: MTLSize { width: W, height: W, depth: 1 } }, 0) };
        let (c, v, f) = (d.counts(), va.counts(), fa.counts());
        (px, (0..4).map(|k| c.0[k][1] + v.0[k][1] + f.0[k][1]).sum())
    };
    let (plain, d0) = run(false);
    let (filtered, dropped) = run(true);
    assert_eq!(d0, 0);
    assert_eq!(plain, filtered, "same pixels with the filter");
    // The picture is what we drew: left half green then blue on the right half over red.
    assert_eq!(&plain[0..4], &[0, 255, 0, 255]);
    assert_eq!(&plain[(W - 1) * 4..W * 4], &[0, 0, 255, 255]);
    // pipeline 4 repeats, cull 4, scissor 2 (draws 1 and 3), vertex table 4, fragment table 2 (draws 1 and 3).
    assert_eq!(dropped, 4 + 4 + 2 + 4 + 2);
}

#[test]
fn fences_from_deps_for_give_the_cpu_words_for_interleaved_chains() {
    let Some(dev) = device("fences") else { return };
    const CHAINS: usize = 4;
    const K: usize = 6;
    let pso = compute(&dev, STEP, "step");
    // Chain c has two blocks A, B (4096 words each); pass r of the chain reads one and writes the other.
    let init: Vec<Vec<u32>> = (0..CHAINS).map(|c| (0..4096u32).map(|i| i.wrapping_mul(2654435761).wrapping_add(c as u32)).collect()).collect();
    let blocks: Vec<[Retained<ProtocolObject<dyn MTLBuffer>>; 2]> = (0..CHAINS).map(|c| [buffer(&dev, &init[c]), buffer(&dev, &vec![0u32; 4096])]).collect();
    // Pass p = r * CHAINS + c (chains interleaved); block ids: c*2 + side, as resource ids.
    let passes = K * CHAINS;
    let acc: Vec<Access> = (0..passes)
        .map(|p| {
            let (c, r) = (p % CHAINS, p / CHAINS);
            let (from, to) = ((c * 2 + r % 2) as u64, (c * 2 + 1 - r % 2) as u64);
            let mut a = Access::default();
            a.read_resource(from).write_resource(to);
            a.normalize();
            a
        })
        .collect();
    let waits = deps::deps_for(&acc);
    assert!(deps::check(&acc, &waits).is_empty());
    assert_eq!(deps::critical_path(&waits), K, "four chains are independent: the depth is one chain");
    assert!(waits.iter().all(|w| w.len() <= 1));
    let k = buffer(&dev, &[1u32]);
    let resident: Vec<&ProtocolObject<dyn MTLAllocation>> = blocks.iter().flat_map(|b| b.iter().map(|x| alloc_of(x))).chain([alloc_of(&k)]).collect();
    let m = begin(&dev, &resident);
    let t = table(&dev);
    let fences: Vec<_> = (0..passes).map(|_| dev.newFence().unwrap()).collect();
    for p in 0..passes {
        let (c, r) = (p % CHAINS, p / CHAINS);
        let enc = m.cb.computeCommandEncoder().unwrap();
        for &j in &waits[p] {
            enc.waitForFence_beforeEncoderStages(&fences[j], MTLStages::Dispatch);
        }
        enc.setComputePipelineState(&pso);
        unsafe {
            t.setAddress_atIndex(blocks[c][r % 2].gpuAddress(), 0);
            t.setAddress_atIndex(blocks[c][1 - r % 2].gpuAddress(), 1);
            t.setAddress_atIndex(k.gpuAddress(), 2);
        }
        enc.setArgumentTable(Some(&t));
        enc.dispatchThreads_threadsPerThreadgroup(MTLSize { width: 4096, height: 1, depth: 1 }, MTLSize { width: 64, height: 1, depth: 1 });
        enc.updateFence_afterEncoderStages(&fences[p], MTLStages::Dispatch);
        enc.endEncoding();
    }
    commit(&m, &MTL4CommitOptions::new());
    for c in 0..CHAINS {
        let mut v = init[c].clone();
        for _ in 0..K {
            v = cpu_step(&v, 1);
        }
        // K is even: the last write went back to block 0.
        assert_eq!(read(&blocks[c][0], 4096), v, "chain {c}");
    }
}
