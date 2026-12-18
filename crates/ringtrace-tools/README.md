# ringtrace-tools

The collector and the micro bench for [ringtrace](../ringtrace/README.md).

- `ringtrace-collect --shm NAME --out FILE.rtr.zst`: drains the rings of a producer process into a zstd file with
  sequential writes. It waits until the producer starts.
- `ringtrace-bench all`: per-event cost and drain throughput.

The reader is `tools/ringtrace/ringtrace-read.py`. The format is in `docs/ringtrace/design.md`.

```sh
cargo build --release -p ringtrace-tools
```

GPL-3.0-or-later. See ../../LICENSE.
