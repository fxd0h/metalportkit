#!/usr/bin/env bash
# build-archive.sh OUTDIR: the prebuilt programs for this machine (ringtrace-collect, ringtrace-bench, cachekey-gate, zstd) with their licences,
# as OUTDIR/metalportkit-macos-arm64.tar.gz or metalportkit-linux-x86_64.tar.gz. Used by .github/workflows/release.yml and the clean-machine test.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd); mkdir -p "$1"; out=$(cd "$1" && pwd)
case "$(uname -s)-$(uname -m)" in Darwin-arm64) n=metalportkit-macos-arm64;; Linux-x86_64) n=metalportkit-linux-x86_64;; *) echo "build-archive: no release for this machine" >&2; exit 1;; esac
export MACOSX_DEPLOYMENT_TARGET=${MACOSX_DEPLOYMENT_TARGET:-11.0}
target=${CARGO_TARGET_DIR:-$root/target}; work=$target/release-archive; rm -rf "$work"; mkdir -p "$work/$n/bin" "$work/$n/licenses"
pin() { sed -n "s/^$1=\([^ ]*\).*/\1/p" "$root/install.sh"; }
(cd "$root" && cargo build --release --locked -p ringtrace-tools -p cachekey-tools)
for b in ringtrace-collect ringtrace-bench cachekey-gate; do cp "$target/release/$b" "$work/$n/bin/"; done
bash "$root/tools/release/build-zstd.sh" "$(pin ZSTD)" "$(pin ZSTD_SHA)" "$work/zstd" "$work/$n/bin/zstd" "$work/$n/licenses"
cp "$root/LICENSE" "$work/$n/licenses/metalportkit-LICENSE"
# the licences of the crates that are linked in
(cd "$root" && cargo metadata --format-version 1 --locked) | python3 -c '
import json, os, shutil, sys
d, out = json.load(sys.stdin), sys.argv[1]
nodes = {n["id"]: n for n in d["resolve"]["nodes"]}; pk = {p["id"]: p for p in d["packages"]}
todo, seen = [p["id"] for p in d["packages"] if p["name"] in ("ringtrace-tools", "cachekey-tools")], set()
while todo:
    i = todo.pop()
    if i not in seen:
        seen.add(i); todo += [x["pkg"] for x in nodes[i]["deps"] if any(k["kind"] is None for k in x["dep_kinds"])]
for p in (pk[i] for i in sorted(seen) if pk[i]["source"]):
    here = os.path.dirname(p["manifest_path"]); fs = [f for f in sorted(os.listdir(here)) if f.upper().startswith(("LICENSE", "COPYING", "NOTICE"))]
    if not fs: sys.exit("no licence file in the crate " + p["name"])
    for f in fs: shutil.copy(os.path.join(here, f), os.path.join(out, "%s-%s-%s" % (p["name"], p["version"], f)))
' "$work/$n/licenses"
if [ "$(uname -s)" = Darwin ]; then                      # nothing but the system may be linked
  bad=$(otool -L "$work/$n/bin/"* | grep -v ':$' | grep -vE '^\s+(/usr/lib/|/System/)' || true); [ -z "$bad" ] || { echo "build-archive: foreign libraries: $bad" >&2; exit 1; }
fi
(cd "$work/$n" && COPYFILE_DISABLE=1 tar -czf "$out/$n.tar.gz" bin licenses)
python3 "$root/tools/release/crates-tree.py" "$root" > "$out/$n.tree"
echo "built $out/$n.tar.gz"
