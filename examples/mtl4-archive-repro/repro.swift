// The working recipe in Swift: CaptureBinaries alone, blocking compiles on worker threads, then one save.
//   swiftc -O repro.swift -o repro-swift && ./repro-swift 8
import Foundation
import Metal

let n = CommandLine.arguments.count > 1 ? Int(CommandLine.arguments[1]) ?? 4 : 4
guard let device = MTLCreateSystemDefaultDevice() else { fatalError("no Metal device") }

var source = "#include <metal_stdlib>\nusing namespace metal;\n"
for i in 0..<n {
    source += "kernel void k\(i)(device uint *o [[buffer(0)]], uint i [[thread_position_in_grid]]) { o[i] = \(i)u + \(UInt32.random(in: 0...UInt32.max))u * 0u; }\n"
}
let library = try device.makeLibrary(source: source, options: nil)

let sd = MTL4PipelineDataSetSerializerDescriptor()
sd.configuration = .captureBinaries          // NOT .captureDescriptors, NOT [.captureDescriptors, .captureBinaries]
let serializer = device.makePipelineDataSetSerializer(descriptor: sd)

let cd = MTL4CompilerDescriptor()
cd.pipelineDataSetSerializer = serializer
let compiler = try device.makeCompiler(descriptor: cd)

var kept: [Any] = []
let lock = NSLock()
DispatchQueue.concurrentPerform(iterations: n) { i in
    let f = MTL4LibraryFunctionDescriptor()
    f.name = "k\(i)"
    f.library = library
    let d = MTL4ComputePipelineDescriptor()
    d.computeFunctionDescriptor = f
    // The blocking entry point. The async/completion-handler one can crash with CaptureBinaries (see the README).
    if let p = try? compiler.makeComputePipelineState(descriptor: d, compilerTaskOptions: nil) {
        lock.lock(); kept.append(p); kept.append(d); lock.unlock()
    }
}

try FileManager.default.createDirectory(atPath: "out", withIntermediateDirectories: true)
let url = URL(fileURLWithPath: "out/swift-\(getpid()).mtl4archive")
try serializer.serializeAsArchiveAndFlush(url: url)  // flushes: a second call with nothing new says "Nothing to serialize"
let size = (try FileManager.default.attributesOfItem(atPath: url.path)[.size] as? UInt64) ?? 0
print("pipelines=\(kept.count / 2) archive=\(size) bytes")
