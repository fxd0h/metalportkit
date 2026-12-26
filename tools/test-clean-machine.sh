#!/usr/bin/env bash
# The one command on a clean machine, from a release made of this checkout: `curl | sh` with an empty HOME, the PATH of a new Mac, no Homebrew, no Rust,
# and Apple's command line tools out of reach (DEVELOPER_DIR points nowhere, so git, cc and python3 in /usr/bin fail as they do without them).
# Needs the network (uv, Python, numpy) and an archive from tools/release/build-archive.sh.
# Usage: tools/test-clean-machine.sh ARCHIVE_DIR      Exit 0 ok, 1 failure.
set -u
root=$(cd "$(dirname "$0")/.." && pwd); fail=0; n=0
ok() { n=$((n + 1)); if [ "$2" = 0 ]; then echo "ok   $1"; else echo "FAIL $1"; fail=$((fail + 1)); fi; }
has() { case "$2" in *"$3"*) ok "$1" 0;; *) ok "$1" 1; echo "  | looked for: $3"; printf '%s\n' "$2" | tail -15 | sed 's/^/  | /';; esac; }
d=${MPK_TEST_DIR:-$root/target/mpk-test}/clean-$$; mkdir -p "$d"; d=$(cd "$d" && pwd); trap 'rm -rf "$d"' EXIT
v=$(sed -n 's/^version *= *"\([0-9.]*\)".*/\1/p' "$root/Cargo.toml" | head -1); rel="$d/release/download/v$v"; mkdir -p "$rel" "$d/release/latest/download"
cp "$1"/metalportkit-*.tar.gz "$1"/*.tree "$rel/" && bash "$root/tools/release/assemble.sh" "$rel" > "$d/assemble.log" 2>&1; ok "the release is assembled" $?
cp "$rel/install.sh" "$d/release/latest/download/"

# stand-ins: xcode-select must not open its dialog, only say that it was asked to; the four agents where their installers put them
mkdir -p "$d/bin" "$d/agents"
printf '#!/bin/sh\n[ "$1" = --install ] && { touch "%s/dialog"; exit 0; }\nexec /usr/bin/xcode-select "$@"\n' "$d" > "$d/bin/xcode-select"; chmod +x "$d/bin/xcode-select"
[ "$(uname -s)" = Darwin ] || rm "$d/bin/xcode-select"
new_home() {
  h="$d/$1"; mkdir -p "$h/.local/bin" "$h/.opencode/bin"
  for c in claude codex agy opencode; do
    ln -sf "$root/tools/metalportkit/tests/fake_client.py" "$d/agents/$c"; t="$h/.local/bin/$c"; [ $c != opencode ] || t="$h/.opencode/bin/$c"
    printf '#!/bin/sh\nexec "$HOME/.local/share/metalportkit/venv/bin/python" "%s/agents/%s" "$@"\n' "$d" "$c" > "$t"; chmod +x "$t"
  done
}
clean() { env -i HOME="$h" PATH="$d/bin:/usr/bin:/bin:/usr/sbin:/sbin" TMPDIR="$d" DEVELOPER_DIR=/nonexistent MPK_NO_PATH_PROBE=1 MPK_INSTALL_BASE="file://$d/release" "$@" 2>&1 < "${in:-/dev/null}"; }
notty() { python3 -c 'import os,sys;os.fork() and sys.exit(os.waitstatus_to_exitcode(os.wait()[1]));os.setsid();os.execvp(sys.argv[1],sys.argv[1:])' "$@"; }

if [ "$(uname -s)" = Darwin ]; then
  new_home bare; clean git --version >/dev/null; [ $? != 0 ]; ok "git does not work in the clean environment" $?
  clean python3 -c 1 >/dev/null; [ $? != 0 ]; ok "python3 does not work in the clean environment" $?
  export h d; in="$rel/install.sh" out=$(in="$rel/install.sh"; notty env -i HOME="$h" PATH="$d/bin:/usr/bin:/bin:/usr/sbin:/sbin" DEVELOPER_DIR=/nonexistent MPK_NO_PATH_PROBE=1 MPK_INSTALL_BASE="file://$d/release" sh < "$in" 2>&1); rc=$?
  [ $rc = 1 ]; ok "nobody to ask and no --yes: exit 1" $?
  has "and it names what is missing" "$out" "needed and not here: Python"
  [ ! -e "$h/.local/share/metalportkit/venv" ]; ok "and installs nothing" $?
fi

new_home home; printf '{\n  "mine": 1\n}\n' > "$d/settings.json"; mkdir -p "$h/.claude"; cp "$d/settings.json" "$h/.claude/settings.json"
in="$root/install.sh"; out=$(clean sh -s -- --yes); rc=$?         # the script of the main branch: it hands over to the released one
[ $rc = 0 ]; ok "curl | sh -s -- --yes on a clean machine: exit 0" $?; [ $rc = 0 ] || printf '%s\n' "$out" | tail -40 | sed 's/^/  | /'
has "the released installer ran" "$out" "running the installer of the last release"
has "prebuilt commands were taken" "$out" "prebuilt, of release $v"
has "doctor found no FAIL" "$out" "fail=0"
has "the selftests ran" "$out" "tools selftest: ok"
s="$h/.local/share/metalportkit"
for b in ringtrace-collect cachekey-gate runkit metalportkit; do [ -x "$h/.local/bin/$b" ]; ok "$b is there" $?; done
if [ "$(uname -s)" = Darwin ]; then ls "$s"/python/*/bin/python3 >/dev/null 2>&1; ok "a private Python" $?; "$s/bin/zstd" --version >/dev/null; ok "a private zstd" $?; fi
[ -s "$s/licenses/zstd-LICENSE" ]; ok "with its licence" $?
unset in
has "a bash command finds its Python" "$(clean "$h/.local/bin/runkit" running --name no-such-program-here; echo "rc=$?")" "rc=1"
out=$(clean "$h/.local/bin/metalportkit" doctor --client claude --client agy --client opencode); ok "claude, agy and opencode are ready" $?
has "the server answers the client" "$out" "client opencode server: registered for all projects; answers initialize"
out=$(clean "$h/.local/bin/metalportkit" doctor --client codex); [ $? = 1 ]; ok "codex is not ready until its hooks are trusted" $?
has "and doctor says how" "$out" "type /hooks"
in="$rel/install.sh"; out=$(clean sh -s -- --yes --no-selftest); ok "a second run" $?
has "builds and fetches no commands again" "$out" "ok Rust commands"
has "and changes no agent" "$out" "claude: all there, nothing to change"
unset in; out=$(clean sh "$s/src/install.sh" --uninstall); ok "uninstall" $?
cmp -s "$d/settings.json" "$h/.claude/settings.json"; ok "the agent's settings have their old bytes back" $?
left=$(cd "$h" && find .local .agents .claude .codex .config .gemini .opencode \( -type f -o -type l \) 2>/dev/null | grep -vE '^\.local/bin/(claude|codex|agy)$|^\.opencode/bin/opencode$|^\.claude/settings.json$|^\.codex/config.toml$')
[ -z "$left" ]; ok "nothing is left behind" $?; [ -z "$left" ] || printf '%s\n' "$left" | head | sed 's/^/  | /'

# a file that is not the pinned one, and sources the prebuilt commands do not fit
new_home bad; printf x >> "$rel/metalportkit-src.tar.gz"
in="$rel/install.sh"; out=$(clean sh -s -- --yes); [ $? = 1 ]; ok "a changed archive stops the installer" $?
has "and it says why" "$out" "is not the pinned file"
[ ! -e "$h/.local/share/metalportkit/src" ]; ok "and nothing of it was used" $?
if [ "$(uname -s)" = Darwin ]; then
  new_home other; mkdir "$d/clone"; git -C "$root" archive HEAD | tar -xf - -C "$d/clone"; echo "// edited" >> "$d/clone/crates/mpk-base/src/lib.rs"
  unset in; out=$(clean sh "$d/clone/install.sh" --yes --no-setup --no-selftest); [ $? = 1 ]; ok "edited sources and no compiler: exit 1" $?
  has "they do not get the prebuilt commands" "$out" "no prebuilt commands for exactly these sources"
  has "it names Apple's step" "$out" "xcode-select --install"
  [ -e "$d/dialog" ]; ok "and it started it" $?
fi
echo "clean-machine: $n checks, $fail failed"; [ $fail = 0 ]
