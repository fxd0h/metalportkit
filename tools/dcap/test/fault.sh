#!/bin/sh
# A REAL GPU fault (not-resident.m) must be reported as a restart, and the same copy done right must not.  tools/dcap/test/fault.sh WORK_DIR
# It restarts the GPU of the whole machine: run it ALONE, never beside another job.
work="$1"; [ -n "$work" ] || { echo "usage: $0 WORK_DIR" >&2; exit 2; }
mkdir -p "$work"; here=$(cd "$(dirname "$0")" && pwd); unset DCAP_GPU_LOG_COMMAND; fail=0
/usr/bin/clang -arch arm64 -mmacosx-version-min=26.0 -O2 -fobjc-arc -Wall -Wno-unused-function -DDCAP_RUNKIT_LIB="\"$(cd "$here/../../runkit/lib" && pwd)\"" \
  "$here/not-resident.m" -o "$work/not-resident" -framework Metal -framework Foundation || exit 2
run() { "$work/not-resident" $1 2> "$work/fault$1.err"; rc=$?; cat "$work/fault$1.err"; [ $rc = "$2" ] && echo "PASS $3: exit $rc" || { echo "FAIL $3: exit $rc, wanted $2"; fail=1; }; }
run sound 0 "texture resident, no restart"
run "" 4 "texture not resident, the restart is reported"
sleep 5
run sound 0 "a sound run after it"
exit $fail
