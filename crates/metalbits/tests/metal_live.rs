//! Tests on a real Metal device (macOS only; they skip, loudly, when there is none).
//! Run: cargo test --release --test metal_live -- --nocapture --test-threads=1
#![cfg(all(target_os = "macos", feature = "metal"))]

use metalbits::clock::{mask, Clock};
use metalbits::deps::{self, Access};
use metalbits::metal::{track, ComputeDedup, RenderDedup};
use metalbits::retire::{Moved, Retire};
use objc2::rc::Retained;
use objc2::runtime::ProtocolObject;
use objc2_foundation::NSString;
use objc2_metal::*;
use std::ptr::NonNull;
use std::time::{Duration, Instant};

type Dev = Retained<ProtocolObject<dyn MTLDevice>>;

fn device() -> Option<Dev> {
    let d = MTLCreateSystemDefaultDevice();
    if d.is_none() {
        eprintln!("SKIP: no Metal device");
    }
    d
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
    let Some(dev) = device() else { return };
    let clock = Clock::new(1);
    let owner = Retire::new(clock.clone());
    let pso = compute(&dev, STEP, "step");
    let (a, o) = (buffer(&dev, &vec![1u32; 4096]), buffer(&dev, &vec![0u32; 4096]));
    let kbuf = [3u32];
    let queue = dev.newCommandQueue().unwrap();
    let cb = queue.commandBuffer().unwrap();
    let sub = clock.begin(0);
    track(&sub, &cb);
    let enc = cb.computeCommandEncoder().unwrap();
    enc.setComputePipelineState(&pso);
    unsafe {
        enc.setBuffer_offset_atIndex(Some(&a), 0, 0);
        enc.setBuffer_offset_atIndex(Some(&o), 0, 1);
        enc.setBytes_length_atIndex(NonNull::new(kbuf.as_ptr() as *mut _).unwrap(), 4, 2);
    }
    enc.dispatchThreads_threadsPerThreadgroup(MTLSize { width: 4096, height: 1, depth: 1 }, MTLSize { width: 64, height: 1, depth: 1 });
    enc.endEncoding();
    // The host is done with `a` now, but the GPU has not started: retire it.
    let bytes = 4096 * 4;
    // SAFETY: Metal objects may be released from any thread.
    owner.retire(0, mask(0), bytes, Box::new(unsafe { Moved::new(a) }));
    assert_eq!(owner.reap(), 0, "encoding and not committed: covered");
    drop(sub); // the encoding thread is done; the committed command buffer still holds the number
    assert_eq!(owner.reap(), 0, "not committed yet, but the landing token is held");
    cb.commit();
    cb.waitUntilCompleted();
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
    let Some(dev) = device() else { return };
    let pso = compute(&dev, STEP, "step");
    let init: Vec<u32> = (0..4096u32).map(|i| i.wrapping_mul(2654435761)).collect();
    let run = |dedup: bool| -> (Vec<u32>, u64) {
        let (x, y) = (buffer(&dev, &init), buffer(&dev, &vec![0u32; 4096]));
        let queue = dev.newCommandQueue().unwrap();
        let cb = queue.commandBuffer().unwrap();
        let enc = cb.computeCommandEncoder().unwrap();
        let d = ComputeDedup::new(&enc);
        let sz = (MTLSize { width: 4096, height: 1, depth: 1 }, MTLSize { width: 64, height: 1, depth: 1 });
        // 8 passes ping-ponging x <-> y, with the same program and bytes repeated and the bytes changed halfway.
        for r in 0..8u32 {
            let (from, to) = if r % 2 == 0 { (&x, &y) } else { (&y, &x) };
            let k = [if r < 4 { 3u32 } else { 5 }];
            let bytes = unsafe { std::slice::from_raw_parts(k.as_ptr() as *const u8, 4) };
            if dedup {
                d.set_pipeline(&pso);
                unsafe {
                    d.set_buffer(Some(from), 0, 0);
                    d.set_buffer(Some(to), 0, 1);
                }
                d.set_bytes(bytes, 2);
            } else {
                enc.setComputePipelineState(&pso);
                unsafe {
                    enc.setBuffer_offset_atIndex(Some(from), 0, 0);
                    enc.setBuffer_offset_atIndex(Some(to), 0, 1);
                    enc.setBytes_length_atIndex(NonNull::new(bytes.as_ptr() as *mut _).unwrap(), 4, 2);
                }
            }
            enc.dispatchThreads_threadsPerThreadgroup(sz.0, sz.1);
            enc.memoryBarrierWithScope(MTLBarrierScope::Buffers);
        }
        enc.endEncoding();
        cb.commit();
        cb.waitUntilCompleted();
        let c = d.counts();
        (read(&x, 4096), (0..4).map(|k| c.0[k][1]).sum())
    };
    let (plain, d0) = run(false);
    let (filtered, dropped) = run(true);
    assert_eq!(d0, 0);
    assert_eq!(plain, filtered, "same words with the filter");
    // 8 calls of each of 4 kinds: pipeline repeats 7, bytes repeats 6 (changes at r=4), buffers never repeat (ping-pong).
    assert_eq!(dropped, 7 + 6, "the pipeline 7 times and the bytes 6 times");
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
    let Some(dev) = device() else { return };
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
        let rp = MTLRenderPassDescriptor::new();
        let ca = unsafe { rp.colorAttachments().objectAtIndexedSubscript(0) };
        ca.setTexture(Some(&tex));
        ca.setLoadAction(MTLLoadAction::Clear);
        ca.setClearColor(MTLClearColor { red: 0.0, green: 0.0, blue: 0.0, alpha: 1.0 });
        ca.setStoreAction(MTLStoreAction::Store);
        let queue = dev.newCommandQueue().unwrap();
        let cb = queue.commandBuffer().unwrap();
        let enc = cb.renderCommandEncoderWithDescriptor(&rp).unwrap();
        let d = RenderDedup::new(&enc);
        let f32b = |v: &[f32]| unsafe { std::slice::from_raw_parts(v.as_ptr() as *const u8, v.len() * 4) }.to_vec();
        // Draws: red full, red again (all repeats), green left half (scissor + colour change), green again, red back with full scissor.
        let draws: [(MTLScissorRect, [f32; 4]); 5] = [
            (MTLScissorRect { x: 0, y: 0, width: W, height: W }, [1.0, 0.0, 0.0, 1.0]),
            (MTLScissorRect { x: 0, y: 0, width: W, height: W }, [1.0, 0.0, 0.0, 1.0]),
            (MTLScissorRect { x: 0, y: 0, width: W / 2, height: W }, [0.0, 1.0, 0.0, 1.0]),
            (MTLScissorRect { x: 0, y: 0, width: W / 2, height: W }, [0.0, 1.0, 0.0, 1.0]),
            (MTLScissorRect { x: W / 2, y: 0, width: W / 2, height: W }, [0.0, 0.0, 1.0, 1.0]),
        ];
        for (sc, col) in draws {
            let off = f32b(&[0.0, 0.0]);
            let c = f32b(&col);
            if dedup {
                d.set_pipeline(&pso);
                d.set_cull_mode(MTLCullMode::None);
                d.set_scissor(sc);
                d.set_vertex_bytes(&off, 0);
                d.set_fragment_bytes(&c, 0);
            } else {
                enc.setRenderPipelineState(&pso);
                enc.setCullMode(MTLCullMode::None);
                enc.setScissorRect(sc);
                unsafe {
                    enc.setVertexBytes_length_atIndex(NonNull::new(off.as_ptr() as *mut _).unwrap(), off.len(), 0);
                    enc.setFragmentBytes_length_atIndex(NonNull::new(c.as_ptr() as *mut _).unwrap(), c.len(), 0);
                }
            }
            unsafe { enc.drawPrimitives_vertexStart_vertexCount(MTLPrimitiveType::Triangle, 0, 3) };
        }
        enc.endEncoding();
        cb.commit();
        cb.waitUntilCompleted();
        let mut px = vec![0u8; W * W * 4];
        unsafe { tex.getBytes_bytesPerRow_fromRegion_mipmapLevel(NonNull::new(px.as_mut_ptr().cast()).unwrap(), W * 4, MTLRegion { origin: MTLOrigin { x: 0, y: 0, z: 0 }, size: MTLSize { width: W, height: W, depth: 1 } }, 0) };
        let c = d.counts();
        (px, (0..4).map(|k| c.0[k][1]).sum())
    };
    let (plain, d0) = run(false);
    let (filtered, dropped) = run(true);
    assert_eq!(d0, 0);
    assert_eq!(plain, filtered, "same pixels with the filter");
    // The picture is what we drew: left half green then blue on the right half over red.
    assert_eq!(&plain[0..4], &[0, 255, 0, 255]);
    assert_eq!(&plain[(W - 1) * 4..W * 4], &[0, 0, 255, 255]);
    // pipeline 4 repeats, cull 4, scissor 2 (draw 1 and 3), bytes: vertex 4 repeats; fragment 2 repeats (draws 1 and 3).
    assert_eq!(dropped, 4 + 4 + 2 + 4 + 2);
}

#[test]
fn fences_from_deps_for_give_the_cpu_words_for_interleaved_chains() {
    let Some(dev) = device() else { return };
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
    let queue = dev.newCommandQueue().unwrap();
    let cb = queue.commandBuffer().unwrap();
    let fences: Vec<_> = (0..passes).map(|_| dev.newFence().unwrap()).collect();
    for p in 0..passes {
        let (c, r) = (p % CHAINS, p / CHAINS);
        let enc = cb.computeCommandEncoderWithDispatchType(MTLDispatchType::Concurrent).unwrap();
        for &j in &waits[p] {
            enc.waitForFence(&fences[j]);
        }
        enc.setComputePipelineState(&pso);
        let k = [1u32];
        unsafe {
            enc.setBuffer_offset_atIndex(Some(&blocks[c][r % 2]), 0, 0);
            enc.setBuffer_offset_atIndex(Some(&blocks[c][1 - r % 2]), 0, 1);
            enc.setBytes_length_atIndex(NonNull::new(k.as_ptr() as *mut _).unwrap(), 4, 2);
        }
        enc.dispatchThreads_threadsPerThreadgroup(MTLSize { width: 4096, height: 1, depth: 1 }, MTLSize { width: 64, height: 1, depth: 1 });
        enc.updateFence(&fences[p]);
        enc.endEncoding();
    }
    cb.commit();
    cb.waitUntilCompleted();
    assert_eq!(cb.status(), MTLCommandBufferStatus::Completed);
    for c in 0..CHAINS {
        let mut v = init[c].clone();
        for _ in 0..K {
            v = cpu_step(&v, 1);
        }
        // K is even: the last write went back to block 0.
        assert_eq!(read(&blocks[c][0], 4096), v, "chain {c}");
    }
}
