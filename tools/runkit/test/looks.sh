# Sourced by selftest.sh: waiting for what must come, never for a time. NEVER is only against hanging: when it passes, the
# state never came (the check after it is red), it does not say that something was wrong with the time.
NEVER=600
export MPK_RUNKIT_LOOKS=1
await() { # await COMMAND-TEXT: until it succeeds
  local end=$((SECONDS + NEVER)); until eval "$1"; do [ $SECONDS -lt $end ] || { echo "  | never came: $1"; return 1; }; sleep 0.1; done; }
looks() { local f=$MPK_RUNKIT_HOME/jobs/$1.looks; if [ -f "$f" ]; then echo $(( $(wc -c < "$f") )); else echo 0; fi; }
looked() { # looked JOB...: each has looked twice more (or ended): "still queued" after this is what the program decided
  local j m; for j in "$@"; do m=$(( $(looks "$j") + 2 )); await "[ \$(looks $j) -ge $m ] || grep -q '\"state\": *\"finished\"' \"\$MPK_RUNKIT_HOME/jobs/$j.json\""; done; }
