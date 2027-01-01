#!/bin/bash
# End to end: record with the C API and with the Metal sample, then read both with the Python tools.
# Usage: tests/e2e.sh          (builds with cargo; the Metal sample runs only on macOS)
# Output goes to $MPK_TEST_DIR (default target/mpk-test)/framediff-e2e-<pid>.
set -eu
cd "$(dirname "$0")/../../.."
W="${MPK_TEST_DIR:-target/mpk-test}/framediff-e2e-$$"; mkdir -p "$W"
export PYTHONPATH=tools/framediff PYTHONDONTWRITEBYTECODE=1
T=${CARGO_TARGET_DIR:-target}
cargo build --release -q -p framediff
clang -Wall -Wextra -I crates/framediff/include crates/framediff/examples/c/record.c "$T/release/libframediff.a" -o "$W/record"
"$W/record" "$W/c-run"
python3 -m framediff info "$W/c-run" | grep -q "frames=2 passes=2"
python3 -m framediff ranges "$W/c-run" "$W/c-run" | grep -q "differing=0"
if [ "$(uname)" = Darwin ]; then
  cargo build --release -q --examples -p framediff-metal
  S=$T/release/examples/sample
  $S --out "$W/a" --frames 3 >/dev/null; $S --out "$W/a2" --frames 3 >/dev/null; $S --out "$W/b" --frames 3 --tint 0.2 >/dev/null
  python3 -m framediff compare "$W/a" "$W/a2" | tail -1 | grep -q "changed=0"
  if python3 -m framediff compare "$W/a" "$W/b" >/dev/null; then echo "FAIL: tint 0.2 not seen"; exit 1; fi
  python3 -m framediff heat "$W/a" "$W/b" "$W/heat.png" --target f0/tint/color
fi
echo "e2e ok ($W)"
