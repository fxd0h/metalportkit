#!/usr/bin/env bash
# assemble.sh DIR: DIR holds the archives (and .tree files) of build-archive.sh; adds the sources of HEAD, metalportkit-release.txt, an install.sh
# with the version and the SHA-256 sums written in, and SHA256SUMS. These files are the release. An archive from other sources stops it.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd); dir=$(cd "$1" && pwd)
v=$(sed -n 's/^version *= *"\([0-9.]*\)".*/\1/p' "$root/Cargo.toml" | head -1); tree=$(python3 "$root/tools/release/crates-tree.py" "$root")
sum() { [ ! -f "$1" ] || (command -v shasum >/dev/null && shasum -a 256 "$1" || sha256sum "$1") | cut -d' ' -f1; }
[ -z "$(git -C "$root" status --porcelain --untracked-files=no)" ] || { echo "assemble: the tree has edits that are not committed" >&2; exit 1; }
for t in "$dir"/*.tree; do [ "$(cat "$t")" = "$tree" ] || { echo "assemble: $t was built from other sources" >&2; exit 1; }; done
git -C "$root" archive --format=tar HEAD | gzip -n > "$dir/metalportkit-src.tar.gz"
{ echo "version=$v"; echo "tree=$tree"; echo "src=$(sum "$dir/metalportkit-src.tar.gz")"
  echo "macos_arm64=$(sum "$dir/metalportkit-macos-arm64.tar.gz")"; echo "linux_x86_64=$(sum "$dir/metalportkit-linux-x86_64.tar.gz")"; } > "$dir/metalportkit-release.txt"
val() { sed -n "s/^$1=//p" "$dir/metalportkit-release.txt"; }
sed "s|^R_VERSION=\"\" .*|R_VERSION=\"$v\" R_TREE=\"$tree\" R_SRC=\"$(val src)\" R_MACOS_ARM64=\"$(val macos_arm64)\" R_LINUX_X86_64=\"$(val linux_x86_64)\"|" "$root/install.sh" > "$dir/install.sh"
grep -q "^R_VERSION=\"$v\" R_TREE=\"$tree\"" "$dir/install.sh" || { echo "assemble: the versions did not get into install.sh" >&2; exit 1; }
rm -f "$dir"/*.tree
(cd "$dir" && for f in install.sh metalportkit-*; do echo "$(sum "$f")  $f"; done > SHA256SUMS && cat SHA256SUMS)
