//! A stand-alone sample: renders two passes per frame with Metal and records them with framediff.
//!
//!   cargo run --release -p framediff-metal --example sample -- --out out/run-a --frames 3
//!   cargo run --release -p framediff-metal --example sample -- --out out/run-b --frames 3 --tint 0.2
//!
//! Pass "gradient": a render pass drawing a gradient that moves with the frame number into an RGBA8 target.
//! Pass "tint": a compute kernel that reads the gradient, scales its red channel by (1 + tint) and writes a second
//! target. Both targets, the GPU time of each pass's command buffer and the digest of the kernel's constants are
//! recorded. Compare two runs with `framediff compare` (tools in tools/framediff).

use framediff::Run;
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
    let queue = dev.newCommandQueue().unwrap();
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

    let mut run = Run::create(&out, "framediff-metal sample").unwrap();
    run.meta("tint", &tint.to_string());
    run.meta("device", &dev.name().to_string());
    for n in 0..frames {
        let phase = n as f32 * 0.25;
        // Pass 1: gradient.
        let rp = MTLRenderPassDescriptor::new();
        let ca = unsafe { rp.colorAttachments().objectAtIndexedSubscript(0) };
        ca.setTexture(Some(&grad));
        ca.setLoadAction(MTLLoadAction::Clear);
        ca.setStoreAction(MTLStoreAction::Store);
        let cb1 = queue.commandBuffer().unwrap();
        let enc = cb1.renderCommandEncoderWithDescriptor(&rp).unwrap();
        enc.setRenderPipelineState(&rpso);
        unsafe {
            enc.setFragmentBytes_length_atIndex(NonNull::new(&phase as *const f32 as *mut _).unwrap(), 4, 0);
            enc.drawPrimitives_vertexStart_vertexCount(MTLPrimitiveType::Triangle, 0, 3);
        }
        enc.endEncoding();
        cb1.commit();
        cb1.waitUntilCompleted();
        // Pass 2: tint.
        let cb2 = queue.commandBuffer().unwrap();
        let enc = cb2.computeCommandEncoder().unwrap();
        enc.setComputePipelineState(&cpso);
        unsafe {
            enc.setTexture_atIndex(Some(&grad), 0);
            enc.setTexture_atIndex(Some(&tinted), 1);
            enc.setBytes_length_atIndex(NonNull::new(&tint as *const f32 as *mut _).unwrap(), 4, 0);
        }
        enc.dispatchThreads_threadsPerThreadgroup(MTLSize { width: w, height: h, depth: 1 }, MTLSize { width: 16, height: 16, depth: 1 });
        enc.endEncoding();
        cb2.commit();
        cb2.waitUntilCompleted();

        let mut frame = run.frame(n).unwrap();
        let mut p = frame.pass("gradient");
        if let Some(ms) = gpu_ms(&cb1) {
            p.gpu_ms(ms);
        }
        p.program("sample-gradient");
        record_texture(&mut p, "color", &queue, &grad).unwrap();
        p.buffer("phase", 0, &phase.to_le_bytes());
        p.end();
        let mut p = frame.pass("tint");
        if let Some(ms) = gpu_ms(&cb2) {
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
