# Sourced by the shell tools. Provides: RK_LIB, RK_HOME, rk_cfg SECTION KEY [DEFAULT].
RK_LIB=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$RK_LIB/../../lib/mpk_compat.sh"
RK_HOME=$(python3 -I "$RK_LIB/runkit_config.py" --home) || exit 4
[ -n "${MPK_RUNKIT_HOME:-}" ] || export MPK_RUNKIT_HOME_AUTO=$RK_HOME   # a default, not a choice: runkit_config.old_home
export MPK_RUNKIT_HOME=$RK_HOME
rk_cfg() { python3 -I "$RK_LIB/runkit_config.py" "$@"; }
rk_have() { command -v "$1" >/dev/null 2>&1; }
rk_now() { date +%s; }
