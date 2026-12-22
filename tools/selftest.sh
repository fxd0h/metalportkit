#!/usr/bin/env bash
# Checks that the installer works and the tools start. Runs in a private directory.
set -euo pipefail
# MPK_TEST_REQUIRE=1 (CI): a skipped test is a failure (tools/lib/mpk_verdict.py has the same rule for Python).
skip() { if [ "${MPK_TEST_REQUIRE:-0}" != 0 ]; then echo "FAIL $1: skipped ($2) and MPK_TEST_REQUIRE=1"; exit 1; fi; echo "skip $1: $2"; }
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
base="${MPK_TEST_DIR:-$here/../target/mpk-test}"; mkdir -p "$base"; d="$base/tools-selftest-$$"; mkdir -p "$d"; trap 'rm -rf "$d"' EXIT
bash "$here/install.sh" --prefix "$d" >/dev/null
[ -x "$d/bin/runkit-compare" ] || { echo "FAIL install"; exit 1; }
[ -x "$d/bin/labfarm" ] || { echo "FAIL install labfarm"; exit 1; }
"$d/bin/labfarm" -h >/dev/null || { echo "FAIL labfarm start through the symlink"; exit 1; }
"$d/bin/runkit-critpath" waste -h >/dev/null || { echo "FAIL runkit-critpath waste start through the symlink"; exit 1; }
if python3 -c "import numpy" 2>/dev/null; then
  python3 -I "$here/ringtrace/ringtrace-read.py" --help >/dev/null 2>&1 || python3 "$here/ringtrace/ringtrace-read.py" --help >/dev/null
  bash "$here/ringtrace/tests/test_read_filters.sh" >/dev/null || { echo "FAIL ringtrace-read --ids/--f32x2"; exit 1; }
  "$d/bin/ringtrace-query.py" --help >/dev/null || { echo "FAIL ringtrace-query.py start through the install"; exit 1; }
  bash "$here/ringtrace/tests/test_query.sh" >/dev/null || { echo "FAIL ringtrace-query tests"; exit 1; }
else
  skip "ringtrace-read check" "numpy not installed (pip install numpy)"
fi
python3 "$here/framediff/bin/framediff" --help >/dev/null || { echo "FAIL framediff --help (must work without numpy)"; exit 1; }
python3 "$here/revfacts/bin/revfacts" --help >/dev/null || { echo "FAIL revfacts --help"; exit 1; }
python3 -c "import sys; sys.path.insert(0, '$here/lib'); import mpk_config, mpk_digest, mpk_exit; assert mpk_digest.digest128(b'abc') == '3393659aa7a09c205fb9cc9b7cc3f805'" || { echo "FAIL shared python modules"; exit 1; }
python3 "$here/framediff/tests/test_nonumpy.py" >/dev/null 2>&1 || { echo "FAIL framediff tests without numpy"; exit 1; }
if python3 -c "import numpy" 2>/dev/null; then
  python3 "$here/framediff/tests/test_framediff.py" >/dev/null 2>&1 || { echo "FAIL framediff tests"; exit 1; }
else
  skip "framediff picture tests" "numpy not installed (pip install numpy)"
fi
python3 "$here/revfacts/tests/test_revfacts.py" >/dev/null 2>&1 || { echo "FAIL revfacts tests"; exit 1; }
"$d/bin/metalportkit" --version >/dev/null || { echo "FAIL metalportkit --version"; exit 1; }
python3 "$here/metalportkit/bin/metalportkit" doctor >/dev/null || [ $? -eq 1 ] || { echo "FAIL metalportkit doctor crashed"; exit 1; }
bash "$here/install.sh" --prefix "$d" --python "$(command -v python3)" >/dev/null
grep -q metalportkit-wrapper "$d/bin/labfarm" && "$d/bin/labfarm" -h >/dev/null || { echo "FAIL wrapper install"; exit 1; }
bash "$here/install.sh" --prefix "$d" --uninstall >/dev/null
[ ! -e "$d/bin/runkit-compare" ] || { echo "FAIL uninstall"; exit 1; }
echo "tools selftest: ok"
