#!/bin/bash
# runkit-gpucap end-to-end test on a real GPU (macOS 26, Metal 4, with /usr/bin/gpucapture and gpudebug): builds the small Metal
# fixture (test/gpucap-fixture), runs it with MTL_CAPTURE_ENABLED=1, captures one command buffer after its frame 50,
# inspects it, and checks the pass list (3 encoders: compute, render, compute with the copy; the labelled render pipeline) and the
# fetched targets (depth, final as PNG), then profiles it (shaders.tsv). Output under scratch/gpucap-test (git-ignored), kept for reading.
set -u
here=$(cd "$(dirname "$0")" && pwd); bin=$here/../bin/runkit-gpucap
out=${GPUCAP_TEST_OUT:-$here/../scratch/gpucap-test}; mkdir -p "$out"
[ -x /usr/bin/gpucapture ] && [ -x /usr/bin/gpudebug ] || { echo "SKIPPED test_gpucap: no gpucapture/gpudebug"; exit 0; }
[ "$(sw_vers -productVersion | cut -d. -f1)" -ge 26 ] || { echo "SKIPPED test_gpucap: the fixture needs macOS 26 (Metal 4)"; exit 0; }
swiftc -O "$here/gpucap-fixture/fixture.swift" -o "$out/fixture" || { echo "FAIL: fixture build"; exit 1; }
rm -rf "$out/run"
"$out/fixture" 0 > "$out/fixture.log" 2>&1
[ $? = 75 ] && { echo "SKIPPED test_gpucap: no Metal 4 device"; exit 0; }
MTL_CAPTURE_ENABLED=1 "$out/fixture" 60 > "$out/fixture.log" 2>&1 & fp=$!
"$bin" run --name '^fixture$' --wait-log "$out/fixture.log" --frame-re 'fixture frame=(\d+)' --frame 50 --wait-max 60 \
  --dir "$out/run" > "$out/run.txt" 2>&1; rc=$?
kill "$fp" 2>/dev/null
fail=0; chk() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
chk "runkit-gpucap run exit 0 (rc=$rc)" '[ $rc = 0 ]'
chk "3 encoders" 'grep -q "encoders=3 compute=2 render=1" "$out/run/summary.txt"'
chk "render pipeline label in passes.tsv" 'grep -q "fixture.triangle x1" "$out/run/passes.tsv"'
chk "the copy is listed" 'grep -q "^calls=3 blit=1 disp=1 draw=1" "$out/run/summary.txt"'
chk "compute function named" 'grep -q "fill" "$out/run/calls.tsv"'
chk "depth target PNG" 'file "$out/run/targets/depth.png" | grep -q "PNG image data, 256 x 256"'
chk "final target PNG" 'file "$out/run/targets/final.png" | grep -q "PNG image data, 256 x 256"'
"$bin" profile "$out/run/frame.gputrace" --out "$out/run/profile" > "$out/profile.txt" 2>&1; rc=$?
chk "runkit-gpucap profile exit 0 (rc=$rc; needs M3 or newer)" '[ $rc = 0 ]'
chk "shaders.tsv names the compute function" 'cut -f2 "$out/run/profile/shaders.tsv" | grep -q "fill"'
# a capture that is not whole: the replay itself draws it without a word
tex=$(cd "$out/run/frame.gputrace" && ls -S | grep -E '^MTL(Texture|Buffer)' | head -1)
for how in half gone; do
  rm -rf "$out/cut.gputrace"; cp -R "$out/run/frame.gputrace" "$out/cut.gputrace"; cp "$out/run/frame.gputrace.capture.json" "$out/cut.gputrace.capture.json"
  "$bin" inspect "$out/cut.gputrace" --out "$out/cut" > /dev/null 2>&1; chk "$how: the copy is taken while it is whole" "[ $? = 0 ]"
  if [ $how = half ]; then truncate -s $(($(stat -f %z "$out/cut.gputrace/$tex") / 2)) "$out/cut.gputrace/$tex"; else rm -f "$out/cut.gputrace/$tex"; fi
  "$bin" inspect "$out/cut.gputrace" --out "$out/cut" > "$out/cut.txt" 2>&1; chk "$how: a capture with $tex cut is refused" "[ $? = 78 ]"
done
[ $fail = 0 ] && echo "PASS runkit-gpucap" || { echo "FAIL runkit-gpucap (see $out/run.txt)"; exit 1; }
