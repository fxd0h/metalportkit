# Importing a finished repo into metalportkit

Keep the history. Work in a clone, never in the original. `git-filter-repo` is needed (`brew install git-filter-repo`).

Targets: a Rust library goes to `crates/<name>` (workspace members are `crates/*`, so it is picked up with no
edit); a bash or Python tool goes to `tools/<name>`; notes and SVGs go to `docs/<name>/`.

```sh
W=~/work/monorepo; M=~/Documents/github/fxd0h-libs/metalportkit
cd $W && git clone ~/Documents/github/fxd0h-libs/<name> <name>-imp && cd <name>-imp
# the repo must have its work committed first (a clone only gets commits)
git filter-repo --mailmap ../mailmap.txt \
  --path Cargo.toml --path src --path tests --path examples --path include --path README.md \
  --to-subdirectory-filter crates/<name>
# docs: add  --path docs  and  --path-rename crates/<name>/docs/:docs/<name>/  (or filter docs in a second pass)
cd $M && git remote add imp $W/<name>-imp && git fetch imp
git merge --allow-unrelated-histories -m "Import <name> with history" imp/main && git remote remove imp
```

`mailmap.txt` maps every author line to the repository author (see `git config user.name` and `user.email` in this repo).

After the merge, fix the crate manifest:

1. Replace `license`, `repository`, `authors`, `version`, `edition`, `rust-version`, `publish` with `.workspace = true`.
2. Keep `description`, `keywords` (at most 5), `categories`, add `readme = "README.md"`.
3. Path dependencies on other crates need `version = "..."` as well (crates.io rule).
4. Delete the crate's own `Cargo.lock`, `LICENSE` and `.gitignore` (the root ones apply). For a crate with several
   members (rdna2-oracle), copy the members into `crates/` and drop the old workspace manifest.
5. Fix relative links in the README (`docs/x.svg` becomes `../../docs/<name>/x.svg`) and the table in the root README.
6. `cargo build --workspace --release && cargo test --workspace --release`, then the string check:
   `git grep -n -i -E '<private words>'` must print nothing.

After the merge also: add a row to `tools/arch-check/layers.tsv` (and `edges.tsv` for a same-layer edge), and run
`python3 tools/arch-check/arch-check` until it exits 0.

Status: imported ringtrace, runkit, probejack, framediff, metalbits, rdna2-oracle, inputtape, siltune, macpad (as
`inputtape-macos`), revfacts, agent-ops-playbook (as `docs/agent-ops/`), mtl4-archive-notes (docs plus `repro/` as `examples/mtl4-archive-repro/`).
