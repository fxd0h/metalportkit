#!/bin/bash
# show-failure.sh LOG: what failed in a sub-suite, for a selftest or CI log: the failed tests and their assertions, not
# the last lines. A unittest log gives every failure's block; another short log is printed whole.
log=$1
{
  if grep -qE '^(FAIL|ERROR): ' "$log"; then
    awk '/^=====/{on=1} /^Ran [0-9]+ test/{on=0} on' "$log"
  elif [ "$(wc -l < "$log")" -le 300 ]; then
    cat "$log"
  else
    grep -nE -A3 'FAIL|Error|error:|assert|panicked|Traceback' "$log"; echo "--- last lines"; tail -40 "$log"
  fi
} | sed 's/^/  | /'
