#!/bin/sh
# Metal 4 example with real MTL4 objects: queue A writes a buffer, queue B reads it, with and without an event wait.
# Expects runkit-hazards READ_BEFORE_WRITE_ORDERED = 1 without the wait and 0 with it (both "checked", never n/a).
# Needs: cargo, cc, zstd, numpy, a Metal 4 device. Exit 0 also when there is no Metal 4 device (skipped, says so).
set -eu
cd "$(dirname "$0")/../../.."
ROOT=$(pwd)
T="${CARGO_TARGET_DIR:-$ROOT/target}"
OUT="${MPK_TEST_DIR:-$T/mpk-test}/probejack-mtl4"
cargo build --release -q -p probejack -p ringtrace-tools
mkdir -p "$OUT"
cc -O1 -fobjc-arc -Icrates/probejack/include crates/probejack/examples/metal4/hazards.m -L"$T/release" -lprobejack \
   -framework Metal -framework Foundation -o "$OUT/hazards"
run() {
  mode=$1; NAME="pjm4$$$mode"
  "$T/release/ringtrace-collect" --shm "$NAME" --out "$OUT/$mode.rtr.zst" >"$OUT/collect-$mode.log" 2>&1 &
  CP=$!
  sleep 0.5
  rc=0
  DYLD_LIBRARY_PATH="$T/release" MPK_PROBEJACK_LEVEL=hazards MPK_PROBEJACK_SHM="$NAME" MPK_PROBEJACK_CAP_LOG2=12 "$OUT/hazards" "$mode" || rc=$?
  if [ "$rc" = 77 ]; then kill $CP 2>/dev/null || true; echo "mtl4 example: skipped (no Metal 4 device)"; exit 0; fi
  [ "$rc" = 0 ] || { echo "FAIL: example exit $rc"; exit 1; }
  wait $CP
  python3 tools/runkit/bin/runkit-hazards probejack "$OUT/$mode.rtr.zst" --min-reads 1 > "$OUT/$mode.txt"
  grep "^READ_BEFORE_WRITE_ORDERED" "$OUT/$mode.txt"
}
U=$(run unordered); O=$(run ordered)
echo "unordered: $U"; echo "ordered:   $O"
echo "$U" | grep -q "count=1 .*checked with" || { echo "FAIL: unordered should report 1"; exit 1; }
echo "$O" | grep -q "count=0 .*checked with" || { echo "FAIL: ordered should report a checked 0"; exit 1; }
grep -q "NOT_RESIDENT .*count=0 .*checked with" "$OUT/ordered.txt" || { echo "FAIL: residency (attached set) should be checked and clean"; exit 1; }
echo "mtl4 example: ok"
