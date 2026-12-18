# Sourced by the shell tools. Provides: RK_LIB, RK_HOME, rk_cfg SECTION KEY [DEFAULT].
RK_LIB=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$RK_LIB/../../lib/mpk_compat.sh"
RK_HOME=${MPK_RUNKIT_HOME:-$HOME/.runkit}; export MPK_RUNKIT_HOME=$RK_HOME
rk_cfg() { python3 -I "$RK_LIB/runkit_config.py" "$@"; }
rk_have() { command -v "$1" >/dev/null 2>&1; }
rk_now() { date +%s; }
