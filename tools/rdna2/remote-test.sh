#!/bin/sh
# Syncs the tree to a remote Linux machine that has cargo (and llvm-mc for regenerating fixtures) and
# runs cargo there. Usage: RDNA2_REMOTE=user@host tools/remote-test.sh [cargo args, default: test --release]
: "${RDNA2_REMOTE:?set RDNA2_REMOTE=user@host}"
rsync -a --delete --exclude target --exclude .git --exclude scratch "$(dirname "$0")/../" "$RDNA2_REMOTE":rdna2-work/src/
ssh "$RDNA2_REMOTE" "cd rdna2-work/src && PATH=\$HOME/.cargo/bin:\$PATH CARGO_TARGET_DIR=\$HOME/rdna2-work/target nice -n 19 cargo ${*:-test --release} 2>&1 | tail -${TAIL:-80}"
