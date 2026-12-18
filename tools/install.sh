#!/usr/bin/env bash
# Install the metalportkit tools into PREFIX/bin (default ~/.local/bin). This is the tools step of the root install.sh.
# Usage: tools/install.sh [--prefix DIR] [--python PATH] [--dry-run] [--uninstall]
#   without --python: bash and Python tools are symlinks (they run with the python3 on PATH)
#   with --python:    Python tools get a small wrapper that runs them with PATH (the private venv's interpreter)
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
prefix="${HOME}/.local"; mode=install; py=""; dry=0
while [ $# -gt 0 ]; do
  case "$1" in
    --prefix) prefix="$2"; shift 2 ;;
    --python) py="$2"; shift 2 ;;
    --dry-run) dry=1; shift ;;
    --uninstall) mode=uninstall; shift ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
bin="$prefix/bin"
files=("$here"/runkit/bin/* "$here"/labfarm/bin/labfarm "$here"/framediff/bin/framediff "$here"/revfacts/bin/revfacts "$here"/ringtrace/ringtrace-read.py "$here"/ringtrace/ringtrace-query.py "$here"/ringtrace/ringtrace-lifecycle.py "$here"/metalportkit/bin/metalportkit)
marker="# metalportkit-wrapper"
act() { if [ "$dry" = 1 ]; then echo "would: $*"; else "$@"; fi; }
if [ "$mode" = install ]; then
  act mkdir -p "$bin"
  for f in "${files[@]}"; do
    [ -f "$f" ] || continue
    name="$(basename "$f")"; dest="$bin/$name"
    if [ -n "$py" ] && head -n1 "$f" | grep -q python; then
      if [ "$dry" = 1 ]; then echo "would: write wrapper $dest -> $py $f"; continue; fi
      [ -e "$dest" ] && [ ! -L "$dest" ] && ! grep -q "$marker" "$dest" && { echo "skip $dest: exists and is not ours" >&2; continue; }
      [ -L "$dest" ] && rm -f "$dest"
      printf '#!/bin/sh\n%s\nexec "%s" "%s" "$@"\n' "$marker" "$py" "$f" > "$dest"; chmod +x "$dest"
      echo "wrapper $dest"
    else
      if [ "$dry" = 1 ]; then echo "would: link $dest -> $f"; continue; fi
      [ -e "$dest" ] && [ ! -L "$dest" ] && grep -q "$marker" "$dest" && rm -f "$dest"
      ln -sf "$f" "$dest"; echo "linked $dest"
    fi
  done
  case ":$PATH:" in *":$bin:"*) ;; *) echo "note: $bin is not on PATH" ;; esac
else
  for f in "${files[@]}"; do
    [ -f "$f" ] || continue
    l="$bin/$(basename "$f")"
    if [ -L "$l" ] || { [ -f "$l" ] && grep -q "$marker" "$l"; }; then act rm -f "$l"; echo "removed $l"; fi
  done
fi
