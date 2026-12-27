#!/usr/bin/env bash
# Checks that the installer works and the tools start. Runs in a private directory.
set -euo pipefail
# MPK_TEST_REQUIRE=1 (CI): a skipped test is a failure (tools/lib/mpk_verdict.py has the same rule for Python).
skip() { if [ "${MPK_TEST_REQUIRE:-0}" != 0 ]; then echo "FAIL $1: skipped ($2) and MPK_TEST_REQUIRE=1"; exit 1; fi; echo "skip $1: $2"; }
# another suite: when it fails, its failed tests and assertions are printed
suite() { local name=$1; shift; "$@" >"$d/suite.log" 2>&1 || { echo "FAIL $name"; bash "$here/lib/show-failure.sh" "$d/suite.log"; exit 1; }; }
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
base="${MPK_TEST_DIR:-$here/../target/mpk-test}"; mkdir -p "$base"; d="$base/tools-selftest-$$"; mkdir -p "$d"; trap 'rm -rf "$d"' EXIT
bash "$here/install.sh" --prefix "$d" >/dev/null
[ -x "$d/bin/runkit-compare" ] || { echo "FAIL install"; exit 1; }
[ -x "$d/bin/labfarm" ] || { echo "FAIL install labfarm"; exit 1; }
"$d/bin/labfarm" -h >/dev/null || { echo "FAIL labfarm start through the symlink"; exit 1; }
"$d/bin/runkit-critpath" waste -h >/dev/null || { echo "FAIL runkit-critpath waste start through the symlink"; exit 1; }
if python3 -c "import numpy" 2>/dev/null; then
  python3 -I "$here/ringtrace/ringtrace-read.py" --help >/dev/null 2>&1 || python3 "$here/ringtrace/ringtrace-read.py" --help >/dev/null
  suite "ringtrace-read --ids/--f32x2" bash "$here/ringtrace/tests/test_read_filters.sh"
  "$d/bin/ringtrace-query.py" --help >/dev/null || { echo "FAIL ringtrace-query.py start through the install"; exit 1; }
  suite "ringtrace-query tests" bash "$here/ringtrace/tests/test_query.sh"
  suite "ringtrace-frames tests" bash "$here/ringtrace/tests/test_frames.sh"
else
  skip "ringtrace-read check" "numpy not installed (pip install numpy)"
fi
python3 "$here/framediff/bin/framediff" --help >/dev/null || { echo "FAIL framediff --help (must work without numpy)"; exit 1; }
# checks of the repository itself, in a checkout: an installed copy from a release has no .git, and its machine may have no git
if [ -e "$here/../.git" ]; then
  suite "doc-check selftest" "$here/doc-check/doc-check" --selftest
  # names in the documents (commands, options, settings, paths, links) and the version, against the source
  suite "documents against the code (tools/doc-check/doc-check)" "$here/doc-check/doc-check"
  suite "settings files changed in place (mpk_jsonedit)" python3 "$here/metalportkit/tests/test_jsonedit.py"
  suite "hooks" python3 "$here/../agent/hooks/tests/test_hooks.py"
  suite "mcp server" python3 "$here/../agent/mcp/tests/test_server.py"
  suite "guard-check: the faults it exists for" "$here/guard-check/guard-check" --selftest
  suite "setup, doctor and hooks for each coding agent" python3 "$here/metalportkit/tests/test_setup.py"
  # the name of crates/ without git is git's own name for it (compared on a clean checkout only)
  if [ -z "$(git -C "$here/.." status --porcelain -- crates)" ]; then
    case "$(python3 "$here/release/crates-tree.py")" in "$(git -C "$here/.." rev-parse HEAD:crates)"-*) ;; *) echo "FAIL crates-tree.py and git name crates/ differently"; exit 1;; esac
  fi
fi
python3 "$here/revfacts/bin/revfacts" --help >/dev/null || { echo "FAIL revfacts --help"; exit 1; }
python3 -c "import sys; sys.path.insert(0, '$here/lib'); import mpk_config, mpk_digest, mpk_exit; assert mpk_digest.digest128(b'abc') == '3393659aa7a09c205fb9cc9b7cc3f805'" || { echo "FAIL shared python modules"; exit 1; }
suite "framediff tests without numpy" python3 "$here/framediff/tests/test_nonumpy.py"
if python3 -c "import numpy" 2>/dev/null; then
  suite "framediff tests" python3 "$here/framediff/tests/test_framediff.py"
else
  skip "framediff picture tests" "numpy not installed (pip install numpy)"
fi
suite "revfacts tests" python3 "$here/revfacts/tests/test_revfacts.py"
"$d/bin/metalportkit" commands thermal | head -1 | grep -q runkit-thermal || { echo "FAIL metalportkit commands"; exit 1; }
"$d/bin/metalportkit" --version >/dev/null || { echo "FAIL metalportkit --version"; exit 1; }
python3 "$here/metalportkit/bin/metalportkit" doctor >/dev/null || [ $? -eq 1 ] || { echo "FAIL metalportkit doctor crashed"; exit 1; }
# doctor must run the Metal compiler, not only find its file (macOS; fake xcrun and xcodebuild on PATH)
if [ "$(uname)" = Darwin ]; then
  fk="$d/fake-xcode"; mkdir -p "$fk"
  printf '#!/bin/sh\nif [ "$1" = --find ]; then echo /fake/bin/metal; exit 0; fi\necho "error: cannot execute tool metal due to missing Metal Toolchain" >&2; exit 1\n' > "$fk/xcrun"
  printf '#!/bin/sh\ncase "$1" in -version) printf "Xcode 1.0\\nBuild version 1A1\\n";; *) echo "Build Version: 2B2";; esac\n' > "$fk/xcodebuild"
  printf '#!/bin/sh\necho "%s"\n' "$fk" > "$fk/xcode-select"
  chmod +x "$fk/xcrun" "$fk/xcodebuild" "$fk/xcode-select"
  out=$(PATH="$fk:$PATH" python3 "$here/metalportkit/bin/metalportkit" doctor) || true
  echo "$out" | grep -q '^warn  *metal-compiler: .*cannot compile a kernel.*missing Metal Toolchain' || { echo "FAIL doctor: a compiler that cannot run is not ok"; exit 1; }
  echo "$out" | grep -q 'fix: xcodebuild -downloadComponent MetalToolchain' || { echo "FAIL doctor: no fix for the missing toolchain"; exit 1; }
  printf '#!/bin/sh\ncase "$*" in *--version*) echo "Apple metal version 9.9";; --find*) echo /fake/bin/metal;; *) cat >/dev/null;; esac\n' > "$fk/xcrun"
  out=$(PATH="$fk:$PATH" python3 "$here/metalportkit/bin/metalportkit" doctor) || true
  echo "$out" | grep -q '^ok  *metal-compiler: .*Apple metal version 9.9; toolchain 2B2, Xcode build 1A1' || { echo "FAIL doctor: versions of a working compiler"; exit 1; }
fi
bash "$here/install.sh" --prefix "$d" --python "$(command -v python3)" >/dev/null
grep -q metalportkit-wrapper "$d/bin/labfarm" && "$d/bin/labfarm" -h >/dev/null || { echo "FAIL wrapper install"; exit 1; }
bash "$here/install.sh" --prefix "$d" --uninstall >/dev/null
[ ! -e "$d/bin/runkit-compare" ] || { echo "FAIL uninstall"; exit 1; }
# Metal 4 only: no source file of the tree makes a Metal 3 queue (the bracketed letters keep this line out of its own net).
m3_queues() { grep -rnE '(new[C]ommandQueue|make[C]ommandQueue|new_command_[q]ueue)(With[A-Za-z]*)?[]):( ;"'\'']' \
  --include='*.rs' --include='*.m' --include='*.mm' --include='*.swift' --include='*.h' --include='*.c' --include='*.cpp' --include='*.py' --include='*.sh' \
  --exclude-dir=target --exclude-dir=.git --exclude-dir=scratch "$1" || true; }
mkdir -p "$d/m3/fault" "$d/m3/fine"
printf 'id q = [dev new%sQueue];\n' Command > "$d/m3/fault/a.m"
printf 'let q = dev.make%sQueue()!\n' Command > "$d/m3/fault/b.swift"
printf 'let q = dev.new%sQueueWithMaxCommandBufferCount(4);\n' Command > "$d/m3/fault/c.rs"
printf 'id q = [dev newMTL4CommandQueue]; let r = dev.makeMTL4CommandQueue()\n' > "$d/m3/fine/d.m"
[ "$(m3_queues "$d/m3/fault" | wc -l | tr -d ' ')" = 3 ] && [ -z "$(m3_queues "$d/m3/fine")" ] || { echo "FAIL Metal 3 queue check: it does not catch the faults put in"; exit 1; }
hits=$(m3_queues "$here/.."); [ -z "$hits" ] || { echo "FAIL a Metal 3 queue came into the tree (use an MTL4CommandQueue):"; echo "$hits"; exit 1; }
echo "tools selftest: ok"
