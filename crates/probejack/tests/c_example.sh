#!/bin/sh
# Builds the C example against the release cdylib, runs it with a ringtrace collector, checks the records and the
# identity file. Needs: cargo, cc, zstd, python3 with numpy. Writes under $MPK_TEST_DIR (default target/mpk-test).
set -eu
cd "$(dirname "$0")/../../.."
ROOT=$(pwd)
T="${CARGO_TARGET_DIR:-$ROOT/target}"
OUT="${MPK_TEST_DIR:-$T/mpk-test}/probejack-c"
cargo build --release -q -p probejack -p ringtrace-tools
mkdir -p "$OUT"
cc -O2 -Icrates/probejack/include crates/probejack/examples/c/demo.c -L"$T/release" -lprobejack -o "$OUT/demo"
rm -rf "$OUT/out"; mkdir -p "$OUT/out"
NAME="pjc$$"
"$T/release/ringtrace-collect" --shm "$NAME" --out "$OUT/run.rtr.zst" >"$OUT/collect.log" 2>&1 &
CP=$!
sleep 0.5
DYLD_LIBRARY_PATH="$T/release" LD_LIBRARY_PATH="$T/release" MPK_PROBEJACK_SHM="$NAME" MPK_PROBEJACK_OUT="$OUT/out" DEMO_FAST_PATH=1 "$OUT/demo"
wait $CP
python3 tools/ringtrace/ringtrace-read.py "$OUT/run.rtr.zst" --tsv --names tools/probejack/ids.tsv > "$OUT/run.tsv"
for n in FRAME_BEGIN PASS_BEGIN PASS_END GPU_TIME DIGEST COUNTER FRAME_END; do
  c=$(grep -c "$n" "$OUT/run.tsv" || true)
  echo "$n $c"
  [ "$c" -ge 30 ] || { echo "FAIL: expected >= 30 $n records"; exit 1; }
done
grep -q '"DEMO_FAST_PATH":"1"' "$OUT"/out/identity-*.json || { echo "FAIL: switch missing"; exit 1; }
grep -q '"cache_key":"demo-cache-key"' "$OUT"/out/identity-*.json || { echo "FAIL: cache key missing"; exit 1; }
echo "c example: ok"
