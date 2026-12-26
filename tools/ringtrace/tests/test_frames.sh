#!/usr/bin/env bash
# ringtrace-frames.py on three made-up queues: an even one, one that beats at the copies only, one whose GPU ends beat.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
base="${MPK_TEST_DIR:-$here/../../target/mpk-test}"; d="$base/rt-frames-$$"; mkdir -p "$d"
command -v zstd >/dev/null || [ -x /opt/homebrew/bin/zstd ] || { echo "skip: zstd not installed"; exit 0; }
python3 -c 'import numpy' 2>/dev/null || { echo "skip: numpy not installed"; exit 0; }
fail() { echo "FAIL $1"; shift; printf '%s\n' "$@"; exit 1; }
for k in even copylate gpubeat; do
  python3 "$here/tests/make_frames_trace.py" $k "$d/$k.rtr.zst"
  python3 "$here/ringtrace-frames.py" "$d/$k.rtr.zst" > "$d/$k.txt" || fail "$k: exit" "$(cat "$d/$k.txt")"
done
# says WORD KIND STEP: the last lines put that step under UNEVEN or EVEN
says() { grep "in the uneven blocks $1:" "$d/$2.txt" | grep -q "$3"; }
grep -q '^blocks: 0 uneven, 4 even, 0 mixed' "$d/even.txt" || fail "an even queue is even" "$(cat "$d/even.txt")"
grep -q 'mean 27.8 a second, felt 27.8, [01] % of neighbours' "$d/even.txt" || fail "felt = mean when even" "$(sed -n 2p "$d/even.txt")"
grep -q '^blocks: 4 uneven, 0 even, 0 mixed' "$d/copylate.txt" || fail "late copies make uneven presents" "$(cat "$d/copylate.txt")"
says EVEN copylate "GPU ends the frame" && says UNEVEN copylate "copy to the screen ends" || fail "copylate: the GPU is even, the copies are not" "$(tail -3 "$d/copylate.txt")"
says UNEVEN gpubeat "GPU ends the frame" || fail "gpubeat: the GPU's ends are uneven" "$(tail -3 "$d/gpubeat.txt")"
grep -Eq 'mean 27.8 a second, felt 19.[0-9], 100 % of neighbours' "$d/gpubeat.txt" || fail "the mean hides it, felt does not" "$(sed -n 2p "$d/gpubeat.txt")"
python3 "$here/ringtrace-frames.py" "$d/copylate.rtr.zst" --line 101 > "$d/line.txt"
[ "$(grep -c 'GPU .* ENDS (heard' "$d/line.txt")" = 20 ] && [ "$(grep -c 'copy ENDS' "$d/line.txt")" = 10 ] || fail "time line of ten frames" "$(cat "$d/line.txt")"
python3 "$here/tests/make_typed_trace.py" "$d/other.rtr.zst"
rc=0; python3 "$here/ringtrace-frames.py" "$d/other.rtr.zst" > "$d/other.txt" || rc=$?
[ $rc = 3 ] && grep -q "CANNOT READ: no frame_present" "$d/other.txt" || fail "a file without the events exits 3" "$rc $(cat "$d/other.txt")"
# --whole: 400 presents of 1000 are too few; the same file is cut when the log goes on; no file is no recording
printf 'x \033[3mframe\033[0m\033[2m=\033[0m2000 ms=3\n' > "$d/log"
rc=0; python3 "$here/ringtrace-frames.py" "$d/even.rtr.zst" --whole "$d/log" > "$d/w.txt" || rc=$?
[ $rc = 1 ] && grep -q '400 presents, 1000 needed; ends at frame 400, the log at 2000' "$d/w.txt" || fail "--whole refuses" "$rc $(cat "$d/w.txt")"
rc=0; python3 "$here/ringtrace-frames.py" "$d/none" --whole "$d/log" > "$d/w.txt" || rc=$?; [ $rc = 1 ] || fail "--whole without a file" "$rc"
echo "ringtrace-frames: PASS"
