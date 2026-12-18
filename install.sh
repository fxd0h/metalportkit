#!/bin/sh
# metalportkit installer: one command from a clean machine to working tools.
#
#   ./install.sh [options]                                    from a clone
#   curl -fsSL <raw-url>/install.sh | sh -s -- [options]      without a clone (fetches the sources with git)
#
# Options:
#   --prefix DIR     install under DIR (default ~/.local): DIR/bin commands, DIR/share/metalportkit venv and sources
#   --yes            answer yes to every offer (install rustup, brew packages); needed when there is no terminal
#   --dry-run        print every step, change nothing
#   --no-selftest    skip the selftests
#   --uninstall      remove what this script installed (commands, venv, cargo binaries, a fetched source copy);
#                    keeps ~/.metalportkit (your config and state)
#   --repo URL       where to fetch the sources when run without a clone (default: MPK_INSTALL_REPO or the project repo)
#   --ref REF        branch or tag to fetch (default: MPK_INSTALL_REF or main)
#   --toolchain T    rustup toolchain to install when Rust is missing or too old (default: stable)
#   -h, --help       this text
#
# Steps: check platform and tools; Rust (offer rustup) >= the workspace rust-version; Python >= 3.9 and a private
# venv with the pinned requirements (tools/requirements.txt); zstd; Xcode command line tools (macOS); build and install
# the Rust commands with `cargo install`; install the bash and Python tools with venv wrappers; write a default
# metalportkit.toml if none; run `metalportkit doctor` and the selftests. Safe to run again: finished steps are skipped.
# Nothing is installed system-wide and nothing needs sudo. Exit: 0 done, 1 a step failed, 2 usage.
set -eu

prefix="${MPK_PREFIX:-$HOME/.local}"
repo="${MPK_INSTALL_REPO:-https://github.com/fxd0h/metalportkit.git}"
ref="${MPK_INSTALL_REF:-main}"
toolchain="stable"
yes=0; dry=0; selftest=1; mode=install
while [ $# -gt 0 ]; do
  case "$1" in
    --prefix) prefix="$2"; shift 2 ;;
    --yes|-y) yes=1; shift ;;
    --dry-run) dry=1; shift ;;
    --no-selftest) selftest=0; shift ;;
    --uninstall) mode=uninstall; shift ;;
    --repo) repo="$2"; shift 2 ;;
    --ref) ref="$2"; shift 2 ;;
    --toolchain) toolchain="$2"; shift 2 ;;
    -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
    *) echo "install.sh: unknown argument: $1" >&2; exit 2 ;;
  esac
done
case "$prefix" in /*) ;; *) prefix="$PWD/$prefix" ;; esac

# Homebrew's directories are often missing from the PATH of non-interactive shells (ssh, curl | sh): look there last.
# (MPK_NO_PATH_PROBE=1 turns the probe off: for testing the no-Rust branch on a machine whose Homebrew has Rust)
if [ "${MPK_NO_PATH_PROBE:-0}" != 1 ]; then
  for d in /opt/homebrew/bin /usr/local/bin; do
    case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$PATH:$d" ;; esac
  done
fi
export PATH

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

share="$prefix/share/metalportkit"
venv="$share/venv"
os="$(uname -s)"; arch="$(uname -m)"
mac=0; [ "$os" = Darwin ] && mac=1

# ---- uninstall ------------------------------------------------------------------------------------------------------
if [ "$mode" = uninstall ]; then
  # a rustup-installed cargo is not on the PATH of a new shell until the profile runs: look for it
  cenv="${CARGO_HOME:-$HOME/.cargo}/env"
  have cargo || { [ -f "$cenv" ] && . "$cenv"; } || true
  src="$share/src"
  [ -d "$src" ] || src="$(cat "$share/source-path" 2>/dev/null || true)"
  # the recorded sources may have moved: the clone this script runs from has the same tools list
  if [ ! -f "$src/tools/install.sh" ]; then
    case "$0" in */*) d="$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)" ;; *) d="$PWD" ;; esac
    [ -f "$d/tools/install.sh" ] && src="$d"
  fi
  if [ -n "$src" ] && [ -f "$src/tools/install.sh" ]; then
    act bash "$src/tools/install.sh" --prefix "$prefix" --uninstall
  else
    warn "sources not found: the commands in $prefix/bin are not removed (remove them by hand)"
  fi
  if have cargo && [ -d "$prefix/.crates.toml" -o -f "$prefix/.crates.toml" ]; then
    act cargo uninstall --root "$prefix" ringtrace-tools || true
    grep -q cachekey-tools "$prefix/.crates.toml" 2>/dev/null && { act cargo uninstall --root "$prefix" cachekey-tools || true; }
  fi
  if ! have cargo && grep -q ringtrace-tools "$prefix/.crates.toml" 2>/dev/null; then
    warn "cargo not found: ringtrace-collect and ringtrace-bench in $prefix/bin stay (put cargo on PATH and run again)"
  fi
  [ -d "$venv" ] && act rm -rf "$venv"
  [ -f "$share/fetched-source" ] && [ -d "$share/src" ] && act rm -rf "$share/src"
  for f in install.env installed-stamp fetched-source source-path; do [ -e "$share/$f" ] && act rm -f "$share/$f"; done
  [ -d "$share" ] && act rmdir "$share" 2>/dev/null || true
  # cargo leaves its empty bookkeeping behind: remove it only when no package is listed, then the empty directories
  if [ -f "$prefix/.crates.toml" ] && [ "$(grep -vc '^\[v1\]$' "$prefix/.crates.toml" || true)" = 0 ]; then
    act rm -f "$prefix/.crates.toml" "$prefix/.crates2.json"
  fi
  for d in "$prefix/bin" "$prefix/share"; do [ -d "$d" ] && act rmdir "$d" 2>/dev/null || true; done
  say "uninstalled from $prefix (kept ~/.metalportkit: your config and state)"
  exit 0
fi

say "prefix $prefix; $os $arch$( [ "$dry" = 1 ] && echo '; DRY RUN, nothing is changed' )"
case "$os" in
  Darwin) [ "$arch" = arm64 ] || warn "Apple Silicon is the target; $arch is untested" ;;
  Linux) say "Linux: the platform-neutral crates and the tools are installed; there is no Metal here" ;;
  *) die "unsupported system $os (macOS and Linux only)" ;;
esac

# ---- sources --------------------------------------------------------------------------------------------------------
self_dir=""
case "$0" in
  */*) self_dir="$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)" ;;
  install.sh) [ -f ./install.sh ] && self_dir="$PWD" ;;
esac
if [ -n "$self_dir" ] && [ -f "$self_dir/tools/install.sh" ] && [ -f "$self_dir/Cargo.toml" ]; then
  src="$self_dir"
  say "using the clone at $src"
else
  have git || die "git is needed to fetch the sources. macOS: xcode-select --install. Linux: apt install git"
  src="$share/src"
  if [ -d "$src/.git" ]; then
    say "updating sources in $src"
    act git -C "$src" fetch --quiet --depth 1 origin "$ref"
    act git -C "$src" checkout --quiet FETCH_HEAD
  else
    say "fetching $repo ($ref) into $src"
    act mkdir -p "$share"
    act git clone --quiet --depth 1 --branch "$ref" "$repo" "$src"
    act touch "$share/fetched-source"
  fi
fi

# ---- prerequisites --------------------------------------------------------------------------------------------------
missing=""
need() { missing="$missing
  - $1"; }

# C toolchain / Xcode command line tools
if [ "$mac" = 1 ]; then
  if xcode-select -p >/dev/null 2>&1; then say "ok xcode command line tools"; else
    need "Xcode command line tools: run  xcode-select --install  (a dialog opens), then run this script again"
  fi
  if xcrun --find metal >/dev/null 2>&1; then say "ok metal compiler"; else
    warn "no Metal compiler (only needed to build Metal shaders; these tools do not need it)"
  fi
else
  if have cc || have gcc; then say "ok C compiler"; else need "a C compiler: apt install build-essential  (or: dnf groupinstall 'Development Tools')"; fi
fi
have curl || have wget || need "curl (to fetch rustup)"

# Python >= 3.9
pybin=""
for c in python3.13 python3.12 python3.11 python3.10 python3.9 python3; do
  if have "$c" && "$c" -c 'import sys, venv; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then pybin="$(command -v "$c")"; break; fi
done
if [ -n "$pybin" ]; then say "ok python $("$pybin" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])') at $pybin"; else
  if [ "$mac" = 1 ]; then need "Python >= 3.9 with venv: xcode-select --install (ships 3.9) or  brew install python@3.12"
  else need "Python >= 3.9 with venv: apt install python3 python3-venv  (or: dnf install python3)"; fi
fi

# zstd
if have zstd; then say "ok zstd"; else
  if [ "$mac" = 1 ] && have brew && ask "install zstd with Homebrew?"; then act brew install zstd
  elif [ "$mac" = 1 ]; then need "zstd: brew install zstd  (Homebrew: https://brew.sh)"
  else need "zstd: apt install zstd  (or: dnf install zstd)"; fi
fi

# Rust >= the workspace rust-version
msrv="1.85"
[ -f "$src/Cargo.toml" ] && msrv="$(sed -n 's/^rust-version *= *"\([0-9.]*\)".*/\1/p' "$src/Cargo.toml" | head -n1)"
rust_ok=0
if have cargo && have rustc; then
  rv="$(rustc --version | sed -n 's/^rustc \([0-9.]*\).*/\1/p')"
  if version_ge "$rv" "$msrv"; then say "ok rust $rv (needs >= $msrv)"; rust_ok=1; else warn "rust $rv is older than $msrv"; fi
fi
if [ "$rust_ok" = 0 ]; then
  if have rustup; then
    if ask "update the Rust toolchain with rustup ($toolchain)?"; then act rustup toolchain install "$toolchain" --profile minimal; act rustup default "$toolchain"; rust_ok=1
    else need "Rust >= $msrv: rustup update $toolchain"; fi
  elif ask "install Rust $toolchain with rustup (into ~/.cargo and ~/.rustup, no sudo)?"; then
    if [ "$dry" = 1 ]; then say "would run: curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain $toolchain"
    else
      curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain "$toolchain" || die "rustup failed"
      # shellcheck disable=SC1091
      cenv="${CARGO_HOME:-$HOME/.cargo}/env"
      [ -f "$cenv" ] && . "$cenv"
    fi
    rust_ok=1
  else
    need "Rust >= $msrv: curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal   (or re-run with --yes)"
  fi
fi

if [ -n "$missing" ]; then
  if [ "$dry" = 1 ]; then say "DRY RUN: these would block a real install:$missing"
  else printf 'install: cannot continue, missing:%s\n' "$missing" >&2; exit 1; fi
fi

# ---- private venv ---------------------------------------------------------------------------------------------------
req="$src/tools/requirements.txt"
sum=0; [ -f "$req" ] && sum="$(cksum < "$req" | cut -d' ' -f1)"
vpy="$venv/bin/python"
if [ -x "$vpy" ] && [ "$(cat "$venv/.requirements-sum" 2>/dev/null || true)" = "$sum" ] && "$vpy" -c 'import numpy' 2>/dev/null; then
  say "ok venv $venv (requirements unchanged)"
else
  say "creating the private venv $venv"
  act mkdir -p "$share"
  act "${pybin:-python3}" -m venv "$venv"
  act "$vpy" -m pip install --quiet --disable-pip-version-check -r "$req"
  [ "$dry" = 1 ] || echo "$sum" > "$venv/.requirements-sum"
fi

# ---- Rust commands --------------------------------------------------------------------------------------------------
head_id="$(git -C "$src" rev-parse HEAD 2>/dev/null || echo nogit)"
rver="$(rustc --version 2>/dev/null || echo none)"
# A dirty tree (local edits, untracked files) must rebuild: the stamp carries a hash of the uncommitted changes.
dirty="$( { git -C "$src" diff HEAD -- crates Cargo.toml Cargo.lock 2>/dev/null
            git -C "$src" ls-files --others --exclude-standard -- crates 2>/dev/null | while IFS= read -r f; do echo "$f"; cat "$src/$f" 2>/dev/null; done
          } | cksum | cut -d' ' -f1)"
stamp="$head_id dirty=$dirty $rver"
if [ -x "$prefix/bin/ringtrace-collect" ] && [ -x "$prefix/bin/cachekey-gate" ] && [ "$(cat "$share/installed-stamp" 2>/dev/null || true)" = "$stamp" ]; then
  say "ok rust commands (same sources and compiler as the last install)"
else
  say "building and installing the Rust commands (cargo install, a few minutes the first time)"
  if act cargo install --locked --path "$src/crates/ringtrace-tools" --root "$prefix" --quiet &&
     act cargo install --locked --path "$src/crates/cachekey-tools" --root "$prefix" --quiet; then
    [ "$dry" = 1 ] || echo "$stamp" > "$share/installed-stamp"
  else
    if [ "$mac" = 1 ]; then die "cargo install failed"; else warn "cargo install failed on Linux (platform support is not yet verified); the Python and bash tools are still installed"; fi
  fi
fi

# ---- tools ----------------------------------------------------------------------------------------------------------
say "installing the bash and Python tools into $prefix/bin"
if [ "$dry" = 1 ]; then act bash "$src/tools/install.sh" --prefix "$prefix" --python "$vpy" --dry-run
else
  act bash "$src/tools/install.sh" --prefix "$prefix" --python "$vpy" >/dev/null
  printf '%s\n' "$src" > "$share/source-path"
  printf 'prefix=%s\nsource=%s\nvenv=%s\nrev=%s\n' "$prefix" "$src" "$venv" "$head_id" > "$share/install.env"
fi

# ---- default config -------------------------------------------------------------------------------------------------
mhome="${MPK_HOME:-$HOME/.metalportkit}"
if [ -n "${MPK_CONFIG:-}" ] || [ -f "$mhome/metalportkit.toml" ]; then say "ok config exists, left alone"
else
  say "writing the default config $mhome/metalportkit.toml"
  act mkdir -p "$mhome"
  act cp "$src/tools/metalportkit/metalportkit.default.toml" "$mhome/metalportkit.toml"
fi

# ---- doctor and selftests -------------------------------------------------------------------------------------------
if [ "$dry" = 1 ]; then say "would run: metalportkit doctor --prefix $prefix; tools/selftest.sh"; say "DRY RUN finished: nothing was changed"; exit 0; fi
PATH="$prefix/bin:$venv/bin:$PATH"; export PATH
say "metalportkit doctor"
"$venv/bin/python" "$src/tools/metalportkit/bin/metalportkit" doctor --prefix "$prefix" ||
  die "doctor reports a FAIL: the install is not usable; fix the lines above and run the installer again"
if [ "$selftest" = 1 ]; then
  say "selftests"
  bash "$src/tools/selftest.sh" || die "tools selftest failed"
  [ -x "$prefix/bin/ringtrace-collect" ] && { ringtrace-collect --help >/dev/null 2>&1 || ringtrace-collect -h >/dev/null 2>&1 || warn "ringtrace-collect did not start"; }
fi
say "done. Add to your shell profile if $prefix/bin is not on PATH:  export PATH=\"$prefix/bin:\$PATH\""
