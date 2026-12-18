#!/bin/sh
# runkit-difftrace selftest (writes and removes a scratch folder in the current directory).
here=$(cd "$(dirname "$0")" && pwd)
cd "${TMPDIR_OVERRIDE:-$here}" && python3 "$here/../bin/runkit-difftrace" --selftest
