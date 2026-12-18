#!/usr/bin/env bash
# install.sh must work without a terminal under dash (/bin/sh on Debian and Ubuntu): when `: </dev/tty` fails, dash
# exits on the failed redirection of a special builtin, so `ask` has to probe the tty inside a subshell.
# This runs the real `ask` function and a dry run of install.sh under dash, in a session with no controlling terminal
# and no stdin, and checks that both carry on. When git history has the old code (bf40b14^), it also checks that the
# test would have caught the bug. Exit 0 ok, 1 failure, 77 skipped (no dash).
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; inst="$here/../install.sh"
DASH=$(command -v dash || true); [ -n "$DASH" ] || { echo "SKIP no dash on this machine"; exit 77; }
fail=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fail=1; }

# notty CMD...: run CMD in a new session (no controlling tty), stdin from /dev/null; prints its stdout, exits with its status.
notty() {
  python3 -I -c '
import os, sys
pid = os.fork()
if pid == 0:
    os.setsid()
    fd = os.open(os.devnull, os.O_RDONLY); os.dup2(fd, 0)
    os.execvp(sys.argv[1], sys.argv[1:])
_, st = os.waitpid(pid, 0)
sys.exit(os.waitstatus_to_exitcode(st))' "$@"
}

# the notty helper really has no tty (otherwise the test proves nothing)
out=$(notty "$DASH" -c 'if ( : </dev/tty ) 2>/dev/null; then echo tty; else echo notty; fi'); [ "$out" = notty ] && ok "test session has no controlling tty" || bad "test session still has a tty ($out)"

body_of() { sed -n '/^ask() {/,/^}/p'; }
fn=$(body_of < "$inst"); [ -n "$fn" ] || { bad "ask() not found in install.sh"; exit 1; }
mkdir -p "$here/../target"; t="$here/../target/.ask-test.$$.sh"
printf 'yes=0; dry=0\n%s\nif ask "install something?"; then echo answered-yes; else echo answered-no; fi\necho after\n' "$fn" > "$t"
out=$(notty "$DASH" "$t" 2>&1); rc=$?
[ $rc = 0 ] && [ "$out" = "answered-no
after" ] && ok "dash, no tty: ask() answers no and the script goes on" || bad "dash, no tty: ask() aborted or misbehaved (rc=$rc, out='$out')"

# with --yes there is nothing to ask
printf 'yes=1; dry=0\n%s\nask q && echo yes-ok\n' "$fn" > "$t"
out=$(notty "$DASH" "$t" 2>&1); [ "$out" = yes-ok ] && ok "dash, no tty, --yes: ask() says yes" || bad "--yes path ('$out')"

# the whole script, dry run, non-interactive, no tty, under dash
d=$(mktemp -d "$here/../target/.inst-dash.XXXXXX")
out=$(notty "$DASH" "$inst" --dry-run --no-selftest --prefix "$d/p" 2>&1); rc=$?
[ $rc = 0 ] && ok "install.sh --dry-run under dash with no tty exits 0" || bad "install.sh --dry-run under dash with no tty: rc=$rc: $(echo "$out" | tail -3)"
[ ! -e "$d/p" ] && ok "dry run changed nothing" || bad "dry run created $d/p"
rmdir "$d" 2>/dev/null

# sensitivity: the code before the fix aborts here. Needs the history (not in a shallow CI checkout): skipped otherwise.
old=$(git -C "$here/.." show 'bf40b14^:install.sh' 2>/dev/null | body_of)
if [ -n "$old" ]; then
  printf 'yes=0; dry=0\n%s\nask q; echo after\n' "$old" > "$t"
  out=$(notty "$DASH" "$t" 2>&1); rc=$?
  case "$out" in *after*) bad "the test does not catch the old bug (old ask() carried on)";; *) ok "the old ask() aborts under dash with no tty, so this test catches the bug";; esac
else
  echo "note: history before bf40b14 not available; sensitivity check skipped"
fi
rm -f "$t"
[ $fail = 0 ] && echo "install-dash: all ok" || echo "install-dash: FAILED"
exit $fail
