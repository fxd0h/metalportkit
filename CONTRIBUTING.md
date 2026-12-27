# Contributing

Issues and pull requests are welcome.

- Keep every piece generic: no game, title or product names, no private paths or hostnames, no data from any
  commercial program (shader bytes, captures, decompiled code). Examples use neutral names.
- Settings variables use the `MPK_` prefix (or the component's own prefix); nothing reads a project-specific prefix.
- Before sending a change run what the README lists under "Build and test":
  `cargo test --workspace --release`, `bash tools/runkit/test/selftest.sh`, `bash tools/labfarm/test/selftest.sh`, `bash tools/selftest.sh`, and
  `tools/arch-check/arch-check` for the rules of ARCHITECTURE.md. `tools/doc-check/doc-check` (part of `tools/selftest.sh`) finds names in the documents
  that the code no longer has, and a version that is not the same everywhere.
- A guard counts when it was seen to stop the real fault it exists for. Each command that can refuse or stop, and each adapter key of
  `runkit-experiment`, has a row in `tools/guard-check/guards.tsv` with a proof that CI runs; `tools/guard-check/guard-check` is red without it. Attack the
  promise, not the code: the harder fault beside the tested one (watcher killed, SIGTERM ignored, clock set back, empty or unreadable input).
- Tools fail closed: a check that cannot run says so (exit code, `VOID`, "not checkable"); it never reports a pass.
- Commit messages say what changed and why, in plain language.
- By contributing you agree your work is licensed under MIT, like the rest of the repository.
