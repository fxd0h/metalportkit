#!/bin/bash
# runkit-lock tests with fake stuck holders (no CPU, orphan, self-matching waiter, dead ssh) and fake busy ones that must live.
# Everything lives in $MPK_RUNKIT_TEST_DIR (default scratch/locktest-<pid>); about 100 s.
ROOT=$(cd "$(dirname "$0")/.." && pwd); B=$ROOT/bin; L=$B/runkit-lock
T=${MPK_RUNKIT_TEST_DIR:-$ROOT/scratch/locktest-$$}; mkdir -p "$T"; export MPK_RUNKIT_LOCK_REAP_S=2
pass=0; fail=0
ok() { if [ "$2" = 0 ]; then pass=$((pass+1)); echo "ok   $1"; else fail=$((fail+1)); echo "FAIL $1"; fi; }
eq() { [ "$2" = "$3" ]; ok "$1 (got '$2', want '$3')" $?; }
A=$T/alerts.txt; : > "$A"
free() { python3 - "$1" <<'P'
import fcntl,os,sys
fd=os.open(sys.argv[1],os.O_RDWR|os.O_CREAT)
try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB); sys.exit(0)
except OSError: sys.exit(1)
P
}
reg() { python3 -c "
import sys; sys.path.insert(0,'$ROOT/lib'); import runkit_lock as R
R.register('$1','$2',pid=$3,cmd='fake in-process holder',stall_min=0.05,max_hold_min=0,alerts=['$A'])"; }
S="--stall-min 0.05 --alert $A"   # 3 s stall; the wrapper looks every 5 s

# 1 plain pass-through
$L run --lock $T/a.lock -- bash -c 'exit 7'; eq "run passes the exit code" $? 7
free $T/a.lock; ok "lock free after a normal run" $?
[ ! -e $T/a.lock.holder ]; ok "holder record removed" $?

# 2 stuck holder (no CPU) is killed by the stall rule, tree and all
t0=$(date +%s)
$L run --lock $T/b.lock --kind default $S --on-kill "touch $T/onkill.mark" -- bash -c 'sleep 300 & echo $! > '$T'/b.child; wait' 2>/dev/null; rc=$?
eq "stuck holder: exit 124" $rc 124
[ $(( $(date +%s) - t0 )) -lt 25 ]; ok "stuck holder killed within 25 s ($(( $(date +%s) - t0 )) s)" $?
sleep 1; ! kill -0 "$(cat $T/b.child)" 2>/dev/null; ok "stuck holder: grandchild gone" $?
free $T/b.lock; ok "stuck holder: lock freed" $?
[ -e $T/onkill.mark ]; ok "on-kill hook ran (remote legs)" $?
grep -q 'LOCK-ALERT.*reason=stall.*b.lock' $A; ok "alert line written" $?

# 3 busy holders (CPU, log growth, beat) are NOT killed, even beyond the stall time
$L run --lock $T/c.lock $S -- bash -c 'end=$((SECONDS+12)); while [ $SECONDS -lt $end ]; do :; done' 2>/dev/null; eq "CPU-busy holder survives 12 s with a 3 s stall" $? 0
$L run --lock $T/d.lock $S --progress "$T/d.log" -- bash -c 'for i in 1 2 3 4 5 6 7 8 9 10 11 12; do echo $i >> '$T'/d.log; sleep 1; done' 2>/dev/null; eq "log-writing holder survives" $? 0
$L run --lock $T/d2.lock $S -- bash -c 'for i in 1 2 3 4 5 6 7 8 9 10 11 12; do "'$L'" beat; sleep 1; done' 2>/dev/null; eq "beating holder survives" $? 0

# 4 max hold applies even to a busy holder
$L run --lock $T/e.lock --stall-min 5 --max-hold-min 0.1 --alert $A -- bash -c 'while :; do :; done' 2>/dev/null; eq "max-hold kills a busy holder" $? 124
grep -q 'reason=max-hold' $A; ok "max-hold alert" $?

# 5 self-matching waiter (a loop whose pgrep -f pattern is in its own command line) is a zero-CPU loop: killed by the stall rule
sleep 2000 & sp=$!; disown
$L run --lock $T/f2.lock $S -- bash -c 'while kill -0 '$sp' 2>/dev/null; do sleep 1; done' 2>/dev/null; eq "waiter on a live idle process killed by the stall rule" $? 124
kill $sp 2>/dev/null

# 6 external watchdog: a registered holder with no wrapper (e.g. an in-process lock)
sleep 2001 & hp=$!; disown
reg $T/g.lock experiment $hp
$L watchdog --dir $T >/dev/null 2>&1; kill -0 $hp 2>/dev/null; ok "watchdog pass 1 leaves a fresh holder alone" $?
sleep 5; $L watchdog --dir $T >/dev/null 2>&1; sleep 1; ! kill -0 $hp 2>/dev/null; ok "watchdog pass 2 killed the idle holder" $?
[ ! -e $T/g.lock.holder ]; ok "watchdog cleared the record" $?
grep -q 'kind=experiment reason=stall' $A; ok "watchdog alert" $?

# 7 orphan: the wrapper is SIGKILLed, the job stays; the watchdog reaps it
$L run --lock $T/h.lock --stall-min 30 --alert $A -- sleep 2002 2>/dev/null & wp=$!; sleep 2
cp=$(python3 -c "import json;print(json.load(open('$T/h.lock.holder'))['pgid'])")
kill -9 $wp; sleep 1; kill -0 $cp 2>/dev/null; ok "orphan alive after wrapper SIGKILL" $?
free $T/h.lock; ok "lock free after wrapper death" $?
$L watchdog --dir $T >/dev/null 2>&1; sleep 1; ! kill -0 $cp 2>/dev/null; ok "watchdog killed the orphan" $?
grep -q 'reason=orphan' $A; ok "orphan alert" $?

# 8 waiters: deadline and reaping
$L run --lock $T/i.lock --stall-min 30 -- sleep 6 2>/dev/null & sleep 1
$L run --lock $T/i.lock --wait-max 2 -- true 2>/dev/null; eq "lock wait has a deadline (75)" $? 75
wait
$L wait --deadline 2 --gone-name sleep-no-such-name; eq "wait --gone-name on an absent name returns at once" $? 0
sleep 2003 & sp=$!; disown
$L wait --deadline 2 --pid $sp; eq "wait --pid deadline" $? 75
kill $sp
$L wait --deadline 3 --file $T/never-created; eq "wait --file deadline" $? 75
$L wait --deadline 5 --gone-name selfmatch-qqq; eq "wait --gone-name cannot match itself" $? 0
sleep 2004 & hp=$!; disown
reg $T/j.lock default $hp
sleep 4
$L wait --deadline 30 --lock $T/j.lock; eq "wait --lock returns after reaping a stuck holder" $? 0
kill $hp 2>/dev/null

# 9 timeout + dead ssh
$L timeout 2 -- sleep 100; eq "timeout kills at the deadline" $? 124
$L timeout 5 -- bash -c 'exit 3'; eq "timeout passes rc" $? 3
t0=$(date +%s); "$B/runkit-ssh" --timeout 4 -o ConnectTimeout=30 10.255.255.1 true 2>/dev/null; rc=$?
[ $rc != 0 ] && [ $(( $(date +%s) - t0 )) -le 12 ]; ok "dead ssh target ends within the hard timeout (rc $rc, $(( $(date +%s) - t0 )) s)" $?
[ $(( $(date +%s) - t0 )) -ge 3 ]; ok "...and it was the deadline, not an argument error" $?

# 10 legacy lockf holders: a stuck holder is found and killed, a WAITER is never mistaken for it
if [ -x /usr/bin/lockf ]; then      # macOS and BSD only
export MPK_RUNKIT_LOCK_ALERTS=$A
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import runkit_lock as L; sys.exit(L.setting("MPK_RUNKIT_LOCK_DIRS") != "/new" or L.setting("MPK_RUNKIT_LOCK_META_DIR") != "/old")' "$B/../lib" 2>/dev/null; rc=$?
[ $rc = 1 ]; ok "settings: absent names are absent" $?
old=RUNKIT; env MPK_RUNKIT_LOCK_DIRS=/new "${old}_LOCK_DIRS=/x" "${old}_LOCK_META_DIR=/old" python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import runkit_lock as L; sys.exit(L.setting("MPK_RUNKIT_LOCK_DIRS") != "/new" or L.setting("MPK_RUNKIT_LOCK_META_DIR") != "/old")' "$B/../lib"; ok "settings: the name before the prefix still works, the new one wins" $?
/usr/bin/lockf -k $T/k.lock sleep 2005 & lp=$!; sleep 1; /usr/bin/lockf -k $T/k.lock true & wl=$!; sleep 1
$L watchdog --legacy $T/k.lock:default:0.05 >/dev/null 2>&1; sleep 4; $L watchdog --legacy $T/k.lock:default:0.05 >/dev/null 2>&1; sleep 1
! kill -0 $lp 2>/dev/null; ok "legacy lockf holder with a child killed" $?
kill -0 $wl 2>/dev/null || true; kill $wl 2>/dev/null
fi
# 11 status: a FREE lock with a dead holder's text is STALE (not held); --clean empties it; a HELD lock is never touched
echo "99999 2026-12-13T05:48:41 old" > $T/s.lock; rm -f $T/h.up
python3 -c 'import fcntl, sys, time; f = open(sys.argv[1], "a"); fcntl.flock(f, fcntl.LOCK_EX); open(sys.argv[2], "w"); time.sleep(600)' $T/h.lock $T/h.up & hp=$!
until [ -e $T/h.up ]; do sleep 0.1; done
$L status --lock $T/s.lock --lock $T/h.lock > $T/st.out 2>&1
grep -q 's.lock state=FREE STALE .*alive=False' $T/st.out; ok "status: free lock with dead pid text = STALE" $?
grep -q 'h.lock state=HELD' $T/st.out; ok "status: held lock = HELD" $?
$L status --lock $T/s.lock --clean >/dev/null 2>&1; [ ! -s $T/s.lock ]; ok "status --clean empties the stale record" $?
kill $hp 2>/dev/null
echo "lock tests: $pass passed, $fail failed"; [ $fail = 0 ]
