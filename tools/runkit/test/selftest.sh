#!/bin/bash
# runkit selftest: exercises every tool against synthetic data. No network, no global state: everything lives in
# $MPK_RUNKIT_TEST_DIR (default scratch/selftest-<pid> inside this repo, git-ignored). It waits for timeouts; a full run
# starts its blocks side by side and takes about a minute.
# Usage: test/selftest.sh [name-filter]      (a filter runs the matching blocks one after another)
ROOT=$(cd "$(dirname "$0")/.." && pwd); B=$ROOT/bin; LF=$(cd "$ROOT/../labfarm/bin" && pwd)/labfarm
T=${MPK_RUNKIT_TEST_DIR:-$ROOT/scratch/selftest-$$}; mkdir -p "$T"
source "$ROOT/test/looks.sh"
export MPK_RUNKIT_HOME=$T/home MPK_HOME=$T/mpkhome MPK_LIB=$ROOT/../lib; mkdir -p "$MPK_RUNKIT_HOME" "$MPK_HOME"; unset MPK_RUNKIT_CONFIG MPK_CONFIG MPK_RUNKIT_JOB_KIND
export MPK_RUNKIT_GPULOG=0    # the kernel log takes over a second a job; the part `gpulog` turns it on, with a recorded log
pass=0; fail=0; only=${1:-}
# a job that runs until the file "$0" is there; for blocks of every part
hold='for i in $(seq 9000); do [ -e "$0" ] && exit 0; sleep 0.1; done; exit 1'    # runkit-lint: ok (waits for a file, with an end)
ok() { # ok NAME CONDITION-EXIT-STATUS
  if [ "$2" = 0 ]; then pass=$((pass + 1)); echo "ok   $1"; else fail=$((fail + 1)); echo "FAIL $1"; fi
}
PART=${MPK_RUNKIT_SELFTEST_PART:-}     # set by the parallel run below: exactly this block
want() { if [ -n "$PART" ]; then [ "$1" = "$PART" ]; else [ -z "$only" ] || [[ $1 == *$only* ]]; fi; }
SCHED_PARTS="sched-plan sched-race sched-dead sched-foreign sched-misc sched-guard sched-peaks sched-still sched-room sched-idle"

# ---------------------------------------------------------------- a full run: every block is a process of its own, several at a time
# Each part has its own work directory and state. MPK_RUNKIT_SELFTEST_JOBS: how many at once (default: half the cores, 3 to 10).
if [ -z "$only$PART" ]; then
  parts="$(sed -n 's/^if want \([a-z0-9]*\); then.*/\1/p' "$0") lint $SCHED_PARTS"; t0=$(date +%s)
  nj=${MPK_RUNKIT_SELFTEST_JOBS:-$(n=$(( $(getconf _NPROCESSORS_ONLN) / 2 )); [ $n -lt 3 ] && n=3; [ $n -gt 10 ] && n=10; echo $n)}
  # these read the memory of a Mac, or build Metal shaders
  [ "$(uname)" = Darwin ] || parts=$(printf '%s\n' $parts | grep -vxE 'realmem|attacks|build|memwatch')
  # the longest first, so that none is left alone at the end
  first=$(for p in slots queue build prio jobs gate; do case " $(echo $parts) " in (*" $p "*) echo $p;; esac; done | xargs); parts="$first $(for p in $parts; do case " $first " in (*" $p "*) ;; (*) echo $p;; esac; done)"
  ALONE=realmem
  together() { xargs -P "$1" -I{} env MPK_RUNKIT_SELFTEST_PART={} MPK_RUNKIT_TEST_DIR="$T/{}" bash -c 's=$(date +%s); bash "$0" > "$1/part-$2.txt" 2>&1; echo "$2 rc=$? secs=$(( $(date +%s) - s ))" >> "$1/parts.txt"' "$0" "$T" {}; }
  printf '%s\n' $parts | grep -vx "$ALONE" | together "$nj"
  case " $(echo $parts) " in (*" $ALONE "*) echo "$ALONE" | together 1;; esac
  for p in $parts; do
    if grep -q '^FAIL ' "$T/part-$p.txt"; then grep -E '^(ok  |FAIL|  \|) ' "$T/part-$p.txt"      # with what a failed suite says of itself
    else grep -E '^(ok  |FAIL) ' "$T/part-$p.txt"; fi
    l=$(tail -1 "$T/part-$p.txt")
    case $l in "runkit selftest: "*) set -- $l; pass=$((pass + $3)); fail=$((fail + $5));; *) echo "FAIL part $p did not finish: $l"; fail=$((fail + 1));; esac
  done
  # every job this run started is closed: none still says queued or running, and so none has a live process
  if python3 "$ROOT/test/sweep_jobs.py" "$B/runkit" "$T"; then pass=$((pass + 1)); echo "ok   sweep: no job of the run is left queued or running"
  else fail=$((fail + 1)); echo "FAIL sweep: no job of the run is left queued or running"; fi
  # Declared count: a full run must execute exactly this many checks (a silently skipped block fails the suite).
  DECLARED=734
  [ "$(uname)" = Darwin ] || DECLARED=692
  if [ $((pass + fail)) -ne $DECLARED ]; then
    echo "FAIL declared count: ran $((pass + fail)) checks, the suite declares $DECLARED (update DECLARED with the change that adds or removes checks)"; fail=$((fail + 1))
  fi
  echo "runkit selftest: $pass passed, $fail failed in $(( $(date +%s) - t0 )) s, $nj parts at a time (work dir $T, times in parts.txt)"
  [ "$fail" = 0 ]; exit
fi
eq() { [ "$2" = "$3" ]; ok "$1 (got '$2', want '$3')" $?; }
nsub=0
suite() { # suite NAME COMMAND...: another suite as one check; when it fails, its failed tests and assertions are printed
  local name=$1 log rc; shift; nsub=$((nsub + 1)); log=$T/suite-$nsub.log
  "$@" >"$log" 2>&1; rc=$?
  ok "$name" $rc
  [ $rc = 0 ] || { echo "  | exit $rc, whole log: $log"; bash "$ROOT/../lib/show-failure.sh" "$log"; }
}

# ---------------------------------------------------------------- one home for all commands, with nothing set (an empty HOME)
if want heavyhome; then
  for t in runkit-ssh runkit-heavy-wait runkit-sharedbuild; do "$ROOT/bin/$t" --help 2>/dev/null | grep -q "^$t"; ok "help: $t --help prints its text" $?; done
  bare() { env -u MPK_RUNKIT_HOME -u MPK_RUNKIT_HOME_AUTO -u MPK_HOME -u MPK_RUNKIT_CONFIG -u MPK_CONFIG HOME="$1" MPK_RUNKIT_HEAVY_POLL=1 MPK_RUNKIT_HEAVY_WAIT_MAX=2 "${@:2}"; }
  hold() { python3 -c 'import fcntl, sys, time
f = open(sys.argv[1], "a"); fcntl.flock(f, fcntl.LOCK_EX); open(sys.argv[1] + ".up", "w"); time.sleep(20)' "$1" & holder=$!
    for _ in $(seq 50); do [ -e "$1.up" ] && break; sleep 0.1; done; }
  N=$T/new; mkdir -p "$N"
  bare "$N" "$B/runkit-heavy" -- bash -c 'touch "$0"; sleep 6' "$N/up" 2>/dev/null & job=$!
  for _ in $(seq 100); do [ -e "$N/up" ] && break; sleep 0.1; done; [ -e "$N/up" ]; ok "home: the heavy job runs in an empty HOME" $?
  bare "$N" "$B/runkit-heavy-wait" 2>/dev/null; eq "home: heavy-wait sees the job of runkit-heavy with nothing set" $? 75
  wait $job; bare "$N" "$B/runkit-heavy-wait" 2>/dev/null; eq "home: heavy-wait says free when the job has ended" $? 0
  [ ! -e "$N/.runkit" ]; ok "home: no command makes the old ~/.runkit" $?
  mkdir -p "$N/.runkit"; hold "$N/.runkit/heavy.lock"      # an older runkit still at work beside the new home
  bare "$N" "$B/runkit-heavy-wait" 2>/dev/null; eq "home: heavy-wait sees a lock in the old home" $? 75
  bare "$N" "$B/runkit-heavy" --wait-max 2 -- true 2>/dev/null; eq "home: runkit-heavy waits for a lock in the old home" $? 75
  kill $holder; wait $holder 2>/dev/null
  bare "$N" "$B/runkit-heavy" --wait-max 9 -- true 2>/dev/null; eq "home: runkit-heavy runs when the old lock is free" $? 0
  O=$T/old; mkdir -p "$O/.runkit"; hold "$O/.runkit/heavy.lock"      # only the old home exists: it is the home
  bare "$O" "$B/runkit-heavy-wait" 2>/dev/null; eq "home: heavy-wait uses the old home when only that exists" $? 75
  kill $holder; wait $holder 2>/dev/null
fi

# ---------------------------------------------------------------- heavy: process-group timeout
if want heavy; then
  export MPK_RUNKIT_HEAVY_LOCK=$T/heavy.lock MPK_RUNKIT_HEAVY_POLL=1
  # The job starts a grandchild that would outlive a plain kill of the wrapper.
  t0=$(date +%s)
  "$B/runkit-heavy" --timeout 2 -- bash -c 'sleep 300 & echo $! > '"$T"'/child.pid; wait' 2>"$T/heavy-timeout.err"; rc=$?
  el=$(( $(date +%s) - t0 ))
  eq "heavy timeout exit code" $rc 124
  [ $el -lt 15 ]; ok "heavy timeout returns promptly (${el}s)" $?
  sleep 1; kill -0 "$(cat "$T/child.pid")" 2>/dev/null; [ $? -ne 0 ]; ok "heavy timeout killed the grandchild (process group)" $?
  "$B/runkit-heavy-wait"; eq "heavy lock free after timeout" $? 0
  "$B/runkit-heavy" -- bash -c 'exit 7'; eq "heavy passes the command's exit code" $? 7
  "$B/runkit-heavy" -- bash -c 'kill -TERM $$'; eq "heavy reports death by signal as 128+N" $? 143
  # queue: two jobs never overlap
  ( "$B/runkit-heavy" -- bash -c 'echo a-start >> '"$T"'/order; sleep 2; echo a-end >> '"$T"'/order' ) &
  sleep 0.6
  ( "$B/runkit-heavy" -- bash -c 'echo b-start >> '"$T"'/order; echo b-end >> '"$T"'/order' ) &
  wait
  eq "heavy jobs run one at a time, in order" "$(tr '\n' ' ' < "$T/order")" "a-start a-end b-start b-end "
  # heavy-wait sees a held lock
  rm -f "$T/h-up" "$T/h-go"
  ( "$B/runkit-heavy" -- bash -c ': > "$1"; for i in $(seq 9000); do [ -e "$0" ] && exit 0; sleep 0.1; done' "$T/h-go" "$T/h-up" ) &
  await '[ -e "$T/h-up" ]'
  MPK_RUNKIT_HEAVY_WAIT_MAX=2 "$B/runkit-heavy-wait" 2>/dev/null; eq "heavy-wait gives up with 75 while a job holds the lock" $? 75
  : > "$T/h-go"; wait
  # a busy measured run blocks the queue (pattern match), then 75
  command sleep 33 & busy=$!; await '[ "$(ps -o command= -p $busy)" = "sleep 33" ]'
  MPK_RUNKIT_HEAVY_BUSY_PATTERN='^sleep 33$' "$B/runkit-heavy" --wait-max 2 -- true 2>/dev/null; eq "heavy waits behind a busy measured run, gives up with 75" $? 75
  kill -9 $busy 2>/dev/null; wait $busy 2>/dev/null
  # pre-hook refusal stops the job
  printf '#!/bin/bash\nexit 78\n' > "$T/hook.sh"; chmod +x "$T/hook.sh"
  MPK_RUNKIT_HEAVY_PRE_HOOK="$T/hook.sh" "$B/runkit-heavy" -- touch "$T/should-not-exist" 2>/dev/null; rc=$?
  eq "heavy pre_hook refusal propagates" $rc 78; [ ! -e "$T/should-not-exist" ]; ok "heavy pre_hook refusal: job did not run" $?
  unset MPK_RUNKIT_HEAVY_LOCK MPK_RUNKIT_HEAVY_POLL
fi

# ---------------------------------------------------------------- pending
if want pending; then
  export MPK_RUNKIT_PENDING_REGISTRY=$T/pending.tsv; mkdir -p "$T/p1" "$T/p2" "$T/pendtest-p3"
  echo "result: DONE-OK" > "$T/p1/a.out"
  echo "partial" > "$T/p2/b.out"; echo "again" > "$T/p2/b.requeue1.out"; echo "result: DONE-OK" >> "$T/p2/b.requeue1.out"
  echo "partial" > "$T/pendtest-p3/c.out"
  "$B/runkit-pending" add job-one "$T/p1/a.out" 'DONE-OK' q1 nextA
  "$B/runkit-pending" add job-two "$T/p2/b.out" 'DONE-OK'
  "$B/runkit-pending" add job-three "$T/pendtest-p3/c.out" 'DONE-OK'
  out=$("$B/runkit-pending" check); rc=$?
  echo "$out" | grep -q 'job-one *DONE'; ok "pending: marker in output = DONE" $?
  echo "$out" | grep -q 'job-two *DONE.*requeue1'; ok "pending: marker in a requeue sibling = DONE" $?
  echo "$out" | grep -q 'job-three *LOST'; ok "pending: no marker, no process = LOST" $?
  eq "pending check exits 1 when something is LOST" $rc 1
  bash -c 'sleep 34; true' pendtest-p3 & sp=$!; sleep 0.3
  "$B/runkit-pending" check | grep -q 'job-three *QUEUED/RUNNING'; ok "pending: a live process carrying the output dir name = QUEUED/RUNNING" $?
  kill -9 $sp 2>/dev/null; wait $sp 2>/dev/null
  bash -c 'sleep 35; true' unrelated-p3 other & sp=$!; sleep 0.3
  out=$("$B/runkit-pending" check); echo "$out" | grep -q 'job-three *LOST'; [ $? = 0 ] || echo "$out"; echo "$out" | grep -q 'job-three *LOST'; ok "pending: a process that only contains the name as a substring does not count" $?
  kill -9 $sp 2>/dev/null; wait $sp 2>/dev/null
  "$B/runkit-pending" done job-three; "$B/runkit-pending" list | grep -q job-three; [ $? -ne 0 ]; ok "pending: done removes the row" $?
  unset MPK_RUNKIT_PENDING_REGISTRY
fi

# ---------------------------------------------------------------- stall watch
if want stall; then
  mkdir -p "$T/stall-old" "$T/stall-new"; echo x > "$T/stall-old/f"; touch -t 202001010000 "$T/stall-old/f"; echo y > "$T/stall-new/f"
  bash -c 'sleep 36; true' stalltest-job --out "$T/stall-old" & p_old=$!
  bash -c 'sleep 37; true' stalltest-job --out "$T/stall-new" & p_new=$!
  sleep 0.5
  "$B/runkit-stall-watch" --match 'stalltest-job' --dir-regex='--out (\S+)' --stall 5 --once --dry-run --log "$T/stall.log" >/dev/null
  kill -0 $p_old 2>/dev/null; ok "stall: --dry-run does not kill" $?
  "$B/runkit-stall-watch" --match 'stalltest-job' --dir-regex='--out (\S+)' --stall 5 --once --log "$T/stall.log" >/dev/null
  sleep 0.5; kill -0 $p_old 2>/dev/null; [ $? -ne 0 ]; ok "stall: job with an old output dir is terminated" $?
  kill -0 $p_new 2>/dev/null; ok "stall: job with a fresh output dir is left alone" $?
  grep -q "KILL pid $p_old" "$T/stall.log"; ok "stall: kill is logged" $?
  kill -9 $p_new 2>/dev/null; wait 2>/dev/null
fi

# ---------------------------------------------------------------- contention
if want contention; then
  printf '3.1|42|20 app|10 sh|1 vim\n' > "$T/calm.txt"
  printf '5.0|90|180 builder|150 indexer|10 vim\n' > "$T/busy.txt"
  printf '5.0|90|250 builder|10 sh|1 vim\n' > "$T/hot.txt"
  : > "$T/step.tsv"
  "$B/runkit-contention" step --state "$T/step2.state" --tsv "$T/step.tsv" --foreign-tsv "$T/stepf.tsv" --t0 100 --now 100 --sustain 5 --sample-file "$T/busy.txt" >/dev/null
  w=$("$B/runkit-contention" step --state "$T/step2.state" --tsv "$T/step.tsv" --t0 100 --now 110 --sustain 5 --sample-file "$T/busy.txt"); echo "$w" | grep -q '^WHY	foreign cpu 340'; ok "contention: step keeps its streak in --state and names the culprit" $?
  [ "$(wc -l < "$T/step.tsv")" -eq 2 ] && grep -q '^foreign' "$T/stepf.tsv"; ok "contention: step appends a row to --tsv and --foreign-tsv" $?
  printf 'a\t1\nb\t2\n' > "$T/d1.tsv"; printf 'a\t1\nb\t3\n' > "$T/d2.tsv"
  "$B/runkit-compare" digest --json "$T/d1.tsv" "$T/d1.tsv" "$T/d2.tsv" | grep -q '"differ": \["b"\]'; ok "compare: digest --json" $?
  "$B/runkit-contention" sample --sample-file "$T/busy.txt" | grep -q 'foreign_cpu=340'; ok "contention: sample sums the foreign CPU" $?
  out=$("$B/runkit-contention" run --sample-file "$T/calm.txt" --interval 0.3 --sustain 1 --tsv "$T/c1.tsv" -- sleep 2); rc=$?
  echo "$out" | grep -q 'verdict=CLEAN'; ok "contention: calm machine = CLEAN" $?; eq "contention: exit code is the command's" $rc 0
  out=$("$B/runkit-contention" run --sample-file "$T/busy.txt" --interval 0.3 --sustain 1 --tsv "$T/c2.tsv" -- sleep 2)
  echo "$out" | grep -q 'verdict=CONTENDED.*foreign cpu 340'; ok "contention: sustained foreign CPU above the limit = CONTENDED" $?
  out=$("$B/runkit-contention" run --sample-file "$T/hot.txt" --interval 0.3 --sustain 1 -- sleep 2)
  echo "$out" | grep -q 'verdict=CONTENDED.*builder 250%'; ok "contention: one hot foreign process = CONTENDED, named" $?
  out=$("$B/runkit-contention" run --sample-file "$T/busy.txt" --interval 0.3 --sustain 60 -- sleep 1)
  echo "$out" | grep -q 'verdict=CLEAN'; ok "contention: a spike shorter than --sustain is ignored" $?
  "$B/runkit-contention" run --sample-file "$T/busy.txt" --interval 0.3 --sustain 1 --strict -- sleep 2 >/dev/null; eq "contention: --strict exits 3 when CONTENDED" $? 3
  "$B/runkit-contention" run --sample-file "$T/calm.txt" --interval 0.3 -- bash -c 'exit 5' >/dev/null; eq "contention: command's failure passes through" $? 5
  grep -q "CL\|L" "$T/c2.tsv"; ok "contention: TSV carries the flags" $?
  "$B/runkit-contention" sample >/dev/null; eq "contention: real sample works on this machine" $? 0
fi

# ---------------------------------------------------------------- config: the installed metalportkit.toml, any Python >= 3.9
if want config; then
  mkdir -p "$T/cfg"; printf '[runkit.heavy]\nlock = "/x/from-mpk"\nbin_regex = %s\n' "'(^|/)app\$'" > "$T/cfg/metalportkit.toml"
  for PY in python3 /usr/bin/python3; do
    command -v "$PY" >/dev/null || continue
    v=$(env -u MPK_RUNKIT_CONFIG -u MPK_RUNKIT_HEAVY_LOCK MPK_CONFIG=$T/cfg/metalportkit.toml "$PY" "$ROOT/lib/runkit_config.py" heavy lock dflt)
    eq "config: runkit reads [runkit.heavy] of metalportkit.toml ($("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])'))" "$v" "/x/from-mpk"
    v=$(env -u MPK_RUNKIT_CONFIG MPK_CONFIG=$T/cfg/metalportkit.toml "$PY" "$ROOT/lib/runkit_config.py" heavy bin_regex)
    eq "config: TOML literal string kept raw" "$v" '(^|/)app$'
  done
  printf '[heavy]\nlock = "/x/explicit"\n' > "$T/cfg/rk.toml"
  v=$(env -u MPK_RUNKIT_HEAVY_LOCK MPK_RUNKIT_CONFIG=$T/cfg/rk.toml MPK_CONFIG=$T/cfg/metalportkit.toml python3 "$ROOT/lib/runkit_config.py" heavy lock dflt); eq "config: MPK_RUNKIT_CONFIG is the one file when set" "$v" "/x/explicit"
  printf '[runkit.heavy]\nlock = """x"""\n' > "$T/cfg/bad.toml"
  # the subset parser (used on Python < 3.11 without tomli) names the construct it cannot read: checked directly, so the count is the same on every machine
  python3 -c "import sys; sys.path.insert(0, '$ROOT/../lib'); import mpk_config as c
try:
    c.parse_toml_subset(open('$T/cfg/bad.toml').read()); sys.exit(1)
except c.TomlSubsetError as e:
    sys.exit(0 if 'multi-line strings need Python >= 3.11' in str(e) else 1)"; ok "config: the subset parser names the construct it cannot read (Python < 3.11 path)" $?
fi

# ---------------------------------------------------------------- budget gate (PASS / FAIL / VOID)
if want budget; then
  BG=$B/runkit-budget-gate; D=$T/budget; mkdir -p "$D"
  { echo "scene	ms"; for i in $(seq 1 400); do echo "street	20"; done; for i in $(seq 1 400); do echo "cafe	$([ $i -le 380 ] && echo 25 || echo 40)"; done; } > "$D/ok.tsv"
  "$BG" --budget-ms 33.3 --pct 90 "$D/ok.tsv" > "$D/o1"; eq "budget: p90 inside the budget passes" $? 0
  grep -q 'BUDGET verdict=PASS n=2' "$D/o1"; ok "budget: summary line with n" $?
  "$BG" --budget-ms 33.3 --pct 90,99 "$D/ok.tsv" > "$D/o2"; eq "budget: p99 over the budget fails (seeded)" $? 1
  grep -q 'scene=cafe' "$D/o2" && grep -q 'BUDGET verdict=FAIL n=400 scene=cafe' "$D/o2"; ok "budget: names the failing scene" $?
  { echo "scene	ms"; for i in $(seq 1 50); do echo "street	20"; done; } > "$D/small.tsv"
  "$BG" "$D/small.tsv" >/dev/null; eq "budget: n below --min-n is VOID (seeded)" $? 3
  echo "scene	ms" > "$D/empty.tsv"; "$BG" "$D/empty.tsv" >/dev/null; eq "budget: n=0 is VOID (seeded)" $? 3
  "$BG" "$D/nosuch.tsv" >/dev/null; eq "budget: a missing input is VOID (seeded)" $? 3
  "$BG" --pct 90 --contended "$D/ok.tsv" >/dev/null; eq "budget: a contended run is VOID even when fast (seeded)" $? 3
  echo "CONTENTION verdict=CONTENDED samples=10" > "$D/cont"; "$BG" --pct 90 --contention "$D/cont" "$D/ok.tsv" >/dev/null; eq "budget: contention file not CLEAN is VOID" $? 3
  "$BG" --pct 90 --contention "$D/nocont" "$D/ok.tsv" >/dev/null; eq "budget: missing contention file is VOID" $? 3
  echo "CONTENTION verdict=CLEAN samples=10" > "$D/cont"; "$BG" --pct 90 --contention "$D/cont" "$D/ok.tsv" >/dev/null; eq "budget: CLEAN contention and fast: PASS" $? 0
  { cat "$D/ok.tsv"; echo "street	nan"; } > "$D/bad.tsv"; "$BG" --pct 90 "$D/bad.tsv" >/dev/null; eq "budget: a bad frame time makes the scene VOID" $? 3
  "$BG" >/dev/null 2>&1; eq "budget: no input is usage" $? 2
  python3 -c "import sys; sys.path.insert(0,'$ROOT/../lib'); import mpk_verdict as v; assert v.worst([])=='VOID' and v.worst(['PASS','FAIL'])=='FAIL' and v.worst(['FAIL','VOID'])=='VOID'"; ok "verdict helper: VOID beats FAIL beats PASS, nothing judged is VOID" $?
  MPK_TEST_REQUIRE=1 python3 -c "import sys; sys.path.insert(0,'$ROOT/../lib'); import mpk_verdict as v; sys.exit(0 if v.skip('x','no numpy') is False else 1)" >/dev/null; ok "verdict helper: a skip is a failure under MPK_TEST_REQUIRE=1" $?
fi

# ---------------------------------------------------------------- fresh gate + cache (fail closed: every refusal below is a SEEDED failure that must refuse)
if want gate; then
  R=$T/repo; mkdir -p "$R"; G="git -C $R -c user.name=t -c user.email=t@t"
  git -C "$R" init -q; echo 1 > "$R/f"; $G add f; $G commit -qm "first"; C1=$($G rev-parse --short=8 HEAD)
  echo 2 > "$R/f"; $G commit -qam "second: the fix"; C2=$($G rev-parse --short=8 HEAD)
  echo 3 > "$R/f"; $G commit -qam "third"; C3=$($G rev-parse --short=8 HEAD)
  export MPK_RUNKIT_GATE_REPO=$R MPK_RUNKIT_GATE_REQUIRED_FIXES=$T/fixes.txt MPK_RUNKIT_GATE_BIN_REGISTRY=$T/bins.tsv MPK_RUNKIT_GATE_LOG=$T/gate.log
  export MPK_RUNKIT_GATE_SWITCHES=$T/ledger.tsv MPK_RUNKIT_GATE_VAR_PREFIX=APP_
  export MPK_RUNKIT_CACHE_KEY_CMD='echo 1111111111111111; echo 2222222222222222' MPK_RUNKIT_CACHE_REGISTRY=$T/cache-reg.tsv MPK_RUNKIT_CACHE_CANON=$T/canon MPK_RUNKIT_CACHE_SUBDIR=keys
  FG=$B/runkit-fresh-gate
  echo "$C2 second: the fix" > "$T/fixes.txt"
  mkdir -p "$T/bins/app-$C1" "$T/bins/app-$C3" "$T/bins/other"; echo old > "$T/bins/app-$C1/app"; echo new > "$T/bins/app-$C3/app"; echo anon > "$T/bins/other/app"
  printf 'name\tstatus\tconflict_rules\nAPP_FAST\tLIVE\t-\nAPP_OLD\tDEAD\t-\nAPP_DIAG\tPROBE\t-\n' > "$T/ledger.tsv"
  mkdir -p "$T/cacheOK/keys/1111111111111111" "$T/cacheOK/keys/2222222222222222"; CK=(--cache "$T/cacheOK")
  "$FG" --bin "$T/bins/app-$C1/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: binary without a required fix is refused (78)" $? 78
  "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" >"$T/g.out" 2>&1; eq "gate: binary containing the fix, complete cache: passes" $? 0
  grep -q '^FRESH-GATE verdict=PASS refusals=0' "$T/g.out"; ok "gate: summary line FRESH-GATE verdict=PASS" $?
  "$FG" --bin "$T/bins/other/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: binary of unknown commit is refused" $? 78
  "$FG" --register "$T/bins/other/app" "$C3"; "$FG" --bin "$T/bins/other/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: registered binary passes" $? 0
  "$FG" --bin "$T/bins/nosuch/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: missing binary is refused" $? 78
  # LIST: missing / empty required-fixes and ledger (seeded)
  MPK_RUNKIT_GATE_REQUIRED_FIXES=$T/nofixes.txt "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: missing required-fixes file is refused" $? 78
  printf '# only a comment\n' > "$T/emptyfixes.txt"; MPK_RUNKIT_GATE_REQUIRED_FIXES=$T/emptyfixes.txt "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: required-fixes with zero rows is refused (need=0)" $? 78
  MPK_RUNKIT_GATE_SWITCHES=$T/noledger.tsv "$FG" --env "APP_FAST=1" >/dev/null 2>&1; eq "gate: missing switch ledger is refused" $? 78
  printf 'name\tstatus\n' > "$T/emptyledger.tsv"; MPK_RUNKIT_GATE_SWITCHES=$T/emptyledger.tsv "$FG" --env "APP_FAST=1" >/dev/null 2>&1; eq "gate: switch ledger with no rows is refused" $? 78
  # registry v2: a combination forbidden in play (off = emulated path) refuses the launch; allowed in measure
  printf '# runkit.switches 2\nname\tdefault\toff\tcache_class\tlive\tstatus\tconsequences\tforbid\nAPP_FAST\t0\t\tno\tno\tLIVE\t-\t-\nAPP_HW\t0\tunset,0\tyes\tno\tLIVE\t!APP_HW => emul\tplay: path:emul\n' > "$T/ledger2.tsv"
  MPK_RUNKIT_GATE_SWITCHES=$T/ledger2.tsv "$FG" --env "APP_HW=0" >"$T/g2.out" 2>&1; eq "gate: registry v2 forbidden-in-play combination is refused" $? 78
  grep -q 'FORBIDDEN APP_HW' "$T/gate.log"; ok "gate: the refusal names the forbidden switch" $?
  MPK_RUNKIT_GATE_SWITCHES=$T/ledger2.tsv MPK_RUNKIT_GATE_CONTEXT=measure "$FG" --env "APP_HW=0" >/dev/null 2>&1; eq "gate: the same combination passes in another context" $? 0
  MPK_RUNKIT_GATE_SWITCHES=$T/ledger2.tsv "$FG" --env "APP_HW=1" >/dev/null 2>&1; eq "gate: registry v2 with the hardware path on passes" $? 0
  "$FG" >/dev/null 2>&1; eq "gate: no arguments is usage (2)" $? 2
  "$FG" --job nothing >/dev/null 2>&1; eq "gate: a gate run that checks nothing is refused" $? 78
  # retired env overrides are ignored (seeded: they must NOT let a stale binary through)
  MPK_RUNKIT_ALLOW_STALE=1 "$FG" --bin "$T/bins/app-$C1/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: MPK_RUNKIT_ALLOW_STALE=1 no longer lifts a refusal" $? 78
  MPK_RUNKIT_FRESH_GATE=off "$FG" --bin "$T/bins/app-$C1/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: MPK_RUNKIT_FRESH_GATE=off no longer skips" $? 78
  grep -q "IGNORED MPK_RUNKIT_FRESH_GATE=off" "$T/gate.log"; ok "gate: the retired variable is logged as IGNORED" $?
  # --dry: report only
  "$FG" --bin "$T/bins/app-$C1/app" "${CK[@]}" --dry >"$T/g.out" 2>&1; eq "gate: --dry exits 0" $? 0
  grep -q 'verdict=WOULD-REFUSE.*dry=1 (report only)' "$T/g.out"; ok "gate: --dry says WOULD-REFUSE and report only" $?
  # one-time override tokens
  "$FG" --grant BINARY --job 'tok-*' >/dev/null 2>&1; eq "gate: --grant without a reason is usage" $? 2
  "$FG" --grant BINARY --job 'tok-*' --reason "seeded test" >/dev/null; eq "gate: --grant writes a token" $? 0
  "$FG" --job other --bin "$T/bins/app-$C1/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: a token for another job does not apply" $? 78
  "$FG" --job tok-1 --bin "$T/bins/app-$C1/app" "${CK[@]}" --dry >/dev/null 2>&1; ls "$MPK_RUNKIT_HOME/overrides/"*.token >/dev/null 2>&1; ok "gate: --dry spends no token" $?
  "$FG" --job tok-1 --bin "$T/bins/app-$C1/app" "${CK[@]}" >"$T/g.out" 2>&1; eq "gate: the matching token lifts the refusal once" $? 0
  grep -q 'overrides=1' "$T/g.out" && grep -q "check=BINARY OVERRIDE token" "$T/gate.log"; ok "gate: the override is counted and logged with the token" $?
  "$FG" --job tok-2 --bin "$T/bins/app-$C1/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: the token is spent (one time)" $? 78
  ls "$MPK_RUNKIT_HOME/overrides/used/" | grep -q token; ok "gate: the spent token is kept in used/" $?
  "$FG" --grant CACHE --job 'tok-*' --reason "x" --uses 2 --ttl 1 >/dev/null; sleep 2
  "$FG" --job tok-3 --bin "$T/bins/app-$C3/app" --no-cache >/dev/null 2>&1; eq "gate: an expired token does not apply" $? 78
  # CACHE (seeded failures)
  "$FG" --bin "$T/bins/app-$C3/app" --no-cache >/dev/null 2>&1; eq "gate: --no-cache without a token is refused" $? 78
  "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" --no-env --env APP_FAST=1 >/dev/null 2>&1; eq "gate: --no-env without a token is refused" $? 78
  eq "cache: keys of a binary" "$("$B/runkit-cache" keys "$T/bins/app-$C3/app" | tr '\n' ' ')" "1111111111111111 2222222222222222 "
  d=$("$B/runkit-cache" for "$T/bins/app-$C3/app" 2>/dev/null); rc=$?; eq "cache: not registered exits 3" $rc 3; eq "cache: ... and names the dir it would use" "$d" "$T/canon/1111111111111111"
  mkdir -p "$T/canon/1111111111111111/keys/2222222222222222" "$T/canon/1111111111111111/keys/1111111111111111"
  "$B/runkit-cache" register 2222222222222222 "$T/canon/1111111111111111" y note1
  d=$("$B/runkit-cache" for "$T/bins/app-$C3/app"); rc=$?; eq "cache: registered exits 0" $rc 0; eq "cache: ... and prints the dir" "$d" "$T/canon/1111111111111111"
  "$B/runkit-cache" for 2222222222222222 >/dev/null; eq "cache: a bare key works" $? 0
  "$FG" --bin "$T/bins/app-$C3/app" >/dev/null 2>&1; eq "gate: no --cache: the registry's canonical dir is checked" $? 0
  "$B/runkit-cache" register 1111111111111111 "$T/canon/gone" y; "$B/runkit-cache" for 1111111111111111 >/dev/null 2>&1; eq "cache: registered but the dir is missing exits 4" $? 4
  MPK_RUNKIT_CACHE_KEY_CMD='exit 3' "$B/runkit-cache" keys "$T/bins/app-$C3/app" >/dev/null 2>&1; eq "cache: a failing key_cmd is an error, not zero keys" $? 3
  mkdir -p "$T/cacheA/keys/9999999999999999" "$T/cacheB/keys/1111111111111111" "$T/cacheC"
  "$FG" --bin "$T/bins/app-$C3/app" --cache "$T/cacheA" >/dev/null 2>&1; eq "gate: cache with entries but none of the binary's keys is STALE (78)" $? 78
  "$FG" --bin "$T/bins/app-$C3/app" --cache "$T/cacheB" >/dev/null 2>&1; eq "gate: cache holding 1 of the binary's 2 keys is refused" $? 78
  "$FG" --bin "$T/bins/app-$C3/app" --cache "$T/cacheC" >/dev/null 2>&1; eq "gate: an empty cache dir (cold) is refused" $? 78
  "$FG" --bin "$T/bins/app-$C3/app" --cache "$T/nocache" >/dev/null 2>&1; eq "gate: a missing cache dir is refused" $? 78
  MPK_RUNKIT_CACHE_KEY_CMD='exit 3' "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: a failing key command is refused" $? 78
  MPK_RUNKIT_CACHE_KEY_CMD='true' "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: a key command that prints no key is refused" $? 78
  MPK_RUNKIT_CACHE_KEY_CMD= "$FG" --bin "$T/bins/app-$C3/app" >/dev/null 2>&1; eq "gate: no --cache and no key_cmd is refused" $? 78
  MPK_RUNKIT_CACHE_KEY=1111111111111111 MPK_RUNKIT_CACHE_KEY_CMD='echo 3333333333333333' "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: MPK_RUNKIT_CACHE_KEY cannot inject a key" $? 78
  # variables
  "$FG" --env "APP_FAST=1" >/dev/null 2>&1; eq "gate: known live variable passes" $? 0
  "$FG" --env "APP_TYPO=1" >/dev/null 2>&1; eq "gate: unknown variable is refused" $? 78
  "$FG" --env "APP_OLD=1" >/dev/null 2>&1; eq "gate: DEAD variable is refused" $? 78
  "$FG" --env "APP_DIAG=1" >/dev/null 2>&1; eq "gate: PROBE variable refused without --probe" $? 78
  "$FG" --env "APP_DIAG=1" --probe >/dev/null 2>&1; eq "gate: PROBE variable allowed with --probe" $? 0
  echo "APP_FAST=1
APP_GONE=1" > "$T/run.env"; "$FG" --config "$T/run.env" >/dev/null 2>&1; eq "gate: unknown variable inside a config file is refused" $? 78
  # probejack identity files
  S3=$(shasum -a 1 "$T/bins/app-$C3/app" | cut -c1-8); S1=$(shasum -a 1 "$T/bins/app-$C1/app" | cut -c1-8)
  printf '%s\t%s\n%s\t%s\n' "$S3" "$C3" "$S1" "$C1" > "$T/bins.tsv"
  idf() { printf '{"format":"probejack.identity","version":1,"exe":"x","sha1":"","sha1_8":"%s","switches":{%s},"cache_key":"%s","counters":{}}\n' "$1" "$2" "${3:-}" > "$T/id.json"; }
  idf "$S3" '"APP_FAST":"1"'; "$FG" --identity "$T/id.json" >/dev/null 2>&1; eq "gate: identity of a fresh binary with a live switch passes" $? 0
  idf "$S1" ''; "$FG" --identity "$T/id.json" >/dev/null 2>&1; eq "gate: identity of a binary lacking a required fix is refused" $? 78
  idf "00000000" ''; "$FG" --identity "$T/id.json" >/dev/null 2>&1; eq "gate: identity of an unregistered binary is refused" $? 78
  idf "$S3" '"APP_OLD":"1"'; "$FG" --identity "$T/id.json" >/dev/null 2>&1; eq "gate: identity with a DEAD switch is refused" $? 78
  idf "$S3" '' 1111111111111111; "$FG" --identity "$T/id.json" "${CK[@]}" >/dev/null 2>&1; eq "gate: identity whose cache_key is in the cache passes" $? 0
  idf "$S3" ''; "$FG" --identity "$T/id.json" "${CK[@]}" >/dev/null 2>&1; eq "gate: identity without a cache_key, cache given: refused" $? 78
  idf "$S3" '' 1111111111111111; "$FG" --identity "$T/id.json" --cache "$T/cacheC" >/dev/null 2>&1; eq "gate: identity against an empty cache: refused" $? 78
  echo '{"schema":1}' > "$T/id.json"; "$FG" --identity "$T/id.json" >/dev/null 2>&1; eq "gate: identity file of another format is exit 3" $? 3
  # WRAP (seeded: a wrapped job with no binary must refuse unless it declares itself a tool job)
  APP_NOPE=1 "$FG" --wrap --kind tool -- true >/dev/null 2>&1; eq "gate: --wrap checks the process environment" $? 78
  "$FG" --wrap -- env APP_FAST=1 true >/dev/null 2>&1; eq "gate: --wrap with no bin_regex and no --kind is refused" $? 78
  "$FG" --wrap --kind tool -- env APP_FAST=1 true >/dev/null 2>&1; eq "gate: --wrap --kind tool passes a clean tool command" $? 0
  MPK_RUNKIT_JOB_KIND=tool "$FG" --wrap -- true >/dev/null 2>&1; eq "gate: MPK_RUNKIT_JOB_KIND=tool declares a tool job" $? 0
  MPK_RUNKIT_GATE_RUN_MARKERS='replay|--bench' "$FG" --wrap --kind tool -- sh run.sh --bench >/dev/null 2>&1; eq "gate: a tool job that matches run_markers is refused" $? 78
  MPK_RUNKIT_GATE_BIN_REGEX='/bins/' "$FG" --wrap "${CK[@]}" -- "$T/bins/app-$C1/app" >/dev/null 2>&1; eq "gate: --wrap refuses a stale binary named in the command" $? 78
  MPK_RUNKIT_GATE_BIN_REGEX='/bins/' "$FG" --wrap "${CK[@]}" -- "$T/bins/app-$C3/app" >/dev/null 2>&1; eq "gate: --wrap passes a fresh binary named in the command" $? 0
  MPK_RUNKIT_GATE_BIN_REGEX='/bins/' "$FG" --wrap -- sh hidden-binary.sh >/dev/null 2>&1; eq "gate: --wrap with no binary found is refused" $? 78
  # MANIFEST: launch only from a verified copy
  python3 - "$T/bins/app-$C3" "$C3" <<'PY'
import sys, os; sys.path.insert(0, os.environ["MPK_LIB"]); import mpk_manifest as m
d = sys.argv[1]; m.save(os.path.join(d, "labfarm.manifest.json"), m.make(d, ["app"], sys.argv[2], host="host-a"))
PY
  "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" --manifest "$T/bins/app-$C3/labfarm.manifest.json" >/dev/null 2>&1; eq "gate: binary in a matching manifest passes" $? 0
  MPK_RUNKIT_GATE_MANIFEST_REQUIRED=true "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: manifest_required finds <bindir>/labfarm.manifest.json" $? 0
  MPK_RUNKIT_GATE_MANIFEST_REQUIRED=true "$FG" --bin "$T/bins/other/app" "${CK[@]}" >/dev/null 2>&1; eq "gate: manifest_required and no manifest: refused" $? 78
  cp "$T/bins/app-$C3/app" "$T/app.keep"; echo tampered >> "$T/bins/app-$C3/app"
  "$FG" --register "$T/bins/app-$C3/app" "$C3"
  "$FG" --bin "$T/bins/app-$C3/app" "${CK[@]}" --manifest "$T/bins/app-$C3/labfarm.manifest.json" >/dev/null 2>&1; eq "gate: a copy that differs from its manifest is refused" $? 78
  cp "$T/app.keep" "$T/bins/app-$C3/app"
  # sections, OFF values, queue file, extra check, extra log, measure-ok
  printf 'name\tstatus\tconflict_rules\nAPP_FAST\tLIVE\t-\nAPP_OLD\tDEAD\t-\nAPP_DIAG\tPROBE\t-\nAPP_REJ\tREJECTED\t-\nAPP_CFG\tCONFIG\t-\nAPP_MEAS\tPROBE\t-\n' > "$T/ledger.tsv"
  printf '[common]\nAPP_FAST=1  # live\n# APP_OLD=1\n[small]\nAPP_REJ=1\n[big]\nAPP_CFG=1\n' > "$T/sect.cfg"
  "$FG" --config "$T/sect.cfg" --section big >/dev/null 2>&1; eq "gate: config section that holds only live names passes" $? 0
  "$FG" --config "$T/sect.cfg" --section small >/dev/null 2>&1; eq "gate: REJECTED name set on in the chosen section is refused" $? 78
  "$FG" --env "APP_REJ=0 APP_DIAG=off" >/dev/null 2>&1; eq "gate: REJECTED and PROBE names set to an OFF value are allowed" $? 0
  "$FG" --env "APP_OLD=0" >/dev/null 2>&1; eq "gate: DEAD is refused even set to 0" $? 78
  "$FG" --env "APP_FAST=1" --env "APP_TYPO=1" >/dev/null 2>&1; eq "gate: --env may be repeated" $? 78
  MPK_RUNKIT_GATE_MEASURE_OK=APP_MEAS "$FG" --env "APP_MEAS=1" --measure-ok >/dev/null 2>&1; eq "gate: --measure-ok allows the configured names" $? 0
  "$FG" --env "APP_TYPO=1" --log "$T/extra.log" >/dev/null 2>&1; grep -q "REFUSE" "$T/extra.log"; ok "gate: --log appends the lines to a second file" $?
  printf 'name\tsection\tx\ty\tz\tbin\tenv\nok\tbig\t-\t-\t-\t%s\tAPP_FAST=1\nbad\tbig\t-\t-\t-\t%s\tAPP_FAST=1\n' "$T/bins/app-$C3/app" "$T/bins/app-$C1/app" > "$T/queue.tsv"
  "$FG" --queue-file "$T/queue.tsv" >/dev/null 2>&1; eq "gate: queue file with one stale row is refused" $? 78
  "$FG" --queue-file "$T/queue.tsv" --dry >/dev/null 2>&1; eq "gate: queue file --dry exits 0" $? 0
  printf 'name\tsection\tx\ty\tz\tbin\tenv\n' > "$T/queue0.tsv"; "$FG" --queue-file "$T/queue0.tsv" >/dev/null 2>&1; eq "gate: a queue file with no rows is refused" $? 78
  printf '#!/bin/sh\ngrep -q APP_FAST "$FRESH_VARS" && echo "extra said no" && exit 1\nexit 0\n' > "$T/extra.sh"; chmod +x "$T/extra.sh"
  MPK_RUNKIT_GATE_EXTRA_CHECK="sh $T/extra.sh" "$FG" --env "APP_FAST=1" >/dev/null 2>&1; eq "gate: extra_check refuses (78)" $? 78
  MPK_RUNKIT_GATE_EXTRA_CHECK="sh $T/extra.sh" "$FG" --env "APP_CFG=1" >/dev/null 2>&1; eq "gate: extra_check passes" $? 0
  MPK_RUNKIT_GATE_EXTRA_CHECK="$T/no-such-check" "$FG" --env "APP_CFG=1" >/dev/null 2>&1; eq "gate: an extra_check that cannot start is refused" $? 78
  # the gate in front of the heavy queue
  MPK_RUNKIT_HEAVY_LOCK=$T/heavy2.lock MPK_RUNKIT_HEAVY_PRE_HOOK="$FG --wrap --kind tool --" "$B/runkit-heavy" -- env APP_TYPO=1 true >/dev/null 2>&1; eq "gate in front of runkit-heavy: refused job exits 78" $? 78
  MPK_RUNKIT_HEAVY_LOCK=$T/heavy2.lock MPK_RUNKIT_HEAVY_PRE_HOOK="$FG --wrap --kind tool --" "$B/runkit-heavy" -- true >/dev/null 2>&1; eq "gate in front of runkit-heavy: clean tool job runs" $? 0
  MPK_RUNKIT_HEAVY_LOCK=$T/heavy2.lock MPK_RUNKIT_HEAVY_PRE_HOOK="$FG --wrap --" "$B/runkit-heavy" -- true >/dev/null 2>&1; eq "gate in front of runkit-heavy: undeclared job without a binary is refused" $? 78
  unset MPK_RUNKIT_GATE_REPO MPK_RUNKIT_GATE_REQUIRED_FIXES MPK_RUNKIT_GATE_BIN_REGISTRY MPK_RUNKIT_GATE_LOG MPK_RUNKIT_GATE_SWITCHES MPK_RUNKIT_GATE_VAR_PREFIX MPK_RUNKIT_CACHE_KEY_CMD MPK_RUNKIT_CACHE_REGISTRY MPK_RUNKIT_CACHE_CANON MPK_RUNKIT_CACHE_SUBDIR
fi

# ---------------------------------------------------------------- switches
if want switch; then
  export MPK_RUNKIT_SWITCHES_LEDGER=$T/sw.tsv MPK_RUNKIT_SWITCHES_PREFIX=APP_
  printf 'name\tstatus\tconflict_rules\tnote\nAPP_A\tLIVE\tAPP_A=0|APP_B=1;APP_C>0|APP_D=1\tx\nAPP_B\tLIVE\t-\ty\nAPP_C\tLIVE\t-\t\nAPP_D\tLIVE\t-\t\nAPP_E\tDEAD\t-\t\nAPP_F\tLIVE\t-\t\n' > "$T/sw.tsv"
  "$B/runkit-switches" check APP_A=0 APP_B=1 | grep -q 'SWITCH-CONFLICT APP_A=0 + APP_B=1'; ok "switches: equality conflict found" $?
  "$B/runkit-switches" check APP_A=1 APP_B=1 >/dev/null; eq "switches: no conflict when A is not 0" $? 0
  "$B/runkit-switches" check APP_C=32 APP_D=1 >/dev/null; eq "switches: greater-than conflict found (exit 1)" $? 1
  "$B/runkit-switches" check APP_C=0 APP_D=1 >/dev/null; eq "switches: greater-than boundary not a conflict" $? 0
  "$B/runkit-switches" check APP_E=1 | grep -q 'WARN DEAD-SWITCH APP_E'; ok "switches: DEAD switch set = warning" $?
  mkdir -p "$T/src"; printf 'let a = std::env::var("APP_A");\nlet b = std::env::var("APP_B");\n// APP_C mentioned only\nlet z = std::env::var("APP_ZED");\n' > "$T/src/x.rs"
  inv=$("$B/runkit-switches" inventory --src "$T/src"); rc=$?
  echo "$inv" | grep -q '^UNLISTED *APP_ZED'; ok "switches: inventory finds a name used in code but not in the ledger" $?
  echo "$inv" | grep -q '^NO-READER *APP_C'; ok "switches: inventory flags a ledger name that is only mentioned" $?
  echo "$inv" | grep -q '^NO-READER *APP_F'; ok "switches: inventory flags a ledger name that is not in the code at all" $?
  echo "$inv" | grep -q '^ok *APP_A readers=1'; ok "switches: inventory counts a reader" $?
  eq "switches: inventory exit 1 when anything is off" $rc 1
  out=$("$B/runkit-switches" explain APP_A=0 APP_B=1 APP_NOPE=1); eq "switches explain: conflict and unknown = exit 1" $? 1
  echo "$out" | grep -q '"conflict": true' && echo "$out" | grep -q '"unknown": \["APP_NOPE"\]'; ok "switches explain: names both in JSON" $?
  "$B/runkit-switches" explain APP_A=1 APP_B=1 | grep -q '"conflict": false'; ok "switches explain: no conflict is said" $?
  "$B/runkit-switches" status APP_B | grep -q 'note=y'; ok "switches: status prints the row" $?
  # registry v2 + the experiment engine: their own suite (test/test_experiment.py, one line per test there)
  # in three processes at a time: the end-to-end runs, the application lock, everything else
  py=$(command -v python3); X=$ROOT/test/test_experiment.py; mkdir -p "$T/x1" "$T/x2" "$T/x3"
  rest=$(sed -n 's/^class \([A-Za-z]*\)(unittest.TestCase).*/\1/p' "$X" | grep -v -x -e EndToEnd -e App)
  ( MPK_TEST_DIR=$T/x1 "$py" "$X" EndToEnd > "$T/x1.txt" 2>&1; echo $? > "$T/x1.rc" ) &
  ( MPK_TEST_DIR=$T/x2 "$py" "$X" App > "$T/x2.txt" 2>&1; echo $? > "$T/x2.rc" ) &
  MPK_TEST_DIR=$T/x3 "$py" "$X" $rest > "$T/x3.txt" 2>&1; echo $? > "$T/x3.rc"; wait
  out=$(cat "$T/x1.txt" "$T/x2.txt" "$T/x3.txt"; echo "Ran $(cat "$T"/x?.txt | awk '/^Ran /{n+=$2} END{print n+0}') tests"); rc=$(sort -n "$T"/x?.rc | tail -1)
  eq "switch registry v2 + experiment engine suite ($(echo "$out" | grep -E '^Ran ' | tail -1))" $rc 0
  [ $rc = 0 ] || for x in "$T"/x?.txt; do bash "$ROOT/../lib/show-failure.sh" "$x"; done
  unset MPK_RUNKIT_SWITCHES_LEDGER MPK_RUNKIT_SWITCHES_PREFIX
fi

# ---------------------------------------------------------------- guard: idle / helper activity / time / exit code
if want guard; then
  "$B/runkit-guard" -- bash -c 'exit 5' 2>/dev/null; eq "guard passes the command's exit code" $? 5
  "$B/runkit-guard" --idle-s 3 --gpu-busy 0 -- sleep 60 2>"$T/guard-idle.err"; rc=$?
  eq "guard aborts an idle job with 97" $rc 97
  grep -q 'RUNKIT-GUARD abort job idle' "$T/guard-idle.err"; ok "guard says why (idle)" $?
  "$B/runkit-guard" --max-s 2 -- sleep 60 2>/dev/null; eq "guard aborts a job past --max-s with 97" $? 97
  # a job that sleeps while a helper process (matched by --activity-re) burns CPU is not idle
  bash -c 'exec -a rkhelperbusy perl -e "\$e=time+9; while(time<\$e){}"' & hp=$!
  "$B/runkit-guard" --idle-s 3 --gpu-busy 0 --activity-re rkhelperbusy --helper-cpu 20 -- sleep 6 2>"$T/guard-help.err"; rc=$?
  eq "guard: helper activity (MTLCompilerService-style) keeps a quiet job alive" $rc 0
  wait $hp 2>/dev/null
  echo 5 > "$T/free.txt"
  MPK_RUNKIT_GUARD_FREE_FILE="$T/free.txt" "$B/runkit-guard" --min-free 10 -- sleep 60 2>/dev/null; eq "guard aborts when free memory stays below the limit" $? 97
fi

# ---------------------------------------------------------------- attacks: the real fault each guard exists for (test_attacks.py)
if want attacks; then
  for c in Guard Start Timeout Jobs YieldTo Stall Pressure Remote SharedBuild RemoteDelete TimingLock Judges; do suite "attacks: $c" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/test_attacks.py" "$c"; done
fi
# takes real memory: a part of its own that runs when all others have ended (ALONE)
if want realmem; then suite "attacks: RealMemory" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/test_attacks.py" RealMemory; fi

# ---------------------------------------------------------------- suites that stood in the tree and that nobody ran
if want hushes; then
  for t in test_hush.py test_recordings.py test_hazards.py test_probejack_hazards.py test_bottlenecks.py test_gpucounters.py; do suite "$t" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/$t"; done
  mkdir -p "$T/dt" "$T/gc"; suite "test_difftrace.sh" env MPK_RUNKIT_TEST_DIR="$T/dt" bash "$ROOT/test/test_difftrace.sh"
  suite "test_gpucap.sh" env MPK_RUNKIT_TEST_DIR="$T/gc" bash "$ROOT/test/test_gpucap.sh"
fi
if want locks; then mkdir -p "$T/lk"; suite "test_lock.sh" env MPK_RUNKIT_TEST_DIR="$T/lk" bash "$ROOT/test/test_lock.sh"; fi

# ---------------------------------------------------------------- memfit / wired guard (injected fake limits)
if want memfit; then
  # 24 GB machine, 10 GB wired already, GPU limit 18 GB, nothing in use: floor = max(3 GB, 10 %) = 3 GB (3072 MB; 10 % = 2457)
  export MPK_RUNKIT_MEM_FAKE="memsize_mb=24576,wired_mb=10240,avail_mb=8000,gpu_limit_mb=18432,gpu_inuse_mb=0,ncpu=15"
  "$B/runkit-memfit" --need-mb 8000 2>/dev/null; eq "memfit: 10 GB wired + 8 GB on 24 GB fits" $? 0
  "$B/runkit-memfit" --need-mb 12000 2>"$T/mf.err"; eq "memfit: 10 GB wired + 12 GB refuses with 75" $? 75
  grep -q 'REFUSE' "$T/mf.err"; ok "memfit: says REFUSE" $?
  "$B/runkit-memfit" --need-mb 11264 2>/dev/null; eq "memfit: exactly the room (11264) fits" $? 0
  "$B/runkit-memfit" --need-mb 11265 2>/dev/null; eq "memfit: 1 MB past the floor edge (room 11264) refuses" $? 75
  MPK_RUNKIT_MEM_FAKE="memsize_mb=24576,wired_mb=1000,avail_mb=8000,gpu_limit_mb=18432,gpu_inuse_mb=12000,ncpu=15" "$B/runkit-memfit" --need-mb 8000 2>"$T/mf.err"; eq "memfit: GPU room (in use 12 GB of 18) refuses" $? 75
  grep -q 'GPU room' "$T/mf.err"; ok "memfit: names the GPU limit" $?
  "$B/runkit-memfit" --need-mb 100 --json 2>/dev/null | grep -q '"ok": true'; ok "memfit: --json" $?
  "$B/runkit-memfit" --need-mb 100 -- bash -c 'exit 9'; eq "memfit: runs the command when it fits, returns its code" $? 9
  "$B/runkit-memfit" --need-mb 99999 -- bash -c 'touch '"$T"'/memfit-ran'; [ ! -e "$T/memfit-ran" ]; ok "memfit: a refused command is not started" $?
  # the incident: 24 GB, 22.5 GB wired, 14 MB free
  MPK_RUNKIT_MEM_FAKE="memsize_mb=24576,wired_mb=23040,avail_mb=14,gpu_limit_mb=18432,gpu_inuse_mb=0,ncpu=15" "$B/runkit-memfit" --need-mb 1 2>/dev/null; eq "memfit: the panic state refuses even 1 MB" $? 75
  # runtime: the file changes while the job runs
  printf 'memsize_mb=24576,wired_mb=10000,avail_mb=8000,ncpu=15\n' > "$T/mem.txt"
  ( sleep 2; printf 'memsize_mb=24576,wired_mb=23000,avail_mb=14,ncpu=15\n' > "$T/mem.txt" ) &
  t0=$(date +%s)
  MPK_RUNKIT_MEM_FAKE_FILE="$T/mem.txt" "$B/runkit-guard" --wired-guard -- sleep 60 2>"$T/wg.err"; rc=$?
  eq "wired guard: aborts with 76 when wired grows past the floor" $rc 76
  [ $(( $(date +%s) - t0 )) -lt 8 ]; ok "wired guard: reacts within seconds" $?
  grep -q 'abort wired' "$T/wg.err"; ok "wired guard: says why" $?
  printf 'memsize_mb=24576,wired_mb=10000,avail_mb=8000,ncpu=15\n' > "$T/mem.txt"
  MPK_RUNKIT_MEM_FAKE_FILE="$T/mem.txt" "$B/runkit-guard" --wired-guard -- sleep 2 2>/dev/null; eq "wired guard: healthy machine, exit 0" $? 0
  unset MPK_RUNKIT_MEM_FAKE
fi

# ---------------------------------------------------------------- compare
if want compare; then
  printf 'a\t1\nb\t2\nc\t3\nd\t4\ne\t5\n' > "$T/off1.tsv"; printf 'a\t1\nb\t2\nc\t3\nd\tX\ne\t5\n' > "$T/off2.tsv"; printf 'a\t1\nb\tCHANGED\nc\t3\nd\tY\n' > "$T/on.tsv"
  out=$("$B/runkit-compare" digest "$T/off1.tsv" "$T/off2.tsv" "$T/on.tsv"); rc=$?
  eq "compare digest: exit 1 when a stable key differs" $rc 1
  echo "$out" | grep -q 'stable 4 noisy 1; ON differs on 1 stable keys \[.b.\]; ON missing 1'; ok "compare digest: noisy key d ignored, b reported, e missing apart ($out)" $?
  printf 'a\t1\nb\t2\nc\t3\n' > "$T/s1.tsv"; printf 'a\t1\nb\t2\nc\t3\n' > "$T/s2.tsv"; printf 'a\t1\nb\t2\nc\t3\n' > "$T/s3.tsv"
  printf 'k1\t10,20,30\nk2\t100,100\nk3\t0,0\n' > "$T/g1.tsv"; printf 'k1\t10,26,30\nk2\t100,100\nk3\t0,0\n' > "$T/g2.tsv"
  printf 'k1\t10,40,30\nk2\t100,100\nk3\t0,30\n' > "$T/g3.tsv"
  out=$("$B/runkit-compare" sig --floor 12 --noise-out "$T/noise.tsv" "$T/g1.tsv" "$T/g2.tsv" "$T/g3.tsv"); rc=$?
  eq "compare sig: exit 1 when a key moved more than its allowance" $rc 1
  echo "$out" | grep -q 'CHANGED k3 distance=30 allowed=12'; ok "compare sig: quiet key k3 changed by 30 > 12" $?
  echo "$out" | grep -q 'CHANGED k1 distance=20 allowed=18'; ok "compare sig: noisy key k1 (noise 6) allowance 18, change 20 reported" $?
  grep -q "^k1	6" "$T/noise.tsv"; ok "compare sig: noise file written" $?
  "$B/runkit-compare" sig --floor 12 "$T/g1.tsv" "$T/g2.tsv" "$T/g2.tsv" >/dev/null; eq "compare sig: change within noise allowance passes" $? 0
  # N >= 2 baselines: a key that differs only across the third run is noise; ON inside the baseline set is noise
  printf 'a\t1\nb\t2\nc\t3\nd\t4\ne\t5\n' > "$T/n3.tsv"; sed -i.bak 's/^c\t3/c\tZ/' "$T/n3.tsv"
  out=$("$B/runkit-compare" digest "$T/off1.tsv" "$T/off2.tsv" "$T/n3.tsv" "$T/on.tsv"); rc=$?
  eq "compare digest N=3: exit 1 (b still stable and differs)" $rc 1
  echo "$out" | grep -q 'stable 3 noisy 2; ON differs on 1 stable keys \[.b.\]'; ok "compare digest N=3: c becomes noisy only with the third run ($out)" $?
  echo "$out" | grep -q 'baselines 3; noisy keys with ON outside the baseline set 1 \[.d.\]'; ok "compare digest N=3: d (ON=Y not in {4,X,4}) listed apart" $?
  printf 'a\t1\nb\t2\nc\t3\nd\tX\ne\t5\n' > "$T/on2.tsv"
  "$B/runkit-compare" digest "$T/off1.tsv" "$T/off2.tsv" "$T/n3.tsv" "$T/on2.tsv" >/dev/null; eq "compare digest N=3: ON inside baseline set is noise, exit 0" $? 0
  "$B/runkit-compare" digest "$T/off1.tsv" "$T/off2.tsv" "$T/off1.tsv" "$T/off2.tsv" "$T/on.tsv" | grep -q 'baselines 4'; ok "compare digest N=4 accepted" $?
  printf 'k1\t10,32,30\n' > "$T/h1.tsv"; printf 'k1\t10,20,30\n' > "$T/h2.tsv"; printf 'k1\t10,26,30\n' > "$T/h3.tsv"
  printf 'k1\t10,50,30\n' > "$T/hon.tsv"
  out=$("$B/runkit-compare" sig --floor 12 "$T/g1.tsv" "$T/g2.tsv" "$T/h1.tsv" "$T/h3.tsv" "$T/hon.tsv"); rc=$?
  echo "$out" | grep -q 'noise_max=12'; ok "compare sig N=4: noise is the largest pairwise distance ($out)" $?
  printf 'k1\t10,28,30\nk2\t100,100\nk3\t0,0\n' > "$T/hin.tsv"
  "$B/runkit-compare" sig --floor 12 "$T/g1.tsv" "$T/g2.tsv" "$T/h1.tsv" "$T/hin.tsv" >/dev/null; eq "compare sig N=3: value inside the baseline range passes" $? 0
fi

# ---------------------------------------------------------------- timing: lock, wait, pause and resume by process group
if want timing; then
  export MPK_RUNKIT_TIMING_DIR=$T/timing; mkdir -p "$T/timing"
  "$B/runkit-timing" hold -- sh -c 'exit 9'; eq "timing hold passes the command's exit code" $? 9
  "$B/runkit-timing" status --quiet; eq "timing lock free after hold" $? 0
  ( "$B/runkit-timing" hold --label measured -- sleep 5 ) & holder=$!; sleep 1
  "$B/runkit-timing" status --quiet; eq "timing status: held" $? 1
  "$B/runkit-timing" hold --wait 1 -- true 2>/dev/null; eq "second hold gives up with 75" $? 75
  "$B/runkit-timing" job --wait 1 --poll 1 -- true 2>/dev/null; eq "job waits for the timing run, gives up with 75" $? 75
  wait $holder
  ( "$B/runkit-timing" job -- sh -c 'sleep 6; echo done > '"$T"'/timing-job.out' ) & sleep 1
  ( "$B/runkit-timing" hold -- sleep 3 ) & holder=$!; sleep 1
  "$B/runkit-timing" pause >/dev/null
  n=$(pgrep -f '^sleep 6$' | while read p; do ps -o state= -p $p; done | grep -c T); eq "pause stops the registered job's whole group" "$n" 1
  eq "pause leaves this script alone" "$(ps -o state= -p $$ | grep -c T)" 0
  "$B/runkit-timing" resume >/dev/null
  n=$(pgrep -f '^sleep 6$' | while read p; do ps -o state= -p $p; done | grep -c T); eq "resume continues it" "$n" 0
  wait; [ -f "$T/timing-job.out" ]; ok "the paused job finished" $?
  grep -q STOP "$T/timing/events.tsv" && grep -q CONT "$T/timing/events.tsv"; ok "events file has STOP and CONT" $?
  "$B/runkit-timing" job -- sh -c 'kill -TERM $$'; eq "job reports death by signal as 128+N" $? 143
  unset MPK_RUNKIT_TIMING_DIR
fi

# ---------------------------------------------------------------- jobs: wait, registry, start, slots, idle, caps, lint
if want jobs || want wait || want slots || want idle || want queue || want cap || want lint || want doctor || want prio || want class || want build || want relaunch || want drain || want limit || want hosts || want fifo || want shlock || want memq || want mark; then
  export MPK_RUNKIT_HOME=$T/jhome; rm -rf "$MPK_RUNKIT_HOME" 2>/dev/null; mkdir -p "$MPK_RUNKIT_HOME"
  export MPK_RUNKIT_HEAVY_LOCK=$T/jobs.lock MPK_RUNKIT_HEAVY_POLL=1 MPK_RUNKIT_JOBS_HEARTBEAT=1 MPK_RUNKIT_JOBS_IDLE_POLL=1
  export MPK_RUNKIT_HEAVY_GRACE=1 MPK_RUNKIT_FREE_MB_FAKE=8000
  export MPK_RUNKIT_MEM_FAKE="memsize_mb=24576,wired_mb=3072,avail_mb=15360,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15"   # not the cores and memory of this machine
  export MPK_RUNKIT_JOBS_DEFAULT_CLASS=heavy      # these blocks test the exclusive lock; the default (auto) has the sched blocks
  R=$B/runkit
  jf() { python3 -I -c 'import json,sys; v=json.load(open(sys.argv[1]+"/jobs/"+sys.argv[2]+".json")).get(sys.argv[3]); print("" if v is None else v)' "$MPK_RUNKIT_HOME" "$1" "$2"; }
  jid() { sed -n 's/^JOB \([^ ]*\) .*/\1/p' <<<"$1"; }
  # killed with its supervisor, once it has decided to run or to wait (before that it may have no pid yet); back when both are gone
  killjob() {
    looked "$1"; local w g; w=$(jf "$1" waiter); g=$(jf "$1" pgid)
    kill -9 "$w" 2>/dev/null; kill -9 -- "-$g" 2>/dev/null          # the supervisor first, or it may write down the end of its job
    [ -z "$w" ] || await "! ps -o stat= -p $w | grep -qv Z"; }
fi

if want wait; then
  # --pid / --done / --job; none of them has a command line another process could match
  sleep 2 & sp=$!
  t0=$(date +%s); "$R" wait --pid $sp >/dev/null; rc=$?; el=$(( $(date +%s) - t0 ))
  eq "wait --pid returns 0 when the process ends" $rc 0; [ $el -ge 1 ] && [ $el -le 6 ]; ok "wait --pid actually waited (${el}s)" $?
  sleep 30 & sp=$!
  "$R" wait --pid $sp --timeout 1 >/dev/null; eq "wait --pid --timeout gives up with 75 while the process lives" $? 75
  kill $sp; wait $sp 2>/dev/null
  rm -f "$T/done-flag"; ( sleep 1; touch "$T/done-flag" ) &
  "$R" wait --done "$T/done-flag" --timeout 10 >/dev/null; eq "wait --done returns 0 when the file appears" $? 0
  "$R" wait --done "$T/never-flag" --timeout 1 >/dev/null; eq "wait --done --timeout gives up with 75" $? 75
  "$R" wait >/dev/null 2>&1; eq "wait with no selector is a usage error (2)" $? 2
  "$R" wait --pid 1 --done x >/dev/null 2>&1; eq "wait with two selectors is a usage error (2)" $? 2
  "$R" wait --job nosuch-job >/dev/null 2>&1; eq "wait --job of an unknown job is 3" $? 3
  # The failure this tool exists to prevent: a wait that matches command lines (its own, its launcher's) instead of a pid.
  sleep 3 & sp=$!
  timeout_run() { # run a command for at most N s; 124 when it had to be killed
    perl -e 'my $t=shift; my $p=fork; if(!$p){exec @ARGV or die} $SIG{ALRM}=sub{kill "KILL",$p; exit 124}; alarm $t; waitpid($p,0); exit($?>>8)' "$@"; }
  timeout_run 8 bash -c '"'"$R"'" wait --pid '$sp' >/dev/null; echo ended SELFMATCH-MARK' >/dev/null 2>&1; rc=$?
  eq "runkit wait inside a command line that contains the pattern ends" $rc 0
  wait
fi

if want jobs; then
  # start: returns only once the job really runs; prints the state
  out=$("$R" start --name t1 -- sleep 30); rc=$?; J1=$(jid "$out")
  eq "start exits 0" $rc 0
  case "$out" in *"state=running"*) ok "start printed state=running" 0;; *) ok "start printed state=running ($out)" 1;; esac
  pid=$(sed -n 's/.* pid=\([0-9]*\).*/\1/p' <<<"$out"); kill -0 "$pid" 2>/dev/null; ok "the job pid printed by start is alive when start returns" $?
  [ -n "$(jf "$J1" waiter)" ] && kill -0 "$(jf "$J1" waiter)" 2>/dev/null; ok "record names a live supervisor" $?
  # heartbeat advances
  h1=$(jf "$J1" heartbeat); sleep 2.3; h2=$(jf "$J1" heartbeat)
  python3 -c "import sys; sys.exit(0 if float('$h2') > float('$h1') else 1)"; ok "heartbeat advances while the job runs" $?
  # a second exclusive job queues behind a LIVE waiter, and start says so
  out2=$("$R" start -- sleep 30); rc=$?; J2=$(jid "$out2")
  eq "start of a queued job exits 0" $rc 0
  case "$out2" in *"state=queued"*) ok "start printed state=queued" 0;; *) ok "start printed state=queued ($out2)" 1;; esac
  kill -0 "$(jf "$J2" waiter)" 2>/dev/null; ok "queued job has a live waiter" $?
  lst=$("$R" jobs); rc=$?
  eq "jobs exits 0 with no lost job" $rc 0
  echo "$lst" | grep "$J1" | grep -q RUNNING; ok "jobs lists the running job" $?
  echo "$lst" | grep "$J2" | grep -q QUEUED; ok "jobs lists the queued job" $?
  echo "$lst" | grep -q '^JOBS queued=1 running=1 lost=0'; ok "jobs summary counts queued=1 running=1 lost=0" $?
  "$R" wait --job "$J1" --timeout 1 >/dev/null; eq "wait --job times out with 75 while the job runs" $? 75
  # kill the running one: it died of a signal, wait says so, and the queued one takes over
  kill -TERM -- "-$(jf "$J1" pgid)"
  "$R" wait --job "$J1" --timeout 10 >/dev/null; eq "wait --job: job killed by TERM returns 143" $? 143
  sleep 2; eq "queued job started once the lock freed" "$(jf "$J2" state)" running
  killjob "$J2"; sleep 1
  # LOST (queued, waiter killed): found by `jobs`, recorded, wait says 70
  out=$("$R" start -- sleep 30); JA=$(jid "$out")
  out=$("$R" start -- sleep 30); JB=$(jid "$out")
  eq "second job is queued" "$(jf "$JB" state)" queued
  kill -9 "$(jf "$JB" waiter)"; sleep 0.3
  lst=$("$R" jobs); rc=$?
  eq "jobs exits 1 when a job is lost" $rc 1
  echo "$lst" | grep "$JB" | grep -q 'LOST.*waiter process .* is gone'; ok "jobs reports the queued-without-waiter job as LOST with the reason" $?
  eq "the lost state is recorded in the job file" "$(jf "$JB" state)" lost
  "$R" wait --job "$JB" >/dev/null; eq "wait --job of a lost job returns 70" $? 70
  "$R" jobs --ack-lost >/dev/null; "$R" jobs >/dev/null; eq "after --ack-lost jobs exits 0 again" $? 0
  # LOST (running, supervisor killed -9): the orphan is named
  kill -9 "$(jf "$JA" waiter)"; sleep 0.3
  "$R" jobs 2>&1 | grep "$JA" | grep -q 'STILL RUNNING'; ok "running job whose supervisor died is LOST and its orphan is named" $?
  killjob "$JA"; "$R" jobs --ack-lost >/dev/null
  # pid reuse: a live pid that is not runkit's must not count as the waiter
  sleep 20 & other=$!
  python3 -I - "$MPK_RUNKIT_HOME" "$other" <<'PY'
import json, sys, time
h, pid = sys.argv[1], int(sys.argv[2])
r = dict(id="fake-reuse", name="", cmd=["x"], cwd="/", **{"class": "heavy"}, slots=0, exclusive=True, cap_s=0, idle_min=0,
         kill_idle=False, min_free_mb=0, wait_max=1, out="", result="", state="running", outcome="", reason="", rc=None,
         sig=None, exit=None, queued_at=time.time(), started_at=time.time(), finished_at=None, heartbeat=time.time(),
         waiter=pid, pid=pid, pgid=pid, ready=True, waiting="", idle=None, idle_events=0, host_pid=0)
json.dump(r, open(h + "/jobs/fake-reuse.json", "w"))
PY
  "$R" jobs --job fake-reuse | grep -q LOST; ok "a reused pid (not runkit) is not mistaken for the supervisor" $?
  kill $other; wait $other 2>/dev/null
  "$R" jobs --ack-lost >/dev/null
  # finished: own rc is kept apart from the wrapper's
  out=$("$R" start -- bash -c 'exit 3'); J3=$(jid "$out"); "$R" wait --job "$J3" >"$T/w3.out"; rc=$?
  eq "wait --job: a job that exited 3 gives 1" $rc 1; grep -q 'rc=3' "$T/w3.out"; ok "the wait line shows the job's own rc=3" $?
  out=$("$R" start -- bash -c 'echo hello'); J4=$(jid "$out"); "$R" wait --job "$J4" >/dev/null; eq "wait --job: rc 0 gives 0" $? 0
  grep -q hello "$(jf "$J4" out)"; ok "job output went to its out file" $?
  # refused by pre_hook
  printf '#!/bin/bash\nexit 78\n' > "$T/jhook.sh"; chmod +x "$T/jhook.sh"
  out=$(MPK_RUNKIT_HEAVY_PRE_HOOK="$T/jhook.sh" "$R" start -- true); rc=$?
  eq "start of a job refused by pre_hook exits 7" $rc 7; echo "$out" | grep -q 'outcome=refused'; ok "start says outcome=refused" $?
  "$R" jobs --json | python3 -I -c 'import sys,json; [json.loads(l) for l in sys.stdin]'; ok "jobs --json is one JSON object per line" $?
  "$R" jobs --prune 0 >/dev/null; eq "jobs --prune runs" $? 0
fi

if want slots; then
  export MPK_RUNKIT_HEAVY_LOCK=$T/slots.lock
  mkdir -p "$T/conc"; : > "$T/conc.log"
  sj() { # a slot job that records how many run at once
    "$B/runkit-heavy" --slots 2 --class check -- bash -c 'touch "'"$T"'/conc/$$"; ls "'"$T"'/conc" | wc -l >> "'"$T"'/conc.log"; sleep 1.5; rm -f "'"$T"'/conc/$$"' 2>/dev/null; }
  sj & sj & sj & sj & wait
  eq "slots: 4 jobs with --slots 2 never exceed 2 at once" "$(tr -d ' ' < "$T/conc.log" | sort -n | tail -1)" 2
  eq "slots: and did reach 2" "$(tr -d ' ' < "$T/conc.log" | grep -c '^2$')" "$(tr -d ' ' < "$T/conc.log" | grep -c '^2$')"
  grep -q '^2$' <(tr -d ' ' < "$T/conc.log"); ok "slots: two jobs really ran side by side" $?
  # exclusive waits for slots to drain
  : > "$T/ord"
  ( "$B/runkit-heavy" --slots 2 --class check -- bash -c 'echo s-start >> '"$T"'/ord; for i in $(seq 1 600); do [ -e '"$T"'/s-go ] && break; sleep 0.1; done; echo s-end >> '"$T"'/ord' 2>/dev/null ) &
  for i in $(seq 1 100); do grep -q s-start "$T/ord" && break; sleep 0.1; done   # the slot job is really running
  ( "$B/runkit-heavy" -- bash -c 'echo x-start >> '"$T"'/ord; sleep 1; echo x-end >> '"$T"'/ord' 2>/dev/null ) &
  for i in $(seq 1 100); do "$R" jobs | grep -q QUEUED && break; sleep 0.1; done   # the exclusive job is waiting for the slot to drain
  # heavy-wait must also see the slot job (same lock, shared)
  MPK_RUNKIT_HEAVY_WAIT_MAX=1 "$B/runkit-heavy-wait" 2>/dev/null; eq "heavy-wait gives up with 75 while a slot job runs" $? 75
  touch "$T/s-go"   # only now may the slot job end: a fixed length is over too soon on a slow machine
  # a slot job started while the exclusive one is waiting/running does not start beside it
  ( "$B/runkit-heavy" --slots 2 --class check -- bash -c 'echo t-start >> '"$T"'/ord; echo t-end >> '"$T"'/ord' 2>/dev/null ) &
  wait
  eq "exclusive waited for the slot job; a later slot job did not start beside it" "$(tr '\n' ' ' < "$T/ord")" "s-start s-end x-start x-end t-start t-end "
  # free-RAM gate and unambiguous codes
  MPK_RUNKIT_FREE_MB_FAKE=100 "$B/runkit-heavy" --slots 2 --class check --min-free-mb 500 --wait-max 2 --result "$T/res-ram" -- true 2>/dev/null; rc=$?
  eq "slot job waits on low free RAM, gives up with 75" $rc 75
  grep -q '^outcome=gave-up' "$T/res-ram" && grep -q 'RAM' "$T/res-ram"; ok "result file: outcome=gave-up, reason names RAM" $?
  grep -q '^job_rc=$' "$T/res-ram"; ok "result file: job_rc is empty when the job never ran" $?
  echo 100 > "$T/ram"; ( sleep 2; echo 9000 > "$T/ram" ) &
  MPK_RUNKIT_FREE_MB_FAKE= MPK_RUNKIT_FREE_MB_FAKE_FILE="$T/ram" "$B/runkit-heavy" --slots 2 --class check --min-free-mb 500 --wait-max 15 -- true 2>/dev/null
  eq "slot job starts once RAM is free again" $? 0
  "$B/runkit-heavy" --result "$T/res-own" -- bash -c 'exit 75' 2>/dev/null; rc=$?
  eq "a job that exits 75 itself gives 75" $rc 75
  grep -q '^outcome=failed' "$T/res-own" && grep -q '^job_rc=75$' "$T/res-own"; ok "result file tells the job's own 75 (outcome=failed job_rc=75) from lock-busy" $?
  ( "$B/runkit-heavy" -- sleep 3 2>/dev/null ) & sleep 0.7
  "$B/runkit-heavy" --wait-max 1 --result "$T/res-busy" -- true 2>/dev/null; rc=$?
  eq "lock busy gives 75" $rc 75; grep -q '^outcome=gave-up' "$T/res-busy" && grep -q '^job_rc=$' "$T/res-busy"; ok "result file: lock busy is outcome=gave-up with no job_rc" $?
  wait
  "$B/runkit-heavy" --slots 0 -- true 2>/dev/null; eq "--slots 0 is a usage error" $? 2
  export MPK_RUNKIT_HEAVY_LOCK=$T/jobs.lock
fi

if want idle; then
  out=$("$R" start --idle-min 0.03 -- sleep 60); JI=$(jid "$out"); sleep 5
  "$R" jobs | grep "$JI" | grep -q 'IDLE'; ok "idle watchdog reports a ~0% CPU job without killing it" $?
  eq "idle job (report only) is still running" "$(jf "$JI" state)" running
  [ "$("$R" jobs | sed -n 's/^JOBS.* idle=\([0-9]*\)$/\1/p')" = 1 ]; ok "jobs summary counts idle=1" $?
  killjob "$JI"; "$R" jobs --ack-lost >/dev/null
  t0=$(date +%s)
  "$B/runkit-heavy" --idle-min 0.03 --kill-idle --result "$T/res-idle" -- sleep 60 2>/dev/null; rc=$?; el=$(( $(date +%s) - t0 ))
  eq "--kill-idle kills an idle job: exit 71" $rc 71; [ $el -lt 20 ]; ok "idle kill came promptly (${el}s)" $?
  grep -q '^outcome=idle-killed' "$T/res-idle" && grep -q 'idle watchdog' "$T/res-idle"; ok "idle kill is recorded with its reason" $?
  # a busy job is not idle (CPU), and a quiet-CPU job that writes output is not idle (output growth)
  "$B/runkit-heavy" --idle-min 0.03 --kill-idle --timeout 6 -- bash -c 'while :; do :; done' 2>/dev/null; eq "a CPU-bound job is not killed as idle (hits the cap, 124)" $? 124
  "$B/runkit-heavy" --idle-min 0.15 --kill-idle --out "$T/idle-out.txt" -- bash -c 'for i in $(seq 48); do echo line $i; sleep 0.25; done' 2>/dev/null
  eq "a job that keeps writing output is not idle" $? 0
fi

if want queue; then
  export MPK_RUNKIT_HEAVY_POLL=0.2
  Q=$T/queue; mkdir -p "$Q"
  # the rule on injected records: a job of one thread held 13 min, four jobs behind it, one of them exclusive
  cat > "$Q/rule.py" <<'PY'
import sys
sys.path.insert(0, sys.argv[1] + "/lib")
import runkit_jobs as J
T = 10000.0
def rec(i, state, cls, held=0, waited=0, excl=False, **kw):
    r = dict(id=i, cmd=["job-" + i], name="", exclusive=excl, queued_at=T - waited, started_at=T - held, pid=1,
             output_visible=True, output_at=None, **{"class": cls})
    r.update(kw)
    return r, state
holder = rec("h", "running", "build", held=780)
behind = [rec("w1", "queued", "build", waited=600), rec("x", "queued", "measured", waited=500, excl=True),
          rec("w2", "queued", "check", waited=300), rec("w3", "queued", "build", waited=200)]
run = lambda recs: J.queue_report(recs, T, 360.0, 120.0)
what = sys.argv[2]
r = run([holder] + behind)
if what == "alone":
    print(len(run([holder])))
elif what == "short":
    print(len(run([rec("h", "running", "build", held=200)] + behind)))
elif what == "fresh":
    print(len(run([holder, rec("w", "queued", "build", waited=30)])))
elif what == "case":
    print(len(r), r[0]["id"], int(r[0]["held_s"]), r[0]["class"], ",".join(q["id"] for q in r[0]["waiting"]), r[0]["blocking_exclusive"])
elif what == "class":
    other = [rec("w", "queued", "check", waited=600)]
    print(len(run([holder] + other)), len(run([rec("h", "running", "heavy", held=780, excl=True)] + other)))
elif what == "again":
    said = {}
    print(*[len(J.due(r, said, t, 900.0)) for t in (T, T + 60, T + 899, T + 900)])
elif what == "off":
    print(len(J.queue_report([holder] + behind, T, 0.0, 120.0)))
elif what == "line":
    r[0]["cores"] = 0.97
    print(J.report_line(r[0]))
PY
  qr() { python3 -I "$Q/rule.py" "$ROOT" "$1"; }
  eq "queue: held long with nobody waiting is not reported" "$(qr alone)" 0
  eq "queue: a short hold is not reported" "$(qr short)" 0
  eq "queue: a job that has only just queued does not count as waiting" "$(qr fresh)" 0
  eq "queue: the case: one report, all four waiters, the exclusive one named" "$(qr case)" "1 h 780 build w1,x,w2,w3 x"
  eq "queue: another class waits behind an exclusive holder, not behind a slot holder" "$(qr class)" "0 1"
  eq "queue: said once, then again only after the interval" "$(qr again)" "1 0 0 1"
  eq "queue: hold_min 0 turns it off" "$(qr off)" 0
  qr line | grep -q 'QUEUE job h (job-h) class=build has held its slot 13 min, cores=0.97, no output since it started; 4 waiting: .*x (class=measured exclusive) 8.3 min.*exclusive job x is queued'; ok "queue: the line says time, cores, output, waiters and the exclusive job" $?
  # real jobs, short limits
  export MPK_RUNKIT_JOBS_HOLD_MIN=0.03 MPK_RUNKIT_JOBS_WAIT_MIN=0.01 MPK_RUNKIT_JOBS_WATCH_EVERY=0.3
  out=$("$R" start --class check --slots 1 -- bash -c 'while :; do :; done'); JS=$(jid "$out"); sleep 3
  eq "queue: a real job held long with nobody waiting is silent" "$("$R" jobs --report)" ""
  "$R" wait --report --timeout 1 >/dev/null; eq "queue: wait --report times out with 75 when there is nothing" $? 75
  out=$("$R" start --class check --slots 1 -- true); JW=$(jid "$out")
  # What the holder really got, measured beside the report: a loaded machine gives a busy loop less than a core.
  cpu_at() { echo "$(python3 -c 'import time; print(time.time())') $(ps -o time= -p "$(jf "$JS" pid)" | awk -F: '{s = 0; for (i = 1; i <= NF; i++) s = s * 60 + $i; print s}')"; }
  c0=$(cpu_at)
  "$R" wait --report --timeout 60 > "$Q/wait.out"; eq "queue: wait --report ends at the first report" $? 0
  c1=$(cpu_at)
  grep -q "QUEUE job $JS .*cores=[01]\.[0-9]*, no output since it started; 1 waiting: $JW" "$Q/wait.out"; ok "queue: it names the holder, its cores and the waiter" $?
  got=$(awk -F'cores=' '/QUEUE/{split($2,a,","); print a[1]; exit}' "$Q/wait.out")
  echo "$c0 $c1 $got" | awk '{rate = ($4 - $2) / ($3 - $1); floor = rate / 2 < 0.3 ? rate / 2 : 0.3; printf "  | cores=%s, measured beside it %.2f\n", $5, rate; exit !($5 > 0 && $5 >= floor)}'; ok "queue: cores are the CPU really used" $?
  "$R" jobs | grep -q "QUEUE job $JS "; ok "queue: jobs shows it" $?
  "$R" jobs | tail -1 | grep -q '^JOBS queued=1 '; ok "queue: the JOBS summary stays the last line" $?
  "$R" jobs --report --json | python3 -I -c 'import json,sys; x=json.loads(sys.stdin.readline()); sys.exit(0 if x["id"]==sys.argv[1] and x["waiting"][0]["id"]==sys.argv[2] else 1)' "$JS" "$JW"; ok "queue: --report --json" $?
  "$R" jobs --watch --every 0.2 > "$Q/watch.out" & wp=$!; end=$((SECONDS + 60))
  while [ $SECONDS -lt $end ] && ! grep -q "QUEUE job $JS " "$Q/watch.out"; do sleep 0.2; done
  sleep 4; kill $wp; wait $wp 2>/dev/null      # several more intervals: it must not say it again
  eq "queue: watch says it once inside the interval" "$(grep -c "QUEUE job $JS " "$Q/watch.out")" 1
  eq "queue: the waiting job says it once in its log" "$(grep -c "waiting: QUEUE job $JS " "$MPK_RUNKIT_HOME/jobs/$JW.log")" 1
  eq "queue: report only, the holder still runs" "$(jf "$JS" state)" running
  killjob "$JS"; "$R" wait --job "$JW" --timeout 20 >/dev/null; "$R" jobs --ack-lost >/dev/null
  # last output: a file is watched; for a pipe the copy that runkit keeps
  "$B/runkit-heavy" --class check --slots 2 -- bash -c 'echo hello; sleep 9' > "$Q/fg.out" 2>&1 & f1=$!
  ( "$B/runkit-heavy" --class check --slots 2 -- sleep 9 2>&1 | cat >/dev/null ) & f2=$!; sleep 1
  "$R" start --class check --slots 2 -- true >/dev/null; sleep 3; out=$("$R" jobs --report)
  echo "$out" | grep -q 'echo hello.*last output .* ago'; ok "queue: last output of a job redirected to a file" $?
  echo "$out" | grep -q 'sleep 9.*no output since it started'; ok "queue: last output of a job in a pipe" $?
  wait $f1 $f2
  unset MPK_RUNKIT_HEAVY_POLL MPK_RUNKIT_JOBS_HOLD_MIN MPK_RUNKIT_JOBS_WAIT_MIN MPK_RUNKIT_JOBS_WATCH_EVERY
fi

if want cap; then
  out=$("$R" start --class check -- true); JC=$(jid "$out"); "$R" wait --job "$JC" >/dev/null
  eq "class check default cap is 1800 s" "$(jf "$JC" cap_s)" 1800
  out=$("$R" start --class build -- true); JC=$(jid "$out"); "$R" wait --job "$JC" >/dev/null
  eq "class build has no cap by default" "$(jf "$JC" cap_s)" 0
  out=$("$R" start --class build --timeout 7 -- true); JC=$(jid "$out"); "$R" wait --job "$JC" >/dev/null
  eq "--timeout overrides the class cap" "$(jf "$JC" cap_s)" 7
  eq "MPK_RUNKIT_CAPS_<CLASS> sets a class cap" "$(MPK_RUNKIT_CAPS_TEST=11 "$R" start --class test -- true | sed -n 's/^JOB \([^ ]*\) .*/\1/p' | while read i; do sleep 0.5; jf "$i" cap_s; done)" 11
  "$B/runkit-heavy" --class check --timeout 2 --result "$T/res-cap" -- sleep 60 2>/dev/null; rc=$?
  eq "a cap kill exits 124" $rc 124
  grep -q '^outcome=cap' "$T/res-cap" && grep -q 'wall cap of class check exceeded' "$T/res-cap"; ok "the cap kill is recorded with its reason" $?
  out=$(MPK_RUNKIT_CAPS_CHECK=2 "$R" start --class check -- sleep 60); JC=$(jid "$out")
  "$R" wait --job "$JC" --timeout 20 >/dev/null; eq "wait --job of a cap-killed job returns 124" $? 124
  eq "job record: outcome=cap" "$(jf "$JC" outcome)" cap
  "$R" jobs --all | grep "$JC" | grep -q 'reason: wall cap'; ok "jobs shows the cap reason" $?
  "$B/runkit-heavy" --class build --timeout 0 -- bash -c 'sleep 1' 2>/dev/null; eq "--timeout 0 means no cap" $? 0
fi

if want drain; then
  # --drain-max: a job that runs alone must not keep the machine idle behind a long job
  export MPK_RUNKIT_HEAVY_POLL=0.2 MPK_RUNKIT_SCHED_POLL=0.2
  seed() { PYTHONPATH="$ROOT/lib" python3 -c 'import sys, runkit_sched as s; s.record(sys.argv[1], s.machine(), dict(id="seed", mem_mb=10, wired_mb=None, wired_src="no GPU use seen", cores=1, seconds=float(sys.argv[2]), gpu=False, full=True, at=0))' "$1" "$2"; }
  st() { jf "$1" state; }
  gone() { "$R" wait --job "$1" --timeout $NEVER >/dev/null 2>&1; }   # an event: the job ended
  stop() { for j in "$@"; do kill "$(jf "$j" waiter)" 2>/dev/null; gone "$j"; done; }
  rm -f "$T/drain-release"
  seed longjob 1800
  JH=$(jid "$("$R" start --class check --slots 2 --kind longjob -- bash -c "$hold" "$T/never")")
  # control: with no limit the waiting job keeps a free slot empty
  JM=$(jid "$("$R" start --class measured --drain-max 0 -- true)"); looked $JM
  JB=$(jid "$("$R" start --class check --slots 2 -- true)"); looked $JB
  eq "drain: with --drain-max 0 a waiting measured job keeps a free slot idle (the control)" "$(st "$JB")" queued
  stop "$JM"; gone "$JB"
  JM=$(jid "$("$R" start --class measured --drain-max 30 --priority 5 -- true)"); looked $JM
  JB=$(jid "$("$R" start --class check --slots 2 -- true)"); gone "$JB"
  eq "drain: behind a job with 30 min to go it stands aside, and a lower priority job starts" "$(st "$JB") $(st "$JM")" "finished queued"
  out=$("$R" jobs --report); echo "$out" | grep -q "QUEUE job $JM .*--drain-max 30s stands aside for .*, blocks nobody; waits for $JH .* left"
  ok "drain: the report says who it waits for and that it blocks nobody" $?
  stop "$JM" "$JH"
  # no history: it may close the queue, until the limit
  JH=$(jid "$("$R" start --class check --slots 2 --kind nohistory --timeout 0 -- bash -c "$hold" "$T/drain-release")")
  JM=$(jid "$("$R" start --class measured --drain-max 25 -- true)"); looked $JM
  out=$("$R" jobs --report); echo "$out" | grep -q "QUEUE job $JM .*closes the queue for .*waits for $JH "
  ok "drain: inside the limit the report says it closes the queue, and after whom" $?
  JB=$(jid "$("$R" start --class check --slots 2 -- true)")
  eq "drain: inside the limit the others wait" "$(st "$JB")" queued
  gone "$JB"
  eq "drain: when the limit passes it gives its place back" "$(st "$JB") $(st "$JH") $(st "$JM")" "finished running queued"
  : > "$T/drain-release"; gone "$JM"
  eq "drain: it runs once the job that was too long has ended" "$(jf "$JM" outcome)" ok
  # the same for a timing job, admitted by memory
  seed longfit 1800
  JH=$(jid "$("$R" start --class auto --kind longfit --need-mb 32 --cores 1 -- bash -c "$hold" "$T/never")"); looked $JH
  JM=$(jid "$("$R" start --class timing --drain-max 30 --need-mb 32 -- true)"); looked $JM
  JB=$(jid "$("$R" start --class auto --kind short --need-mb 32 --cores 1 -- true)"); gone "$JB"
  eq "drain: a timing job stands aside too" "$(st "$JB") $(st "$JM")" "finished queued"
  stop "$JM" "$JH"
  "$R" start --class check --slots 2 --drain-max 5 -- true >/dev/null 2>&1; eq "drain: --drain-max on a slot job is a usage error" $? 2
  # no history, or past it: the wall cap says how long a job may go on, and the queue is not closed for it
  seed pasthistory 0.5
  for kind in unseen pasthistory; do
    JH=$(jid "$("$R" start --class check --slots 2 --kind $kind --timeout 120 -- bash -c "$hold" "$T/h-$kind")"); [ $kind = pasthistory ] && sleep 3.5
    JM=$(jid "$("$R" start --class measured --drain-max 30 -- true)"); looked $JM
    w=$(jf "$JM" waiting); JB=$(jid "$("$R" start --class check --slots 2 -- true)"); gone "$JB"
    case $w in ("waits for $JH,"*"does not hold the queue") w=says ;; esac
    eq "drain: $kind job with a long cap: the exclusive job does not close the queue, and says whom it waits for" "$(st "$JB") $w" "finished says"
    : > "$T/h-$kind"; gone "$JM" 20; eq "drain: ... and runs when that job has ended" "$(jf "$JM" outcome) $(st "$JH")" "ok finished"
  done
  # a sure turn: slots that are refilled all the time must not keep a job that runs alone out for ever
  W=$T/drain; mkdir -p "$W"; rm -f "$W"/*
  faulty() { # faulty NAME SED: a copy of the tool with a fault in it; it must differ and still run
    local w=$W/$1/runkit; rm -rf "$W/$1"; mkdir -p "$w"; cp -R "$ROOT/bin" "$ROOT/lib" "$w/"; cp -R "$ROOT/../lib" "$W/$1/lib"
    sed "$2" "$ROOT/lib/runkit_jobs.py" > "$w/lib/runkit_jobs.py"; ! cmp -s "$ROOT/lib/runkit_jobs.py" "$w/lib/runkit_jobs.py" && "$w/bin/runkit" jobs >/dev/null 2>&1; [ $? -le 1 ]; }
  handover() { # handover RUNKIT KIND: until $W/stop, the next job of KIND is started (and the job in $W/m has looked at it)
    local i=0 j          # before the one before it is let end: the slots are never found free by chance
    while [ ! -e "$W/stop" ]; do
      i=$((i + 1)); j=$(jid "$("$1" start --class check --slots 2 --kind $2 --timeout 0 -- bash -c "$hold" "$W/go.$i")"); echo "$j" >> "$W/fed"
      if [ -s "$W/m" ]; then looked "$(cat "$W/m")"; fi
      [ $i -gt 1 ] && : > "$W/go.$((i - 1))"; echo $i > "$W/hands"; sleep 0.1
    done; : > "$W/go.$i"; }
  fed() { # fed RUNKIT KIND HANDOVERS PATIENCE START-OPTIONS... -> M's state after that many handovers, or as soon as it ended
    local r=$1 kind=$2 n=$3 pat=$4 f i M h; shift 4; rm -f "$W/stop" "$W/fed" "$W/m" "$W/hands" "$W"/go.*
    handover "$r" $kind & f=$!
    await '[ -s "$W/hands" ]'
    M=$(jid "$(MPK_RUNKIT_JOBS_DRAIN_PATIENCE_S=$pat "$r" start --class measured "$@" -- true)"); h=$(cat "$W/hands"); echo "$M" > "$W/m"
    await '[ "$(st "$M")" = finished ] || { [ '$n' -gt 0 ] && [ "$(cat "$W/hands")" -ge '$((h + n))' ]; }'
    st "$M"; : > "$W/stop"; wait $f; gone "$M"; for i in $(cat "$W/fed"); do gone "$i"; done; }
  seed refill 30
  refilled() { fed "$1" refill $2 1200 --drain-max 1; }      # refilled RUNKIT HANDOVERS (0 = until it ran)
  eq "drain: slots that are refilled all the time do not starve it: each drain given up makes the next longer" "$(refilled "$R" 0)" finished
  faulty same 's/2 \*\* min(n, 20)/1/'; ok "drain: the fault of a drain that never grows is in" $?
  eq "drain: with that fault it is still waiting, so the check sees it" "$(refilled "$W/same/runkit/bin/runkit" 8)" queued
  # one drain for all of them: they run one after the other, before the slot job that came later.
  # No step leans on how fast the machine is: the slot job holds until all the others are queued, and each job that runs
  # alone stays until the next has closed the queue behind it (which it does at its next poll). Both waits have an end.
  cat > "$W/until.py" <<'PY'
import fcntl, os, sys, time


def ready():
    if sys.argv[1] != "closed":
        return os.path.exists(sys.argv[1])
    gate = open(os.environ["MPK_RUNKIT_HEAVY_HELD"] + ".gate")
    try:
        fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    fcntl.flock(gate, fcntl.LOCK_UN)
    return False


for _ in range(20 * int(sys.argv[2])):  # runkit-lint: ok (Python, not a shell loop)
    if ready():
        sys.exit(0)
    time.sleep(0.05)
sys.exit("waited too long for " + sys.argv[1])
PY
  shared() { # shared RUNKIT -> "what the second says | the order in which they ran"
    local r=$1 H1 M1 M2 M3 S w next="python3 $W/until.py closed 15"; rm -f "$W/order" "$W/go"
    H1=$(jid "$("$r" start --class check --slots 2 --kind held --timeout 0 -- python3 "$W/until.py" "$W/go" 60)")
    M1=$(jid "$("$r" start --class measured --drain-max 600 -- sh -c "echo m1 >> $W/order; $next")")
    M2=$(jid "$("$r" start --class measured --drain-max 600 -- sh -c "echo m2 >> $W/order; $next")")
    M3=$(jid "$("$r" start --class measured --drain-max 600 -- sh -c "echo m3 >> $W/order")")
    S=$(jid "$("$r" start --class check --slots 2 -- sh -c "echo slot >> $W/order")")
    w=$(jf "$M2" waiting); : > "$W/go"      # `start` answers once a job has said why it waits: all are in line now
    for i in $H1 $M1 $M2 $M3 $S; do gone $i; done
    case $w in ("shares the drain of job $M1"*) w=shares ;; (*) w=alone ;; esac
    echo "$w | $(tr '\n' ' ' < "$W/order")"; }
  eq "drain: several jobs that run alone share one drain and run one after the other" "$(shared "$R")" "shares | m1 m2 m3 slot "
  faulty own 's/return sorted(others + \[j.d\], key.*/return [j.d]/'; ok "drain: the fault of a drain of its own is in" $?
  out=$(shared "$W/own/runkit/bin/runkit")
  eq "drain: with that fault the second does not share, so the check sees it" "${out%% *} $(echo "${out#*| }" | tr ' ' '\n' | grep -c '^m')" "alone 3"
  faulty nocap 's/if not left and r.get("cap_s"):/if False:/'; ok "drain: the fault of a cap not looked at is in" $?
  # each step waits for the state of the one before: the long job holds until it is told, and the third comes when the queue is closed
  rm -f "$W/go"
  JH=$(jid "$("$R" start --class check --slots 2 --kind unseen2 --timeout 120 -- python3 "$W/until.py" "$W/go" 900)")
  JM=$(jid "$("$W/nocap/runkit/bin/runkit" start --class measured --drain-max 600 -- true)")
  await '[[ $(jf "$JM" waiting) == "the heavy lock is busy"* ]]'       # it has closed the queue and waits for the lock
  JB=$(jid "$("$R" start --class check --slots 2 -- true)")       # answers when the job runs or has said why it waits
  eq "drain: with that fault it closes the queue for the long job, so the check sees it" "$(st "$JB") $(st "$JH")" "queued running"
  : > "$W/go"
  for j in $JM $JB $JH; do gone $j; done
  # standing aside has an end: a queue that always has a new long job
  seed longrefill 1800
  eq "drain: standing aside without end: with a new long job always there it never runs (today's rule, patience 0)" "$(fed "$R" longrefill 6 0 --drain-max 1)" queued
  eq "drain: after its patience it holds the queue and runs when the running jobs end" "$(fed "$R" longrefill 0 3 --drain-max 1)" finished
  seed bg 400; seed quick 0.2; seed slow 1000; rm -f "$W/go"
  JH=$(jid "$("$R" start --class check --slots 3 --kind bg -- python3 "$W/until.py" "$W/go" 120)")
  JM=$(jid "$(MPK_RUNKIT_JOBS_DRAIN_PATIENCE_S=1 "$R" start --class measured --drain-max 1 -- true)")
  await '[[ $(jf "$JM" waiting) == "holds the queue"* ]]'
  case $(jf "$JM" waiting) in "holds the queue until the running jobs end"*) w=says ;; *) w=$(jf "$JM" waiting) ;; esac
  eq "drain: a job that holds the queue says so" "$w" says
  case $("$R" jobs) in *"holds the queue until the running jobs end"*) true ;; *) false ;; esac; ok "drain: and runkit jobs shows it" $?
  JL=$(jid "$("$R" start --class check --slots 3 --kind slow -- true)"); JU=$(jid "$("$R" start --class check --slots 3 --kind never-seen --timeout 0 -- true)"); looked $JL $JU
  JS=$(jid "$("$R" start --class check --slots 3 --kind quick -- true)"); gone "$JS"
  eq "drain: meanwhile a job that ends before the running ones starts, though longer ones queued before it" "$(st "$JS") $(st "$JH") $(st "$JM")" "finished running queued"
  eq "drain: a longer one and one of unknown length wait" "$(st "$JL") $(st "$JU")" "queued queued"
  : > "$W/go"
  gone "$JM"; gone "$JL"; gone "$JU"
  eq "drain: all run in the end" "$(st "$JM") $(st "$JL") $(st "$JU")" "finished finished finished"
  # and when the first stands aside, the others do too: none of them closes the queue in its place
  JH=$(jid "$("$R" start --class check --slots 2 --kind longjob -- bash -c "$hold" "$T/never")")
  M1=$(jid "$("$R" start --class measured --drain-max 30 -- true)"); looked $M1
  M2=$(jid "$("$R" start --class measured --drain-max 3000 -- true)"); looked $M2
  JB=$(jid "$("$R" start --class check --slots 2 -- true)"); gone "$JB"
  eq "drain: when the first stands aside, one behind it does not close the queue in its place" "$(st "$JB") $(st "$M1") $(st "$M2")" "finished queued queued"
  stop "$M2" "$M1" "$JH"
  unset MPK_RUNKIT_HEAVY_POLL MPK_RUNKIT_SCHED_POLL
fi

if want limit; then
  # nobody gives --drain-max: a job that runs alone has a limit all the same ([jobs] drain_max_s)
  export MPK_RUNKIT_HEAVY_POLL=0.2 MPK_RUNKIT_SCHED_POLL=0.2; unset MPK_RUNKIT_JOBS_DRAIN_MAX_S MPK_RUNKIT_JOBS_DRAIN_PATIENCE_S
  seed() { PYTHONPATH="$ROOT/lib" python3 -c 'import sys, runkit_sched as s; s.record(sys.argv[1], s.machine(), dict(id="seed", mem_mb=10, wired_mb=None, wired_src="no GPU use seen", cores=1, seconds=float(sys.argv[2]), gpu=False, full=True, at=0))' "$1" "$2"; }
  st() { jf "$1" state; }
  gone() { "$R" wait --job "$1" --timeout $NEVER >/dev/null 2>&1; }   # an event: the job ended
  stop() { for j in "$@"; do kill "$(jf "$j" waiter)" 2>/dev/null; gone "$j"; done; }
  small() { jid "$("$R" start --class cpu --kind "$1" --need-mb 32 --cores 1 -- "${@:2}")"; }
  # the case: one cpu job of one core for minutes, a timing job waits for it, and others come
  seed longone 480; JH=$(small longone sleep 60); sleep 1
  JM=$(jid "$("$R" start --class timing --need-mb 32 -- true)"); looked $JM
  J1=$(small new1 true); J2=$(small new2 true); gone "$J1"; gone "$J2" 3
  eq "limit: a timing job behind a job of 8 min does not close the queue for the others" "$(st "$J1") $(st "$J2") $(st "$JM") $(st "$JH")" "finished finished queued running"
  eq "limit: the default is in its record" "$(jf "$JM" drain_max)" 120.0
  # it blocks nobody, and it waits by its own rule: neither is news
  out=$(MPK_RUNKIT_JOBS_HOLD_MIN=0.01 MPK_RUNKIT_JOBS_WAIT_MIN=0.01 "$R" wait --report --poll 0.3 --timeout 2); rc=$?
  eq "limit: a job that stands aside does not end wait --report" "$rc" 75
  stop "$JM"
  JM=$(jid "$("$R" start --class measured -- true)"); looked $JM
  JB=$(jid "$("$R" start --class check --slots 2 -- true)"); gone "$JB"
  eq "limit: the same for a measured job" "$(st "$JB") $(st "$JM")" "finished queued"
  stop "$JM"
  # the old behaviour, by an explicit value: for one job, and for the machine
  JM=$(jid "$("$R" start --class timing --need-mb 32 --drain-max 0 -- true)"); looked $JM; JB=$(small new3 true); looked $JB
  eq "limit: --drain-max 0 closes the queue until the job has run" "$(st "$JB") $(jf "$JM" drain_max)" "queued 0.0"
  stop "$JM"; gone "$JB"
  out=$("$R" jobs relaunch "$JM"); JM=$(jid "$out"); eq "limit: a relaunch keeps the 0" "$(jf "$JM" drain_max)" 0.0
  stop "$JM"
  JM=$(jid "$(MPK_RUNKIT_JOBS_DRAIN_MAX_S=0 "$R" start --class timing --need-mb 32 -- true)"); looked $JM; JB=$(small new4 true); looked $JB
  eq "limit: [jobs] drain_max_s = 0 is the old behaviour for all" "$(st "$JB")" queued
  stop "$JM" "$JH"; gone "$JB"
  "$R" start --class measured --drain-max -1 -- true >/dev/null 2>&1; eq "limit: a negative one is a usage error" $? 2
  JM=$(jid "$("$R" start --class heavy -- true)"); eq "limit: class heavy has none unless it is given" "$(jf "$JM" drain_max)" ""; gone "$JM"
  # a job that was killed with its supervisor still says `running` in its record: nobody stands aside for it
  JH=$(jid "$("$R" start --class check --slots 1 -- bash -c "$hold" "$T/never")"); killjob "$JH"
  JM=$(jid "$("$R" start --class measured -- true)"); gone "$JM"; eq "limit: it does not stand aside for a dead job" "$(st "$JM") $(st "$JH")" "finished running"
  "$R" jobs --ack-lost >/dev/null
  # a job past the time its kind usually takes is named so, by the job that waits for it and by the queue report
  seed usual 0.2; JH=$(jid "$("$R" start --class check --slots 1 --kind usual --timeout 600 -- bash -c "$hold" "$T/never")"); JM=$(jid "$("$R" start --class measured -- true)")
  JB=$(jid "$("$R" start --class check --slots 1 -- true)"); looked $JH $JM $JB; sleep 3
  out=$(MPK_RUNKIT_JOBS_HOLD_MIN=0.01 MPK_RUNKIT_JOBS_WAIT_MIN=0.01 "$R" jobs --report)
  eq "limit: a job past its usual time is named" "$(grep -c "QUEUE job $JM .*waits for $JH .*LONGER THAN USUAL" <<<"$out") $(grep -c "QUEUE job $JH .*LONGER THAN USUAL.*1 waiting: $JB" <<<"$out")" "1 1"
  stop "$JM"; killjob "$JH"; gone "$JB"; "$R" jobs --ack-lost >/dev/null
  # no starvation, no overlap: long jobs keep coming, the timing job still gets its turn, alone
  seed longfeed 1800; W=$T/limit; mkdir -p "$W"; rm -f "$W"/*
  ( while [ ! -e "$W/stop" ]; do small longfeed sleep 2.5 >> "$W/fed"; sleep 1; done ) & f=$!
  sleep 2; JM=$(jid "$(MPK_RUNKIT_JOBS_DRAIN_PATIENCE_S=3 "$R" start --class timing --need-mb 32 -- sleep 1)"); gone "$JM"
  eq "limit: with a new long job always there it runs after drain_patience_s" "$(st "$JM")" finished
  touch "$W/stop"; wait $f; for i in $(cat "$W/fed"); do gone "$i"; done
  python3 -I - "$MPK_RUNKIT_HOME/jobs" "$JM" $(cat "$W/fed") <<'PY'; ok "limit: jobs started while it stood aside, and none ran beside it" $?
import json, sys
m, *fed = [json.load(open("%s/%s.json" % (sys.argv[1], i))) for i in sys.argv[2:]]
beside = [r["id"] for r in fed if r["started_at"] < m["finished_at"] and r["finished_at"] > m["started_at"]]
passed = [r["id"] for r in fed if m["queued_at"] < r["started_at"] < m["started_at"]]
print("  | beside it: %s; started while it waited: %d" % (beside or "none", len(passed)))
sys.exit(1 if beside or not passed else 0)
PY
  unset MPK_RUNKIT_HEAVY_POLL MPK_RUNKIT_SCHED_POLL
fi

if want hosts; then
  # the report over several machines. host-a and host-b are folders here: the ssh program is a script that runs the command there
  H=$T/hosts; mkdir -p "$H/host-a" "$H/host-b"; here=$MPK_RUNKIT_HOME; rm -f "$H"/*/down
  cat > "$H/ssh" <<'SH'
#!/bin/bash
while [ "$1" = -o ]; do shift 2; done
h=${0%/*}/$1; echo "$1" >> "${0%/*}/asked"
[ -e "$h/down" ] && { echo "ssh: connect to host $1 port 22: Operation timed out" >&2; exit 255; }
export MPK_RUNKIT_HOME=$h MPK_RUNKIT_HEAVY_LOCK=$h/heavy.lock; echo "Welcome to $1"
exec bash -c "$2"
SH
  chmod +x "$H/ssh"
  export MPK_RUNKIT_SSH_BIN=$H/ssh MPK_RUNKIT_JOBS_HOLD_MIN=0.02 MPK_RUNKIT_JOBS_WAIT_MIN=0.01 MPK_RUNKIT_JOBS_REMOTE_RUNKIT=$R
  on() { MPK_RUNKIT_HOME=$H/$1 MPK_RUNKIT_HEAVY_LOCK=$H/$1/heavy.lock "${@:2}"; }     # on HOST COMMAND: as if typed there
  both() { "$R" "$@" --host host-a --host host-b; }
  eq "hosts: nothing to say on three machines" "$(both jobs --report)" ""
  eq "hosts: and it asked both" "$(sort "$H/asked" | tr '\n' ' ')" "host-a host-b "
  both wait --report --poll 0.3 --timeout 1 > "$H/none.out"; eq "hosts: wait times out with 75 when no machine has anything" $? 75
  # a queue that stands still on another machine
  JS=$(jid "$(on host-b "$R" start --class check --slots 1 -- sleep 60)")
  JW=$(jid "$(on host-b "$R" start --class check --slots 1 -- true)")
  both wait --report --poll 0.3 --timeout 30 > "$H/wait.out"; rc=$?
  eq "hosts: wait ends at a queue that stands still on another machine, and names the machine" \
    "$rc $(grep -c "^host-b: QUEUE job $JS .*1 waiting: $JW" "$H/wait.out") $(wc -l < "$H/wait.out" | tr -d ' ')" "0 1 1"
  both jobs --report --json | python3 -I -c 'import json,sys; x=[json.loads(l) for l in sys.stdin]; sys.exit(0 if [(y["host"], y["id"]) for y in x] == [("host-b", sys.argv[1])] else 1)' "$JS"; ok "hosts: --report --json has the machine" $?
  on host-b killjob "$JS"; on host-b "$R" wait --job "$JW" --timeout 20 >/dev/null; on host-b "$R" jobs --ack-lost >/dev/null
  # this machine counts too
  JS=$(jid "$("$R" start --class check --slots 1 -- sleep 60)"); JW=$(jid "$("$R" start --class check --slots 1 -- true)")
  both wait --report --poll 0.3 --timeout 30 > "$H/wait.out"; grep -q "^local: QUEUE job $JS " "$H/wait.out"; ok "hosts: this machine is looked at too" $?
  # lost: what was lost before the first look is no news; what is lost later is, once, also between two waits
  killjob "$JS"; "$R" wait --job "$JW" --timeout 20 >/dev/null; rm -f "$here/report-lost-seen.json"
  lose1() { local j; j=$(jid "$(on host-a "$R" start --class check --slots 2 -- sleep 60)"); on host-a killjob "$j"; echo "$j"; }
  JL=$(lose1); both wait --report --poll 0.3 --timeout 1 > "$H/lost.out" 2> "$H/lost.err"
  eq "hosts: a job lost before the first look does not end the wait, and is said on stderr" "$? $(grep -c 'host-a: 1 job(s) were lost before the first look' "$H/lost.err")" "75 1"
  JN=$(lose1); both wait --report --poll 0.3 --timeout 30 > "$H/lost.out"; rc=$?
  eq "hosts: a job lost since the last wait ends the next one" "$rc $(grep -c "^host-a: LOST job $JN " "$H/lost.out") $(grep -c "$JL" "$H/lost.out")" "0 1 0"
  both wait --report --poll 0.3 --timeout 1 >/dev/null; eq "hosts: it is said once" $? 75
  eq "hosts: --report lists every lost job nobody has acknowledged" "$(both jobs --report | grep -c '^host-a: LOST job ')" 2
  # no answer: N looks in a row, not one
  touch "$H/host-b/down"; : > "$H/asked"
  both wait --report --poll 0.2 --misses 3 --timeout 30 > "$H/down.out" 2>/dev/null; rc=$?
  eq "hosts: a machine that does not answer ends the wait after N looks" "$rc $(grep -c '^host-b: NO ANSWER, 3 looks in a row: .*timed out' "$H/down.out") $(grep -c host-b "$H/asked")" "0 1 3"
  ( sleep 1.5; rm "$H/host-b/down" ) & both wait --report --poll 0.5 --misses 60 --timeout 5 > "$H/back.out" 2>/dev/null; rc=$?; wait $!
  eq "hosts: one that answers again starts from zero" "$rc $(cat "$H/back.out")" "75 WAIT report state=timeout after=5.0s"
  touch "$H/host-b/down"; out=$(both jobs --report); eq "hosts: --report exits 1 when a machine did not answer" "$? $(grep -c '^host-b: NO ANSWER, 1 look' <<<"$out")" "1 1"; rm "$H/host-b/down"
  out=$("$R" jobs --report --host host-a=/no/such/runkit); eq "hosts: a machine without runkit is not an empty queue" "$? $(grep -c '^host-a: NO ANSWER.*/no/such/runkit' <<<"$out")" "1 1"
  # a job that stands aside there blocks nobody; one that says so from an older runkit is known by its place line
  JH=$(jid "$(on host-a "$R" start --class check --slots 2 --timeout 600 -- sleep 60)"); JM=$(jid "$(on host-a "$R" start --class measured -- true)"); sleep 2
  both jobs --report | grep -q "^host-a: QUEUE job $JM .*stands aside for .*, blocks nobody"; ok "hosts: the report has the job that stands aside" $?
  both wait --report --poll 0.3 --timeout 2 >/dev/null; eq "hosts: it does not end the wait" $? 75
  PYTHONPATH="$ROOT/lib" python3 - <<'PY'; ok "hosts: nor does an older runkit's report that counts it as waiting" $?
import runkit_hosts as h
w = lambda i, s: dict(id=i, waited_s=s)
x = dict(waiting=[w("m", 300), w("b", 300)], blocking_exclusive="m")
aside, holds = [dict(id="m", state="aside")], [dict(id="m", state="holds")]
assert h.not_aside([dict(x, waiting=[w("m", 300)])], aside, 1200) == []
assert h.not_aside([x], aside, 1200) == [dict(waiting=[w("b", 300)], blocking_exclusive=None)]
assert h.not_aside([x], holds, 1200) == [x]
assert len(h.not_aside([dict(x, waiting=[w("m", 1300)])], aside, 1200)) == 1      # too long for "by its own rule"
PY
  on host-a killjob "$JH"; on host-a "$R" wait --job "$JM" --timeout 20 >/dev/null
  # usage
  "$R" wait --report --host -oProxyCommand=x >/dev/null 2>&1; eq "hosts: a name that ssh would read as an option is refused" $? 2
  "$R" jobs --host host-a >/dev/null 2>&1; a=$?; "$R" wait --pid 1 --host host-a >/dev/null 2>&1; eq "hosts: --host without --report is a usage error" "$a $?" "2 2"
  on host-a "$R" jobs --ack-lost >/dev/null; "$R" jobs --ack-lost >/dev/null
  unset MPK_RUNKIT_SSH_BIN MPK_RUNKIT_JOBS_HOLD_MIN MPK_RUNKIT_JOBS_WAIT_MIN MPK_RUNKIT_JOBS_REMOTE_RUNKIT
fi

if want lsof; then
  # lsof can block for ever behind a process stuck in the kernel: a time limit, and "could not tell" is not "nobody"
  W=$T/lsof; mkdir -p "$W/bin"; rm -f "$W"/x.lock*
  printf '#!/bin/sh\nsleep 8\n' > "$W/bin/lsof"; chmod +x "$W/bin/lsof"; : > "$W/x.lock"
  t=$(date +%s); out=$(PATH="$W/bin:$PATH" MPK_RUNKIT_LOCK_LSOF_S=1 "$B/runkit-lock" watchdog --legacy "$W/x.lock" 2>&1); rc=$?
  [ $(( $(date +%s) - t )) -lt 7 ]; ok "lsof: one that hangs does not hang the watchdog" $?
  eq "lsof: it says it could not tell who has the lock open, and leaves it" "$rc $(echo "$out" | grep -c 'could not tell who has it open: left as it is')" "0 1"
  printf '#!/bin/sh\nexit 1\n' > "$W/bin/lsof"
  eq "lsof: one that answers 'nobody' is not reported (the control)" "$(PATH="$W/bin:$PATH" "$B/runkit-lock" watchdog --legacy "$W/x.lock" 2>&1)" ""
  L=$W/lint; mkdir -p "$L"
  printf '%s\n' 'find / -name x' 'x=$(find "/" -type f)' "ssh host 'find / -name y'" > "$L/find.sh"  # runkit-lint: ok (test data)
  printf '%s\n' 'lsof -t /tmp/a' 'sudo /usr/sbin/lsof +D .' "sh -c 'lsof /x'" > "$L/lsof.sh"  # runkit-lint: ok (test data)
  printf '%s\n' 'find /Users -name x' 'find "$D/" -name x' 'find / -maxdepth 1' 'lsof -p 12' 'lsof -a -p $$ -d cwd' 'timeout 10 lsof -t f' 'echo "never run find / or lsof here"' 'command -v lsof >/dev/null' > "$L/fine.sh"
  eq "lint: find / is RK006, also quoted and over ssh" "$("$B/runkit" doctor --scripts "$L/find.sh" | grep -c ' RK006 ')" 3
  eq "lint: lsof without -p or a time limit is RK007" "$("$B/runkit" doctor --scripts "$L/lsof.sh" | grep -c ' RK007 ')" 3
  "$B/runkit" doctor --scripts "$L/fine.sh" >/dev/null; ok "lint: bounded find and lsof, and words about them, pass" $?
  printf '%s\n' 'ssh host \' '  "cd x; lockf -k /tmp/l nice -n 10 $*"' 'ssh host nohup "$@"' 'ssh "$H" "timeout 60 env A=1 ${@}"' 'ssh host "runkit run --cores 4 -- $*"' > "$L/remote.sh"  # runkit-lint: ok (test data)
  printf '%s\n' 'ssh host "$*"' 'ssh host -- "$@"' "ssh host 'exec nice -n 10 \"\$@\"' _" 'ssh host "sh -c '\''exec nice \"\$@\"'\'' _ $q"' 'ssh host date; nice -n 10 "$@"' 'nice -n 10 "$@"' > "$L/remote-fine.sh"  # runkit-lint: ok (test data)
  eq "lint: a wrapper in front of the arguments of a remote command is RK008" "$("$B/runkit" doctor --scripts "$L/remote.sh" | grep -c ' RK008 ')" 4
  "$B/runkit" doctor --scripts "$L/remote-fine.sh" >/dev/null; ok "lint: arguments alone as the remote command, remote variables and local wrappers pass" $?
  printf '%s\n' 'pgrep -x rustc >/dev/null && pkill -STOP -x rustc' 'if pgrep -x make; then exit 1; fi' 'while pgrep -q app; do sleep 1; done' > "$L/byname.sh"  # runkit-lint: ok (test data)
  printf '%s\n' 'pids=$(pgrep -x app)' 'pgrep -x app | wc -l' 'pgrep -P $$ >/dev/null && wait' 'echo "if pgrep -x app"' 'runkit running --name app --args run && exit 1' > "$L/byname-fine.sh"  # runkit-lint: ok (test data)
  eq "lint: a guard that asks for a name only is RK010" "$("$B/runkit" doctor --scripts "$L/byname.sh" | grep -c ' WARN RK010 ')" 3
  eq "lint: a pid listing, a question about children and the question by arguments are not" "$("$B/runkit" doctor --strict --scripts "$L/byname-fine.sh" | grep -c ' RK010 ')" 0
fi

if want fifo; then
  # slot tokens go in order of arrival, whatever each waiter's poll is
  F=$T/fifo; mkdir -p "$F"; rm -f "$F"/*
  held() { printf 'while [ ! -e %s ]; do sleep 0.1; done' "$1"; }
  q() { MPK_RUNKIT_HEAVY_POLL=$1 "$R" start --class fifo --slots ${3:-1} -- sh -c "echo $2 >> $F/order; sleep 0.3"; }
  export MPK_RUNKIT_HEAVY_POLL=0.2
  "$R" start --class fifo --slots 1 -- sh -c "$(held "$F/go")" >/dev/null; sleep 0.5
  A=$(jid "$(q 0.5 a)"); B1=$(jid "$(q 0.05 b)"); C=$(jid "$(q 0.05 c)")
  sleep 1; jf "$C" waiting | grep -q 'place 3 of 3 in the queue, behind job '; ok "fifo: the wait line says the place in the queue" $?
  touch "$F/go"; for x in $A $B1 $C; do "$R" wait --job $x --timeout 30 >/dev/null; done
  eq "fifo: three waiters start in the order they arrived" "$(tr '\n' ' ' < "$F/order")" "a b c "
  rm -f "$F"/*
  "$R" start --class fifo --slots 1 -- sh -c "$(held "$F/go")" >/dev/null; sleep 0.5
  A=$(jid "$(q 0.2 a)"); B1=$(jid "$(q 0.2 b)"); C=$(jid "$(q 0.2 c)")
  kill -9 "$(jf "$A" waiter)"; touch "$F/go"; for x in $B1 $C; do "$R" wait --job $x --timeout 30 >/dev/null; done
  eq "fifo: a killed first waiter blocks nobody" "$(tr '\n' ' ' < "$F/order")" "b c "
  rm -f "$F"/*
  "$R" start --class fifo --slots 1 -- sh -c "$(held "$F/go")" >/dev/null; sleep 0.5
  A=$(jid "$(q 0.5 a 1)"); B1=$(jid "$(q 0.05 b 3)"); sleep 1
  eq "fifo: a job with more --slots does not overtake an older one" "$(jf "$B1" state)" queued
  touch "$F/go"; for x in $A $B1; do "$R" wait --job $x --timeout 30 >/dev/null; done
  eq "fifo: then both run, the older first" "$(tr '\n' ' ' < "$F/order")" "a b "
  rm -f "$F"/*
  # a job started from inside a slot job of the class does not wait behind those who wait for that job
  O=$(jid "$("$R" start --class fifo --slots 2 -- sh -c "$(held "$F/in"); '$B/runkit-heavy' --class fifo --slots 2 --wait-max 10 -- touch $F/nested; $(held "$F/go")")")
  "$R" start --class fifo --slots 2 -- sh -c "$(held "$F/go")" >/dev/null; sleep 0.5
  A=$(jid "$(q 0.2 a 1)"); touch "$F/in"; sleep 0.5
  for i in 1 2 3 4 5 6; do [ -e "$F/nested" ] && break; sleep 0.5; done
  [ -e "$F/nested" ] || [ "$(jf "$A" state)" = queued ]; rc=$?
  touch "$F/go"; "$R" wait --job $O --timeout 30 >/dev/null; "$R" wait --job $A --timeout 30 >/dev/null
  [ -e "$F/nested" ]; ok "fifo: a nested job of the class does not deadlock behind older waiters" $?
  unset MPK_RUNKIT_HEAVY_POLL
fi

if want shlock; then
  # runkit-lock run --shared: many at once, never beside an exclusive one, a waiting exclusive one goes first
  H=$T/shlock; mkdir -p "$H"; L=$B/runkit-lock; K=$H/gpu.lock
  export MPK_RUNKIT_LOCK_POLL_S=0.1 MPK_RUNKIT_LOCK_REAP_S=1
  for v in MPK_RUNKIT_LOCK_META_DIR MPK_RUNKIT_LOCK_DIRS MPK_RUNKIT_LOCK_NEST; do unset $v ${v#MPK_}; done    # also the names from before the prefix
  hold() { printf 'echo in-%s >> %s/order; while [ ! -e %s/%s ]; do sleep 0.1; done; echo out-%s >> %s/order' $1 "$H" "$H" $1 $1 "$H"; }
  seen() { local i=0; while ! grep -q "$2" "$1" 2>/dev/null; do i=$((i+1)); [ $i -gt 100 ] && return 1; sleep 0.1; done; }
  take() { local n=$1; shift; "${TAKE:-$L}" run --lock "$K" --wait-max 60 "$@" -- bash -c "$(hold $n)" 2>"$H/$n.err" & eval "P_$n=$!"; }
  # in: its command runs; holds: its record is written too (that comes a moment after the start)
  holds() { seen "$H/order" in-$1 && seen "$H/$1.err" 'runkit-lock: HOLD'; }
  take s1 --shared; take s2 --shared; holds s1 && holds s2; ok "shared: two hold at once" $?
  "$L" status --lock "$K" >"$H/st" 2>&1; eq "shared: status names both holders" "$(grep -c '^  shared pid=[0-9]* alive=True' "$H/st")" 2
  take x; seen "$H/x.err" 'waiting for .*2 shared holder'; ok "shared: exclusive waits and names the shared holders" $?
  take s3 --shared; seen "$H/s3.err" 'an exclusive job waits first'; ok "shared: a new shared waits behind a waiting exclusive" $?
  "$L" status --lock "$K" | grep -q 'exclusive_waiting_pid='; ok "shared: status says an exclusive one waits" $?
  touch "$H/s1"; seen "$H/order" out-s1; sleep 0.5; ! grep -q in-x "$H/order"; ok "shared: exclusive waits for the second too" $?
  touch "$H/s2"; holds x; ok "shared: then the exclusive runs" $?
  "$L" status --lock "$K" >"$H/st"; grep -q "gpu.lock kind=\|^  exclusive pid=$P_x " "$H/st"; ok "shared: status names the exclusive holder" $?
  touch "$H/x" "$H/s3"; wait $P_s1 $P_s2 $P_x $P_s3
  eq "shared: order was shared, exclusive, late shared" "$(grep in- "$H/order" | sed -n '3,4p' | tr '\n' ' ')" "in-x in-s3 "
  # the exclusive one gives its place back at its maximum
  rm -f "$H"/*; take s1 --shared; holds s1
  "$L" run --lock "$K" --wait-max 2 -- true 2>"$H/x.err" & x=$!; sleep 0.5
  take s2 --shared; sleep 0.7; ! grep -q in-s2 "$H/order"; ok "shared: held back while the exclusive one still waits" $?
  wait $x; eq "shared: the exclusive one gives up at its maximum (75)" $? 75
  holds s2; ok "shared: and the shared go on" $?
  touch "$H/s1" "$H/s2"; wait $P_s1 $P_s2
  # a stopped exclusive waiter cannot leave: past its maximum it holds nobody back
  rm -f "$H"/*; take s1 --shared; holds s1
  "$L" run --lock "$K" --wait-max 1 -- true 2>"$H/x.err" & x=$!; seen "$H/x.err" waiting; kill -STOP $x
  take s2 --shared; holds s2; ok "shared: a stopped exclusive waiter blocks nobody after its maximum" $?
  kill -9 $x; touch "$H/s1" "$H/s2"; wait $P_s1 $P_s2 $x 2>/dev/null
  # killed holders of each kind
  for kind in --shared ""; do
    rm -f "$H"/*; take s1 $kind; holds s1
    take x; seen "$H/x.err" waiting; kill -9 $P_s1; touch "$H/x"; wait $P_x; eq "shared: a killed ${kind:-exclusive} holder frees the lock" $? 0
    "$L" status --lock "$K" >"$H/st"; ! grep -q 'alive=True' "$H/st" && ! grep -q '^  shared' "$H/st"
    ok "shared: ... and leaves no holder behind (${kind:-exclusive})" $?
    touch "$H/s1"
  done
  # nesting, and under a runkit job
  rm -f "$H"/*
  "$L" run --lock "$K" --shared -- "$L" run --lock "$K" --shared --wait-max 3 -- true 2>"$H/n.err"; ok "shared: shared inside shared runs" $?
  "$L" run --lock "$K" -- "$L" run --lock "$K" --shared --wait-max 3 -- true 2>"$H/n.err"; ok "shared: shared inside exclusive runs" $?
  "$L" run --lock "$K" --shared -- "$L" run --lock "$K" --wait-max 30 -- true 2>"$H/n.err"; eq "shared: exclusive inside shared is refused at once" $? 2
  "$B/runkit-heavy" --class timing --wait-max 20 -- "$L" run --lock "$K" --shared --wait-max 5 -- true >"$H/n.out" 2>&1 &&
    "$B/runkit-heavy" --class timing --wait-max 20 -- "$L" run --lock "$K" --wait-max 5 -- true >>"$H/n.out" 2>&1
  ok "shared: both kinds inside an exclusive runkit job do not wait for their parent" $?
  # holder records kept in another directory (MPK_RUNKIT_LOCK_META_DIR)
  rm -f "$H"/*; export MPK_RUNKIT_LOCK_META_DIR=$H/meta
  take s1 --shared; take s2 --shared; holds s1 && holds s2; "$L" status --lock "$K" >"$H/st"
  eq "shared: records elsewhere, status --lock still names both" "$(grep -c '^  shared pid=[0-9]* alive=True' "$H/st")" 2
  take x; touch "$H/s1" "$H/s2"; holds x; "$L" status --lock "$K" >"$H/st"; grep -q "^  exclusive pid=$P_x " "$H/st"
  ok "shared: ... and the exclusive holder" $?
  touch "$H/x"; wait $P_s1 $P_s2 $P_x; unset MPK_RUNKIT_LOCK_META_DIR; rm -rf "$H/meta"
  # injected fault: a shared taker that ignores the gate overtakes the waiting exclusive one, and the order check sees it
  rm -f "$H"/*; mkdir -p "$H/bad"
  sed 's/free = try_flock(gfd, fcntl.LOCK_SH)$/free = True/' "$ROOT/lib/runkit_lock.py" >"$H/bad/runkit_lock.py"
  printf '#!/bin/bash\nPYTHONPATH=%s exec python3 %s/bad/runkit_lock.py "$@"\n' "$ROOT/lib" "$H" >"$H/bad/lock"; chmod +x "$H/bad/lock"
  TAKE=$H/bad/lock; take s1 --shared; holds s1; take x; seen "$H/x.err" waiting; take s3 --shared
  holds s3; ok "shared: injected fault (gate ignored) is seen: the late shared overtakes" $?
  touch "$H/s1" "$H/s3" "$H/x"; wait $P_s1 $P_x $P_s3; unset TAKE
  unset MPK_RUNKIT_LOCK_POLL_S MPK_RUNKIT_LOCK_REAP_S
fi

if want memq; then
  # a slot job that waits for free memory holds its place only while it is really asking for a token
  M=$T/memq; mkdir -p "$M"; rm -f "$M"/*
  export MPK_RUNKIT_HEAVY_POLL=0.2 MPK_RUNKIT_FREE_MB_FAKE_FILE=$M/free MPK_RUNKIT_SCHED_PASS_S=600
  mq() { local n=$1; shift; jid "$("$R" start --class memq --slots 2 "$@" -- sh -c "echo $n >> $M/order; while [ ! -e $M/$n ]; do sleep 0.1; done")"; }
  runs() { local i=0; while [ "$(jf "$1" state)" != running ]; do i=$((i+1)); [ $i -gt 60 ] && return 1; sleep 0.1; done; }
  over() { local x; for x in "$@"; do "$R" wait --job $x --timeout 30 >/dev/null; done; }
  echo 500 > "$M/free"
  A=$(mq a --min-free-mb 1000); sleep 0.5; B1=$(mq b --min-free-mb 0)
  runs $B1; ok "memq: a job behind one that waits for memory takes a free slot at once" $?
  D=$(mq d --min-free-mb 0); runs $D; C=$(mq c --min-free-mb 0); sleep 0.5
  echo 5000 > "$M/free"; touch "$M/b"; runs $A; ok "memq: with its memory there the older job is first again" $?
  eq "memq: ... and the later one still waits" "$(jf "$C" state)" queued
  touch "$M/a" "$M/c" "$M/d"; over $A $B1 $C $D
  rm -f "$M"/*; echo 500 > "$M/free"
  A=$(mq a --min-free-mb 1000 --priority 5); sleep 0.5; B1=$(mq b --min-free-mb 0)
  runs $B1; ok "memq: a higher priority that waits for memory does not hold back a lower one" $?
  echo 5000 > "$M/free"; runs $A; touch "$M/a" "$M/b"; over $A $B1
  # after pass_s it is not passed by new jobs while others of the class still run; with none running they go on
  rm -f "$M"/*; echo 500 > "$M/free"; export MPK_RUNKIT_SCHED_PASS_S=2
  A=$(mq a --min-free-mb 1000); B1=$(mq b --min-free-mb 0); runs $B1; sleep 2.5
  E=$(mq e --min-free-mb 0); sleep 1.5; eq "memq: past pass_s nothing new starts beside the running ones" "$(jf "$E" state)" queued
  touch "$M/b"; runs $E; ok "memq: ... and when they have ended the next one runs, the large job cannot stop the class" $?
  F=$(mq f --min-free-mb 0); echo 5000 > "$M/free"; touch "$M/e"; runs $A
  ok "memq: ... and the large job takes the memory at the next end" $?
  touch "$M/a" "$M/f"; over $A $B1 $E $F
  unset MPK_RUNKIT_HEAVY_POLL MPK_RUNKIT_FREE_MB_FAKE_FILE MPK_RUNKIT_SCHED_PASS_S
fi

if want mark; then
  # --after-mark: a job waits for a line of a file, found by its start
  export MPK_RUNKIT_HEAVY_POLL=0.2
  W=$T/mark; mkdir -p "$W"; rm -f "$W"/*
  J=$(jid "$(cd "$W" && "$R" start --priority 5 --after-mark gate.out:GATE-END -- sh -c "echo ran > $W/ran")")
  "$R" jobs > "$W/jobs.txt" 2>&1; grep "$J" "$W/jobs.txt" | grep -q "for a line starting with 'GATE-END' in .*/mark/gate.out"
  ok "mark: jobs says which line and file the job waits for" $?
  O=$(jid "$("$R" start --class mk --slots 1 -- true)"); "$R" wait --job $O --timeout 20 >/dev/null
  ok "mark: it holds back nobody, not even as an exclusive job of higher priority" $?
  echo "note: GATE-END is not here yet" > "$W/gate.out"; sleep 1
  eq "mark: the words inside a line are not the mark" "$(jf "$J" state)" queued
  echo "GATE-END 05:54:42 rc=0" >> "$W/gate.out"; "$R" wait --job $J --timeout 20 >/dev/null
  eq "mark: a line that starts with it lets the job run (the rest of the line is free)" "$(cat "$W/ran" 2>/dev/null)" ran
  N=$(jid "$("$R" start --wait-max 2 --after-mark "$W/never:DONE" -- true)"); "$R" wait --job $N --timeout 20 >/dev/null
  eq "mark: --wait-max ends the wait" "$(jf "$N" outcome) $(jf "$N" exit)" "gave-up 75"
  echo DONE > "$W/never"; M=$(jid "$("$R" jobs relaunch $N)"); "$R" wait --job $M --timeout 20 >/dev/null
  eq "mark: relaunch keeps the mark" "$(jf "$M" outcome) $(jf "$M" after_mark | grep -c DONE)" "ok 1"
  "$R" start --after-mark nocolon -- true >/dev/null 2>&1; eq "mark: without a prefix it is a usage error" $? 2
  unset MPK_RUNKIT_HEAVY_POLL
fi

if want prio; then
  # priority: a low-priority waiter queued first must not take the slot before a high-priority one
  export MPK_RUNKIT_HEAVY_POLL=0.2
  P=$T/prio; mkdir -p "$P"; rm -f "$P"/*
  # the holders end when the test says so, not after a time: on a slow machine a fixed sleep ends before the others are queued
  held() { printf 'while [ ! -e %s ]; do sleep 0.1; done' "$1"; }
  out=$("$R" start --name holder -- sh -c "$(held "$P/go1")"); JH=$(jid "$out")
  await '[ "$(jf $JH state)" = running ]'
  out=$("$R" start --priority 1 -- bash -c "echo low >> $P/order"); JL=$(jid "$out"); looked $JL
  out=$("$R" start --priority 9 -- bash -c "echo high >> $P/order"); JHI=$(jid "$out"); looked $JL $JHI     # both are in the queue
  eq "priority is recorded" "$(jf "$JHI" priority)" 9
  touch "$P/go1"
  "$R" wait --job "$JL" --timeout 600 >/dev/null; "$R" wait --job "$JHI" --timeout 600 >/dev/null
  [ "$(tr '\n' ' ' < "$P/order")" = "high low " ]
  ok "priority inversion: the high-priority job queued LATER starts before the low-priority one" $?
  # slot jobs of one class: same rule
  : > "$P/order"
  out=$("$R" start --class check --slots 1 -- sh -c "$(held "$P/go2")"); JH=$(jid "$out"); await '[ "$(jf $JH state)" = running ]'
  out=$("$R" start --class check --slots 1 --priority 0 -- bash -c "echo low >> $P/order"); JL=$(jid "$out"); looked $JL
  out=$("$R" start --class check --slots 1 --priority 5 -- bash -c "echo high >> $P/order"); JHI=$(jid "$out"); looked $JL $JHI
  touch "$P/go2"; "$R" wait --job "$JL" --timeout 600 >/dev/null; "$R" wait --job "$JHI" --timeout 600 >/dev/null
  [ "$(tr '\n' ' ' < "$P/order")" = "high low " ]
  ok "priority: slot jobs of a class obey it too" $?
  # equal priority keeps working (no deadlock), default 0
  "$R" wait --job "$JH" >/dev/null
  "$B/runkit-heavy" -- true; eq "priority: default jobs still run" $? 0
  "$R" start --priority x -- true >/dev/null 2>&1; eq "priority: a non-number is a usage error" $? 2
  # the same, with no time between the higher job's arrival and the free lock: the waiter's cached answer is older than it
  cat > "$P/late.py" <<'EOF'
import os, sys, fcntl
sys.path.insert(0, sys.argv[1]); import runkit_jobs as J
def job(prio, slots):
    j = J.Job(J.make_record(dict(cmd=["true"], priority=prio, slots=slots, cls="late")))
    j.set(waiter=os.getpid(), heartbeat=J.now())
    return j
def one(slots):        # no line of this text starts like a shell loop, the script lint reads here-documents too
    low = job(0, slots); a = J.Admission(low)
    holder = os.open(J.lock_path(), os.O_RDWR | os.O_CREAT); fcntl.flock(holder, fcntl.LOCK_EX)
    assert a.try_admit()                      # it waits, and has just looked for a higher priority
    high = job(9, slots); os.close(holder)    # both happen before its next look
    print("waits" if a.try_admit() else "admitted")
    [j.set(state="finished") for j in (low, high)]
    a.release()
list(map(one, (None, 1)))
EOF
  out=$(MPK_RUNKIT_HEAVY_LOCK=$P/late.lock MPK_RUNKIT_HOME=$P/late python3 "$P/late.py" "$ROOT/lib" 2>&1 | tr '\n' ' ')
  eq "priority: a higher job that arrives just before the lock frees still goes first (exclusive, slot)" "$out" "waits waits "
  unset MPK_RUNKIT_HEAVY_POLL
fi

if want class; then
  export MPK_RUNKIT_HEAVY_POLL=0.2
  # the bug: a check whose command line contains the busy pattern was counted as a measured run
  out=$("$R" start --class check --slots 1 -- bash -c 'sleep 8; :' --bench); JC=$(jid "$out"); sleep 0.5
  t0=$(date +%s)
  MPK_RUNKIT_HEAVY_BUSY_PATTERN='--bench' "$B/runkit-heavy" --class check --slots 2 --wait-max 20 -- true; rc=$?; el=$(( $(date +%s) - t0 ))
  eq "class check: --bench in its command line is not a measured run" $rc 0
  [ $el -lt 6 ]; ok "class check: the build did not wait for it (${el}s)" $?
  # control: the same text in an unregistered process still counts
  bash -c 'sleep 4; :' --bench & sp=$!; sleep 0.3
  MPK_RUNKIT_HEAVY_BUSY_PATTERN='--bench' "$B/runkit-heavy" --wait-max 1 -- true 2>/dev/null; eq "class: an unregistered --bench process is still a measured run (75)" $? 75
  kill $sp 2>/dev/null; wait $sp 2>/dev/null; killjob "$JC"
  # measured excludes everything else, slot jobs included
  M=$T/measured; mkdir -p "$M"; rm -f "$M"/*
  out=$("$R" start --class measured -- bash -c "date +%s.%N > $M/m-start; while [ ! -e $M/go ]; do sleep 0.1; done; date +%s.%N > $M/m-end"); JM=$(jid "$out"); sleep 0.5
  out=$("$R" start --class check --slots 3 -- bash -c "date +%s.%N > $M/c"); JC=$(jid "$out")
  out=$("$R" start --class build -- bash -c "date +%s.%N > $M/b"); JB=$(jid "$out")
  eq "class measured: a check queues behind it" "$(jf "$JC" state)" queued
  sleep 1; touch "$M/go"
  "$R" wait --job "$JC" --timeout 30 >/dev/null; "$R" wait --job "$JB" --timeout 30 >/dev/null
  python3 -c 'import sys; e=float(open(sys.argv[1]).read()); sys.exit(0 if float(open(sys.argv[2]).read())>=e and float(open(sys.argv[3]).read())>=e else 1)' "$M/m-end" "$M/c" "$M/b"
  ok "class measured: nothing else ran until it ended" $?
  "$R" start --class measured --slots 2 -- true >/dev/null 2>&1; eq "class measured cannot take --slots" $? 2
  unset MPK_RUNKIT_HEAVY_POLL
fi

if want build; then
  # two fake hosts: each is its own state dir; the fake ssh runs the command line under that host's home
  F=$T/fake; mkdir -p "$F/hosts/alpha" "$F/hosts/beta"
  printf '#!/bin/bash\nh=$1; shift\nunset MPK_RUNKIT_HEAVY_LOCK\nexport MPK_RUNKIT_HOME=%s/hosts/${h#user@}\nexport MPK_RUNKIT_REMOTE_RUNKIT=%s\necho "$h" >> %s/ssh.log\nexec bash -c "$1"\n' "$F" "$R" "$F" > "$F/ssh"; chmod +x "$F/ssh"
  export MPK_RUNKIT_SSH=$F/ssh MPK_RUNKIT_REMOTE_RUNKIT=$R MPK_RUNKIT_HOSTS_ALPHA=user@alpha MPK_RUNKIT_HOSTS_BETA=user@beta
  hr() { env -u MPK_RUNKIT_HEAVY_LOCK MPK_RUNKIT_HOME=$F/hosts/$1 "$R" "${@:2}"; }
  out=$("$R" build --hosts alpha,beta --max-queue 1 -- bash -c 'echo built'); rc=$?
  eq "build: idle first host builds, exit 0" $rc 0
  echo "$out" | grep -q '^BUILD host=alpha job='; ok "build: records the host that built (alpha)" $?
  grep -q '"host": "alpha"' "$MPK_HOME/labfarm/builds.jsonl"; ok "build: builds.jsonl (labfarm state) has the host" $?
  # alpha gets a running build: queue 1, not shorter than 1 -> beta
  hr alpha start --class build -- sleep 40 >/dev/null; hr beta start --class check --slots 1 -- true >/dev/null
  out=$("$R" build --hosts alpha,beta --max-queue 1 -- bash -c 'echo built'); rc=$?
  eq "build: falls back to the next host, exit 0" $rc 0
  echo "$out" | grep -q '^BUILD host=beta job='; ok "build: busy alpha skipped, beta built" $?
  echo "$out" | grep -q 'HOST alpha busy: build queue 1 >= 1'; ok "build: says why alpha was skipped" $?
  hr beta jobs --all | grep -q "BUILD\|build"; ok "build: the job lives in beta's registry, class build" $?
  # both busy
  hr beta start --class build -- sleep 40 >/dev/null
  "$R" build --hosts alpha,beta --max-queue 1 -- true >/dev/null; eq "build: no host eligible -> 75" $? 75
  # a larger queue limit takes busy alpha
  out=$("$R" build --hosts alpha,beta --max-queue 2 --no-wait -- true); echo "$out" | grep -q '^BUILD host=alpha'; ok "build: --max-queue 2 accepts a host with one build" $?
  # an unreachable host is skipped
  out=$(MPK_RUNKIT_SSH=/nonexistent/ssh "$R" build --hosts alpha,beta --max-queue 9 -- true); rc=$?
  eq "build: no reachable host -> 75" $rc 75
  echo "$out" | grep -q 'HOST alpha skipped'; ok "build: unreachable host is reported as skipped" $?
  # a failing build returns the wait's code
  printf 'import json,os,signal,sys\nfor f in sys.argv[1:]:\n    d=json.load(open(f))\n    if d.get("state")=="running":\n        for t,k in ((os.killpg,"pgid"),(os.kill,"waiter")):\n            try: t(d[k],signal.SIGKILL)\n            except OSError: pass\n' > "$F/killall.py"
  python3 -I "$F/killall.py" "$F"/hosts/alpha/jobs/2*[0-9a-f].json "$F"/hosts/beta/jobs/2*[0-9a-f].json
  "$R" build --hosts beta --max-queue 3 -- bash -c 'exit 5' >/dev/null; eq "build: failed build -> exit 1 (job failed)" $? 1
  # a host whose listing is not JSON lines is skipped, never counted as an empty queue (seeded)
  printf '#!/bin/sh\necho "ID STATE CLASS"\necho "x running build"\n' > "$F/oldrunkit"; chmod +x "$F/oldrunkit"
  out=$(MPK_LABFARM_REMOTE_RUNKIT=$F/oldrunkit "$R" build --hosts alpha --max-queue 9 -- true 2>/dev/null); rc=$?
  eq "build: non-JSON job listing -> host skipped, 75" $rc 75
  echo "$out" | grep -q 'HOST alpha skipped: unreadable job listing'; ok "build: says the listing was unreadable" $?
  printf '#!/bin/sh\necho "Traceback: broken" >&2\nexit 1\n' > "$F/deadrunkit"; chmod +x "$F/deadrunkit"
  MPK_LABFARM_REMOTE_RUNKIT=$F/deadrunkit "$R" build --hosts alpha --max-queue 9 -- true >/dev/null 2>&1; eq "build: a remote runkit that crashes is no empty queue, 75" $? 75
  # verified artefacts
  python3 -I "$F/killall.py" "$F"/hosts/alpha/jobs/2*[0-9a-f].json "$F"/hosts/beta/jobs/2*[0-9a-f].json 2>/dev/null
  mkdir -p "$F/work" "$F/dest"
  out=$("$R" build --hosts alpha --max-queue 9 --cwd "$F/work" --artefact out.bin --artefact lib --dest "$F/dest" --build-id b42 -- bash -c 'mkdir -p lib; echo payload > out.bin; chmod +x out.bin; echo l > lib/x.so' 2>&1); rc=$?
  eq "build artefacts: build + copy + re-hash, exit 0" $rc 0
  echo "$out" | grep -q 'ARTEFACTS verdict=VERIFIED build=b42 host=alpha files=2'; ok "build artefacts: ARTEFACTS verdict=VERIFIED with 2 files" $?
  [ -x "$F/dest/out.bin" ] && [ -f "$F/dest/lib/x.so" ] && [ -f "$F/dest/labfarm.manifest.json" ]; ok "build artefacts: files and manifest in --dest, exec bit kept" $?
  "$LF" verify "$F/dest/labfarm.manifest.json" >/dev/null; eq "verify: the local copy matches" $? 0
  echo tampered >> "$F/dest/out.bin"; "$LF" verify "$F/dest/labfarm.manifest.json" >/dev/null 2>&1; eq "verify: a changed file is refused (78)" $? 78
  mkdir -p "$F/dest3" "$F/work/void"
  "$R" build --hosts alpha --max-queue 9 --cwd "$F/work" --artefact out.bin --artefact shut.bin --dest "$F/dest3" -- bash -c 'echo x > shut.bin; chmod 000 shut.bin' >/dev/null 2>&1; eq "build artefacts: one that cannot be read -> exit 1" $? 1
  "$R" build --hosts alpha --max-queue 9 --cwd "$F/work" --artefact out.bin --artefact void --dest "$F/dest3" -- true >/dev/null 2>&1; eq "build artefacts: an empty directory -> exit 1" $? 1
  "$LF" verify "$F/nosuch.json" >/dev/null 2>&1; eq "verify: a missing manifest is exit 3" $? 3
  # seeded: the copy is corrupted in transit -> mismatch, nothing moved into dest
  printf '#!/bin/bash\nh=$1; shift\nunset MPK_RUNKIT_HEAVY_LOCK\nexport MPK_RUNKIT_HOME=%s/hosts/${h#user@}\ncase "$1" in *" && cat "*) bash -c "$1"; echo X; exit 0;; esac\nexec bash -c "$1"\n' "$F" > "$F/badssh"; chmod +x "$F/badssh"
  mkdir -p "$F/dest2"
  out=$(MPK_RUNKIT_SSH=$F/badssh "$R" build --hosts alpha --max-queue 9 --cwd "$F/work" --artefact out.bin --dest "$F/dest2" -- true 2>&1); rc=$?
  eq "build artefacts: corrupted copy -> exit 1" $rc 1
  echo "$out" | grep -q 'ARTEFACTS verdict=MISMATCH'; ok "build artefacts: says MISMATCH" $?
  [ ! -e "$F/dest2/out.bin" ] && [ ! -e "$F/dest2/labfarm.manifest.json" ]; ok "build artefacts: nothing moved into --dest on a mismatch" $?
  out=$("$R" build --hosts alpha --max-queue 9 --cwd "$F/work" --artefact nosuch.bin --dest "$F/dest2" -- true 2>&1); eq "build artefacts: a missing artefact -> exit 1" $? 1
  "$R" build --hosts alpha --max-queue 9 --artefact out.bin -- true >/dev/null 2>&1; eq "build artefacts: --artefact without --cwd/--dest is usage" $? 2
  unset MPK_RUNKIT_SSH MPK_RUNKIT_REMOTE_RUNKIT MPK_RUNKIT_HOSTS_ALPHA MPK_RUNKIT_HOSTS_BETA
fi

if want relaunch; then
  # a caller that goes away (a dropped connection) must not lose the queued job
  export MPK_RUNKIT_HEAVY_POLL=0.2
  "$R" start -- sleep 3 >/dev/null; sleep 0.5; rm -f "$T/gone-ran"
  python3 -c 'import os,subprocess,sys
r,w=os.pipe(); os.close(r)
subprocess.run(sys.argv[1:], stdout=w, stderr=w)' "$B/runkit-heavy" -- touch "$T/gone-ran"
  [ -e "$T/gone-ran" ]; ok "a queued job whose caller's pipe is closed waits and runs" $?
  unset MPK_RUNKIT_HEAVY_POLL
  W=$T/relaunch-cwd; mkdir -p "$W"
  out=$(cd "$W" && RELAUNCH_PROBE="v a l ue" OTHER_PROBE=2 "$R" start -- bash -c 'echo "$RELAUNCH_PROBE|$OTHER_PROBE|$PWD" '"> $T/relaunch.out"); JR=$(jid "$out")
  "$R" wait --job "$JR" --timeout 20 >/dev/null; cp "$T/relaunch.out" "$T/relaunch.first"; rm -f "$T/relaunch.out"
  out=$(cd / && env -u RELAUNCH_PROBE -u OTHER_PROBE "$R" jobs relaunch "$JR"); rc=$?
  eq "relaunch: exit 0" $rc 0
  JN=$(jid "$out"); [ -n "$JN" ] && [ "$JN" != "$JR" ]; ok "relaunch: a new job id" $?
  "$R" wait --job "$JN" --timeout 20 >/dev/null
  eq "relaunch: env vars and cwd survive (even called without them, from another dir)" "$(cat "$T/relaunch.out")" "$(cat "$T/relaunch.first")"
  grep -q 'v a l ue|2|' "$T/relaunch.out"; ok "relaunch: the value with spaces is intact" $?
  eq "relaunch: records where it came from" "$(jf "$JN" relaunch_of)" "$JR"
  eq "relaunch: the env file is private (0600)" "$(stat -c %a "$MPK_RUNKIT_HOME/jobs/$JR.env.json" 2>/dev/null || stat -f %Lp "$MPK_RUNKIT_HOME/jobs/$JR.env.json")" 600
  out=$("$R" start -- sleep 20); JS=$(jid "$out")
  "$R" jobs relaunch "$JS" >/dev/null 2>&1; eq "relaunch: a running job is refused (3)" $? 3
  killjob "$JS"; "$R" jobs --ack-lost >/dev/null
  rm -f "$MPK_RUNKIT_HOME/jobs/$JR.env.json"
  "$R" jobs relaunch "$JR" >/dev/null 2>&1; eq "relaunch: no recorded env -> refused (3), never guessed from ps" $? 3
  "$R" jobs relaunch nosuch-job >/dev/null 2>&1; eq "relaunch: unknown id is 3" $? 3
fi

if want lint || want doctor; then
  L=$T/lint; mkdir -p "$L/bad" "$L/good"
  printf '#!/bin/bash\nwhile pgrep -f foo >/dev/null; do sleep 1; done\n' > "$L/bad/loop.sh"
  printf '#!/bin/bash\nbash -c "pgrep -f foo && echo up"\n' > "$L/bad/inline.sh"
  printf '#!/bin/bash\nssh host '"'"'while pgrep -f server; do sleep 5; done'"'"'\n' > "$L/bad/ssh.sh"
  printf '#!/bin/bash\nuntil ! pgrep -fl worker >/dev/null; do\n  sleep 2\ndone\n' > "$L/bad/multi.sh"
  printf '#!/bin/sh\nfor i in 1 2 3; do\n  pkill -f stuck\ndone\n' > "$L/bad/pkill"
  printf '#!/bin/bash\nwhile ps aux | grep worker | grep -qv xx; do sleep 1; done\n' > "$L/bad/psgrep.sh"
  printf '#!/bin/bash\nrunkit wait --pid "$1"\nrunkit wait --done out.flag --timeout 60\nif pgrep -x worker; then echo up; fi\npgrep -f once | while read p; do echo $p; done\nwhile pgrep -f foo; do sleep 1; done # runkit-lint: ok\nwhile ps aux | grep [w]orker; do sleep 1; done\n' > "$L/good/ok.sh"
  printf 'while pgrep -f foo; do sleep 1; done\n' > "$L/good/notes.txt"
  for f in loop inline ssh multi; do
    "$R" doctor --scripts "$L/bad/$f.sh" >"$T/lint.out"; rc=$?
    eq "lint: bad/$f.sh is an error (exit 1)" $rc 1
  done
  grep -q RK002 <("$R" doctor --scripts "$L/bad/inline.sh"); ok "lint: bash -c with pgrep -f is RK002" $?
  grep -q RK001 <("$R" doctor --scripts "$L/bad/loop.sh"); ok "lint: while pgrep -f is RK001" $?
  "$R" doctor --scripts "$L/bad/pkill" | grep -q RK001; ok "lint: finds an extensionless sh script, pkill -f in a for loop" $?
  "$R" doctor --scripts "$L/bad/psgrep.sh" | grep -q RK003; ok "lint: ps | grep in a loop is RK003 (warning)" $?
  "$R" doctor --scripts "$L/bad/psgrep.sh" >/dev/null; eq "lint: a warning alone exits 0" $? 0
  "$R" doctor --scripts "$L/bad/psgrep.sh" --strict >/dev/null; eq "lint --strict: a warning exits 1" $? 1
  "$R" doctor --scripts "$L/good" | tail -1 | grep -q 'verdict=CLEAN files=1 errors=0 warnings=0'; ok "lint: clean directory (wait, pgrep -x, suppression, pipe into while, [w]orker, .txt ignored)" $?
  "$R" doctor --scripts "$L/bad" | tail -1 | grep -q 'verdict=FAIL files=6'; ok "lint: directory scan counts files and fails" $?
  printf '#!/bin/bash\nif pgrep -f "app run" >/dev/null; then echo up; fi\n' > "$L/rk4a.sh"
  printf '#!/bin/bash\n[ -z "$X" ] && { pgrep -f "app run" >/dev/null || pgrep -f rec >/dev/null; } && exit 75\n' > "$L/rk4b.sh"
  "$R" doctor --scripts "$L/rk4a.sh" | grep -q RK004; ok "lint: if pgrep -f >/dev/null is RK004" $?
  "$R" doctor --scripts "$L/rk4b.sh" | grep -q RK004; ok "lint: pgrep -f in && { || } guard is RK004" $?
  # runkit running: by argv[0] basename, never by command text
  # The program is compiled here: a re-signed copy of a system binary (arm64e) is killed at launch by some macOS versions.
  mkdir -p "$T/rr"; printf '#include <unistd.h>\nint main(void) { sleep(60); return 0; }\n' > "$T/rr/fakeapp.c"
  cc -o "$T/rr/fakeapp" "$T/rr/fakeapp.c" 2>"$T/rr/build.txt"; codesign -f -s - "$T/rr/fakeapp" >"$T/rr/sign.txt" 2>&1; signed=$?
  "$T/rr/fakeapp" run >/dev/null 2>"$T/rr/run.txt" & fp=$!
  found=1; end=$((SECONDS + 30))   # a new program's first launch is checked by the system: slow on a loaded machine
  while [ $SECONDS -lt $end ] && kill -0 $fp 2>/dev/null; do
    "$R" running --name fakeapp --args ' run( |$)' --quiet && { found=0; break; }
    sleep 0.2
  done
  eq "running: real fakeapp run is found" $found 0
  if [ $found != 0 ]; then
    echo "  | process: $(ps -o pid=,stat=,etime=,comm= -p $fp 2>&1 || echo gone)"
    kill -0 $fp 2>/dev/null || { wait $fp; echo "  | it exited with $?"; }
    echo "  | codesign rc=$signed $(cat "$T/rr/sign.txt"); verify: $(codesign -v -vv "$T/rr/fakeapp" 2>&1)"
    cat "$T/rr/build.txt" "$T/rr/run.txt" | sed 's/^/  | /'
  fi
  bash -c 'x="fakeapp run"; sleep 2' & sp=$!; kill $fp; wait $fp 2>/dev/null; sleep 0.3
  "$R" running --name fakeapp --json | grep -q '"running": false'; ok "running --json" $?
  "$R" running --name fakeapp --quiet; eq "running: a shell that only mentions fakeapp is NOT found" $? 1
  kill $sp 2>/dev/null; wait $sp 2>/dev/null
  "$R" running >/dev/null; eq "running: no --name is usage (2)" $? 2
  # a path with a blank after the name: `ps` text cut at the first blank reads ".../fakeapp"
  D="$T/rr/fakeapp Launcher.app/Contents/MacOS"; mkdir -p "$D"; cp "$T/rr/fakeapp" "$D/fake-launcher"; ln -s "$D/fake-launcher" "$T/rr/fakelink"
  "$D/fake-launcher" "two words" run & fp=$!; "$T/rr/fakelink" & lp=$!
  end=$((SECONDS + 30)); while [ $SECONDS -lt $end ] && ! { "$R" running --name fake-launcher | grep -qw $fp && "$R" running --name fakelink --quiet; }; do sleep 0.2; done
  "$R" running --name fakeapp --quiet; eq "running: another program in a folder 'fakeapp Launcher.app' is not fakeapp" $? 1
  eq "running: a program whose path holds a blank is found by its own name and arguments" "$("$R" running --name fake-launcher --args '^ two words run$')" $fp
  eq "running: a program started through a link is found by the name it was started with" "$("$R" running --name fakelink)" $lp
  kill $fp $lp 2>/dev/null; wait $fp $lp 2>/dev/null
  "$R" doctor --scripts "$L/nosuch" >/dev/null 2>&1; eq "lint: missing path is 3" $? 3
  "$R" doctor --scripts "$ROOT/bin" "$ROOT/lib" "$ROOT/test" "$ROOT/../../install.sh" >/dev/null; eq "lint: runkit's own scripts are clean" $? 0
  # a case inside $( ) that bash 3.2 cannot parse and `bash -n` accepts
  cat > "$L/rk5.sh" <<'EOF'
#!/bin/bash
x=$(for i in a b; do case " a " in *" $i "*) ;; *) echo $i;; esac; done)
EOF
  cat > "$L/rk5ok.sh" <<'EOF'
#!/bin/bash
x=$(for i in a b; do case " a " in (*" $i "*) ;; (*) echo $i;; esac; done)
case $x in b) echo "$x";; esac
EOF
  "$R" doctor --scripts "$L/rk5.sh" >"$T/lint.out"; eq "lint: an unbalanced case pattern inside \$( ) is an error" $? 1
  grep -q 'rk5.sh:2: ERROR RK005' "$T/lint.out"; ok "lint: it is RK005, with the line" $?
  "$R" doctor --scripts "$L/rk5ok.sh" >/dev/null; eq "lint: patterns written (so), and a case outside \$( ), are clean" $? 0
  "$R" doctor >/dev/null; eq "doctor (no args): the registry and locks work here" $? 0
fi

# ---------------------------------------------------------------- gpucap profile (a fake gpudebug with synthetic answers)
if want gpuprof; then
  P=$T/gpuprof; mkdir -p "$P/a" "$P/b" "$P/c"
  printf '#!/bin/sh\nexec python3 "%s/test/fake-gpudebug.py" "$@"\n' "$ROOT" > "$P/gpudebug"; chmod +x "$P/gpudebug"
  gp() { MPK_FAKE_STATE=$1 MPK_GPUDEBUG=$P/gpudebug "$B/runkit-gpucap" profile "$P/x.gputrace" --out "$1/out" "${@:2}" 2>&1; }
  col() { awk -F'\t' -v s="$2" -v c="$3" 'NR==1{for(i=1;i<=NF;i++)h[$i]=i; next} $1==s{print $h[c]}' "$1/out/shaders.tsv"; }
  gp "$P/a" > "$P/a.txt"; eq "gpucap profile: exit 0" $? 0
  eq "gpucap profile: a trace without a profile gets one collected" "$(cat "$P/a/cmds")" "profile run"
  eq "gpucap profile: one row per shader, costliest first" "$(cut -f1 "$P/a/out/shaders.tsv" | tr '\n' ' ')" "shader frag0 comp0 vert0 "
  eq "gpucap profile: instructions, registers, spill and cost of a shader" "$(col "$P/a" comp0 instructions) $(col "$P/a" comp0 temp_registers) $(col "$P/a" comp0 spilled_bytes) $(col "$P/a" comp0 cost_pct) $(col "$P/a" comp0 pipeline_label)" "900 96 400 30.5000 resolve"
  eq "gpucap profile: an absent figure is empty, not 0" "[$(col "$P/a" vert0 cost_pct)][$(col "$P/a" vert0 spilled_bytes)]" "[][]"
  eq "gpucap profile: a figure without a column of its own is kept" "$(col "$P/a" frag0 Wait)" "4"
  grep -q 'shaders=3 cost_pct_sum=91.8 with_spill=1' "$P/a.txt"; ok "gpucap profile: summary line" $?
  MPK_FAKE_PROFILE=embedded gp "$P/b" >/dev/null; eq "gpucap profile: an embedded profile is loaded, not replayed" "$(cat "$P/b/cmds")" "profile load"
  MPK_FAKE_PROFILE=unsupported gp "$P/c" >/dev/null; eq "gpucap profile: no profile is exit 3" $? 3
  [ ! -e "$P/c/out/shaders.tsv" ]; ok "gpucap profile: no profile writes no table" $?
fi

# ---------------------------------------------------------------- quiet: power source and processes stuck exiting
if want quiet; then
  Q=$T/quiet; mkdir -p "$Q/bin"
  qpy() { python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1] + "/lib"); import runkit_app as A; exec(sys.argv[2])' "$ROOT" "$1"; }
  eq "quiet: battery and low power mode are read" "$(qpy 'p = A.parse_power("Now drawing from \x27Battery Power\x27\n", " sleep 1\n powermode            1\n"); print(p["source"], p["mode"])')" "battery low"
  eq "quiet: charger and high power mode are read" "$(qpy 'p = A.parse_power("Now drawing from \x27AC Power\x27\n", " powermode 2\n"); print(p["source"], p["mode"])')" "ac high"
  eq "quiet: the older lowpowermode key is read" "$(qpy 'print(A.parse_power("", " lowpowermode 1\n")["mode"])')" "low"
  eq "quiet: no pmset output is unknown, never charger" "$(qpy 'p = A.parse_power("", ""); print(p["source"], p["mode"])')" "unknown unknown"
  eq "quiet: only state ?E counts as stuck exiting" "$(qpy 'print(A.parse_stuck("  11 ?E   (app)\n  12 ?Es  /x/other\n  13 SE   sh\n  14 R    ps\n  15 ?    k\n"))')" "[(11, '(app)'), (12, 'other')]"
  # the applied mode: notifyutil answers "NAME 0|1"; anything else is unknown, never a mode
  eq "quiet: a notify state is read" "$(qpy 'print(A.parse_notify("a.b 1\n", "a.b"), A.parse_notify("a.b 0\n", "a.b"))')" "1 0"
  eq "quiet: another answer is no state" "$(qpy 'print(A.parse_notify("", "a.b"), A.parse_notify("a.c 1\n", "a.b"), A.parse_notify("a.b 7\n", "a.b"))')" "None None None"
  notify() { printf '#!/bin/sh\ncase "$2" in *highpowermode) echo "$2 %s";; *) echo "$2 %s";; esac\n' "$1" "$2" > "$Q/bin/notifyutil"; chmod +x "$Q/bin/notifyutil"; }
  applied() { PATH="$Q/bin:$PATH" qpy 'print(A.read_applied())'; }
  notify 1 0; eq "quiet: applied high" "$(applied)" high
  notify 0 1; eq "quiet: applied low" "$(applied)" low
  notify 0 0; eq "quiet: applied automatic" "$(applied)" automatic
  notify 1 1; eq "quiet: both on is unknown" "$(applied)" unknown
  printf '#!/bin/sh\nexit 1\n' > "$Q/bin/notifyutil"; eq "quiet: a name that cannot be read is unknown" "$(applied)" unknown
  notify 0 1
  # the CLI, with pmset, notifyutil and ps replaced by scripts on PATH
  printf '#!/bin/sh\nif [ "$2" = batt ]; then echo "Now drawing from %sBattery Power%s"; else echo " powermode 1"; fi\n' "'" "'" > "$Q/bin/pmset"
  printf '#!/bin/sh\ncase "$*" in *state=*) echo "4242 ?E /opt/x/stuckapp";; *) exec /bin/ps "$@";; esac\n' > "$Q/bin/ps"
  chmod +x "$Q/bin/pmset" "$Q/bin/ps"
  qrun() { PATH="$Q/bin:$PATH" "$B/runkit-app" lock --exe nosuchapp-quiet --lock "$Q/lock" --quiet-window 0.3 --quiet-interval 0.1 --probe 'echo gpu=0 cpu=0' -- true 2>&1; }
  out=$(qrun); rc=$?
  eq "quiet: battery and a stuck process do not refuse the run" $rc 0
  echo "$out" | grep -q 'MACHINE WARN power source=battery mode=low applied=low stuck_exiting=1 (4242 stuckapp)'; ok "quiet: the MACHINE line reports battery, low power and the stuck process" $?
  printf '#!/bin/sh\nif [ "$2" = batt ]; then echo "Now drawing from %sAC Power%s"; else echo " powermode 0"; fi\n' "'" "'" > "$Q/bin/pmset"
  printf '#!/bin/sh\ncase "$*" in *state=*) echo "1 Ss /sbin/init";; *) exec /bin/ps "$@";; esac\n' > "$Q/bin/ps"
  notify 0 0
  qrun | grep -q 'MACHINE power source=ac mode=automatic applied=automatic stuck_exiting=0'; ok "quiet: on the charger with nothing stuck there is no WARN" $?
  notify 1 0
  qrun | grep -q 'MACHINE WARN power source=ac mode=automatic applied=high'; ok "quiet: an applied mode unlike the set one is a WARN" $?
  printf '#!/bin/sh\nexit 1\n' > "$Q/bin/notifyutil"
  qrun | grep -q 'MACHINE WARN power source=ac mode=automatic applied=unknown'; ok "quiet: an applied mode that cannot be read is a WARN" $?
  # a loaded machine: the two pmset calls alone outlast the window. The window must still be sampled, and refuse.
  printf '#!/bin/sh\nsleep 0.5\n' > "$Q/bin/pmset"
  PATH="$Q/bin:$PATH" "$B/runkit-app" lock --exe nosuchapp-quiet --lock "$Q/lock" --quiet-window 0.2 --quiet-interval 0.05 --quiet-max-wait 0.3 --gpu-max 2 --probe 'echo gpu=50 cpu=0' -- true >/dev/null 2>&1
  eq "quiet: a window shorter than the machine checks still takes a sample" $? 75
fi

# ---------------------------------------------------------------- lessons 17 Dec (ab-read, thermal, critpath, remote-guard)
if want selftests17; then
  for t in ab-read passtimes thermal critpath remote-guard waitfor cost-drift sharedbuild; do suite "runkit-$t --selftest" env MPK_RUNKIT_TEST_DIR="$T" "$B/runkit-$t" --selftest; done
fi

# ---------------------------------------------------------------- gpulog: GPU restarts during a job, from a recorded kernel log
if want gpulog; then
  export MPK_RUNKIT_HOME=$T/ghome MPK_RUNKIT_HEAVY_LOCK=$T/g.lock MPK_RUNKIT_HEAVY_POLL=1; mkdir -p "$MPK_RUNKIT_HOME"; unset MPK_RUNKIT_GPULOG
  # the lines are as the macOS kernel writes them; `victim` stands for the program it blames
  cat > "$T/log.faulted" <<'LOG'
Timestamp               Ty Process[PID:TID]
2026-01-02 03:07:31.673 F  kernel[0:866] (IOGPUFamily) void IOGPUScheduler::hardware_error_interrupt(IOInterruptEventSource *, int): GPURestartBegin stampIdx=68 type=1
2026-01-02 03:07:33.237 F  kernel[0:866] (IOGPUFamily) void IOGPUScheduler::hardware_error_interrupt(IOInterruptEventSource *, int): GPURestartBegin stampIdx=68 type=1
2026-01-02 03:07:33.247 F  kernel[0:897] (IOGPUFamily) void IOGPUCommandQueue::retireCommandBuffer(IOGPUEventFence *): Deny submissions/ignore app[victim] with 2 GPURestarts in 74 submissions.
LOG
  head -1 "$T/log.faulted" > "$T/log.clean"
  printf '#!/bin/sh\nprintf "%%s\\n" "$*" >> "%s"\ncase $FAKE_LOG in fails) exit 64;; hangs) exec sleep 30;; junk) echo nothing;; *) cat "%s/log.$FAKE_LOG";; esac\n' "$T/log.args" "$T" > "$T/fakelog"; chmod +x "$T/fakelog"
  export MPK_RUNKIT_GPULOG_CMD="$T/fakelog" MPK_RUNKIT_GPULOG_TIMEOUT=2
  R="$B/runkit"; jid() { echo "$1" | sed -n 's/^JOB \([0-9a-f-]*\) .*/\1/p' | head -1; }
  g() { FAKE_LOG=$1; export FAKE_LOG; shift; J=$(jid "$("$R" start "$@")"); line=$("$R" wait --job "$J" --timeout 30); rc=$?; }
  has() { case $line in *"$1"*) return 0;; *) echo "  | $line"; return 1;; esac; }
  g faulted --class check --slots 2 -- true
  eq "gpulog: a check job over a restart still passes" $rc 0
  has "gpu_restarts=2 by=victim"; ok "gpulog: and its end line says how many restarts and by whom" $?
  grep -q 'WARNING gpu_restarts=2 by=victim' "$MPK_RUNKIT_HOME"/jobs/"$J"*.log 2>/dev/null || grep -rq 'WARNING gpu_restarts=2 by=victim' "$MPK_RUNKIT_HOME"; ok "gpulog: and it is warned about" $?
  grep -q 'show --style compact --start 20.* --end 20.*processID == 0.*GPURestartBegin' "$T/log.args"; ok "gpulog: the kernel is asked, over a time window" $?
  g faulted --class measured -- true
  eq "gpulog: a measured job over a restart is void" $rc 79
  has "outcome=void"; ok "gpulog: with that outcome" $?
  case $("$R" jobs) in *"GPU restarted in the last 6 h, by job"*"$J class=measured gpu_restarts=2 by=victim"*) true ;; *) false ;; esac; ok "gpulog: runkit jobs shows who saw a restart, by job" $?
  g faulted --class measured -- false
  has "outcome=failed"; ok "gpulog: a measured job that failed by itself stays failed" $?
  g clean --class measured -- true
  eq "gpulog: a log without restarts leaves the job as it is" $rc 0
  has "gpu_restarts=0"; ok "gpulog: and says 0" $?
  for how in fails hangs junk; do
    g $how --class measured -- true
    has "gpu_restarts=not known" && [ $rc = 0 ]; ok "gpulog: a log that $how is 'not known', not 0, and voids nothing" $?
  done
  unset MPK_RUNKIT_GPULOG_CMD MPK_RUNKIT_GPULOG_TIMEOUT FAKE_LOG; export MPK_RUNKIT_GPULOG=0
fi

# ---------------------------------------------------------------- keep: the output of a job without --out
if want keep; then
  export MPK_RUNKIT_HOME=$T/khome MPK_RUNKIT_HEAVY_LOCK=$T/k.lock MPK_RUNKIT_HEAVY_POLL=1; mkdir -p "$MPK_RUNKIT_HOME"
  H="$B/runkit-heavy --class check --slots 4"; tl() { "$B/runkit" job "$(ls "$MPK_RUNKIT_HOME/jobs" | sed -n 's/^\([0-9-]*[0-9a-f]*\)\.json$/\1/p' | while read -r i; do grep -l "\"name\": \"$1\"" "$MPK_RUNKIT_HOME/jobs/$i.json"; done | head -1 | sed 's/.*\///; s/\.json//')" --json | python3 -I -c 'import json,sys; print("|".join(json.load(sys.stdin)["output_tail"]))'; }
  seq 1 300000 > "$T/want.txt"
  $H --name big -- cat "$T/want.txt" 2>/dev/null | cmp -s - "$T/want.txt"; ok "keep: the reader of a pipe gets every byte" $?
  tl big | grep -q '|299999|300000$'; ok "keep: runkit job shows the last lines" $?
  eq "keep: stderr stays apart for the caller" "$($H --name two -- bash -c 'echo A; echo B >&2' 2>/dev/null)" A
  eq "keep: both streams are in the copy" "$(tl two)" "A|B"
  echo before > "$T/shared.txt"; $H --name file -- echo mine >> "$T/shared.txt" 2>/dev/null; echo after >> "$T/shared.txt"
  eq "keep: of a file that others write too, only the part of the job" "$(tl file)" mine
  s=$SECONDS; $H --name endless -- yes 2>/dev/null | head -1 >/dev/null; [ $((SECONDS - s)) -lt 20 ]; ok "keep: a job whose reader goes away ends" $?
  MPK_RUNKIT_JOBS_KEEP_OUTPUT_MB=1 $H --name cut -- bash -c 'yes 0123456789 | head -c 5000000; echo last' 2>/dev/null | cat >/dev/null
  f=$(ls -S "$MPK_RUNKIT_HOME"/jobs/*.out | while read -r f; do tail -1 "$f" | grep -q 'last$' && echo "$f"; done | head -1)
  [ -n "$f" ] && [ "$(wc -c < "$f")" -le 1048576 ]; ok "keep: the copy stays under its limit and holds the end" $?
  MPK_RUNKIT_JOBS_KEEP_OUTPUT_MB=0 $H --name off -- echo x 2>/dev/null | cat >/dev/null
  "$B/runkit" jobs --all --json | grep '"name": "off"' | grep -q '"kept": \[\]'; ok "keep: 0 turns it off" $?
  # the supervisor is killed: the job goes on and its output is still kept
  $H --name orphan -- bash -c 'sleep 3; echo still-here' 2>/dev/null | cat > "$T/orphan.txt" & sleep 1.5
  j=$(grep -l '"name": "orphan"' "$MPK_RUNKIT_HOME"/jobs/*.json); kill -9 "$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["waiter"])' "$j")"; wait
  eq "keep: a job whose supervisor is killed still reaches its reader" "$(cat "$T/orphan.txt")" still-here
fi

# ---------------------------------------------------------------- memwatch (fake memory figures, small real jobs)
if want secrets; then
  W=$T/secrets; mkdir -p "$W"; R=$B/runkit; export MPK_RUNKIT_HOME=$W/home MPK_RUNKIT_HEAVY_LOCK=$W/heavy.lock MPK_RUNKIT_HEAVY_POLL=1
  V=sv-7f3a9c   # the value that must not reach any file
  J=$(env DEMO_TOKEN=$V PGPASSWORD=$V MONKEY=banana KEYBOARD=us TOKENIZERS_PARALLELISM=on SHOP_PIN=$V MPK_RUNKIT_JOBS_PRIVATE_NAMES='SHOP_*' \
      "$R" start --class check --slots 2 --result "$W/a.res" -- env AWS_SECRET_ACCESS_KEY=$V sh -c 'echo "got ${DEMO_TOKEN:+t}${AWS_SECRET_ACCESS_KEY:+a}${MONKEY}"' | sed -n 's/^JOB \([^ ]*\).*/\1/p')
  "$R" wait --job "$J" --timeout 30 >/dev/null 2>&1
  eq "secrets: the job itself gets the values" "$(grep -c '^got tabanana$' "$MPK_RUNKIT_HOME/jobs/$J.out")" 1
  eq "secrets: no file of the job holds one" "$(grep -rl "$V" "$MPK_RUNKIT_HOME" | wc -l | tr -d ' ')" 0
  eq "secrets: the names are kept, and the names that only look alike keep their values" "$(python3 -c 'import json,sys; e=json.load(open(sys.argv[1])); print(sorted(set(e["MPK_RUNKIT_LEFT_OUT"].split(",")) & {"DEMO_TOKEN","PGPASSWORD","SHOP_PIN","MONKEY","KEYBOARD","TOKENIZERS_PARALLELISM"}), e["MONKEY"], e["KEYBOARD"], e["TOKENIZERS_PARALLELISM"])' "$MPK_RUNKIT_HOME/jobs/$J.env.json")" "['DEMO_TOKEN', 'PGPASSWORD', 'SHOP_PIN'] banana us on"
  eq "secrets: jobs output does not print one" "$({ "$R" jobs --all; "$R" jobs --all --json; } 2>&1 | grep -c "$V")" 0
  out=$(env -u PGPASSWORD -u SHOP_PIN DEMO_TOKEN=$V AWS_SECRET_ACCESS_KEY=$V "$R" jobs relaunch "$J" 2>&1); J2=$(printf '%s\n' "$out" | sed -n 's/^JOB \([^ ]*\).*/\1/p')
  "$R" wait --job "$J2" --timeout 30 >/dev/null 2>&1
  eq "secrets: a relaunch takes them from the caller and says which are missing" "$(printf '%s\n' "$out" | grep -c 'runs without: PGPASSWORD, SHOP_PIN$') $(grep -c '^got tabanana$' "$MPK_RUNKIT_HOME/jobs/$J2.out") $(grep -rl "$V" "$MPK_RUNKIT_HOME" | wc -l | tr -d ' ')" "1 1 0"
  # files written before the values were left out
  printf '{"DEMO_TOKEN": "%s", "MONKEY": "banana"}' "$V" > "$MPK_RUNKIT_HOME/jobs/$J.env.json"; printf 'waiting before: env DEMO_TOKEN=%s true\n' "$V" > "$MPK_RUNKIT_HOME/jobs/$J.log"
  out=$("$R" jobs scrub 2>&1)
  eq "secrets: scrub without --apply counts, names and changes nothing" "$(printf '%s' "$out" | grep -c 'name=DEMO_TOKEN') $(printf '%s' "$out" | grep -c 'dry-run env_files=1 records=0 logs=1') $(printf '%s' "$out" | grep -c "$V") $(grep -rl "$V" "$MPK_RUNKIT_HOME" | wc -l | tr -d ' ')" "1 1 0 2"
  "$R" jobs scrub --apply >/dev/null 2>&1
  eq "secrets: scrub --apply takes the values out and keeps the rest" "$(grep -rl "$V" "$MPK_RUNKIT_HOME" | wc -l | tr -d ' ') $(grep -c banana "$MPK_RUNKIT_HOME/jobs/$J.env.json") $(stat -c %a "$MPK_RUNKIT_HOME/jobs/$J.env.json" 2>/dev/null || stat -f %Lp "$MPK_RUNKIT_HOME/jobs/$J.env.json")" "0 1 600"
  unset MPK_RUNKIT_HOME MPK_RUNKIT_HEAVY_LOCK MPK_RUNKIT_HEAVY_POLL
fi

if want beside; then
  W=$T/beside; mkdir -p "$W/proj" "$W/other"; R=$B/runkit
  export MPK_RUNKIT_HOME=$W/home MPK_RUNKIT_HEAVY_LOCK=$W/heavy.lock MPK_RUNKIT_HEAVY_POLL=1 MPK_RUNKIT_JOBS_BESIDE_ROOTS=$W/proj
  "$R" run --class measured --result "$W/alone.res" -- sh -c "cd '$W/proj' && perl -e 'sleep 2'" > "$W/alone.out" 2>&1
  eq "beside: a measurement whose own children work in the project is alone" "$(cat "$W/alone.out" "$W/alone.res" | grep -c 'beside')" 0
  ( cd "$W/proj" && exec perl -e 'sleep 60' ) & in=$!
  ( cd "$W/other" && exec perl -e 'sleep 60' ) & out=$!
  "$R" run --class measured --result "$W/r.res" -- true > "$W/r.out" 2>&1; rc=$?
  eq "beside: a process of the project outside every job is named, in the output and in the result" "$rc $(grep -c "beside: $in perl" "$W/r.out") $(grep -c "^beside=$in perl" "$W/r.res")" "0 1 1"
  eq "beside: one in another folder is not (the control)" "$(grep -c "beside: $out " "$W/r.out")" 0
  "$R" run --class check --result "$W/c.res" -- true > "$W/c.out" 2>&1
  eq "beside: a job that measures nothing does not look" "$(grep -c beside "$W/c.out" "$W/c.res" | grep -c ':0$')" 2
  kill $in $out 2>/dev/null; wait $in $out 2>/dev/null
  unset MPK_RUNKIT_JOBS_BESIDE_ROOTS MPK_RUNKIT_HOME MPK_RUNKIT_HEAVY_LOCK MPK_RUNKIT_HEAVY_POLL
fi

# ---------------------------------------------------------------- machine: who uses the GPU, by the recorder
if want machine; then suite "machine tests" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/test_machine.py"; fi

if want kernel; then suite "kernel rewrite gates" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/test_kernel.py"; fi

if want memwatch; then suite "memwatch tests" env MPK_TEST_DIR="$T" python3 "$ROOT/test/test_memwatch.py"; fi

# ---------------------------------------------------------------- guards: log rules, numbers of a run, artefacts, reservations, conditions, media, dumps, pipes
if want guards; then
  suite "guards tests" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/test_guards.py"
  suite "agents-stale selftest" env MPK_TEST_DIR="$T" python3 "$ROOT/../../agent/bin/agents-stale.py" --selftest
fi

# ---------------------------------------------------------------- reading: fields of logs, GPU recordings, GPU profiles, pull requests, loose work
if want reading; then suite "reading tests" env MPK_TEST_DIR="$T" python3 "$ROOT/test/test_reading.py"; fi
if want gather; then suite "gather tests" env MPK_TEST_DIR="$T" python3 "$ROOT/test/test_gather.py"; fi
if want book; then suite "what a running job books, who stands still" python3 "$ROOT/test/test_book.py"; fi
if want book; then suite "what admission books for a kind" python3 "$ROOT/test/test_need.py"; fi
if want book; then suite "waiting loops nothing will end" python3 "$ROOT/test/test_orphans.py"; fi
if want judges; then suite "what an experiment judges decides what runs beside it" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/test_judges.py"; fi
if want room; then suite "several supervisors decide at once" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/test_room.py"; fi
if want decide; then suite "decision rule: 10,000 equal series for each noise" python3 "$ROOT/test/test_decide.py"; fi
if want cancel; then suite "cancel tests" env MPK_TEST_DIR="$T" python3 "$ROOT/test/test_cancel.py"; fi

# ---------------------------------------------------------------- lessons (parity, windows, stackcheck, liftgaps, trigger, verdict, fingerprint, gpusane)
if want lessons; then
  suite "lessons unit tests" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/test_lessons.py"
  suite "verdict work unit tests" env MPK_RUNKIT_TEST_DIR="$T" python3 "$ROOT/test/test_work.py"
fi

# ---------------------------------------------------------------- sched: admission by memory (its own parts; each scenario also runs with a seeded fault)
for sp in $SCHED_PARTS; do
  if want "$sp"; then
    MPK_RUNKIT_TEST_DIR=$T python3 "$ROOT/test/test_sched.py" $( [ "$sp" = sched-plan ] && echo plan || echo "live ${sp#sched-}" ) > "$T/$sp.txt" 2>&1; rc=$?
    grep -E '^(ok  |FAIL) ' "$T/$sp.txt"
    n=$(grep -c '^ok  ' "$T/$sp.txt"); f=$(grep -c '^FAIL' "$T/$sp.txt"); pass=$((pass + n)); fail=$((fail + f))
    [ $rc = 0 ] || [ "$f" -gt 0 ] || { echo "FAIL $sp ended with $rc: $(tail -1 "$T/$sp.txt")"; fail=$((fail + 1)); }
  fi
done

echo "runkit selftest: $pass passed, $fail failed (work dir $T)"
[ "$fail" = 0 ]
