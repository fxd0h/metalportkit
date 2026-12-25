# ringtrace-tools

The collector and the bench of [ringtrace](https://github.com/fxd0h/metalportkit/blob/main/crates/ringtrace/README.md): `ringtrace-collect` writes the events of a running program to a file, so
that the program never waits for a disk. For anyone who has put ringtrace or probejack into a program.

```sh
cargo install --git https://github.com/fxd0h/metalportkit ringtrace-tools
ringtrace-collect --shm demo --out demo.rtr.zst &
ringtrace-bench demo-typed --shm demo --events 1000     # a small producer; yours takes its name from MPK_RINGTRACE_SHM=demo
wait
```

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result.

- `ringtrace-collect --shm NAME --out FILE.rtr.zst`: drains the rings of a producer process into a zstd file with
  sequential writes. It waits until the producer starts. `--stale-secs` waits out an object that a dead process left behind,
  `--flush-ms` lets a reader see the file while it grows, and SIGTERM or SIGINT finishes the file.
- `ringtrace-bench all`: per-event cost and drain throughput; `typed`: the cost of one `event!` call.

Limits: when the collector falls behind and a ring is full, new events are dropped. The footer of the file counts them.

The readers are Python tools of the toolkit: [`ringtrace-query.py`](https://github.com/fxd0h/metalportkit/blob/main/tools/ringtrace/ringtrace-query.py) for typed events,
[`ringtrace-read.py`](https://github.com/fxd0h/metalportkit/blob/main/tools/ringtrace/ringtrace-read.py) for plain records,
[`ringtrace-lifecycle.py`](https://github.com/fxd0h/metalportkit/blob/main/tools/ringtrace/ringtrace-lifecycle.py) for objects that never completed. The format is in
[docs/ringtrace/design.md](https://github.com/fxd0h/metalportkit/blob/main/docs/ringtrace/design.md).

```sh
cargo build --release -p ringtrace-tools
```

MIT.
