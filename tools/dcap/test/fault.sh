#!/bin/sh
# A REAL GPU fault: a kernel that reads an address no buffer holds, through dcap-replay.  tools/dcap/test/fault.sh WORK_DIR
# It can restart the GPU of the whole machine: run it ALONE, never beside another job. WORK_DIR: one that run.sh has filled.
# Passes when the run ends red with no result, and a sound run after it is green.
work="$1"; [ -d "$work/bundles/direct-2" ] || { echo "usage: $0 WORK_DIR (of run.sh)" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd); R="$work/bin/dcap-replay"; unset DCAP_GPU_LOG_COMMAND; fail=0
[ -e "$work/fault.json" ] && mv "$work/fault.json" "$work/fault.json.old.$$"
"$R" "$work/bundles/direct-2" --msl "$here/unmapped-read.metal" --entry unmapped_read --json "$work/fault.json" > "$work/fault.out" 2> "$work/fault.err"; rc=$?
cat "$work/fault.err"
if [ $rc = 4 ] && [ ! -s "$work/fault.out" ] && [ ! -e "$work/fault.json" ]; then echo "PASS a read of an unmapped address: exit 4, no result"; else echo "FAIL a read of an unmapped address: exit $rc, output $(wc -c < "$work/fault.out") bytes"; fail=1; fi
grep -q 'end mark 0' "$work/fault.err" && echo "INFO the end mark saw it" || echo "INFO only the kernel log saw it"
sleep 5; "$R" "$work/bundles/direct-2" > /dev/null 2> "$work/after.err"; rc=$?
[ $rc = 0 ] && echo "PASS a sound run after it" || { echo "FAIL a sound run after it: exit $rc"; cat "$work/after.err"; fail=1; }
exit $fail
