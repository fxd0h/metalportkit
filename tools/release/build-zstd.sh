#!/usr/bin/env bash
# build-zstd.sh VERSION SHA256 WORKDIR OUTPUT LICENSE_DIR: the zstd command from its official source archive, checked, with nothing linked but the system.
set -euo pipefail
v=$1 sum=$2 work=$3 out=$4 lic=$5; mkdir -p "$work" "$lic" "$(dirname "$out")"
f="$work/zstd-$v.tar.gz"
[ -f "$f" ] || curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --retry 3 -o "$f" "https://github.com/facebook/zstd/releases/download/v$v/zstd-$v.tar.gz"
got=$( (command -v shasum >/dev/null && shasum -a 256 "$f" || sha256sum "$f") | cut -d' ' -f1)
[ "$got" = "$sum" ] || { rm -f "$f"; echo "build-zstd: SHA-256 $got, expected $sum" >&2; exit 1; }
tar -xzf "$f" -C "$work"
# libraries that happen to be on this machine must not get in
make -s -C "$work/zstd-$v/programs" HAVE_ZLIB=0 HAVE_LZMA=0 HAVE_LZ4=0 zstd >/dev/null
cp "$work/zstd-$v/programs/zstd" "$out.new"; chmod 755 "$out.new"; mv -f "$out.new" "$out"
cp "$work/zstd-$v/LICENSE" "$lic/zstd-LICENSE"          # zstd is under BSD or GPLv2 at our choice: BSD
"$out" --version
