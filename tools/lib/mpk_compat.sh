# Deprecated settings names, read only here (ARCHITECTURE.md 3.2). Removed in the next minor release.
# Sourced by the shell tools: copies every exported <LEGACY>_<KEY> to MPK_<LEGACY>_<KEY> unless that one is set,
# with one warning per process tree. bash 3.2 compatible.
mpk_legacy_env() {
  local k moved=""
  for k in $(compgen -e); do
    case "$k" in
      RUNKIT_*|LABFARM_*|RINGTRACE_*|PROBEJACK_*)
        if [ -z "${!k+x}" ]; then continue; fi
        local n="MPK_$k"
        if [ -z "${!n+x}" ]; then export "$n=${!k}"; moved="$moved $k"; fi ;;
    esac
  done
  if [ -n "$moved" ] && [ "${MPK_COMPAT_WARNED:-}" != 1 ]; then
    export MPK_COMPAT_WARNED=1
    echo "$(basename "$0"): deprecated variable name(s)$moved: use the MPK_ form (old names are removed in the next release)" >&2
  fi
}
mpk_legacy_env
