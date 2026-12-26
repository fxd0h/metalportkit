#!/bin/bash
# runkit-gpucap profile against known work, on a real GPU (M3 or newer, macOS 26, gpucapture and gpudebug): gpuwork (test/gpuwork-fixture)
# runs every kind of work N times and then 2N times; its loop count is in a buffer, so the shaders are the same. The executed instructions
# of each pass must double, the replay must draw the picture the program made, and a picture of the other run must be refused.
# Not part of the selftest: it replays on the GPU. Run it on an idle machine. Output: $MPK_TEST_DIR or target/mpk-test/gpuprofile.
set -u
here=$(cd "$(dirname "$0")" && pwd); bin=$here/../bin/runkit-gpucap; out=${MPK_TEST_DIR:-$here/../../../target/mpk-test}/gpuprofile-$$; mkdir -p "$out/a" "$out/b"
[ -x /usr/bin/gpucapture ] && [ -x /usr/bin/gpudebug ] || { echo "SKIPPED test_gpuprofile: no gpucapture or gpudebug"; exit 0; }
app=${GPUWORK:-$out/gpuwork}      # GPUWORK: one built elsewhere
[ -x "$app" ] || swiftc -O "$here/gpuwork-fixture/gpuwork.swift" -o "$app" || { echo "FAIL: fixture build"; exit 1; }
"$app" 0 "$out" > /dev/null; [ $? = 75 ] && { echo "SKIPPED test_gpuprofile: no Metal 4 device"; exit 0; }
fail=0; chk() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1 (got '$2', want '$3')"; fail=1; fi; }
one() { d=$1; shift
  MTL_CAPTURE_ENABLED=1 "$app" 60 "$out/$d" "$@" > "$out/$d/log.txt" 2>&1 & p=$!
  "$bin" capture --pid $p --wait-log "$out/$d/log.txt" --frame-re 'gpuwork frame=(\d+)' --frame 20 --wait-max 40 --out "$out/$d/frame.gputrace" > "$out/$d/capture.txt" 2>&1; chk "capture $d" $? 0; kill $p
  "$bin" profile "$out/$d/frame.gputrace" --out "$out/$d/profile" --gpu-state medium --exec serial --repeat 2 --live "$out/$d/live.ppm" > "$out/$d/profile.txt" 2>&1; chk "profile $d, its replay draws the program's picture" $? 0; }
one a alu=400 int=400 mem=32 tex=32 tg=16 frag=64
one b alu=800 int=800 mem=64 tex=64 tg=32 frag=128
"$bin" compare "$out/a/profile" "$out/b/profile" --json > "$out/compare.json"; chk "compare" $? 0
chk "twice the loops, twice the executed instructions (each pass 1.85 to 2.0: what is outside the loop stays)" "$(python3 -c '
import json, sys
r = json.load(open(sys.argv[1]))["encoders"]
print(len(r), all(1.85 < e["instructions"]["after"] / e["instructions"]["before"] <= 2.0 for e in r))' "$out/compare.json")" "6 True"
chk "the loop of pass.alu alone: exactly twice" "$(python3 -c '
import json, sys
e = next(e for e in json.load(open(sys.argv[1]))["encoders"] if e["encoder"] == "pass.alu")["instructions"]
print((e["after"] - e["before"]) % (4096 * 256 * 400))' "$out/compare.json")" 0
"$bin" profile "$out/a/frame.gputrace" --out "$out/a/wrong" --live "$out/b/live.ppm" > "$out/wrong.txt" 2>&1; chk "a replay beside a picture of other work is refused" $? 78
[ $fail = 0 ] && echo "PASS test_gpuprofile ($out)" || { echo "FAIL test_gpuprofile ($out)"; exit 1; }
