#!/usr/bin/env bash
# ringtrace-read.py --ids / --f32x2 on a real collected trace (ringtrace-bench demo -> ringtrace-collect).
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
base="${MPK_TEST_DIR:-$here/../../target/mpk-test}"; mkdir -p "$base"; d="$base/rt-read-$$"; mkdir -p "$d"
command -v ringtrace-bench >/dev/null && command -v ringtrace-collect >/dev/null || { echo "skip: ringtrace-bench/collect not installed"; exit 0; }
shm="$d/demo.shm"
ringtrace-collect --shm "$shm" --out "$d/demo.rtr.zst" > "$d/collect.log" 2>&1 & c=$!
ringtrace-bench demo --shm "$shm" --frames 3 --per-frame 4 --threads 1 > "$d/demo.log"
wait $c || true
r=(python3 "$here/ringtrace-read.py" "$d/demo.rtr.zst")
ids=$("${r[@]}" --tsv --ids 0x101 | cut -f3 | sort -u)   # USER+1 (id::USER = 0x100)
[ "$ids" = "257" ] || { echo "FAIL --ids kept: $ids"; exit 1; }
line=$("${r[@]}" --tsv --ids 0x101 --f32x2 0x101 | awk -F'\t' '$6 ~ /^1.4/ && $7 ~ /^0,0/ {print; exit}')
[ -n "$line" ] || { echo "FAIL --f32x2: no a=1 (1.4e-45,0) b=0 record"; "${r[@]}" --tsv --ids 0x101 --f32x2 0x101 | head -3; exit 1; }
n=$("${r[@]}" --tsv --ids 0x7fff | head -1)
[ "$n" = "no records with ids 0x7fff" ] || { echo "FAIL empty filter: $n"; exit 1; }
echo "PASS ringtrace-read --ids/--f32x2"
mv "$d" "$base/discard-rt-read-$$" 2>/dev/null || true
