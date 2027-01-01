#!/bin/sh
# Unit test of dcap (capture + replay) with a synthetic program, on this Mac's GPU:  tools/dcap/test/run.sh WORK_DIR
# Checks: capture of dispatch 2 (direct) and of an indirect dispatch; replay MATCH of both; positive controls: a changed
# input byte gives MISMATCH, the captured after state differs from the before state (the capture is at the dispatch),
# a 1-ulp candidate gives ulp 1 and not EQUAL, the same program as candidate gives EQUAL; timing n=20; metallib
# candidates and interleaved timing.
set -e
work="$1"; [ -n "$work" ] || { echo "usage: $0 WORK_DIR" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
rm_free() { [ -e "$1" ] && mv "$1" "$1.old.$$" || true; }   # no rm: move aside
rm_free "$work/bundles"
mkdir -p "$work/bundles"
"$here/../build.sh" "$work/bin" >/dev/null
"$work/bin/dcap-synthetic" "$work/bundles" "$here/kernel.metal"
# Exit while bundles are pending: with the exit wait both get manifest.json; with DCAP_EXIT_WAIT_S=0 (control) not both.
for mode in wait nowait; do
  rm_free "$work/exit-$mode"; mkdir -p "$work/exit-$mode"
  if [ $mode = wait ]; then DCAP_TEST_EXIT_EARLY=1 "$work/bin/dcap-synthetic" "$work/exit-$mode" "$here/kernel.metal" 2>/dev/null
  else DCAP_TEST_EXIT_EARLY=1 DCAP_EXIT_WAIT_S=0 "$work/bin/dcap-synthetic" "$work/exit-$mode" "$here/kernel.metal" 2>/dev/null; fi
  eval "man_$mode=$(find "$work/exit-$mode" -name manifest.json | wc -l | tr -d ' ')"
done
# Empty indirect dispatch: not written (empty.txt), group re-armed, next dispatch captured and replayable.
rm_free "$work/empty"; mkdir -p "$work/empty"
DCAP_TEST_EMPTY_FIRST=1 "$work/bin/dcap-synthetic" "$work/empty" "$here/kernel.metal" 2>/dev/null && empty_rc=0 || empty_rc=$?
# Indirect arguments written by the GPU earlier in the same command buffer (CPU copy all zero).
rm_free "$work/gpuargs"; mkdir -p "$work/gpuargs"
DCAP_TEST_GPU_ARGS=1 "$work/bin/dcap-synthetic" "$work/gpuargs" "$here/kernel.metal" 2>/dev/null && gpuargs_rc=0 || gpuargs_rc=$?
# A buffer named only by a pointer inside another buffer's data: captured with DCAP_FOLLOW_DATA, replayed with
# --relocate-data. Controls: without the follow it is not captured; without the relocation the replay differs.
for mode in follow nofollow; do
  rm_free "$work/data-$mode"; mkdir -p "$work/data-$mode"
  if [ $mode = follow ]; then DCAP_TEST_DATA_PTR=1 DCAP_FOLLOW_DATA=1 "$work/bin/dcap-synthetic" "$work/data-$mode" "$here/kernel.metal" >/dev/null 2>&1 || true
  else DCAP_TEST_DATA_PTR=1 "$work/bin/dcap-synthetic" "$work/data-$mode" "$here/kernel.metal" >/dev/null 2>&1 || true; fi
done
# A heap address that is not the start of its buffer: refused with failed.txt, never a wrong bundle.
rm_free "$work/badheap"; mkdir -p "$work/badheap"
DCAP_TEST_BAD_HEAP=1 "$work/bin/dcap-synthetic" "$work/badheap" "$here/kernel.metal" >/dev/null 2>&1 || true
# The Metal 3 calls capture nothing and say so, in one line.
rm_free "$work/metal3"; mkdir -p "$work/metal3"
DCAP_TEST_METAL3=1 "$work/bin/dcap-synthetic" "$work/metal3" "$here/kernel.metal" >"$work/metal3.log" 2>&1 || true
R="$work/bin/dcap-replay"
# The kernel log is the whole machine's: these tests read made-up ones, so that another program's fault does not turn them red.
log() { printf '#!/bin/sh\ncat <<X\n%s\nX\n' "$2" > "$work/log-$1"; chmod +x "$work/log-$1"; }
head='Timestamp               Ty Process[PID:TID]'
log clean "$head"
log restart "$head
2026-01-02 03:04:05.678 F  kernel[0:1] (IOGPUFamily) hardware_error_interrupt: GPURestartBegin stampIdx=1 type=1
2026-01-02 03:04:05.700 Df kernel[0:1] (IOGPUFamily) Deny submissions/ignore app[somebody] with 3 GPURestarts in 60 submissions"
log broken "log: cannot open the store"
export DCAP_GPU_LOG_COMMAND="$work/log-clean"
fail=0
check() { if [ "$1" = "$2" ]; then echo "PASS $3"; else echo "FAIL $3 (got $1 want $2)"; fail=1; fi; }
check "$empty_rc/$([ -f "$work/empty/indirect-1/empty.txt" ] && echo e)/$([ -f "$work/empty/indirect-1/manifest.json" ] && echo m)$([ -f "$work/empty/indirect-2/manifest.json" ] && echo M)" "0/e/M" "empty indirect dispatch skipped, re-armed, next captured"
"$R" "$work/empty/indirect-2" >/dev/null 2>&1 && echo "PASS re-armed capture replay MATCH" || { echo "FAIL re-armed capture replay"; fail=1; }
ga=$(python3 -I -c "import json,sys; print(json.load(open(sys.argv[1]))['dispatch']['groups'])" "$work/gpuargs/indirect-1/manifest.json" 2>/dev/null)
check "$gpuargs_rc $ga" "0 [[1, 1, 1]]" "GPU-written indirect args (same command buffer) recorded"
"$R" "$work/gpuargs/indirect-1" >/dev/null 2>&1 && echo "PASS GPU-written args capture replay MATCH" || { echo "FAIL GPU-written args replay"; fail=1; }
nd() { python3 -I -c "import json,sys; print(sum(1 for b in json.load(open(sys.argv[1]))['buffers'] if b.get('role')=='data'))" "$1/direct-2/manifest.json" 2>/dev/null; }
check "$(nd "$work/data-follow")/$(nd "$work/data-nofollow")" "1/0" "data pointer: buffer captured with DCAP_FOLLOW_DATA (control: not without)"
"$R" "$work/data-follow/direct-2" --relocate-data >/dev/null 2>&1 && echo "PASS data pointer: replay --relocate-data MATCH" || { echo "FAIL data pointer replay --relocate-data"; fail=1; }
"$R" "$work/data-follow/direct-2" >/dev/null 2>&1 && { echo "FAIL control: replay without --relocate-data matched"; fail=1; } || echo "PASS control: without --relocate-data the replay differs"
check "$(grep -c 'not the start' "$work/badheap/direct-2/failed.txt" 2>/dev/null)/$([ -f "$work/badheap/direct-2/manifest.json" ] && echo m)" "1/" "Metal 4: heap address inside a buffer is refused"
check "$(grep -c 'NOT captured: the program submits on a Metal 3 queue' "$work/metal3.log")/$(grep -c 'Metal 3' "$work/metal3/direct-2/failed.txt" 2>/dev/null)/$([ -f "$work/metal3/direct-2/manifest.json" ] && echo m)" "1/1/" "Metal 3 calls: one line says not captured, no bundle"
check "$man_wait" 2 "exit while writing: both bundles finished (exit wait)"
[ "$man_nowait" -lt 2 ] && echo "PASS control: without the exit wait $man_nowait/2 bundles finished" || echo "INFO control: without the wait the bundles still finished ($man_nowait/2; writes were fast)"
set +e
$R "$work/bundles/direct-2" --json "$work/direct.json" >/dev/null; check $? 0 "direct dispatch replay MATCH"
$R "$work/bundles/indirect-1" --json "$work/indirect.json" >/dev/null; check $? 0 "indirect dispatch replay MATCH"
python3 -I - "$work" <<'PY'
import json, sys
w = sys.argv[1]
m = json.load(open(w + "/bundles/direct-2/manifest.json"))
ch = sum(b.get("changed_pages", 0) for b in m["buffers"])
tw = [s for t in m["textures"] for s in t["subresources"] if s.get("after") not in (None, "same")]
print(("PASS" if ch > 0 and tw else "FAIL") + f" after state differs from before (changed pages {ch}, written texture subresources {len(tw)})")
r = json.load(open(w + "/direct.json"))
print(("PASS" if r["deterministic"] else "FAIL") + " reference deterministic on restored inputs")
print(("PASS" if len(m["textures"]) >= 3 and m["samplers"] else "FAIL") + f" textures {len(m['textures'])} (view, parent, rw) samplers {len(m['samplers'])}")
PY
$R "$work/bundles/direct-2" --msl "$here/kernel.metal" --entry main0 >/dev/null; check $? 0 "candidate = same program -> EQUAL"
$R "$work/bundles/direct-2" --msl "$here/candidate-ulp.metal" --entry cand --json "$work/ulp.json" >/dev/null; check $? 2 "1-ulp candidate -> not EQUAL"
python3 -I -c "import json,sys; r=json.load(open(sys.argv[1])); t=r['candidate']['buffers_total']; print(('PASS' if t['max_ulp']==1 and t['words_diff']>0 else 'FAIL')+' ulp report max_ulp=%d words=%d'%(t['max_ulp'],t['words_diff']))" "$work/ulp.json"
# Positive control: one input byte changed in the bundle -> the replay no longer matches.
cp -R "$work/bundles/direct-2" "$work/bundles/tampered"
python3 -I - "$work/bundles/tampered" <<'PY'
import json, sys, struct
d = sys.argv[1]
m = json.load(open(d + "/manifest.json"))
# the root-pointed input buffer: role "root"
i = next(k for k, b in enumerate(m["buffers"]) if b["role"] == "root")
p = d + "/" + m["buffers"][i]["before"]
b = bytearray(open(p, "rb").read())
n = struct.unpack_from("<Q", b, 16)[0]
b[24 + 16 * n + 8] ^= 0x40
open(p, "wb").write(b)
PY
$R "$work/bundles/tampered" >/dev/null; check $? 2 "tampered input -> MISMATCH (positive control)"
$R "$work/bundles/direct-2" --time --n 20 --msl "$here/kernel.metal" --entry main0 --json "$work/time.json" >/dev/null; check $? 0 "timing n=20"
$R "$work/bundles/direct-2" --gfx10-oracle >/dev/null; check $? 3 "gfx10 oracle says unsupported"
$R "$work/bundles/direct-2" --msl "$here/candidate-ulp.metal" --entry cand --msl "$here/candidate-ulp.metal" --entry cand --msl "$here/kernel.metal" --entry main0 --msl "$here/kernel.metal" --entry post --json "$work/fnv.json" >/dev/null 2>&1
check "$(python3 -I -c "import json,sys; f=[c['differs_fnv'] for c in json.load(open(sys.argv[1]))['candidates']]; print(f[0]!='' and f[0]==f[1], f[2]=='', f[3] not in f[:3])" "$work/fnv.json")" "True True True" "differs_fnv: the same for the same output, empty for the reference's, another for another"
# Textures and samplers are numbered apart: the same number for one of each is two things.
rm_free "$work/same-id"; cp -R "$work/bundles/direct-2" "$work/same-id"; python3 -I "$here/same-id.py" "$work/same-id" >"$work/same-id.txt" 2>&1
$R "$work/same-id" >/dev/null 2>&1; check "$?/$(grep -c 'now, as a sampler is' "$work/same-id.txt")" 0/1 "a texture and a sampler with the same id -> each its own, MATCH"
# --dump-only: only what fits is written. A file gone from the folder: refused, and with --incomplete said in the report.
mkdir -p "$work/dump-all" "$work/dump-one"; D2="$work/bundles/direct-2"; C2="--msl $here/candidate-ulp.metal --entry cand"
$R "$D2" $C2 --dump "$work/dump-all" >/dev/null 2>&1; one=$(ls "$work/dump-all" | grep '\.ref$' | head -1)
$R "$D2" $C2 --dump "$work/dump-one" --dump-only "${one%.ref}.cand*" >/dev/null 2>&1; check "$([ -n "$one" ] && echo y)/$(ls "$work/dump-one")" "y/${one%.ref}.cand1" "--dump-only writes the files that fit and no other"
# --dump-buffers: each buffer the capture gives an after state, whole, as the replay left it (a heap holds the replay's own
# addresses, so the bytes are compared where the dispatch wrote). Controls: none without the switch, and from a changed
# input other written bytes than the captured ones.
mkdir -p "$work/dump-buf" "$work/dump-nobuf" "$work/dump-bad"
$R "$D2" --dump "$work/dump-buf" --dump-buffers >/dev/null 2>&1; rc=$?
$R "$D2" --dump "$work/dump-nobuf" >/dev/null 2>&1
$R "$work/bundles/tampered" --dump "$work/dump-bad" --dump-buffers >/dev/null 2>&1
cat > "$work/bufs.py" <<'PY'
import json, struct, sys
bundle, dump = sys.argv[1:]
m = json.load(open(bundle + "/manifest.json"))
right = wrong = 0
for i, b in enumerate(m["buffers"]):
    if not b.get("after"):
        continue
    want, wrote = bytearray(b["length"]), 0
    for f in (b["before"], b["after"]):
        d = open(bundle + "/" + f, "rb").read()
        n = struct.unpack_from("<Q", d, 16)[0]
        at = 24 + 16 * n
        for k in range(n):
            off, size = struct.unpack_from("<QQ", d, 24 + 16 * k)
            want[off:off + size] = d[at:at + size]
            at += size
        wrote = n
    try:
        got = open("%s/buf-%03d.ref" % (dump, i), "rb").read()
    except OSError:
        got = b""
    if len(got) != len(want):
        sys.exit("buffer %d: not dumped whole (%d of %d bytes)" % (i, len(got), len(want)))
    if wrote:
        right, wrong = right + (got == want), wrong + (got != want)
print("%s %s" % ("all" if right and not wrong else "none" if not right else "some", "differ" if wrong else "equal"))
PY
check "$rc/$(python3 -I "$work/bufs.py" "$D2" "$work/dump-buf")" "0/all equal" "--dump-buffers writes each buffer whole, the written bytes as captured"
check "$(ls "$work/dump-nobuf" | grep -c '^buf-')" 0 "without --dump-buffers no buffer file"
case "$(python3 -I "$work/bufs.py" "$D2" "$work/dump-bad")" in *differ) got=differ ;; *) got=equal ;; esac
check "$got/$(ls "$work/dump-bad" | grep -c '^buf-' | sed 's/^[1-9][0-9]*$/some/')" "differ/some" "--dump-buffers shows what the replay wrote: a changed input, other bytes"
rm_free "$work/gone"; cp -R "$D2" "$work/gone"; g=$(python3 -I -c "import json,sys; m=json.load(open(sys.argv[1])); print(next(s['before'] for t in m['textures'] for s in t.get('subresources') or [] if s.get('before')))" "$D2/manifest.json"); mv "$work/gone/$g" "$work/gone-file"
$R "$work/gone" >/dev/null 2>"$work/gone.err"; check "$?/$(grep -c "^NOT FAITHFUL.*1 of .*first $g" "$work/gone.err")" 2/1 "a texture's data gone from the bundle -> NOT FAITHFUL"
$R "$work/gone" --incomplete --json "$work/gone.json" >/dev/null 2>"$work/gone.err"; check "$(grep -c '^INCOMPLETE BUNDLE' "$work/gone.err")/$(grep -c '"inputs_gone" : 1' "$work/gone.json")" 1/1 "--incomplete runs it and says so"
# Static samplers: their table is behind a root pointer. Two of them, neither in a heap; the output changes with either.
for how in 1 undescribed; do rm_free "$work/static-$how"; mkdir -p "$work/static-$how"; DCAP_TEST_STATIC=$how "$work/bin/dcap-synthetic" "$work/static-$how" "$here/kernel.metal" >/dev/null 2>"$work/static-$how.log"; done
S="$work/static-1/direct-2"; U="$work/static-undescribed/direct-2"; K="--msl $here/kernel.metal --entry main0"
mk() { python3 -I "$here/make-rts0.py" "$@"; }
mk "$work/rs-good.dxil" 2 2 0,1,1,1 21,3,3,3; mk "$work/rs-bad.dxil" 2 2 0,1,1,1 21,1,1,1; mk "$work/rs-swap.dxil" 2 2 21,3,3,3 0,1,1,1; mk "$work/rs-moved.dxil" 2 3 0,1,1,1 21,3,3,3
$R "$S" --json "$work/static.json" >/dev/null 2>"$work/static.err"; check "$?/$(grep -c 'root+24: 2 entries, 2 described by the capture (0 checked' "$work/static.err")" 0/1 "static samplers: captured and replayed -> MATCH"
$R "$S" --dxil "$work/rs-good.dxil" >/dev/null 2>"$work/static.err"; check "$?/$(grep -c '2 described by the capture (2 checked' "$work/static.err")" 0/1 "static samplers: the root signature says the same as the capture"
$R "$S" --dxil "$work/rs-bad.dxil" >/dev/null 2>"$work/static.err"; check "$?/$(grep -c '^NOT FAITHFUL.*entry 1' "$work/static.err")" 2/1 "static samplers: another root signature than the captured one -> NOT FAITHFUL"
check "$(grep -c '1 of 2 static samplers are not described' "$work/static-undescribed.log")" 2 "static samplers: the capture says that one was never described"
$R "$U" >/dev/null 2>"$work/static.err"; check "$?/$(grep -c '^NOT FAITHFUL.*entry 0.*described nowhere' "$work/static.err")" 2/1 "static samplers: one left out -> NOT FAITHFUL, exit 2"
$R "$U" --dxil "$work/rs-good.dxil" >/dev/null 2>"$work/static.err"; check "$?/$(grep -c '1 described by the capture (1 checked against the root signature), 1 by the root signature alone' "$work/static.err")" 0/1 "static samplers: the one left out made from the root signature -> MATCH"
$R "$S" $K --dxil "$work/rs-good.dxil" >/dev/null 2>&1; check $? 0 "static samplers: a candidate with its own list, the same -> EQUAL"
$R "$S" $K --dxil "$work/rs-swap.dxil" >/dev/null 2>"$work/static.err"; check "$?/$(grep -c 'kernel.metal: its own 2' "$work/static.err")" 2/1 "static samplers: a candidate with another list -> not EQUAL"
$R "$S" $K --dxil "$work/rs-swap.dxil" $K >/dev/null 2>"$work/static.err"; check "$(grep -c 'no --dxil' "$work/static.err")" 1 "static samplers: a candidate without a list is named"
$R "$S" $K --dxil "$work/rs-moved.dxil" >/dev/null 2>"$work/static.err"; check "$?/$(grep -c '^NOT FAITHFUL.*other top-level arguments' "$work/static.err")" 2/1 "static samplers: a candidate that takes them elsewhere -> NOT FAITHFUL"
# A bundle that does not say where they are (captured before 23 Dec 2026, no converter reflection).
rm_free "$work/static-old"; cp -R "$S" "$work/static-old"
python3 -I -c "import json,sys; p=sys.argv[1]; m=json.load(open(p)); del m['dispatch']['static_samplers']; json.dump(m,open(p,'w'))" "$work/static-old/manifest.json"
$R "$work/static-old" >/dev/null 2>"$work/static.err"; check "$?/$(grep -c '^NOT FAITHFUL.*root+24 leads to' "$work/static.err")" 2/1 "static samplers: a table that nobody told of -> NOT FAITHFUL"
$R "$work/static-old" --static-samplers 24:2 >/dev/null 2>&1; check $? 0 "static samplers: told on the command line -> MATCH"
# Several variants timed in turn.
$R "$work/bundles/direct-2" --msl "$here/kernel.metal" --entry main0 --msl "$here/candidate-ulp.metal" --entry cand --time --n 4 --json "$work/inter.json" >/dev/null; check $? 2 "two candidates: not EQUAL if one differs"
python3 -I - "$work" <<'PY'
import json, sys
w = sys.argv[1]
r = json.load(open(w + "/inter.json"))
t = r["time"]
print(("PASS" if r["time_order"] == ["reference", "candidate", "candidate2"] * 2 else "FAIL") + f" variants are timed in turn {r['time_order']}")
print(("PASS" if t["candidate"]["ratio_to_reference"] > 0 and t["candidate2"]["n"] == 4 else "FAIL") + " per-round ratio to the reference")
print(("PASS" if [c["equal"] for c in r["candidates"]] == [True, False] else "FAIL") + " each candidate judged on its own")
print(("PASS" if "time_order" not in json.load(open(w + "/time.json")) else "FAIL") + " one candidate without --interleave is timed as before")
PY
$R "$work/bundles/direct-2" --msl "$here/kernel.metal" --entry main0 --time --n 2 --interleave --json "$work/inter2.json" >/dev/null; check $? 0 "--interleave with one candidate"
$R "$work/bundles/direct-2" --msl "$here/kernel.metal" --entry main0 --time --n 2 --repeat 64 --json "$work/repeat.json" >/dev/null; check $? 0 "--repeat, outputs equal"
$R "$work/bundles/direct-2" --msl "$here/kernel.metal" --entry main0 --time --n 6 --repeat 64 --steady 2 --json "$work/steady.json" >/dev/null; check $? 0 "--steady, outputs equal"
python3 -I -c "import json,sys; r=json.load(open(sys.argv[1])); s=r['steady']; t=r['time']; assert 1000 < s['filler_median_us'] < 8000, s; assert all(len(t[k]['us'])==6 and min(t[k]['us']) < 1000 for k in ('reference','candidate')), t" "$work/steady.json"; check $? 0 "--steady: the filler takes about what was asked and is not in the times"
python3 - "$work/inter2.json" "$work/repeat.json" <<'PY'; check $? 0 "--repeat 64 dispatches 64 at a time in the timed rounds only"
import json, sys
one, many = (json.load(open(p)) for p in sys.argv[1:])
sys.exit(not (one["repeat"] == 1 and many["repeat"] == 64 and many["queue"]["commits"] == one["queue"]["commits"] and many["time"]["reference"]["n"] == 2))
PY
python3 -I -c "import json,sys; r=json.load(open(sys.argv[1])); print(('PASS' if r['time_order']==['reference','candidate']*2 else 'FAIL')+' --interleave order is A B A B')" "$work/inter2.json"
# A metallib as candidate (needs the Metal toolchain to build one).
if xcrun metal -o "$work/same.metallib" "$here/kernel.metal" 2>/dev/null && xcrun metal -o "$work/ulp.metallib" "$here/candidate-ulp.metal" 2>/dev/null; then
  D2="$work/bundles/direct-2"; ID=$(python3 -I -c "import json,sys; print(json.load(open(sys.argv[1]))['pipeline']['source'])" "$D2/manifest.json")
  $R "$D2" --lib "$work/same.metallib" --entry main0 >/dev/null 2>"$work/id.err"; check "$?/$(grep -c "^NOT FAITHFUL.*another program.*made from $ID" "$work/id.err")" 2/1 "a library that nobody says is the captured program -> refused"
  $R "$D2" --lib "$work/same.metallib" --program 5a5a9999 --entry main0 >/dev/null 2>"$work/id.err"; check "$?/$(grep -c "^NOT FAITHFUL.*5a5a9999" "$work/id.err")" 2/1 "a library of another program -> refused"
  $R "$D2" --lib "$work/same.metallib" --entry main0 --sibling --json "$work/id.json" >/dev/null 2>"$work/id.err"; check "$?/$(grep -c '^SIBLING' "$work/id.err")/$(grep -c '"sibling" : true' "$work/id.json")" 0/1/1 "--sibling runs it and says so"
  cp "$work/same.metallib" "$work/x-$ID.metallib"; $R "$D2" --lib "$work/x-$ID.metallib" --entry main0 >/dev/null 2>&1; check $? 0 "a library with the program's id in its name -> run"
  rm_free "$work/no-source"; cp -R "$D2" "$work/no-source"; python3 -I -c "import json,sys; p=sys.argv[1]; m=json.load(open(p)); del m['pipeline']['source']; json.dump(m,open(p,'w'))" "$work/no-source/manifest.json"
  $R "$work/no-source" --lib "$work/x-$ID.metallib" --entry main0 >/dev/null 2>"$work/id.err"; check "$?/$(grep -c '^NOT FAITHFUL.*source is unknown' "$work/id.err")" 2/1 "a bundle that does not say its program -> refused"
  echo "$ID" > "$work/no-source/source.txt"; $R "$work/no-source" --lib "$work/x-$ID.metallib" --entry main0 >/dev/null 2>&1; check $? 0 "source.txt says it -> run"
  $R "$work/bundles/direct-2" --lib "$work/same.metallib" --program "$ID" --entry main0 >/dev/null; check $? 0 "metallib candidate = same program -> EQUAL"
  $R "$work/bundles/direct-2" --lib "$work/ulp.metallib" --program "$ID" >/dev/null; check $? 2 "metallib with one function, no --entry: 1-ulp candidate -> not EQUAL"
else
  echo "SKIP metallib checks: no Metal toolchain (xcodebuild -downloadComponent MetalToolchain)"
fi
# A run that the GPU did not finish gives no result: a missing end mark, a restart in the kernel log, a log that cannot be read.
red() { name=$1; shift; rm_free "$work/red.json"; env "$1" "$R" "$work/bundles/direct-2" --msl "$here/kernel.metal" --entry main0 --time --n 2 --json "$work/red.json" > "$work/red.out" 2> "$work/red.err"; check "$?/$(wc -c < "$work/red.out" | tr -d ' ')/$([ -e "$work/red.json" ] && echo json)" "4/0/" "$name: exit 4, no result"; }
red "sound run made red by nothing but this: end mark of commit 1 missing" DCAP_TEST_NO_MARK=1
commits=$(python3 -I -c "import json,sys; print(json.load(open(sys.argv[1]))['queue']['commits'])" "$work/time.json")
red "end mark of a late commit missing" DCAP_TEST_NO_MARK=9
red "a restart in the kernel log" DCAP_GPU_LOG_COMMAND="$work/log-restart"
check "$(grep -c 'gpu_restarts=1 by=somebody' "$work/red.err")" 1 "the restart is counted and the blamed program named"
red "a kernel log that cannot be read" DCAP_GPU_LOG_COMMAND="$work/log-broken"
[ "$commits" -gt 9 ] && echo "PASS the late commit exists ($commits commits)" || { echo "FAIL only $commits commits"; fail=1; }
env -u DCAP_GPU_LOG_COMMAND $R "$work/bundles/direct-2" > /dev/null 2> "$work/real.err"; rc=$?
if grep -qE 'gpu_restarts=[0-9]' "$work/real.err"; then echo "PASS the real kernel log was read: $(sed -n 's/^ended.*	//p' "$work/real.err") (exit $rc)"; else echo "FAIL the real kernel log was not read"; fail=1; fi
# A heap entry that names nothing in the capture: refused; with --zero-unmapped it runs and says so.
cp -R "$work/bundles/direct-2" "$work/bundles/stale"
python3 -I - "$work/bundles/stale" <<'PY'
import json, struct, sys
d = sys.argv[1]; m = json.load(open(d + "/manifest.json")); p = d + "/" + m["buffers"][m["dispatch"]["heap"]]["before"]
b = bytearray(open(p, "rb").read()); n = struct.unpack_from("<Q", b, 16)[0]; at = 24 + 16 * n
off, size = struct.unpack_from("<QQ", b, 24)
k = next(k for k in range(size // 24 - 1, 0, -1) if not any(b[at + 24 * k:at + 24 * k + 24])) if off == 0 else sys.exit("the first span does not begin the heap")
struct.pack_into("<QQ", b, at + 24 * k, 0x123456789000, 0xdf57f00d); open(p, "wb").write(b)
PY
rm_free "$work/stale.json"
$R "$work/bundles/stale" --json "$work/stale.json" > /dev/null 2> "$work/stale.err"; check "$?/$([ -e "$work/stale.json" ] && echo json)" "3/" "unmapped heap entry: refused"
$R "$work/bundles/stale" --zero-unmapped --json "$work/stale.json" > /dev/null 2>&1; check $? 0 "unmapped heap entry read as zeros: runs, same output (the program does not use it)"
check "$(python3 -I -c "import json,sys; print('capture_unmapped' in json.load(open(sys.argv[1])))" "$work/stale.json")" True "the report still carries what the capture could not map"
check "$(python3 -I -c "import json,sys; u=json.load(open(sys.argv[1]))['unmapped']; print(u['heap_f0'],u['heap_f1'],u['root'],u['read_as'])" "$work/stale.json")" "1 1 0 zeros" "the report says what was read as zeros"
# Metal 4 only: the report names the queue, and every commit was answered by it.
python3 -I -c "import json,sys; q=json.load(open(sys.argv[1]))['queue']; print(('PASS' if q['api']=='MTL4' and q['commits']==q['feedback']>0 else 'FAIL')+' Metal 4 queue used: %s'%q)" "$work/time.json"
# --synthetic: the same program is equal, an injected wrong texel and buffer word are caught, the queue line is printed.
if xcrun metal -o "$work/syn.metallib" "$here/synthetic-inputs.metal" 2>/dev/null && xcrun metal -DWRONG=1 -o "$work/syn-wrong.metallib" "$here/synthetic-inputs.metal" 2>/dev/null; then
  for tx in 256x256:rgba32f 640x320:rgba16f; do
    $R --synthetic a="$work/syn.metallib" b="$work/syn.metallib" --groups 4,4 --repeat 3 --serial --n 4 --texture $tx > "$work/syn.txt"; check $? 0 "synthetic $tx: same program -> equal"
    check "$(grep -c '^queue	MTL4 ' "$work/syn.txt")/$(grep -c '^time' "$work/syn.txt")" 1/2 "synthetic $tx: queue line and two timed rows"
    check "$(sed -n 's/^out	b .*texels_written=\([0-9]*\).*/\1/p' "$work/syn.txt")" 512 "synthetic $tx: the program wrote its 512 texels"
    $R --synthetic a="$work/syn.metallib" b="$work/syn.metallib" --groups 4,4 --n 0 --texture $tx --special 4 --dump "$work/special.bin" >/dev/null; check $? 0 "synthetic $tx: --special, same program -> equal"
    $R --synthetic a="$work/syn.metallib" --groups 4,4 --n 0 --texture $tx --dump "$work/plain.bin" >/dev/null; cmp -s "$work/special.bin" "$work/plain.bin"; check $? 1 "synthetic $tx: --special changes the inputs"
    $R --synthetic a="$work/syn.metallib" b="$work/syn-wrong.metallib" --groups 4,4 --n 0 --texture $tx > "$work/syn-wrong.txt"; check $? 2 "synthetic $tx: injected wrong output -> exit 2"
    check "$(sed -n 's/^out	b .*texels_differ=\([0-9]*\)	buffer_bytes_differ=\([0-9]*\).*/\1 \2/p' "$work/syn-wrong.txt" | awk '{print $1, ($2>0)}')" "1 1" "synthetic $tx: exactly the wrong texel and its buffer word"
  done
  # --threads X,Y,Z: the second layer of threads writes texels of its own, so 512 only when the third number reaches the dispatch.
  xcrun metal -DDEPTH=1 -o "$work/syn-z.metallib" "$here/synthetic-inputs.metal" 2>/dev/null
  for z in 1:256 2:512; do
    $R --synthetic a="$work/syn-z.metallib" --groups 4,4 --n 0 --threads 4,4,${z%:*} > "$work/syn-z.txt"
    check "$(sed -n 's/^out	a .*texels_written=\([0-9]*\).*/\1/p' "$work/syn-z.txt")" ${z#*:} "synthetic: --threads 4,4,${z%:*} writes ${z#*:} texels"
  done
  $R --synthetic a="$work/syn.metallib" --groups 4,4 --n 0 --threads 8,4,0 >/dev/null 2>&1 && zrc=0 || zrc=1; check $zrc 1 "synthetic: --threads with a depth of 0 is refused"
  # --special reaches a NaN test: a build that may assume "no NaN" differs with it, and only with it.
  xcrun metal -fno-fast-math -DNANTEST=1 -o "$work/nan-keep.metallib" "$here/synthetic-inputs.metal" 2>/dev/null && xcrun metal -ffast-math -DNANTEST=1 -o "$work/nan-drop.metallib" "$here/synthetic-inputs.metal" 2>/dev/null
  $R --synthetic a="$work/nan-keep.metallib" b="$work/nan-drop.metallib" --groups 4,4 --n 0 >/dev/null; check $? 0 "NaN test removed, plain inputs -> equal"
  $R --synthetic a="$work/nan-keep.metallib" b="$work/nan-drop.metallib" --groups 4,4 --n 0 --special 8 >/dev/null; check $? 2 "NaN test removed, --special inputs -> caught"
else
  echo "SKIP synthetic checks: no Metal toolchain"
fi
python3 -I -c "import json,sys; r=json.load(open(sys.argv[1]))['time']; print('micro: GPU us median ref %.1f cand %.1f (n=%d)'%(r['reference']['median_us'],r['candidate']['median_us'],r['reference']['n']))" "$work/time.json"
exit $fail
