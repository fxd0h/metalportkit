// gpucap fixture: a small Metal program to test runkit-gpucap end to end (capture + pass list + target fetch).
// Metal 4 only (macOS 26). Each "frame": one command buffer with a compute dispatch (fills a buffer), a render pass
// (colour rgba8 + depth32f, one triangle) and a copy (a second compute encoder: Metal 4 has no blit encoder). Every
// object is labelled. It prints "fixture frame=N" every 10 frames (the log line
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
guard #available(macOS 26.0, *), let dev = MTLCreateSystemDefaultDevice(), dev.supportsFamily(.metal4) else {
    print("SKIPPED fixture: no Metal 4 device")
    exit(75)
}

@available(macOS 26.0, *)
func frames(_ dev: MTLDevice) throws {
    let lib = try dev.makeLibrary(source: src, options: nil)
    let cps = try dev.makeComputePipelineState(function: lib.makeFunction(name: "fill")!)
    let rd = MTLRenderPipelineDescriptor()
    rd.label = "fixture.triangle"
    rd.vertexFunction = lib.makeFunction(name: "vs"); rd.fragmentFunction = lib.makeFunction(name: "fs")
    rd.colorAttachments[0].pixelFormat = .rgba8Unorm; rd.depthAttachmentPixelFormat = .depth32Float
    let rps = try dev.makeRenderPipelineState(descriptor: rd)
    func tex(_ f: MTLPixelFormat, _ l: String) -> MTLTexture {
        let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: f, width: 256, height: 256, mipmapped: false)
        d.usage = [.renderTarget, .shaderRead]; d.storageMode = .private
        let t = dev.makeTexture(descriptor: d)!; t.label = l; return t
    }
    let color = tex(.rgba8Unorm, "fixture.color"), depth = tex(.depth32Float, "fixture.depth"), copy = tex(.rgba8Unorm, "fixture.final")
    let buf = dev.makeBuffer(length: 4096 * 4, options: .storageModePrivate)!; buf.label = "fixture.buffer"
    let dsd = MTLDepthStencilDescriptor(); dsd.depthCompareFunction = .always; dsd.isDepthWriteEnabled = true
    let dss = dev.makeDepthStencilState(descriptor: dsd)!

    let qd = MTL4CommandQueueDescriptor(); qd.label = "fixture.queue"
    let q = try dev.makeMTL4CommandQueue(descriptor: qd)
    let alloc = dev.makeCommandAllocator()!
    let cb = dev.makeCommandBuffer()!
    let td = MTL4ArgumentTableDescriptor(); td.maxBufferBindCount = 1
    let table = try dev.makeArgumentTable(descriptor: td)
    table.setAddress(buf.gpuAddress, index: 0)
    let set = try dev.makeResidencySet(descriptor: MTLResidencySetDescriptor())
    for a in [color, depth, copy] as [MTLAllocation] + [buf] { set.addAllocation(a) }
    set.commit(); q.addResidencySet(set)
    let done = dev.makeSharedEvent()!

    let t0 = Date(); var n = 0
    while Date().timeIntervalSince(t0) < secs {
        cb.beginCommandBuffer(allocator: alloc); cb.label = "fixture.frame\(n)"
        let ce = cb.makeComputeCommandEncoder()!; ce.label = "fixture.fill"
        ce.setComputePipelineState(cps); ce.setArgumentTable(table)
        ce.dispatchThreadgroups(threadgroupsPerGrid: MTLSize(width: 64, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: 64, height: 1, depth: 1)); ce.endEncoding()
        let p = MTL4RenderPassDescriptor()
        p.colorAttachments[0].texture = color; p.colorAttachments[0].loadAction = .clear; p.colorAttachments[0].storeAction = .store
        p.colorAttachments[0].clearColor = MTLClearColor(red: 0, green: 0, blue: 0.5, alpha: 1)
        p.depthAttachment.texture = depth; p.depthAttachment.loadAction = .clear; p.depthAttachment.storeAction = .store; p.depthAttachment.clearDepth = 1
        let re = cb.makeRenderCommandEncoder(descriptor: p)!; re.label = "fixture.gbuffer"
        re.setRenderPipelineState(rps); re.setDepthStencilState(dss); re.drawPrimitives(primitiveType: .triangle, vertexStart: 0, vertexCount: 3); re.endEncoding()
        let be = cb.makeComputeCommandEncoder()!; be.label = "fixture.present"
        be.barrier(afterQueueStages: .fragment, beforeStages: .blit, visibilityOptions: .device)
        be.copy(sourceTexture: color, destinationTexture: copy); be.endEncoding()
        cb.endCommandBuffer()
        q.commit([cb])
        q.signalEvent(done, value: UInt64(n + 1))
        if !done.wait(untilSignaledValue: UInt64(n + 1), timeoutMS: 30000) { print("fixture: the GPU did not finish frame \(n)"); exit(1) }
        alloc.reset()
        if n % 10 == 0 { print("fixture frame=\(n)") }
        n += 1; usleep(16000)
    }
}
try! frames(dev)
