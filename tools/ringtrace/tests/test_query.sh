#!/usr/bin/env bash
# ringtrace-query.py on a synthetic typed-event trace: decode by schema, --where, --box, --group/--agg, --describe, NaN.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
base="${MPK_TEST_DIR:-$here/../../target/mpk-test}"; d="$base/rt-query-$$"; mkdir -p "$d"
py=python3; command -v zstd >/dev/null || [ -x /opt/homebrew/bin/zstd ] || { echo "skip: zstd not installed"; exit 0; }
$py -c 'import numpy' 2>/dev/null || { echo "skip: numpy not installed"; exit 0; }
$py "$here/tests/make_typed_trace.py" "$d/t.rtr.zst"
q=($py "$here/ringtrace-query.py" "$d/t.rtr.zst")
fail() { echo "FAIL $1"; shift; printf '%s\n' "$@"; exit 1; }

out=$("${q[@]}" --describe)
grep -q "id=0x1400 name=lookup_call events=10 incomplete=1 fields=obj:u32,x:f32,y:f32,z:f32,ret:u32,caller:addr,frame:u64" <<<"$out" || fail describe "$out"

out=$("${q[@]}" -e lookup_call -w 'ret==0' --box 10,10,10:20,20,20 --group caller 2>/dev/null)
[ "$out" = $'caller\tcount\n0x40001000\t4\n0x40002000\t2' ] || fail "box+where+group" "$out"

out=$("${q[@]}" -w 'ret==0' --box 10,10,10:20,20,20 --group caller --agg min:z,max:x --csv 2>/dev/null)
[ "$(sed -n 2p <<<"$out")" = "0x40001000,4,10,19" ] || fail "agg csv" "$out"

out=$("${q[@]}" -e 0x1400 -w 'z==nan' --fields obj,caller,_frame 2>/dev/null)
[ "$out" = $'obj\tcaller\t_frame\n10\t0x40002000\t2' ] || fail "nan + implicit frame" "$out"

out=$("${q[@]}" -e lookup_call --fields obj,_frame --limit 6 2>/dev/null | tail -n +2 | tr '\t\n' '  ')
[ "$out" = "1 1 2 1 3 1 4 1 5 1 6 2 " ] || fail "time order + frame" "$out"

out=$("${q[@]}" -e nope 2>&1 || true)
grep -q "no event 'nope'; have: lookup_call (0x1400)" <<<"$out" || fail "unknown event message" "$out"
out=$("${q[@]}" -e lookup_call --after lookup_call:3 --fields obj 2>/dev/null | tail -n +2 | head -3 | tr '\n' ' ')
[ "$out" = "3 4 5 " ] || fail "--after K-th record" "$out"
rc=0; out=$("${q[@]}" -e lookup_call --after 0x7777 2>&1) || rc=$?
[ $rc = 4 ] && grep -q "window start #1 missing: VOID" <<<"$out" || fail "--after absent -> exit 4" "$rc $out"
n=$("${q[@]}" -e lookup_call --after lookup_call --window-s 0 --fields obj 2>/dev/null | tail -n +2 | wc -l | tr -d ' ')
[ "$n" = 1 ] || fail "--window-s 0 keeps only the start" "$n"
# --per against numbers counted by hand from make_typed_trace.py: 2 FRAME marks in the whole file, 6 calls from A, 4 from B.
# per_ok TOOL: the same file, the whole run, a window that starts at the first mark and one that ends before the second.
per_ok() {
  local t=($py "$1" "$d/t.rtr.zst" -e lookup_call --group caller --agg sum:obj,max:obj --per 0x2) got
  got=$("${t[@]}" 2>/dev/null | tail -n +2 | tr '\t\n' '  ')
  [ "$got" = "0x40001000 3 13 9 0x40002000 2 14.5 10 " ] || { echo "whole run: $got"; return 1; }
  got=$("${t[@]}" --after 0x2 2>/dev/null | tail -n +2 | tr '\t\n' '  ')
  [ "$got" = "0x40002000 1.5 12 10 0x40001000 1 8 9 " ] || { echo "from the first mark: $got"; return 1; }
  got=$("${t[@]}" --after 0x2 --window-s 0.00000004 2>/dev/null | tail -n +2 | sort | tr '\t\n' '  ')
  [ "$got" = "0x40001000 2 16 9 0x40002000 2 14 8 " ] || { echo "window with one mark: $got"; return 1; }
}
out=$(per_ok "$here/ringtrace-query.py") || fail "--per divides count and sum by the marks of the window, not max" "$out"
# the check itself: a tool that counts one mark too many, or the marks of the whole file, must fail it
sed 's/^\( *\)print("# per %s: divided by %d"/\1per += 1\n&/' "$here/ringtrace-query.py" > "$d/one-more.py"
sed 's/(in_window & (r\["id"\]/((r["id"]/' "$here/ringtrace-query.py" > "$d/no-window.py"
for bad in one-more no-window; do
  cmp -s "$d/$bad.py" "$here/ringtrace-query.py" && fail "--per control: the fault $bad was not injected"
  per_ok "$d/$bad.py" >/dev/null && fail "--per control: a wrong count ($bad) passes the check"
done
rc=0; out=$("${q[@]}" -e lookup_call --group caller --per 0x7777 2>&1) || rc=$?
[ $rc = 4 ] && grep -q VOID <<<"$out" || fail "--per absent -> exit 4" "$rc $out"
if "${q[@]}" -e lookup_call --per 0x2 >/dev/null 2>&1; then fail "--per without --group is refused"; fi
out=$("${q[@]}" -e lookup_call --group obj --hex obj --where 'obj==10' 2>/dev/null | tail -n 1 | cut -f1)
[ "$out" = 0xa ] || fail "--hex on a group key" "$out"
out=$("${q[@]}" -e lookup_call --hex obj --fields obj --where 'obj==10' 2>/dev/null | tail -1)
[ "$out" = 0xa ] || fail "--hex" "$out"
if "${q[@]}" -e lookup_call --hex x --limit 1 >/dev/null 2>&1; then fail "--hex on a float is refused"; fi
# a file that is cut, is no trace, or is not there: exit 3 and one line, no Python traceback
head -c $(( $(wc -c < "$d/t.rtr.zst") / 2 )) "$d/t.rtr.zst" > "$d/cut.rtr.zst"; echo text > "$d/text.rtr.zst"
for f in cut text none; do for t in ringtrace-query.py ringtrace-read.py; do
  rc=0; out=$($py "$here/$t" "$d/$f.rtr.zst" 2>&1) || rc=$?
  [ $rc = 3 ] && grep -q "cannot read .*$f.rtr.zst" <<<"$out" && ! grep -q Traceback <<<"$out" || fail "$t on a bad file ($f) -> exit 3" "$rc $out"
done; done
echo "PASS ringtrace-query (describe, where, box, group, agg, nan, frame, csv, after/window, per, hex)"
mv "$d" "$base/discard-rt-query-$$" 2>/dev/null || true
