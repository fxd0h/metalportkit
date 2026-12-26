// gpuwork: a Metal 4 program of KNOWN work, the truth for `runkit-gpucap profile`. Each frame is one command buffer; every pass
// asks the GPU for one kind of work and has its loop count in a buffer, so that twice the count is twice the executed work with
// the same compiled shader. The last pass draws a picture that depends on every result; the program writes the same picture
// itself (live.ppm, 256 x 256), so that the picture of a replay can be checked against it.
//   gpuwork SECONDS OUT_DIR [alu=N] [int=N] [mem=N] [tex=N] [tg=N] [frag=N]      (a pass with N = 0 is left out)
import Metal
import Foundation

let src = """
#include <metal_stdlib>
using namespace metal;
struct P { uint n; uint salt; };
kernel void work_alu(device float *o [[buffer(0)]], constant P &p [[buffer(1)]], uint i [[thread_position_in_grid]]) {
  float a = float(i & 1023u) * 0.001f + 0.5f, b = 0.999f;
  for (uint k = 0; k < p.n; k++) { a = fma(a, b, 0.0013f); b = fma(b, a, -0.0007f); a = fma(a, 0.71f, b); b = fma(b, 0.29f, a * 0.1f); }
  o[i & 65535u] = a + b;
}
kernel void work_int(device uint *o [[buffer(0)]], constant P &p [[buffer(1)]], uint i [[thread_position_in_grid]]) {
  uint a = i + p.salt, b = 0x9e3779b9u;
  for (uint k = 0; k < p.n; k++) { a ^= b << 5; b += a >> 3; a += b ^ k; b ^= a << 7; }
  o[i & 65535u] = a ^ b;
}
kernel void work_mem(device uint *o [[buffer(0)]], constant P &p [[buffer(1)]], device const uint4 *big [[buffer(2)]], uint i [[thread_position_in_grid]]) {
  uint4 s = 0; uint at = i * 977u;
  for (uint k = 0; k < p.n; k++) { s += big[(at + k * 65537u) & 4194303u]; }
  o[i & 65535u] = s.x ^ s.y ^ s.z ^ s.w;
}
kernel void work_tex(device float *o [[buffer(0)]], constant P &p [[buffer(1)]], texture2d<float> t [[texture(0)]], uint i [[thread_position_in_grid]]) {
  constexpr sampler s(filter::linear, address::repeat);
  float4 c = 0; float2 u = float2(i & 1023u, i >> 10) / 1024.0f;
  for (uint k = 0; k < p.n; k++) { c += t.sample(s, u + float2(k) * 0.0137f, level(0)); }
  o[i & 65535u] = c.x + c.y;
}
kernel void work_tg(device uint *o [[buffer(0)]], constant P &p [[buffer(1)]], threadgroup atomic_uint *g [[threadgroup(0)]], uint i [[thread_position_in_grid]], uint l [[thread_index_in_threadgroup]]) {
  uint a = 0;
  for (uint k = 0; k < p.n; k++) { a += atomic_fetch_add_explicit(&g[(l + k) & 255u], 1u, memory_order_relaxed); threadgroup_barrier(mem_flags::mem_threadgroup); }
  o[i & 65535u] = a & 1u;
}
struct V { float4 p [[position]]; };
vertex V vs(uint i [[vertex_id]]) { float2 q[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)}; V v; v.p = float4(q[i], 0.5, 1); return v; }
fragment float4 work_frag(V v [[stage_in]], constant P &p [[buffer(1)]], device const uint *r [[buffer(0)]]) {
  float a = v.p.x * 0.003f, b = v.p.y * 0.003f;
  for (uint k = 0; k < p.n; k++) { a = fract(fma(a, 1.7f, b)); b = fract(fma(b, 1.3f, a)); }
  uint i = uint(v.p.y) * 256u + uint(v.p.x);
  return float4(a, b, (as_type<float>(r[i & 65535u]) != 0.0f) ? 1.0f : 0.25f, 1);
}
"""
setvbuf(stdout, nil, _IOLBF, 0)
let arg = CommandLine.arguments
guard arg.count > 2, let secs = Double(arg[1]) else { print("gpuwork SECONDS OUT_DIR [alu=N] [int=N] [mem=N] [tex=N] [tg=N] [frag=N]"); exit(2) }
var count = ["alu": 400, "int": 400, "mem": 32, "tex": 32, "tg": 16, "frag": 64]
for a in arg.dropFirst(3) { let kv = a.split(separator: "="); if kv.count == 2, let n = Int(kv[1]), count[String(kv[0])] != nil { count[String(kv[0])] = n } else { print("not a pass: \(a)"); exit(2) } }
guard #available(macOS 26.0, *), let dev = MTLCreateSystemDefaultDevice(), dev.supportsFamily(.metal4) else { print("SKIPPED gpuwork: no Metal 4 device"); exit(75) }

@available(macOS 26.0, *)
func frames(_ dev: MTLDevice) throws {
    let lib = try dev.makeLibrary(source: src, options: nil)
    let side = 256, order = ["alu", "int", "mem", "tex", "tg"]
    var pso: [String: MTLComputePipelineState] = [:], par: [String: MTLBuffer] = [:], res: [String: MTLBuffer] = [:]
    var all: [MTLAllocation] = []
    for (i, k) in (order + ["frag"]).enumerated() {
        let p = dev.makeBuffer(length: 256, options: .storageModeShared)!; p.label = "params.\(k)"
        p.contents().storeBytes(of: UInt32(count[k]!), as: UInt32.self); p.contents().storeBytes(of: UInt32(i), toByteOffset: 4, as: UInt32.self)
        let r = dev.makeBuffer(length: 65536 * 4, options: .storageModeShared)!; r.label = "result.\(k)"
        par[k] = p; res[k] = r; all += [p, r]
        if k != "frag" { let d = MTLComputePipelineDescriptor(); d.label = "work.\(k)"; d.computeFunction = lib.makeFunction(name: "work_\(k)")!
            pso[k] = try dev.makeComputePipelineState(descriptor: d, options: [], reflection: nil) }
    }
    let big = dev.makeBuffer(length: 4194304 * 16, options: .storageModeShared)!; big.label = "big"; all.append(big)
    let w = big.contents().bindMemory(to: UInt32.self, capacity: 4194304 * 4); for i in 0..<(4194304 * 4) { w[i] = UInt32(truncatingIfNeeded: i &* 2654435761) }
    func tex(_ l: String, _ n: Int, _ st: MTLStorageMode) -> MTLTexture {
        let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .rgba8Unorm, width: n, height: n, mipmapped: false)
        d.usage = [.renderTarget, .shaderRead]; d.storageMode = st; let t = dev.makeTexture(descriptor: d)!; t.label = l; all.append(t); return t }
    let noise = tex("noise", 1024, .shared), final = tex("final", side, .shared)
    noise.replace(region: MTLRegionMake2D(0, 0, 1024, 1024), mipmapLevel: 0, withBytes: big.contents(), bytesPerRow: 4096)
    let rd = MTLRenderPipelineDescriptor(); rd.label = "work.frag"; rd.vertexFunction = lib.makeFunction(name: "vs"); rd.fragmentFunction = lib.makeFunction(name: "work_frag")
    rd.colorAttachments[0].pixelFormat = .rgba8Unorm
    let rps = try dev.makeRenderPipelineState(descriptor: rd)
    let q = dev.makeMTL4CommandQueue()!, alloc = dev.makeCommandAllocator()!, cb = dev.makeCommandBuffer()!
    let set = try dev.makeResidencySet(descriptor: MTLResidencySetDescriptor()); for a in all { set.addAllocation(a) }; set.commit(); q.addResidencySet(set)
    var tables: [String: MTL4ArgumentTable] = [:]
    for k in order + ["frag"] {
        let td = MTL4ArgumentTableDescriptor(); td.maxBufferBindCount = 3; td.maxTextureBindCount = 1
        let t = try dev.makeArgumentTable(descriptor: td)
        t.setAddress(k == "frag" ? res["alu"]!.gpuAddress : res[k]!.gpuAddress, index: 0); t.setAddress(par[k]!.gpuAddress, index: 1); t.setAddress(big.gpuAddress, index: 2); t.setTexture(noise.gpuResourceID, index: 0)
        tables[k] = t
    }
    let done = dev.makeSharedEvent()!, t0 = Date(); var n = 0, raw = [UInt8](repeating: 0, count: side * side * 4)
    while Date().timeIntervalSince(t0) < secs {
        cb.beginCommandBuffer(allocator: alloc); cb.label = "gpuwork.frame\(n)"
        for k in order where count[k]! > 0 {
            let e = cb.makeComputeCommandEncoder()!; e.label = "pass.\(k)"
            e.barrier(afterQueueStages: .all, beforeStages: .dispatch, visibilityOptions: .device)      // one pass at a time
            e.setComputePipelineState(pso[k]!); e.setArgumentTable(tables[k]!)
            if k == "tg" { e.setThreadgroupMemoryLength(1024, index: 0) }
            e.dispatchThreadgroups(threadgroupsPerGrid: MTLSize(width: 4096, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: 256, height: 1, depth: 1)); e.endEncoding()
        }
        let p = MTL4RenderPassDescriptor(); p.colorAttachments[0].texture = final; p.colorAttachments[0].loadAction = .clear; p.colorAttachments[0].storeAction = .store
        let r = cb.makeRenderCommandEncoder(descriptor: p)!; r.label = "pass.frag"
        r.barrier(afterQueueStages: .all, beforeStages: .vertex, visibilityOptions: .device)
        r.setRenderPipelineState(rps); r.setArgumentTable(tables["frag"]!, stages: [.fragment]); r.drawPrimitives(primitiveType: .triangle, vertexStart: 0, vertexCount: 3); r.endEncoding()
        cb.endCommandBuffer(); q.commit([cb]); q.signalEvent(done, value: UInt64(n + 1))
        if !done.wait(untilSignaledValue: UInt64(n + 1), timeoutMS: 30000) { print("gpuwork: the GPU did not finish frame \(n)"); exit(1) }
        alloc.reset()
        if n == 0 {
            final.getBytes(&raw, bytesPerRow: side * 4, from: MTLRegionMake2D(0, 0, side, side), mipmapLevel: 0)
            var ppm = Data("P6\n\(side) \(side)\n255\n".utf8); for i in 0..<(side * side) { ppm.append(contentsOf: raw[(i * 4)..<(i * 4 + 3)]) }
            try ppm.write(to: URL(fileURLWithPath: arg[2] + "/live.ppm"))
        }
        if n % 10 == 0 { print("gpuwork frame=\(n)") }
        n += 1; usleep(8000)
    }
}
do { try frames(dev) } catch { print("gpuwork: \(error)"); exit(1) }
