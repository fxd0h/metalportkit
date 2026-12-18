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
# typed event: 30 records (one per frame); frames 1..30 with ret==0 are the even ones, caller = 0x1000 + (f % 3) * 0x10
Q="python3 tools/ringtrace/ringtrace-query.py $OUT/run.rtr.zst"
$Q --describe | grep -q "name=demo_call events=30 incomplete=0" || { echo "FAIL: typed event"; $Q --describe; exit 1; }
G=$($Q -e demo_call -w 'ret==0' -w 'x<=12' --group caller --csv 2>/dev/null | tail -n +2 | sort | tr '\n' ' ')
[ "$G" = "0x1000,2 0x1010,2 0x1020,2 " ] || { echo "FAIL: typed query: $G"; exit 1; }
echo "c example: ok"
