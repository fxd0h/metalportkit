// gpucap fixture: a small Metal program to test runkit-gpucap end to end (capture + pass list + target fetch).
// Each "frame": one command buffer with a compute dispatch (fills a buffer), a render pass (colour rgba8 + depth32f,
// one triangle) and a blit. Every object is labelled. It prints "fixture frame=N" every 10 frames (the log line
// runkit-gpucap waits for), runs until SECONDS (argv[1], default 60) pass.
import Metal
import Foundation

let src = """
#include <metal_stdlib>
using namespace metal;
kernel void fill(device float *b [[buffer(0)]], uint i [[thread_position_in_grid]]) { b[i] = float(i); }
struct V { float4 p [[position]]; };
vertex V vs(uint i [[vertex_id]]) { float2 q[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)}; V v; v.p = float4(q[i]*0.5, 0.5, 1); return v; }
fragment float4 fs(V v [[stage_in]]) { return float4(1, 0.5, 0.25, 1); }
"""
setvbuf(stdout, nil, _IOLBF, 0)
let secs = CommandLine.arguments.count > 1 ? Double(CommandLine.arguments[1])! : 60
let dev = MTLCreateSystemDefaultDevice()!
let lib = try! dev.makeLibrary(source: src, options: nil)
let cps = try! dev.makeComputePipelineState(function: lib.makeFunction(name: "fill")!)
let rd = MTLRenderPipelineDescriptor()
rd.label = "fixture.triangle"
rd.vertexFunction = lib.makeFunction(name: "vs"); rd.fragmentFunction = lib.makeFunction(name: "fs")
rd.colorAttachments[0].pixelFormat = .rgba8Unorm; rd.depthAttachmentPixelFormat = .depth32Float
let rps = try! dev.makeRenderPipelineState(descriptor: rd)
func tex(_ f: MTLPixelFormat, _ l: String) -> MTLTexture {
    let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: f, width: 256, height: 256, mipmapped: false)
    d.usage = [.renderTarget, .shaderRead]; d.storageMode = .private
    let t = dev.makeTexture(descriptor: d)!; t.label = l; return t
}
let color = tex(.rgba8Unorm, "fixture.color"), depth = tex(.depth32Float, "fixture.depth"), copy = tex(.rgba8Unorm, "fixture.final")
let buf = dev.makeBuffer(length: 4096 * 4, options: .storageModePrivate)!; buf.label = "fixture.buffer"
let q = dev.makeCommandQueue()!; q.label = "fixture.queue"
let t0 = Date(); var n = 0
while Date().timeIntervalSince(t0) < secs {
    let cb = q.makeCommandBuffer()!; cb.label = "fixture.frame\(n)"
    let ce = cb.makeComputeCommandEncoder()!; ce.label = "fixture.fill"
    ce.setComputePipelineState(cps); ce.setBuffer(buf, offset: 0, index: 0)
    ce.dispatchThreadgroups(MTLSize(width: 64, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: 64, height: 1, depth: 1)); ce.endEncoding()
    let p = MTLRenderPassDescriptor()
    p.colorAttachments[0].texture = color; p.colorAttachments[0].loadAction = .clear; p.colorAttachments[0].storeAction = .store
    p.colorAttachments[0].clearColor = MTLClearColor(red: 0, green: 0, blue: 0.5, alpha: 1)
    p.depthAttachment.texture = depth; p.depthAttachment.loadAction = .clear; p.depthAttachment.storeAction = .store; p.depthAttachment.clearDepth = 1
    let re = cb.makeRenderCommandEncoder(descriptor: p)!; re.label = "fixture.gbuffer"
    re.setRenderPipelineState(rps); re.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3); re.endEncoding()
    let be = cb.makeBlitCommandEncoder()!; be.label = "fixture.present"; be.copy(from: color, to: copy); be.endEncoding()
    cb.commit(); cb.waitUntilCompleted()
    if n % 10 == 0 { print("fixture frame=\(n)") }
    n += 1; usleep(16000)
}
