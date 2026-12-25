# Saving MTL4 pipeline archives

How to write a Metal 4 pipeline archive to disk with `MTL4PipelineDataSetSerializer`, and the three ways it fails
without telling you why. Everything here was measured with the reproducers in `examples/mtl4-archive-repro/` on macOS build 26C5056a
(Apple M5 Max); an earlier probe of the same behaviour on an M5 Pro, build 26C60, gave the same results.

![Serializer configuration, compiler, compile call and save: what works](mechanism.svg)

*Only CaptureBinaries alone saves; the compiler must carry the serializer; blocking compiles are safe, completion-handler compiles with CaptureBinaries can crash.*

## The short version

1. Configure the serializer with `CaptureBinaries` **alone**. `CaptureDescriptors`, and `CaptureDescriptors | CaptureBinaries`,
   make `serializeAsArchiveAndFlushToURL:error:` return `NO` with a nil error and no file.
2. Attach the serializer to the `MTL4Compiler` (`MTL4CompilerDescriptor.pipelineDataSetSerializer`) and create every
   pipeline you want saved through that compiler. Pipelines made any other way are not captured, and with nothing
   captured the save fails with `MTLBinaryArchiveDomain` code 3, "Nothing to serialize".
3. With `CaptureBinaries`, use the **blocking** compile calls (`newComputePipelineStateWithDescriptor:compilerTaskOptions:error:`
   and the render equivalent), from as many threads as you like. The completion-handler forms can crash inside Metal.
4. Save once. The save flushes: a second save with nothing new compiled returns "Nothing to serialize".

## Measurements

`examples/mtl4-archive-repro/repro.m` makes N small compute kernels, compiles them, then saves. One line of output per run. Times are not
measured here; the numbers are outcomes.

| serializer configuration | compile call | N | outcome |
|---|---|---|---|
| CaptureBinaries | blocking, 1 thread | 1 / 4 | save=1, 11,536 / 41,632 bytes |
| CaptureBinaries | blocking, 8 threads | 8 | save=1, 81,776 bytes |
| CaptureBinaries | blocking, 48 / 64 threads | 48 / 64 | save=1 (3 of 3 runs at 48); 644,864 bytes at 64 |
| CaptureDescriptors | blocking | 4 | save=0, no error, no file |
| CaptureDescriptors \| CaptureBinaries | blocking | 4 | save=0, no error, no file |
| CaptureBinaries, compiler without the serializer | blocking | 4 | save=0, "Nothing to serialize" |
| CaptureBinaries | second save right after the first | 4 | save=0, "Nothing to serialize" |
| CaptureBinaries | completion handler | 64 | crash in 3 of 3 runs (SIGBUS or SIGSEGV, exit 138/139) |
| CaptureBinaries | completion handler | 32 | crash in 3 of 3 runs |
| CaptureBinaries | completion handler | 1 to 16 | no crash in 6 runs each, in a quiet period |
| CaptureBinaries | completion handler | 8 | crashed in 3 of 3 runs once, when the machine was busy compiling something else |
| CaptureDescriptors, or both, or no serializer | completion handler | 64 | no crash (the save still fails as above) |

So the async crash is a timing-dependent race that needs the serializer in `CaptureBinaries` mode; more concurrent
compiles make it certain. Do not treat a clean run at small N as evidence it is safe. The same crash was seen earlier
with the Swift `async` entry point, with nil and non-nil task options, and with source and `.metallib` libraries
(earlier probe, not re-run for this note).

The crash, from the `.ips` report: faulting thread queue `com.apple.MTLCompilerConnectionQueue`, frames
`_platform_memmove`, `MTLHashKey::getHashTools(MTLUINT256_t*, unsigned int*) const`,
`MTLCompilerFunctionRequest::serializedRequest`, `MTLSchedulerRequest::generateXPCBlock` (block invoke),
`EXC_BAD_ACCESS` in the stack guard region of a neighbouring thread. It is in Apple's code; the report has no frame of ours.

### What an archive buys

In a separate renderer test (not the reproducer; one machine, one run each), the same pipelines created in a second
process from the saved archive took 311 us (render) and 10 us (compute), against 492,196 us and 248,147 us cold
(a compile). Treat these as an indication of scale, not a benchmark.

## Reproduce

```sh
cd examples/mtl4-archive-repro
clang -fobjc-arc -framework Metal -framework Foundation repro.m -o repro
./repro sync 4                  # save=1
./repro threads 64              # save=1
./repro sync 4 descriptors      # save=0, no error
./repro sync 4 both             # save=0, no error
./repro sync 4 nocompiler       # save=0, Nothing to serialize
TWICE=1 ./repro sync 4          # the second flush says Nothing to serialize
./repro async 64                # crashes (exit 138 or 139)
swiftc -O repro.swift -o repro-swift && ./repro-swift 64    # the working recipe in Swift
```

The archives go to `./out/`. Each tool is one file you can read in a minute.

## If you are in the same place

You moved from `MTLBinaryArchive` (Metal 3) to Metal 4 and the new archive "does nothing": check the configuration
first. If you compile asynchronously for latency, a dedicated thread per pipeline with the blocking call gives the same
non-blocking behaviour for your caller; a hung compile then holds only its own thread. If it is still wrong, run the
reproducer on your OS build and compare with the table.

## Limits

Two Macs, two OS builds, compute pipelines only in the reproducer. No claim about other OS builds: this is the behaviour of 26C5056a and 26C60, and Apple may
change it. Whether the `NO` with a nil error is a bug or a documented restriction is not something Apple's headers
state; the headers describe the two options as flags.

## License

MIT (reproducers included). See the repository root.
