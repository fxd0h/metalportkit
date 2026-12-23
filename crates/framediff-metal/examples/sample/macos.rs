//! A stand-alone sample: renders two passes per frame with Metal 4 and records them with framediff (macOS 26).
//!
//!   cargo run --release -p framediff-metal --example sample -- --out out/run-a --frames 3
//!   cargo run --release -p framediff-metal --example sample -- --out out/run-b --frames 3 --tint 0.2
//!
//! Pass "gradient": a render pass drawing a gradient that moves with the frame number into an RGBA8 target.
//! Pass "tint": a compute kernel that reads the gradient, scales its red channel by (1 + tint) and writes a second
//! target. Both targets, the GPU time of each pass's commit and the digest of the kernel's constants are
//! recorded. Compare two runs with `framediff compare` (tools in tools/framediff).

use framediff::Run;
use block2::RcBlock;
use framediff_metal::record_texture;
use metalbits::metal::gpu_ms;
use objc2::rc::Retained;
use objc2::runtime::ProtocolObject;
use objc2_foundation::NSString;
use objc2_metal::*;
use std::ptr::NonNull;

const SRC: &str = r#"
#include <metal_stdlib>
using namespace metal;
struct V { float4 p [[position]]; float2 uv; };
vertex V vs(uint id [[vertex_id]]) {
  float2 q[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)};
  V v; v.p = float4(q[id], 0, 1); v.uv = q[id] * 0.5 + 0.5; return v;
}
fragment float4 fs(V v [[stage_in]], constant float& phase [[buffer(0)]]) {
  return float4(v.uv.x, v.uv.y, fract(phase), 1.0);
}
kernel void tint(texture2d<float, access::read> src [[texture(0)]], texture2d<float, access::write> dst [[texture(1)]],
                 constant float& t [[buffer(0)]], uint2 gid [[thread_position_in_grid]]) {
  float4 c = src.read(gid);
  dst.write(float4(min(c.r * (1.0 + t), 1.0), c.g, c.b, 1.0), gid);
}
"#;

fn arg(name: &str) -> Option<String> {
    let a: Vec<String> = std::env::args().collect();
    a.iter().position(|x| x == name).and_then(|i| a.get(i + 1).cloned())
}

pub fn main() {
    let out = arg("--out").expect("--out DIR");
    let frames: u64 = arg("--frames").map_or(3, |v| v.parse().unwrap());
    let tint: f32 = arg("--tint").map_or(0.0, |v| v.parse().unwrap());
    let (w, h) = (256usize, 144usize);
    let dev = MTLCreateSystemDefaultDevice().expect("no Metal device");
    if !dev.supportsFamily(MTLGPUFamily::Metal4) {
        eprintln!("SKIPPED sample: no Metal 4 device");
        return;
    }
    let queue = dev.newMTL4CommandQueue().expect("Metal 4 queue");
    let alloc = dev.newCommandAllocator().unwrap();
    let lib = dev.newLibraryWithSource_options_error(&NSString::from_str(SRC), None).expect("MSL");
    let f = |n: &str| lib.newFunctionWithName(&NSString::from_str(n)).unwrap();
    let rd = MTLRenderPipelineDescriptor::new();
    rd.setVertexFunction(Some(&f("vs")));
    rd.setFragmentFunction(Some(&f("fs")));
    unsafe { rd.colorAttachments().objectAtIndexedSubscript(0).setPixelFormat(MTLPixelFormat::RGBA8Unorm) };
    let rpso = dev.newRenderPipelineStateWithDescriptor_error(&rd).unwrap();
    let cpso = dev.newComputePipelineStateWithFunction_error(&f("tint")).unwrap();
    let tex = |usage: MTLTextureUsage| -> Retained<ProtocolObject<dyn MTLTexture>> {
        let d = unsafe { MTLTextureDescriptor::texture2DDescriptorWithPixelFormat_width_height_mipmapped(MTLPixelFormat::RGBA8Unorm, w, h, false) };
        d.setUsage(usage);
        d.setStorageMode(MTLStorageMode::Private);
        dev.newTextureWithDescriptor(&d).unwrap()
    };
    let (grad, tinted) = (tex(MTLTextureUsage::RenderTarget | MTLTextureUsage::ShaderRead), tex(MTLTextureUsage::ShaderWrite));

    // Metal 4 binds by address: the two constants live in buffers, and everything used is made resident.
    let word = |v: f32| unsafe { dev.newBufferWithBytes_length_options(NonNull::new(&v as *const f32 as *mut _).unwrap(), 4, MTLResourceOptions::StorageModeShared) }.unwrap();
    let td = MTL4ArgumentTableDescriptor::new();
    td.setMaxBufferBindCount(1);
    td.setMaxTextureBindCount(2);
    let table = dev.newArgumentTableWithDescriptor_error(&td).unwrap();
    let residency = dev.newResidencySetWithDescriptor_error(&MTLResidencySetDescriptor::new()).unwrap();
    residency.addAllocation(ProtocolObject::from_ref(&*grad));
    residency.addAllocation(ProtocolObject::from_ref(&*tinted));
    let tint_buf = word(tint);
    residency.addAllocation(ProtocolObject::from_ref(&*tint_buf));
    let phases: Vec<_> = (0..frames).map(|n| word(n as f32 * 0.25)).collect();
    for p in &phases {
        residency.addAllocation(ProtocolObject::from_ref(&**p));
    }
    residency.commit();
    queue.addResidencySet(&residency);
    // Commits `cb` and waits; gives the GPU time of that commit.
    let submit = |cb: &ProtocolObject<dyn MTL4CommandBuffer>| -> Option<f64> {
        let (tx, rx) = std::sync::mpsc::channel();
        let block = RcBlock::new(move |f: NonNull<ProtocolObject<dyn MTL4CommitFeedback>>| {
            // SAFETY: Metal hands a live feedback object to the handler.
            let f = unsafe { f.as_ref() };
            let _ = tx.send((f.error().is_some(), gpu_ms(f)));
        });
        let options = MTL4CommitOptions::new();
        // SAFETY: Metal copies the block; it only sends on the channel.
        unsafe { options.addFeedbackHandler(RcBlock::as_ptr(&block)) };
        let mut cbs = [NonNull::from(cb)];
        // SAFETY: one live, ended command buffer.
        unsafe { queue.commit_count_options(NonNull::new(cbs.as_mut_ptr()).unwrap(), 1, &options) };
        let (failed, ms) = rx.recv_timeout(std::time::Duration::from_secs(30)).expect("no feedback");
        assert!(!failed, "command buffer failed");
        ms
    };

    let mut run = Run::create(&out, "framediff-metal sample").unwrap();
    run.meta("tint", &tint.to_string());
    run.meta("device", &dev.name().to_string());
    for n in 0..frames {
        let phase = n as f32 * 0.25;
        // Pass 1: gradient.
        let rp = MTL4RenderPassDescriptor::new();
        let ca = unsafe { rp.colorAttachments().objectAtIndexedSubscript(0) };
        ca.setTexture(Some(&grad));
        ca.setLoadAction(MTLLoadAction::Clear);
        ca.setStoreAction(MTLStoreAction::Store);
        let cb1 = dev.newCommandBuffer().unwrap();
        cb1.beginCommandBufferWithAllocator(&alloc);
        let enc = cb1.renderCommandEncoderWithDescriptor(&rp).unwrap();
        enc.setRenderPipelineState(&rpso);
        unsafe {
            table.setAddress_atIndex(phases[n as usize].gpuAddress(), 0);
            enc.setArgumentTable_atStages(&table, MTLRenderStages::Fragment);
            enc.drawPrimitives_vertexStart_vertexCount(MTLPrimitiveType::Triangle, 0, 3);
        }
        enc.endEncoding();
        cb1.endCommandBuffer();
        let ms1 = submit(&cb1);
        // Pass 2: tint.
        let cb2 = dev.newCommandBuffer().unwrap();
        cb2.beginCommandBufferWithAllocator(&alloc);
        let enc = cb2.computeCommandEncoder().unwrap();
        enc.barrierAfterQueueStages_beforeStages_visibilityOptions(MTLStages::Fragment, MTLStages::Dispatch, MTL4VisibilityOptions::Device);
        enc.setComputePipelineState(&cpso);
        unsafe {
            table.setTexture_atIndex(grad.gpuResourceID(), 0);
            table.setTexture_atIndex(tinted.gpuResourceID(), 1);
            table.setAddress_atIndex(tint_buf.gpuAddress(), 0);
        }
        enc.setArgumentTable(Some(&table));
        enc.dispatchThreads_threadsPerThreadgroup(MTLSize { width: w, height: h, depth: 1 }, MTLSize { width: 16, height: 16, depth: 1 });
        enc.endEncoding();
        cb2.endCommandBuffer();
        let ms2 = submit(&cb2);

        let mut frame = run.frame(n).unwrap();
        let mut p = frame.pass("gradient");
        if let Some(ms) = ms1 {
            p.gpu_ms(ms);
        }
        p.program("sample-gradient");
        record_texture(&mut p, "color", &queue, &grad).unwrap();
        p.buffer("phase", 0, &phase.to_le_bytes());
        p.end();
        let mut p = frame.pass("tint");
        if let Some(ms) = ms2 {
            p.gpu_ms(ms);
        }
        p.program("sample-tint");
        record_texture(&mut p, "color", &queue, &tinted).unwrap();
        p.buffer("constants", 0, &tint.to_le_bytes());
        p.end();
        frame.finish().unwrap();
    }
    run.finish().unwrap();
    println!("recorded {frames} frames to {out}");
}
