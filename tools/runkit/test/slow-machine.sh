#!/bin/bash
# The proof that no test result depends on how fast the machine is: the whole suite (or the parts named) with a random
# delay before every program start and state look, and a busy loop on every core. Run it alone on a machine (class measured).
# Usage: test/slow-machine.sh [-d MAX_DELAY_S] [-n RUNS] [-b BUSY_LOOPS] [name-filter]
d=0.5; n=1; cores=$(getconf _NPROCESSORS_ONLN)
while getopts d:n:b: o; do case $o in d) d=$OPTARG ;; n) n=$OPTARG ;; b) cores=$OPTARG ;; *) exit 2 ;; esac; done; shift $((OPTIND - 1))
here=$(cd "$(dirname "$0")" && pwd); burn=""
trap 'kill $burn 2>/dev/null' EXIT INT TERM
for ((c = 0; c < cores; c++)); do yes >/dev/null & burn="$burn $!"; done
rc=0; mkdir -p "$here/../scratch"
for i in $(seq "$n"); do
  w=$here/../scratch/slow-$$-$i
  echo "slow-machine run $i of $n: delays up to $d s, $(echo $burn | wc -w | tr -d ' ') busy loops, work $w"
  env -u MPK_RUNKIT_JOB_ID MPK_TEST_SLOW_S="$d" PYTHONPATH="$here/slow" MPK_RUNKIT_TEST_DIR="$w" bash "$here/selftest.sh" "$@" > "$here/../scratch/slow-$$-$i.log" 2>&1 || rc=1
  grep -E '^FAIL|^runkit selftest:' "$here/../scratch/slow-$$-$i.log"
  echo "whole log: $here/../scratch/slow-$$-$i.log"
done
exit $rc
