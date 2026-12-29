#!/bin/bash
# labfarm selftest: simulates a farm with localhost and directories. Machines "a" and "c" use the local transport; machine "b"
# uses the ssh transport through a shim that runs the command locally, so the ssh and rsync-over-ssh code paths are exercised.
# Needs: python3, rsync, perl, git. Work dir: $MPK_MPK_TEST_DIR or scratch/selftest-<pid> in this directory (git-ignored).
# Usage: test/selftest.sh [name-filter]   (filters: inventory runkit run timing pipeline ci coord config incremental)
ROOT=$(cd "$(dirname "$0")/.." && pwd); L=$ROOT/bin/labfarm
T=${MPK_MPK_TEST_DIR:-$ROOT/scratch/selftest-$$}; mkdir -p "$T"/{a,b,c,src}
export MPK_HOME=$T/home MPK_CONFIG=$T/metalportkit.toml MPK_LABFARM_SSH_BIN=$T/fakessh MPK_RUNKIT_HOME=$T/home/runkit; unset MPK_RUNKIT_CONFIG
RK=$(cd "$ROOT/../runkit/bin" && pwd)/runkit-timing
mkdir -p "$MPK_HOME/labfarm" "$T/tm"
pass=0; fail=0; only=${1:-}
ok() { if [ "$2" = 0 ]; then pass=$((pass + 1)); echo "ok   $1"; else fail=$((fail + 1)); echo "FAIL $1"; fi; }
want() { [ -z "$only" ] || [[ $1 == *$only* ]]; }
eq() { [ "$2" = "$3" ]; ok "$1 (got '$2', want '$3')" $?; }
rc() { "$@" >/dev/null 2>&1; echo $?; }

cat > "$T/fakessh" <<'SH'
#!/bin/sh
while :; do case "$1" in -o|-l|-p|-i) shift 2;; -*) shift;; *) break;; esac; done
shift   # the host name
exec sh -c "$*"
SH
chmod +x "$T/fakessh"
cat > "$T/metalportkit.toml" <<EOF
[labfarm.machines.a]
transport = "local"
roles = ["timing", "build"]
allow = ["timing", "build"]
root = "$T/a"
runkit_bin = "$RK"
timing_dir = "$T/tm/a"
cores = 8
disk_floor_gb = 1
slots = 1
jobs_env = ["CARGO_BUILD_JOBS"]
jobs_by_free_mem = [[60, 10], [40, 6], [0, 4]]
max_jobs = 10
[labfarm.machines.b]
host = "fake-b"
roles = ["build", "test"]
allow = ["build", "test"]
deny = ["timing"]
root = "$T/b"
runkit_bin = "$RK"
timing_dir = "$T/tm/b"
slots = 2
nice = 19
max_jobs = 4
jobs_by_free_mem = [[60, 4], [0, 2]]
[labfarm.machines.c]
transport = "local"
roles = ["cpu"]
allow = ["translate"]
root = "$T/c"
[labfarm.sync]
exclude = [".git/", "target/"]
EOF

# ---------------------------------------------------------------- inventory
if want inventory; then
  eq "hosts lists 3 machines" "$($L hosts | wc -l | tr -d ' ')" 3
  eq "can: allowed" "$(rc $L can a build)" 0
  eq "can: not in allow list" "$(rc $L can c build)" 1
  eq "can: denied" "$(rc $L can b timing)" 1
  $L status > "$T/status.out"; eq "status: 3 machines up" "$(grep -c ' up ' "$T/status.out")" 3
  MPK_LABFARM_TEST_DISK_GB=0 $L status | grep -q BELOW-DISK-FLOOR; ok "status flags a machine below its disk floor" $?
  eq "pick translate -> c" "$($L pick translate)" c
  eq "pick build -> a (first in priority order)" "$($L pick build)" a
  eq "pick with role test -> b" "$($L pick build --role test)" b
  eq "pick: nobody allows 'nothing'" "$(rc $L pick nothing)" 1
fi

# ---------------------------------------------------------------- runkit on a machine by its name
if want runkit; then
  sed -e 's/^\[labfarm.machines.c\]/runkit_env = { MPK_RUNKIT_HOME = "'"${T//\//\\/}"'\/rkhome-b" }\n&/' "$T/metalportkit.toml" > "$T/rk.toml"
  LR="env MPK_CONFIG=$T/rk.toml $L runkit"
  $LR b -- queue --json | grep -q '"registry": "'"$T/rkhome-b/jobs"; ok "runkit over ssh: reads the registry set in runkit_env" $?
  id=$($LR b --kind build --cwd "$T/src" -- start --json --class check --name "two words" -- sh -c 'echo "a  b"; pwd; exit 3' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  out=$($LR b -- job "$id" --json --wait 20)
  echo "$out" | grep -q '"exit_code": 3' && echo "$out" | grep -q '"a  b"' && echo "$out" | grep -q '/src"'; ok "runkit over ssh: a job keeps its quoting, directory and exit code" $?
  eq "runkit: a kind the machine denies -> 78" "$(rc $LR b --kind timing -- start --class measured -- true)" 78
  eq "runkit: no other command passes" "$(rc $LR b -- wait x)" 78
  eq "runkit: an unknown machine is refused" "$(rc $LR nowhere -- queue)" "$(rc $L can nowhere build)"
  $L claims list --json >/dev/null; ok "claims list --json" $?
fi

# ---------------------------------------------------------------- run: sync, jobs by memory, locks
if want run; then
  mkdir -p "$T/src/wt/target" "$T/src/wt/sub"; echo hello > "$T/src/wt/f.txt"; echo big > "$T/src/wt/target/skip.bin"; echo x > "$T/src/wt/sub/g"
  out=$(MPK_LABFARM_TEST_FREEPCT=70 $L run a --src "$T/src/wt" -- sh -c 'cat f.txt; echo jobs=$MPK_LABFARM_JOBS cargo=$CARGO_BUILD_JOBS; pwd' 2>/dev/null)
  eq "run local: file synced and jobs=10 at 70% free" "$(echo "$out" | sed -n '1,2p' | tr '\n' ' ')" "hello jobs=10 cargo=10 "
  [ -f "$T/a/src/wt/f.txt" ] && [ ! -e "$T/a/src/wt/target" ]; ok "run: excluded dir not synced" $?
  eq "jobs at 45% free" "$(MPK_LABFARM_TEST_FREEPCT=45 $L run a -- sh -c 'echo $MPK_LABFARM_JOBS' 2>/dev/null)" 6
  eq "jobs at 10% free" "$(MPK_LABFARM_TEST_FREEPCT=10 $L run a -- sh -c 'echo $MPK_LABFARM_JOBS' 2>/dev/null)" 4
  eq "jobs on b capped by max_jobs" "$(MPK_LABFARM_TEST_FREEPCT=90 $L run b -- sh -c 'echo $MPK_LABFARM_JOBS' 2>/dev/null)" 4
  mv "$T/src/wt/sub/g" "$T/src/gone"; $L run a --src "$T/src/wt" -- true 2>/dev/null
  [ ! -e "$T/a/src/wt/sub/g" ]; ok "run: a file removed in the source is removed on the machine (--delete)" $?
  # ssh transport (through the shim)
  out=$($L run b --src "$T/src/wt" -- sh -c 'cat f.txt; echo m=$MPK_LABFARM_MACHINE' 2>/dev/null)
  eq "run over ssh+rsync shim" "$(echo "$out" | tr '\n' ' ')" "hello m=b "
  $L run b --src "$T/src/wt" --pull 'f.txt:'"$T"'/pulled' -- true 2>/dev/null; eq "pull fetches a result" "$(cat "$T/pulled/f.txt" 2>/dev/null)" hello
  eq "exit code passes through" "$(rc $L run a -- sh -c 'exit 7')" 7
  eq "kind not allowed -> 78" "$(rc $L run c -- true)" 78
  eq "disk floor -> 78" "$(MPK_LABFARM_TEST_DISK_GB=0 rc $L run a -- true)" 78
  # one slot on a: two jobs never overlap, the second waits
  rm -f "$T/order"
  ( $L run a -- sh -c 'echo a1 >> '"$T"'/order; sleep 2; echo a2 >> '"$T"'/order' 2>/dev/null ) & sleep 0.7
  ( $L run a --poll 1 -- sh -c 'echo b1 >> '"$T"'/order; echo b2 >> '"$T"'/order' 2>/dev/null ) & wait
  eq "slot lock serialises jobs on a machine" "$(tr '\n' ' ' < "$T/order")" "a1 a2 b1 b2 "
  # two slots on b run in parallel
  s=$(date +%s); ( $L run b -- sleep 2 2>/dev/null ) & ( $L run b -- sleep 2 2>/dev/null ) & wait; e=$(( $(date +%s) - s ))
  [ $e -le 4 ]; ok "two slots run in parallel (${e}s for two 2 s jobs)" $?
  # a dead holder's lock is taken over
  mkdir -p "$T/a/.labfarm/locks/slot0"; echo 999999 > "$T/a/.labfarm/locks/slot0/pid"
  eq "stale slot lock (dead pid) is reclaimed" "$($L run a --wait 5 -- echo ok 2>/dev/null)" ok
  # the wrapper killed with SIGKILL: its job still runs, so the slot is not free, neither for the next job nor in the report
  ( $L run a -- sh -c 'echo $$ > '"$T"'/kj; exec sleep 6' >/dev/null 2>&1 & ); for _ in $(seq 50); do [ -s "$T/kj" ] && break; sleep 0.1; done
  kill -9 "$(cat "$T/a/.labfarm/locks/slot0/pid")"; sleep 0.3
  kill -0 "$(cat "$T/kj")" 2>/dev/null; ok "killed wrapper: its job goes on (the case is a real one)" $?
  eq "killed wrapper: the slot stays taken while the job runs" "$(rc $L run a --wait 1 --poll 1 -- true)" 75
  case "$($L status 2>/dev/null | grep '^a ')" in *slots_busy=1/1*) r=0;; *) r=1;; esac; ok "killed wrapper: the report counts the slot" $r
  eq "killed wrapper: the slot is free when the job has ended" "$($L run a --wait 15 --poll 1 -- echo ok 2>/dev/null)" ok
  # a wrapper told to end, with a job that does not listen
  rm -f "$T/kj"; ( $L run a -- sh -c 'trap "" TERM; echo $$ > '"$T"'/kj; sleep 3; sleep 3' >/dev/null 2>&1 & ); for _ in $(seq 50); do [ -s "$T/kj" ] && break; sleep 0.1; done
  kill -TERM "$(cat "$T/a/.labfarm/locks/slot0/pid")"; sleep 0.5
  eq "ended wrapper: the slot stays taken while its job runs" "$(rc $L run a --wait 1 --poll 1 -- true)" 75
  eq "ended wrapper: the slot comes back" "$($L run a --wait 15 --poll 1 -- echo ok 2>/dev/null)" ok
  eq "wait limit -> 75 when the slot is held" "$( ( $L run a -- sleep 3 >/dev/null 2>&1 & sleep 0.8; $L run a --wait 1 --poll 1 -- true >/dev/null 2>&1; echo $?; wait ) | tail -1)" 75
fi

# ---------------------------------------------------------------- timing run (runkit-timing) and pause/resume across machines
if want timing; then
  # a program with a name of its own. A copy of /bin/sleep, signed again, is killed by macOS 15 as it starts (it is arm64e): so a small one is
  # compiled, and the copy serves only where there is no compiler
  printf '#include <stdlib.h>\n#include <unistd.h>\nint main(int n, char **a) { sleep(n > 1 ? atoi(a[1]) : 1); return 0; }\n' > "$T/lf_sleeper.c"
  cc -o "$T/lf_sleeper" "$T/lf_sleeper.c" >/dev/null 2>&1 || { cp /bin/sleep "$T/lf_sleeper"; command -v codesign >/dev/null 2>&1 && codesign --force -s - "$T/lf_sleeper" >/dev/null 2>&1; }
  TA="env MPK_RUNKIT_TIMING_DIR=$T/tm/a"; TB="env MPK_RUNKIT_TIMING_DIR=$T/tm/b"
  # a registered job (own process group) on a and on b, started before the timing run
  ( $L run a -- sh -c 'sleep 20; echo a-done > '"$T"'/a-job.out' >/dev/null 2>&1 ) &
  ( $L run b -- sh -c 'sleep 20; echo b-done > '"$T"'/b-job.out' >/dev/null 2>&1 ) &
  # an unregistered matching process that is NOT a group leader: only that process may be stopped, never the test's group
  # (ended by the test below, not by its time)
  "$T/lf_sleeper" 900 & loose=$!
  sleep 1.5
  kill -0 $loose 2>/dev/null; ok "the loose process of this test runs" $?
  # held until the checks are done, not for a fixed time: on a slow machine they take longer
  ( $TA $RK hold --label measured -- sh -c 'while [ ! -e '"$T"'/release ]; do sleep 0.2; done' ) & holder=$!
  sleep 1
  $L status | grep '^a ' | grep -q TIMING-RUN; ok "labfarm status shows the timing run on a" $?
  eq "runkit-timing status: held (exit 1)" "$(rc $TA $RK status)" 1
  eq "second hold times out -> 75" "$(rc $TA $RK hold --wait 1 -- true)" 75
  eq "labfarm run waits for the timing run, gives up with 75" "$(rc $L run a --wait 1 --poll 1 -- true)" 75
  eq "labfarm pick skips the machine under a timing run" "$($L pick build)" b
  $TA $RK guard --once --pause-re '^lf_sleeper$' --hook-hold "$L pause b" > "$T/guard1.out"
  st=$(ps -o state= -p $loose | tr -d ' ' | cut -c1); eq "guard stopped the loose matching process (SIGSTOP)" "$st" T
  eq "guard + hook stopped both registered job groups (a local, b through labfarm pause)" "$(pgrep -f '^sleep 20$' | while read p; do ps -o state= -p $p; done | grep -c T)" 2
  eq "the test's own group was not stopped" "$(ps -o state= -p $$ | cut -c1 | tr -d ' ' | grep -c T)" 0
  touch "$T/release"; wait $holder
  $TA $RK guard --once --pause-re '^lf_sleeper$' --hook-free "$L resume b" > "$T/guard2.out"
  st=$(ps -o state= -p $loose | tr -d ' ' | cut -c1); [ "$st" != T ]; ok "guard resumed the process once the timing lock was free" $?
  grep -q STOP "$T/tm/a/events.tsv" && grep -q CONT "$T/tm/a/events.tsv" && grep -q CONT "$T/tm/b/events.tsv"; ok "events logs have STOP and CONT rows (a and b)" $?
  head -1 "$T/tm/a/events.tsv" | grep -q '^# runkit.timing-events 1'; ok "events file carries its format line" $?
  kill $loose 2>/dev/null; wait
  [ -f "$T/a-job.out" ] && [ -f "$T/b-job.out" ]; ok "paused jobs finished after the resume" $?
  eq "timing lock is free again" "$(rc $TA $RK status)" 0
  $TA $RK hold -- sh -c 'exit 9'; eq "hold passes the command's exit code" $? 9
  $TA $RK job -- sh -c 'kill -TERM $$'; eq "job reports death by signal as 128+N" $? 143
fi

# ---------------------------------------------------------------- pipeline
if want pipeline; then
  cat > "$T/pipe.toml" <<EOF
order = ["one", "two", "three"]
[pipeline]
name = "demo"
[stage.one]
host = "local"
cmd = "echo one-{tag} >> $T/pipe.count"
[stage.two]
host = "b"
cmd = "test -f $T/pipe.allow && echo two >> $T/pipe.count"
[stage.three]
host = "c"
kind = "translate"
cmd = "echo three >> $T/pipe.count"
EOF
  rm -f "$T/pipe.count" "$T/pipe.allow"
  eq "pipeline fails at stage two" "$(rc $L pipeline run "$T/pipe.toml" --set tag=1)" 1
  $L pipeline status "$T/pipe.toml" | tr '\n' ' ' | grep -q 'one *done.*two *pending.*three *pending'; ok "status: one done, two pending" $?
  touch "$T/pipe.allow"
  eq "resume runs two and three only" "$($L pipeline run "$T/pipe.toml" --set tag=1 >/dev/null 2>&1; tr '\n' ' ' < "$T/pipe.count")" "one-1 two three "
  $L pipeline run "$T/pipe.toml" --set tag=1 >/dev/null 2>&1; eq "complete pipeline reruns nothing" "$(wc -l < "$T/pipe.count" | tr -d ' ')" 3
  $L pipeline run "$T/pipe.toml" --set tag=2 >/dev/null 2>&1
  eq "changed variable invalidates the markers" "$(wc -l < "$T/pipe.count" | tr -d ' ')" 6
  $L pipeline reset "$T/pipe.toml" --stage three; $L pipeline run "$T/pipe.toml" --set tag=2 >/dev/null 2>&1
  eq "reset forgets stage three and later" "$(tail -1 "$T/pipe.count")" three
  eq "reset leaves earlier markers" "$(wc -l < "$T/pipe.count" | tr -d ' ')" 7
fi

# ---------------------------------------------------------------- CI
if want ci; then
  export GIT_AUTHOR_NAME=fxd0h GIT_AUTHOR_EMAIL=1788933+fxd0h@users.noreply.github.com GIT_COMMITTER_NAME=fxd0h GIT_COMMITTER_EMAIL=1788933+fxd0h@users.noreply.github.com
  O=$T/origin.git; git init -q --bare -b main "$O"; git clone -q "$O" "$T/work" 2>/dev/null
  ( cd "$T/work" && echo 1 > f && git add f && git commit -q -m one && git push -q origin main && git checkout -q -b train1 && echo 2 > f && GIT_COMMITTER_DATE="2030-01-01T00:00:00" git commit -q -am two && git push -q origin train1 )
  git clone -q "$O" "$T/ci-src" 2>/dev/null
  cat >> "$T/metalportkit.toml" <<EOF
[labfarm.ci]
repo = "$T/ci-src"
branches = ["main", "train*"]
build_cmd = "echo \$MPK_LABFARM_SHA > \$MPK_LABFARM_ARTEFACT_DIR/sha"
key_cmd = "echo key-\$(git rev-parse --short=4 HEAD)"
artefacts = "$T/artefacts"
discard = "$T/discard"
keep = 1
protect_file = "$T/protect.tsv"
discard_days = 2
rotate_floor_gb = 0
fail_floor_gb = 1
EOF
  printf 'key\nkey-protected\n' > "$T/protect.tsv"; mkdir -p "$T/artefacts/key-protected" "$T/artefacts/key-old1"; touch -t 202001010000 "$T/artefacts/key-protected" "$T/artefacts/key-old1"
  $L ci once > "$T/ci1.out" 2>&1; sha_t=$(git -C "$T/work" rev-parse train1)
  eq "ci builds the newest head by commit date first (train1)" "$(cat "$T"/artefacts/key-*/sha 2>/dev/null | head -1)" "$sha_t"
  [ -d "$T/discard/key-old1" ] && [ -d "$T/artefacts/key-protected" ]; ok "rotation moved the old key to discard and kept the protected one" $?
  $L ci once > /dev/null 2>&1; eq "second pass builds main; rotation (keep=1) moves the train key to discard (with key-old1)" "$(ls "$T/artefacts" | grep -c '^key-') $(ls "$T/discard" | grep -c '^key-')" "2 2"
  $L ci once > "$T/ci3.out" 2>&1; eq "third pass has nothing to do" "$(grep -c building "$T/ci3.out")" 0
  eq "ci log has 2 ok rows" "$($L ci status | grep -c 'ok')" 2
  touch -t 202001010000 "$T/discard/key-old1"; $L ci rotate >/dev/null; [ ! -e "$T/discard/key-old1" ]; ok "discard older than discard_days is deleted" $?
  ( cd "$T/work" && git checkout -q main && echo 3 > f && git commit -q -am three && git push -q origin main )
  MPK_LABFARM_TEST_DISK_GB=0.5 $L ci once >/dev/null 2>&1; $L ci status | tail -1 | grep -q skipped-disk; ok "below the fail floor a build is skipped and logged" $?
  # a changed work tree: git refuses the checkout, and the old commit must not be built under the new name
  echo mine > "$T/ci-src/f"; $L ci once > "$T/ci5.out" 2>&1; sha_m=$(git -C "$T/work" rev-parse main); ( cd "$T/work" && echo 4 > f && git commit -q -am four && git push -q origin main ); sha_n=$(git -C "$T/work" rev-parse main)
  $L ci once > "$T/ci6.out" 2>&1; row=$($L ci status | grep "$sha_n"); echo "$row" | grep -q '	fail	.*checkout'; ok "ci: a refused checkout is logged as fail ($row)" $?
  ! grep -rqs "$sha_n" "$T"/artefacts/key-*/sha; ok "ci: nothing is built after a refused checkout" $?
  git -C "$T/ci-src" checkout -q -f HEAD
  cp "$T/protect.tsv" "$T/protect.full"; : > "$T/protect.tsv"; mkdir -p "$T/artefacts/key-old2"; touch -t 202001010000 "$T/artefacts/key-old2"; before=$(ls "$T/artefacts" | wc -l)
  $L ci rotate >/dev/null; eq "empty protect file: nothing moves" "$(ls "$T/artefacts" | wc -l)" "$before"; cp "$T/protect.full" "$T/protect.tsv"
  mv "$T/protect.tsv" "$T/protect.gone"; before=$(ls "$T/artefacts" | wc -l); $L ci rotate >/dev/null; eq "unreadable protect file: nothing moves" "$(ls "$T/artefacts" | wc -l)" "$before"
fi

# ---------------------------------------------------------------- claims, batch, pending, idle
if want coord; then
  eq "claim take" "$(rc $L claims take --role r1 --resource a:lock --for 1h --note game)" 0
  eq "second role refused on an exclusive claim" "$(rc $L claims take --role r2 --resource a:lock)" 1
  eq "same role renews" "$(rc $L claims take --role r1 --resource a:lock --for 1h)" 0
  eq "claims who" "$($L claims who --resource a:lock | cut -f1)" r1
  $L claims take --role r1 --resource b:disk --shared >/dev/null; eq "shared claim joins a shared claim" "$(rc $L claims take --role r2 --resource b:disk --shared)" 0
  eq "exclusive refused against shared" "$(rc $L claims take --role r3 --resource b:disk)" 1
  eq "release by role+resource" "$(rc $L claims release --role r1 --resource a:lock)" 0
  eq "a free resource can be taken" "$(rc $L claims take --role r2 --resource a:lock --for 1s)" 0
  sleep 2; eq "expired claim no longer blocks" "$(rc $L claims take --role r3 --resource a:lock)" 0
  $L claims gc --archive; [ -f "$MPK_HOME/labfarm/claims.tsv.archive" ]; ok "gc archives finished claims" $?

  $L batch add m3 --ref br1 --switches 'APP_X=1' >/dev/null; $L batch add m4 --ref br2 --switches 'APP_X=1 APP_Y=1' >/dev/null
  eq "duplicate label refused" "$(rc $L batch add m3)" 1
  eq "seal takes both arms into the train" "$($L batch seal --train t31 | wc -l | tr -d ' ')" 2
  $L batch add m5 >/dev/null; eq "second seal for the same train refused (one batch per train)" "$(rc $L batch seal --train t31)" 1
  eq "next train can seal" "$(rc $L batch seal --train t32)" 0
  eq "switches of an arm" "$($L batch switches m4)" "APP_X=1 APP_Y=1"
  $L batch done m3; eq "done removes it from the list" "$($L batch list | grep -c m3)" 0

  export MPK_RUNKIT_HOME=$T/rk; mkdir -p "$MPK_RUNKIT_HOME"
  if [ -x "$ROOT/../runkit/bin/runkit-pending" ]; then
    $L pending add job1 "$T/job1.out" DONEMARK >/dev/null 2>&1; echo DONEMARK > "$T/job1.out"
    $L pending check 2>&1 | grep -q 'job1.*DONE'; ok "pending is delegated to runkit-pending" $?
  fi

  $L claims release --role r3 --resource a:lock >/dev/null; export MPK_LABFARM_TEST_LOAD=0; rm -f "$T/idle.out"
  $L tasks add role:cpu 'echo cpu-task'; $L tasks add '*' 'echo any-task'
  $L claims take --role r9 --resource b:session --for 1h >/dev/null
  $L idle --min-idle 0 --hook 'echo "$MPK_LABFARM_IDLE_HOST:$MPK_LABFARM_NEXT_TASK" >> '"$T"'/idle.out' >/dev/null
  eq "idle hook: a gets the first free task, c the role task, b is claimed" "$(sort "$T/idle.out" | tr '\n' ' ')" "a:echo any-task c:echo cpu-task "
  $L idle --min-idle 0 --hook 'echo again >> '"$T"'/idle.out' >/dev/null; eq "hook fires once per idle episode" "$(grep -c again "$T/idle.out")" 0
  MPK_LABFARM_TEST_LOAD=50 $L idle --min-idle 0 >/dev/null; MPK_LABFARM_TEST_LOAD=0 $L idle --min-idle 0 --hook 'echo back >> '"$T"'/idle.out' >/dev/null
  eq "busy then idle again fires again (a and c)" "$(grep -c back "$T/idle.out")" 2
  unset MPK_LABFARM_TEST_LOAD
fi

# ---------------------------------------------------------------- config parser
if want config; then
  PYTHONPATH=$ROOT/lib python3 - "$ROOT/labfarm.example.toml" "$T/metalportkit.toml" <<'PY'
import sys, labfarm_cfg as c
for f in sys.argv[1:]:
    t = open(f).read()
    sub = c.parse(t)
    assert "machines" in sub["labfarm"], f
    try:
        import tomllib
    except ImportError:
        print("subset parser only", f); continue
    assert c._c.parse_toml_subset(t) == tomllib.loads(t), f
want = {"t": {"e": {"A": "x, y = {1}", "n": 2, "l": [1, 2], "in": {"b": True}}, "empty": {}}}
t = '[t]\ne = { A = "x, y = {1}", n = 2, l = [1, 2], in = { b = true } }  # comment\nempty = {}\n'
assert c._c.parse_toml_subset(t) == want, c._c.parse_toml_subset(t)
for bad in ("[t]\ne = { a = 1\n", "[t]\ne = { a }\n"):
    try:
        c._c.parse_toml_subset(bad)
    except c._c.TomlSubsetError:
        continue
    raise SystemExit("read a broken inline table: %r" % bad)
print("parse ok")
PY
  ok "TOML subset parser agrees with tomllib on the example and the test config" $?
fi

# ---------------------------------------------------------------- incremental (compile only missing keys)
if want incremental; then
  I=$T/incr; mkdir -p $I; printf 'k1\nk2\nk3\nk4\n' > $I/need; : > $I/cache; : > $I/compiled
  INC="$L incremental --state $I/st --list-needed 'cat $I/need' --list-present 'cat $I/cache' --compile 'cat {missing} | tee -a $I/compiled >> $I/cache' --check 'sort -u $I/cache > $I/c.s; sort -u $I/need > $I/n.s; cmp -s $I/c.s $I/n.s'"
  o=$(eval "$INC" 2>&1); eq "cold: compiles all 4" "$(wc -l < $I/compiled | tr -d ' ')" 4
  echo "$o" | grep -q 'INCREMENTAL verdict=COMPILED needed=4 missing=4'; ok "cold verdict COMPILED" $?
  o=$(eval "$INC" 2>&1); eq "warm: compiles nothing" "$(wc -l < $I/compiled | tr -d ' ')" 4
  echo "$o" | grep -q 'SKIP compile (0 missing)'; ok "warm prints SKIP compile" $?
  echo k5 >> $I/need; eval "$INC" >/dev/null 2>&1; eq "one new key: compiles only it" "$(tail -1 $I/compiled)/$(wc -l < $I/compiled | tr -d ' ')" "k5/5"
  o=$(eval "$L incremental --state $I/st --covered true --list-needed false --list-present false --compile false" 2>&1)
  echo "$o" | grep -q 'INCREMENTAL verdict=SKIP reason=covered'; ok "covered: SKIP before listing" $?
  echo k6 >> $I/need; eq "a compile that leaves a key missing fails" "$(rc $L incremental --state $I/st --list-needed "cat $I/need" --list-present "cat $I/cache" --compile true)" 1
  eq "list-present failing fails closed" "$(rc $L incremental --state $I/st --list-needed "cat $I/need" --list-present false --compile true)" 1
fi

DECLARED=100   # a full run executes exactly this many checks
if [ -z "$only" ] && [ $((pass + fail)) -ne $DECLARED ]; then echo "FAIL declared count: ran $((pass + fail)), declared $DECLARED"; fail=$((fail + 1)); fi
echo "labfarm selftest: $pass passed, $fail failed (work dir $T)"
[ $fail = 0 ]
