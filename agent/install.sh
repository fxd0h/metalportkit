#!/bin/sh
# Link the skills into a Claude Code skills directory (symlinks; nothing is copied or removed).
#   agent/install.sh skills [DIR]      DIR default: ~/.claude/skills (all projects); use PROJECT/.claude/skills for one
set -e
here=$(cd "$(dirname "$0")" && pwd)
case "${1:-}" in
  skills)
    dir=${2:-$HOME/.claude/skills}
    mkdir -p "$dir"
    for s in "$here"/skills/*/; do
      n=$(basename "$s")
      if [ -e "$dir/$n" ]; then echo "exists, left alone: $dir/$n"; else ln -s "${s%/}" "$dir/$n"; echo "linked $dir/$n"; fi
    done;;
  *) sed -n 2,4p "$0"; exit 2;;
esac
