#!/usr/bin/env bash
# Record a short demo trace with ringtrace and read it back. Run from the metalportkit root.
set -euo pipefail
out="${1:-example-out}"; mkdir -p "$out"
cargo build --release -p ringtrace-tools
bin=target/release
shm="mpk-example-$$"
"$bin/ringtrace-collect" --shm "$shm" --out "$out/demo.rtr.zst" &
col=$!
"$bin/ringtrace-bench" demo --shm "$shm" --frames 40 --per-frame 1000 --threads 2
wait "$col"
python3 tools/ringtrace/ringtrace-read.py "$out/demo.rtr.zst" --stats --frames | head -20
