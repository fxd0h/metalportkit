#!/bin/sh
# Builds dcap-replay (and the unit test's synthetic program) into OUT_DIR:  tools/dcap/build.sh OUT_DIR
set -e
out="$1"; [ -n "$out" ] || { echo "usage: $0 OUT_DIR" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$out"
cc="/usr/bin/clang -arch arm64 -mmacosx-version-min=15.0 -O2 -g -fobjc-arc -Wall -Wno-unused-function"
# The replayer is Metal 4 only (macOS 26); -mmacosx-version-min given again wins.
$cc -mmacosx-version-min=26.0 -o "$out/dcap-replay" -DDCAP_RUNKIT_LIB="\"$(cd "$here/../runkit/lib" && pwd)\"" "$here/dcap-replay.m" -framework Metal -framework Foundation
$cc -mmacosx-version-min=26.0 -o "$out/dcap-synthetic" "$here/test/synthetic.m" -framework Metal -framework Foundation
for b in dcap-replay dcap-synthetic; do     # neither program may hold a Metal 3 submit path
  if strings - "$out/$b" | grep -qxE "newCommandQueue|blitCommandEncoder|computeCommandEncoderWithDispatchType:"; then
    echo "$b: a Metal 3 submit path is in the binary" >&2; exit 1; fi
done
echo "built $out/dcap-replay $out/dcap-synthetic"
