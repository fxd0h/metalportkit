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
all=$("${q[@]}" -e lookup_call --group caller --agg sum:obj,max:obj 2>/dev/null | sed -n 2p)
frames=$("${q[@]}" -e lookup_call --group caller --per 0x2 2>&1 >/dev/null | sed -n 's/^# per 0x2: divided by //p')
[ "${frames:-0}" -gt 1 ] || fail "--per counts the marks" "$frames"
out=$("${q[@]}" -e lookup_call --group caller --agg sum:obj,max:obj --per 0x2 2>/dev/null | sed -n 2p)
want=$(awk -v n="$frames" 'BEGIN{OFS="\t"}{print $1, sprintf("%.9g",$2/n), sprintf("%.9g",$3/n), $4}' <<<"$all")
[ "$out" = "$want" ] || fail "--per divides count and sum, not max" "$out" "$want"
rc=0; out=$("${q[@]}" -e lookup_call --group caller --per 0x7777 2>&1) || rc=$?
[ $rc = 4 ] && grep -q VOID <<<"$out" || fail "--per absent -> exit 4" "$rc $out"
out=$("${q[@]}" -e lookup_call --hex obj --fields obj --where 'obj==10' 2>/dev/null | tail -1)
[ "$out" = 0xa ] || fail "--hex" "$out"
if "${q[@]}" -e lookup_call --hex x --limit 1 >/dev/null 2>&1; then fail "--hex on a float is refused"; fi
echo "PASS ringtrace-query (describe, where, box, group, agg, nan, frame, csv, after/window, per, hex)"
mv "$d" "$base/discard-rt-query-$$" 2>/dev/null || true
