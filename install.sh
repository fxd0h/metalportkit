#!/bin/sh
# metalportkit installer: one command from a clean machine to working tools. See usage() below and docs/install.md.
# Everything is a function and main is called on the last line: a download that was cut off runs nothing.
set -eu

# A released install.sh has these filled in by tools/release/assemble.sh: what it fetches is what was released with it.
R_VERSION="" R_TREE="" R_SRC="" R_MACOS_ARM64="" R_LINUX_X86_64=""

# Pinned downloads: version, then SHA-256 as the project publishes it. Change them together.
UV=0.14.0
UV_SHA_aarch64_apple_darwin=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1
UV_SHA_x86_64_unknown_linux_gnu=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9
UV_SHA_aarch64_unknown_linux_gnu=8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef
PYTHON=3.13.18                                   # uv checks its archive against the SHA-256 it carries
RUSTUP=1.29.4
RUSTUP_SHA_aarch64_apple_darwin=217d1f3386b158fa54c14e234bf59b060abfb955d511e2603e94ace0467796f8
RUSTUP_SHA_x86_64_unknown_linux_gnu=dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13
RUSTUP_SHA_aarch64_unknown_linux_gnu=62688ed6e38d7331725d3d7d6029811188350be85d74f07f6edf22929a8a9125
RUST=1.101.0                                     # rustup checks each part against the manifest of the version
ZSTD=1.6.0
ZSTD_SHA=2ba599ae2a257976278e7e71e998433a387bfd18aa7b78678229fd5d84f5e9b8

usage() {
  cat <<'USAGE'
metalportkit installer: one command from a clean machine to working tools.

  curl -fsSL https://raw.githubusercontent.com/fxd0h/metalportkit/main/install.sh | sh     the last release
  ./install.sh [options]                                                                   from a clone, as it is
  ... | sh -s -- [options]

  --yes            answer yes to every question (what is missing is fetched, the coding agents are connected); needed without a terminal
  --dry-run        print every step, change nothing
  --prefix DIR     install under DIR (default ~/.local): DIR/bin commands, DIR/share/metalportkit all the rest
  --client X       connect this coding agent (claude, codex, agy, opencode); repeat for more. Default: every one found
  --no-setup       connect none
  --no-selftest    skip the selftests
  --build          build the Rust commands here, also when prebuilt ones fit
  --toolchain T    the Rust version to fetch when one is needed (default: the pinned one)
  --repo URL, --ref REF   take the sources with git from there, not from a release (also MPK_INSTALL_REPO, MPK_INSTALL_REF)
  --uninstall      take the agents' entries out, then remove what this script installed; keeps ~/.metalportkit (your settings and state)
  -h, --help       this text

It needs nothing but curl. A Python, zstd or Rust that is missing is fetched into DIR/share/metalportkit, each at a pinned version with a
checked SHA-256; nothing is installed system-wide, no sudo, no shell profile is touched. Run it again at any time: finished steps are skipped.
Exit: 0 done, 1 a step failed or something needed is missing, 2 usage.
USAGE
}

say() { printf 'install: %s\n' "$*"; }
warn() { printf 'install: warning: %s\n' "$*" >&2; }
die() { printf 'install: error: %s\n' "$*" >&2; exit 1; }
# run a command, or only show it under --dry-run
act() { if [ "$dry" = 1 ]; then say "would run: $*"; else "$@"; fi; }
have() { command -v "$1" >/dev/null 2>&1; }
# ask QUESTION: yes with --yes, else read from the terminal; no terminal means no
ask() {
  [ "$yes" = 1 ] && return 0
  [ "$dry" = 1 ] && return 0
  if [ -r /dev/tty ] && ( : </dev/tty ) 2>/dev/null; then
    printf 'install: %s [y/N] ' "$1" >/dev/tty; read -r a </dev/tty || a=n
    case "$a" in y|Y|yes) return 0 ;; esac
  fi
  return 1
}
# version_ge A B: A >= B for dotted numbers
version_ge() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -t. -k1,1n -k2,2n -k3,3n | head -n1)" = "$2" ]; }

sha_of() {
  if have shasum; then shasum -a 256 "$1"; elif have sha256sum; then sha256sum "$1"; else openssl dgst -sha256 -r "$1"; fi | cut -d' ' -f1
}
# get URL FILE: https only (a test may point MPK_INSTALL_BASE at files)
get() {
  have curl || die "curl is needed. Linux: apt install curl  (or: dnf install curl)"
  case "$1" in file://*) [ -n "${MPK_INSTALL_BASE:-}" ] || return 1; curl -fsS -o "$2" "$1" ;;
    *) curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --retry 3 -o "$2" "$1" ;; esac
}
# fetch URL SHA256 NAME: into the cache directory, checked; sets $got
fetch() {
  got="$cache/$3"
  mkdir -p "$cache"
  if [ ! -f "$got" ] || [ "$(sha_of "$got")" != "$2" ]; then
    say "fetching $1"
    get "$1" "$got" || die "cannot fetch $1"
  fi
  sum="$(sha_of "$got")"
  [ "$sum" = "$2" ] || { rm -f "$got"; die "$1 is not the pinned file: SHA-256 $sum, expected $2. Nothing of it was used"; }
}
# unpack FILE DIR: into a new empty directory
unpack() { rm -rf "$2"; mkdir -p "$2"; tar -xzf "$1" -C "$2" || die "cannot unpack $1"; }

# The programs in /usr/bin of a Mac without the command line tools are stand-ins that open a dialog: never run them there.
real() {
  p="$(command -v "$1" 2>/dev/null)" || return 1
  if [ "$mac" = 1 ] && [ "$clt" = 0 ]; then case "$p" in /usr/bin/python3|/usr/bin/git|/usr/bin/cc|/usr/bin/make|/usr/bin/gcc) return 1 ;; esac; fi
}
python_ok() { real "$1" && "$1" -c 'import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; }

need_compiler() {
  if [ "$mac" = 1 ]; then
    [ "$clt" = 1 ] && return 0
    [ "$dry" = 1 ] && { say "DRY RUN: would stop here: $1 needs Apple's command line tools (xcode-select --install)"; return 0; }
    say "$1 needs Apple's command line tools, which only Apple's own dialog installs"
    ask "open that dialog now (xcode-select --install)?" && xcode-select --install >/dev/null 2>&1 || true
    die "command line tools are missing: finish  xcode-select --install  and run this script again"
  fi
  real cc && real make || { [ "$dry" = 1 ] && { say "DRY RUN: would stop here: no C compiler"; return 0; }; die "$1 needs a C compiler and make: apt install build-essential  (or: dnf groupinstall 'Development Tools')"; }
}

# ---- the release that fits these sources ------------------------------------------------------------------------------
# A released script knows it. A clone asks for the release of its own version; no such file there means: build.
release_info() {
  [ -n "$R_VERSION" ] && return 0
  v="$(sed -n 's/^version *= *"\([0-9.]*\)".*/\1/p' "$src/Cargo.toml" | head -n1)"
  mkdir -p "$cache"
  get "$base/download/v$v/metalportkit-release.txt" "$cache/release.txt" 2>/dev/null || return 1
  val() { sed -n "s/^$1=\([A-Za-z0-9.-]*\)\$/\1/p" "$cache/release.txt"; }
  R_VERSION="$(val version)"; R_TREE="$(val tree)"; R_MACOS_ARM64="$(val macos_arm64)"; R_LINUX_X86_64="$(val linux_x86_64)"
  [ -n "$R_VERSION" ]
}
archive_sha() { case "$os-$arch" in Darwin-arm64) echo "$R_MACOS_ARM64" ;; Linux-x86_64) echo "$R_LINUX_X86_64" ;; esac; }
get_archive() {                                  # the prebuilt programs of the release, into $cache/prebuilt
  [ -x "$cache/prebuilt/bin/zstd" ] && return 0
  s="$(archive_sha)"; [ -n "$s" ] || return 1
  case "$os" in Darwin) n=metalportkit-macos-arm64.tar.gz ;; *) n=metalportkit-linux-x86_64.tar.gz ;; esac
  fetch "$base/download/v$R_VERSION/$n" "$s" "$n"
  unpack "$got" "$cache/prebuilt"
}
put() { cp "$1" "$2.mpk-new"; chmod 755 "$2.mpk-new"; mv -f "$2.mpk-new" "$2"; }      # a new file: a running copy goes on

# ---- uninstall ----------------------------------------------------------------------------------------------------------
uninstall() {
  if [ -x "$venv/bin/python" ] && [ -f "$mhome/setup/state.json" ]; then
    s="$(sed -n 's/^source=//p' "$share/install.env" 2>/dev/null || true)"
    if [ -f "$s/tools/metalportkit/bin/metalportkit" ]; then
      say "taking our entries out of the coding agents"
      if [ "$dry" = 1 ]; then "$venv/bin/python" "$s/tools/metalportkit/bin/metalportkit" setup --remove --dry-run --prefix "$prefix"
      else "$venv/bin/python" "$s/tools/metalportkit/bin/metalportkit" setup --remove --yes --prefix "$prefix" ||
        die "an agent's settings could not be restored: mend what the lines above name and run this again; nothing else was removed"; fi
    fi
  fi
  cenv="${CARGO_HOME:-$HOME/.cargo}/env"
  have cargo || { [ -f "$cenv" ] && . "$cenv"; } || true
  src="$share/src"
  [ -d "$src" ] || src="$(cat "$share/source-path" 2>/dev/null || true)"
  # the recorded sources may have moved: the clone this script runs from has the same tools list
  if [ ! -f "$src/tools/install.sh" ] && [ -n "$self_dir" ]; then src="$self_dir"; fi
  if [ -n "$src" ] && [ -f "$src/tools/install.sh" ]; then
    act bash "$src/tools/install.sh" --prefix "$prefix" --uninstall
  else
    warn "sources not found: the commands in $prefix/bin are not removed (remove them by hand)"
  fi
  # versions before 0.5 installed with `cargo install --root PREFIX`, which keeps its own list
  if grep -q ringtrace-tools "$prefix/.crates.toml" 2>/dev/null; then
    if have cargo; then for c in ringtrace-tools cachekey-tools; do act cargo uninstall --quiet --root "$prefix" "$c" || true; done; fi
  fi
  if [ -f "$share/built-commands" ]; then
    while IFS= read -r f; do case "$f" in "$prefix"/bin/*) [ -f "$f" ] && act rm -f "$f" ;; esac; done < "$share/built-commands"
  elif [ -f "$prefix/bin/ringtrace-collect" ] && ! have cargo; then
    warn "cargo not found: ringtrace-collect, ringtrace-bench and cachekey-gate in $prefix/bin stay (put cargo on PATH and run again)"
  fi
  for d in venv python rust bin licenses cache; do [ -d "$share/$d" ] && act rm -rf "$share/$d"; done
  [ -f "$share/fetched-source" ] && [ -d "$share/src" ] && act rm -rf "$share/src"
  for f in install.env installed-stamp built-commands fetched-source source-path; do [ -e "$share/$f" ] && act rm -f "$share/$f"; done
  [ -d "$share" ] && act rmdir "$share" 2>/dev/null || true
  if [ -f "$prefix/.crates.toml" ] && [ "$(grep -vc '^\[v1\]$' "$prefix/.crates.toml" || true)" = 0 ]; then
    act rm -f "$prefix/.crates.toml" "$prefix/.crates2.json"
  fi
  for d in "$prefix/bin" "$prefix/share"; do [ -d "$d" ] && act rmdir "$d" 2>/dev/null || true; done
  say "uninstalled from $prefix (kept $mhome: your settings and state)"
}

# ---- sources --------------------------------------------------------------------------------------------------------------
sources() {
  if [ -n "$self_dir" ]; then src="$self_dir"; say "using the clone at $src"; return; fi
  src="$share/src"
  if [ -n "$R_VERSION" ] && [ -z "$repo$ref" ]; then
    if [ "$dry" = 1 ]; then say "would fetch metalportkit $R_VERSION (sources and prebuilt commands) into $share"; return; fi
    fetch "$base/download/v$R_VERSION/metalportkit-src.tar.gz" "$R_SRC" metalportkit-src.tar.gz
    unpack "$got" "$share/src.new"
    rm -rf "$share/src.old"
    [ -d "$src" ] && mv "$src" "$share/src.old"
    mv "$share/src.new" "$src"
    rm -rf "$share/src.old"
    touch "$share/fetched-source"
    say "sources of metalportkit $R_VERSION in $src"
    return
  fi
  if [ -z "$repo$ref" ]; then
    # not a released script: hand over to the one of the last release, which has its versions and sums inside
    if [ "$dry" = 1 ]; then say "would fetch $base/latest/download/install.sh and run it"; say "DRY RUN finished: nothing was changed"; exit 0; fi
    mkdir -p "$cache"
    if get "$base/latest/download/install.sh" "$cache/install.sh" 2>/dev/null && grep -q '^R_VERSION="[0-9]' "$cache/install.sh"; then
      say "running the installer of the last release"
      exec sh "$cache/install.sh" "$@"
    fi
    say "the last release has no installer of its own: taking the main branch with git"
  fi
  repo="${repo:-https://github.com/fxd0h/metalportkit.git}"; ref="${ref:-main}"
  if ! real git; then
    [ "$mac" = 1 ] && need_compiler "fetching a branch with git"
    [ "$mac" = 1 ] || die "git is needed to fetch $ref: apt install git  (or: dnf install git)"
  fi
  if [ -d "$src/.git" ]; then
    say "updating sources in $src"
    act git -C "$src" fetch --quiet --depth 1 "$repo" "$ref"
    act git -C "$src" checkout --quiet FETCH_HEAD
  else
    say "fetching $repo ($ref) into $src"
    act mkdir -p "$share"
    [ -d "$src" ] && [ -f "$share/fetched-source" ] && act rm -rf "$src"
    act git clone --quiet --depth 1 --branch "$ref" "$repo" "$src"
    act touch "$share/fetched-source"
  fi
}

# ---- Python and zstd -------------------------------------------------------------------------------------------------------
prerequisites() {
  pybin=""
  for c in python3.13 python3.12 python3.11 python3.10 python3.9 python3.14 python3.15 python3; do
    if python_ok "$c"; then pybin="$(command -v "$c")"; break; fi
  done
  [ -z "$pybin" ] && for c in "$share"/python/cpython-"$PYTHON"-*/bin/python3; do [ -x "$c" ] && pybin="$c"; done
  zstdbin="$(command -v zstd 2>/dev/null || true)"
  [ -z "$zstdbin" ] && [ -x "$share/bin/zstd" ] && zstdbin="$share/bin/zstd"
  miss=""
  [ -n "$pybin" ] || miss="Python $PYTHON (about 30 MB, built by the python-build-standalone project, fetched with uv $UV)"
  [ -n "$zstdbin" ] || miss="$miss${miss:+; }zstd $ZSTD"
  [ -n "$pybin" ] && say "ok python $("$pybin" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])') at $pybin"
  [ -n "$zstdbin" ] && say "ok zstd at $zstdbin"
  [ -n "$miss" ] || return 0
  ask "needed and not here: $miss. Fetch private copies into $share?" ||
    die "needed and not here: $miss. Run again with --yes to fetch private copies into $share, or install them yourself"
  if [ -z "$pybin" ]; then
    if [ "$dry" = 1 ]; then say "would fetch uv $UV and with it Python $PYTHON into $share/python"; pybin=python3; else
      eval "s=\${UV_SHA_$(echo "$triple" | tr - _):-}"
      [ -n "$s" ] || die "no Python >= 3.9 here and no pinned one for $os $arch: install python3 and its venv module"
      fetch "https://github.com/astral-sh/uv/releases/download/$UV/uv-$triple.tar.gz" "$s" "uv-$triple.tar.gz"
      unpack "$got" "$cache/uv"
      say "fetching Python $PYTHON"
      UV_NO_CONFIG=1 UV_PYTHON_INSTALL_DIR="$share/python" UV_CACHE_DIR="$cache/uv-cache" "$cache/uv/uv-$triple/uv" python install --quiet --no-bin "$PYTHON" || die "uv could not install Python $PYTHON"
      for c in "$share"/python/cpython-"$PYTHON"-*/bin/python3; do [ -x "$c" ] && pybin="$c"; done
      python_ok "$pybin" || die "the fetched Python does not start: $pybin"
    fi
  fi
  if [ -z "$zstdbin" ]; then
    if [ "$dry" = 1 ]; then say "would put zstd $ZSTD into $share/bin (from the release, else built from its sources)"; else
      mkdir -p "$share/bin" "$share/licenses"
      if release_info && get_archive; then
        put "$cache/prebuilt/bin/zstd" "$share/bin/zstd"; cp "$cache/prebuilt/licenses/zstd-LICENSE" "$share/licenses/"
      else
        need_compiler "building zstd"
        bash "$src/tools/release/build-zstd.sh" "$ZSTD" "$ZSTD_SHA" "$cache" "$share/bin/zstd" "$share/licenses" || die "zstd could not be built"
      fi
      "$share/bin/zstd" --version >/dev/null || die "the private zstd does not start"
    fi
  fi
}

# ---- the Rust commands ------------------------------------------------------------------------------------------------------
COMMANDS="ringtrace-collect ringtrace-bench cachekey-gate"
rust_commands() {
  if [ "$dry" = 1 ]; then say "would install $COMMANDS: prebuilt when a release has them for exactly these sources, else built here with Rust"; return; fi
  tree="$("$vpy" "$src/tools/release/crates-tree.py" "$src")" || die "cannot read $src/crates"
  stamp="tree=$tree"
  here=1; for c in $COMMANDS; do [ -x "$prefix/bin/$c" ] || here=0; done
  if [ "$here" = 1 ] && [ "$build" = 0 ] && [ "$(cat "$share/installed-stamp" 2>/dev/null || true)" = "$stamp" ]; then say "ok Rust commands (built from these sources)"; return; fi
  from=""
  if [ "$build" = 0 ] && release_info && [ "$R_TREE" = "$tree" ] && get_archive; then
    from="$cache/prebuilt/bin"; say "Rust commands: prebuilt, of release $R_VERSION, from exactly these sources"
    mkdir -p "$share/licenses"; cp "$cache/prebuilt/licenses/"* "$share/licenses/"
  else
    [ "$build" = 1 ] || say "no prebuilt commands for exactly these sources: building them"
    need_compiler "building the Rust commands"
    get_rust
    say "building the Rust commands (a few minutes the first time)"
    CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$src/target}"; export CARGO_TARGET_DIR
    ( cd "$src" && cargo build --release --locked --quiet -p ringtrace-tools -p cachekey-tools ) || die "the Rust commands could not be built"
    from="$CARGO_TARGET_DIR/release"
  fi
  mkdir -p "$prefix/bin"
  # an older version of this script used `cargo install`: take its record along, or cargo and we would both own the files
  if grep -q ringtrace-tools "$prefix/.crates.toml" 2>/dev/null && have cargo; then
    for c in ringtrace-tools cachekey-tools; do cargo uninstall --quiet --root "$prefix" "$c" 2>/dev/null || true; done
  fi
  : > "$share/built-commands"
  for c in $COMMANDS; do put "$from/$c" "$prefix/bin/$c"; echo "$prefix/bin/$c" >> "$share/built-commands"; done
  "$prefix/bin/cachekey-gate" --help >/dev/null 2>&1 || [ $? -eq 2 ] || die "$prefix/bin/cachekey-gate does not start"
  echo "$stamp" > "$share/installed-stamp"
}
get_rust() {
  msrv="$(sed -n 's/^rust-version *= *"\([0-9.]*\)".*/\1/p' "$src/Cargo.toml" | head -n1)"
  cenv="${CARGO_HOME:-$HOME/.cargo}/env"
  have cargo || { [ -f "$cenv" ] && . "$cenv"; } || true
  if have cargo && have rustc; then
    rv="$(rustc --version 2>/dev/null | sed -n 's/^rustc \([0-9.]*\).*/\1/p')"
    if [ -n "$rv" ] && version_ge "$rv" "$msrv"; then say "ok rust $rv (needs >= $msrv)"; return; fi
    say "the Rust here is ${rv:-not working}, $msrv or newer is needed; yours stays as it is"
  fi
  RUSTUP_HOME="$share/rust/rustup"; CARGO_HOME="$share/rust/cargo"; export RUSTUP_HOME CARGO_HOME
  if [ ! -x "$CARGO_HOME/bin/cargo" ] || ! "$CARGO_HOME/bin/rustc" --version >/dev/null 2>&1; then
    ask "Rust is needed to build. Fetch a private Rust $toolchain (about 500 MB) into $share/rust?" ||
      die "Rust >= $msrv is needed to build the commands: run again with --yes to fetch a private one, or install it from https://rustup.rs"
    eval "s=\${RUSTUP_SHA_$(echo "$triple" | tr - _):-}"
    [ -n "$s" ] || die "no pinned rustup for $os $arch: install Rust >= $msrv yourself"
    fetch "https://static.rust-lang.org/rustup/archive/$RUSTUP/$triple/rustup-init" "$s" "rustup-init"
    chmod 755 "$got"
    "$got" -y --quiet --no-modify-path --profile minimal --default-toolchain "$toolchain" || die "rustup failed"
  fi
  PATH="$CARGO_HOME/bin:$PATH"; export PATH
}

main() {
  prefix="${MPK_PREFIX:-$HOME/.local}"
  repo="${MPK_INSTALL_REPO:-}"; ref="${MPK_INSTALL_REF:-}"; toolchain="$RUST"
  yes=0; dry=0; selftest=1; mode=install; build=0; setup=1; clients=""
  for a in "$@"; do case "$a" in -h|--help) usage; exit 0 ;; esac; done
  n=$#; i=0
  while [ $i -lt $n ]; do                        # turns "$@" once around: the arguments are still there for a hand-over
    a="$1"; shift; set -- "$@" "$a"; i=$((i + 1))
    case "$a" in
      --prefix|--repo|--ref|--toolchain|--client)
        [ $i -lt $n ] || { echo "install.sh: $a needs a value" >&2; exit 2; }
        v="$1"; shift; set -- "$@" "$v"; i=$((i + 1))
        case "$a" in --prefix) prefix="$v" ;; --repo) repo="$v" ;; --ref) ref="$v" ;; --toolchain) toolchain="$v" ;;
          --client) case "$v" in claude|codex|agy|opencode) clients="$clients --client $v" ;; *) echo "install.sh: unknown client $v" >&2; exit 2 ;; esac ;; esac ;;
      --yes|-y) yes=1 ;;
      --dry-run) dry=1 ;;
      --no-selftest) selftest=0 ;;
      --no-setup) setup=0 ;;
      --build) build=1 ;;
      --uninstall) mode=uninstall ;;
      *) echo "install.sh: unknown argument: $a" >&2; exit 2 ;;
    esac
  done
  case "$prefix" in /*) ;; *) prefix="$PWD/$prefix" ;; esac

  # Homebrew's directories are often missing from the PATH of non-interactive shells (ssh, curl | sh): look there last.
  # (MPK_NO_PATH_PROBE=1 turns the probe off: for testing a machine without them on one that has them)
  if [ "${MPK_NO_PATH_PROBE:-0}" != 1 ]; then
    for d in /opt/homebrew/bin /usr/local/bin; do
      case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$PATH:$d" ;; esac
    done
  fi
  export PATH

  share="$prefix/share/metalportkit"; venv="$share/venv"; vpy="$venv/bin/python"; cache="$share/cache"
  mhome="${MPK_HOME:-$HOME/.metalportkit}"
  base="${MPK_INSTALL_BASE:-https://github.com/fxd0h/metalportkit/releases}"
  os="$(uname -s)"; arch="$(uname -m)"
  mac=0; clt=1
  if [ "$os" = Darwin ]; then mac=1; d="$(xcode-select -p 2>/dev/null || true)"; [ -n "$d" ] && [ -d "$d" ] || clt=0; fi
  case "$os-$arch" in Darwin-arm64) triple=aarch64-apple-darwin ;; Linux-x86_64) triple=x86_64-unknown-linux-gnu ;;
    Linux-aarch64) triple=aarch64-unknown-linux-gnu ;; *) triple="none" ;; esac
  self_dir=""
  case "$0" in
    */*) self_dir="$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)" ;;
    install.sh) self_dir="$PWD" ;;
  esac
  [ -n "$self_dir" ] && [ -f "$self_dir/tools/install.sh" ] && [ -f "$self_dir/Cargo.toml" ] || self_dir=""

  if [ "$mode" = uninstall ]; then uninstall; exit 0; fi

  say "prefix $prefix; $os $arch$( [ "$dry" = 1 ] && echo '; DRY RUN, nothing is changed' )"
  case "$os" in
    Darwin) [ "$arch" = arm64 ] || warn "Apple Silicon is the target; $arch is untested" ;;
    Linux) say "Linux: the platform-neutral crates and the tools are installed; there is no Metal here" ;;
    *) die "unsupported system $os (macOS and Linux only)" ;;
  esac

  sources "$@"
  prerequisites

  # ---- private venv
  req="$src/tools/requirements.txt"
  sum=0; [ -f "$req" ] && sum="$(cksum < "$req" | cut -d' ' -f1)"
  if [ -x "$vpy" ] && [ "$(cat "$venv/.requirements-sum" 2>/dev/null || true)" = "$sum" ] && "$vpy" -c 'import numpy' 2>/dev/null; then
    say "ok venv $venv (requirements unchanged)"
  else
    say "creating the private venv $venv"
    act mkdir -p "$share"
    act "$pybin" -m venv --clear "$venv"
    act "$vpy" -m pip install --quiet --disable-pip-version-check --require-hashes -r "$req"
    [ "$dry" = 1 ] || echo "$sum" > "$venv/.requirements-sum"
  fi

  rust_commands

  # ---- tools. A machine without its own python3 gets the venv's first on the PATH of the commands; a private zstd goes last
  first=""; last=""
  python_ok python3 || first="$venv/bin"
  [ "$zstdbin" = "$share/bin/zstd" ] || [ -x "$share/bin/zstd" ] && last="$share/bin"
  say "installing the bash and Python tools into $prefix/bin"
  if [ "$dry" = 1 ]; then [ ! -f "$src/tools/install.sh" ] || bash "$src/tools/install.sh" --prefix "$prefix" --python "$vpy" --dry-run
  else
    bash "$src/tools/install.sh" --prefix "$prefix" --python "$vpy" --path-first "$first" --path-last "$last" >/dev/null || die "the tools could not be installed"
    printf '%s\n' "$src" > "$share/source-path"
    printf 'prefix=%s\nsource=%s\nvenv=%s\npath_first=%s\npath_last=%s\ntree=%s\n' "$prefix" "$src" "$venv" "$first" "$last" "$tree" > "$share/install.env"
    rm -rf "$cache"
  fi

  # ---- default config
  if [ -n "${MPK_CONFIG:-}" ] || [ -f "$mhome/metalportkit.toml" ]; then say "ok config exists, left alone"
  else
    say "writing the default config $mhome/metalportkit.toml"
    act mkdir -p "$mhome"
    act cp "$src/tools/metalportkit/metalportkit.default.toml" "$mhome/metalportkit.toml"
  fi

  mpk="$src/tools/metalportkit/bin/metalportkit"
  if [ "$dry" = 1 ]; then
    [ "$setup" = 0 ] || say "would run: metalportkit setup --prefix $prefix$clients (skills, MCP server and hooks for the coding agents)"
    say "would run: metalportkit doctor --prefix $prefix$clients; tools/selftest.sh"; say "DRY RUN finished: nothing was changed"; exit 0
  fi

  # ---- coding agents, doctor, selftests
  later=""
  if [ "$setup" = 1 ]; then
    say "connecting the coding agents"
    if [ "$yes" = 1 ]; then "$vpy" "$mpk" setup --yes --prefix "$prefix" $clients || die "a coding agent could not be connected: mend the lines above, then run  metalportkit setup"
    elif ( : </dev/tty ) 2>/dev/null; then "$vpy" "$mpk" setup --prefix "$prefix" $clients || die "a coding agent could not be connected: mend the lines above, then run  metalportkit setup"
    else later="The coding agents are not connected (nobody to ask): run  $prefix/bin/metalportkit setup"; fi
  fi
  PATH="$prefix/bin:$venv/bin:$PATH${last:+:$last}"; export PATH
  say "metalportkit doctor"
  "$vpy" "$mpk" doctor --prefix "$prefix" || die "doctor reports a FAIL: the install is not usable; fix the lines above and run the installer again"
  if [ "$selftest" = 1 ]; then
    say "selftests"
    bash "$src/tools/selftest.sh" || die "tools selftest failed"
  fi
  say "done. Add to your shell profile if $prefix/bin is not on PATH:  export PATH=\"$prefix/bin:\$PATH\""
  [ -z "$later" ] || say "$later"
}

main "$@"
