#!/bin/sh
# Builds dcap-replay (and the unit test's synthetic program) into OUT_DIR:  tools/dcap/build.sh OUT_DIR
set -e
out="$1"; [ -n "$out" ] || { echo "usage: $0 OUT_DIR" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$out"
cc="/usr/bin/clang -arch arm64 -mmacosx-version-min=15.0 -O2 -g -fobjc-arc -Wall -Wno-unused-function"
$cc -o "$out/dcap-replay" "$here/dcap-replay.m" -framework Metal -framework Foundation
$cc -o "$out/dcap-synthetic" "$here/test/synthetic.m" -framework Metal -framework Foundation
echo "built $out/dcap-replay $out/dcap-synthetic"
