# revfacts

A findings database for reverse engineering. One sqlite file per target binary holds what you learned about it: **symbols** (names, kinds), **facts** (statements about behaviour, each a hypothesis `H` or proven `F`), **negatives** (searched X, here, found nothing, and what that search cannot see) and **provenance** (tool, call, address range, session, date, confidence) for every row. Python standard library only; a small CLI and a Python API.

![A question is looked up in the database first, then goes to the analysis tool; every answer, empty ones included, is stored with its provenance; a fact is promoted after two independent reads](../../docs/revfacts/mechanism.svg)

Why it exists: reverse-engineering work is repeated work. The same question is analysed again because nobody wrote down that the answer was "nothing there", and a guess written as a fact gets built on. revfacts makes the empty answer a first-class row, keeps the evidence behind each row, and refuses to call a fact proven on one read.

Status 0.1. Tested on macOS with Python 3.15; needs 3.9 or later.

## Use

```sh
revfacts init toy.revfacts.sqlite --binary ./toy          # binary id = file name + sha256
export MPK_REVFACTS_DB=toy.revfacts.sqlite

revfacts add symbol 0x1191 add_scaled --role "returns a + 3*b"
revfacts add fact "add_scaled returns a + 3*b" --scope math --addr 0x1191+24 --tool by-hand --call "read pseudo-code"   # prints the fact id
revfacts evidence <id> --tool by-hand --call "read disassembly"                # a second, independent read
revfacts promote <id>                                                          # H to F; refuses with fewer than 2 independent reads
revfacts add negative "string licence" --coverage "defined strings only"

revfacts q add_scaled            # symbols, facts, negatives and questions that mention it
revfacts q --at 0x1195           # everything that covers this address
revfacts why <id>                # the provenance of a fact
revfacts queue add "what is the table at 0x3000?"      # questions waiting for a batch; `queue answer N <fact-id>` closes one
revfacts import-tsv symbols names.tsv ; revfacts export-tsv facts
```

`examples/toy-session.sh` runs a complete session on a toy program. Addresses are hex with `0x`, or decimal; ranges are `A-B` (inclusive), `A..B` or `A+LEN`. The database stores them as integers and does not interpret them: virtual address, file offset or anything else, as long as you use one convention per database.

### TSV formats (header line names the columns)

- symbols: `address`, `name`, and optionally `kind`, `role`, `status`
- facts: `statement`, optionally `scope`, `status`, `addr`
- negatives: `searched`, optionally `scope`, `addr`, `coverage`

Imports are idempotent: importing the same file again writes nothing.

### Was this tried, and does it still hold
```sh
revfacts tried half size shadows --notes ~/notes          # facts, negatives, and per note the LAST line that holds every word; exit 1 = nothing found
revfacts withdraw 12ab34cd56ef --why "a build ran beside it" --by 98fe76dc54ba
```
A withdrawn fact stays readable, but every search shows why it was withdrawn and the fact that holds now, at the end of a chain of corrections. `MPK_REVFACTS_NOTES`
(folders or files separated by `:`) is read each time. Notes are searched by words: another word for the same thing is not found.

## Dependencies

revfacts needs nothing beyond Python. **Adding, querying and TSV import work standalone.** One part needs an external tool:

**REA** (optional, third party): a reverse-engineering MCP server that drives Ghidra and other engines. The `import-rea` command and the workflow in [docs/revfacts/rea-workflow.md](../../docs/revfacts/rea-workflow.md) use it. REA is not part of revfacts and no REA code is included here.
- Where to get it: the project is at <https://github.com/morluto/rea>; it is published on npm as `rea-agents` and installed with `npx -y rea-agents@<version> setup --client <your client> --yes` (read its own documentation first: setup writes client configuration). REA does not install Ghidra, Java or Node for you.
- Tested with: `rea-agents` 7.0.0 with Ghidra 12.2 (the version written in the evidence records the importer test uses). Evidence format 2. Other versions are untested; the importer refuses a bundle whose `evidence_format` is not 2.
- Connect it as an MCP server in your client, either local (`"command": "npx", "args": ["-y", "rea-agents@7.0.0", "mcp"]`) or on another machine over ssh (`"command": "/usr/bin/ssh", "args": ["-o", "BatchMode=yes", "-o", "ServerAliveInterval=30", "analysis-host", "/opt/tools/rea-mcp.sh"]`, where that script sets the environment and ends with `exec npx -y rea-agents@7.0.0 mcp`). Details and the one-server-per-target rule are in the guide.
- Feature detection: `revfacts rea-check` prints whether REA looks available (exit 0 or 1). It looks for `MPK_REVFACTS_REA=1`, a `rea` command on `PATH`, or an MCP server entry that mentions REA in `~/.claude.json`, `./.mcp.json` or `~/.codex/config.toml`. `revfacts import-rea` runs only when REA is detected. If you exported a bundle on another machine, `--assume-rea` reads the file without the check. Everything else in revfacts never looks for REA.

## Importing from REA

`revfacts import-rea bundle.json` reads the file written by REA's `export_evidence_bundle`: matches of `search_procedures` and `search_strings` become symbols (status `F`: a tool observed them), searches that found nothing become negatives with the tool's own statement of what it cannot see, and every row gets provenance with the evidence id. Records of other binaries in the same bundle are ignored; other operations are counted and skipped (they are material for facts, not facts). Re-importing changes nothing.

## Syncing into a RE project (`sync-rea`)

`revfacts sync-rea` pushes the database into a reverse-engineering project so every session on that project sees it: symbols become **names**, facts with an address become **comments** (`[rf <fact-id>] <first 200 chars>`, appended to the pre-comment, skipped when the tag is already there), and `marks` in the config become **bookmarks**. It is delta-only and idempotent: a second run changes nothing. A name the project already holds, that is neither a tool default (`FUN_`, `DAT_`, ...) nor starts with your prefix, is a **conflict**: it is kept and listed, never overwritten.

**Prefix.** Every pushed name is `<prefix><name>`. The default is `mpk_`; set your own with `--prefix` or `"prefix"` in the config file (for example `"prefix": "game_"`). `"legacy_prefixes": ["old_"]` lists prefixes you are migrating away from: names starting with one are renamed to the new prefix instead of being reported as conflicts.

```sh
revfacts sync-rea                                   # prints the plan as JSON (backend "plan"); nothing is written anywhere
revfacts sync-rea --config sync.json --dry-run      # ghidra-headless backend: reports what it WOULD change
revfacts sync-rea --config sync.json                # applies it
```

`sync.json`: `{"prefix": "game_", "backend": "ghidra-headless", "project_dir": "...", "project": "...", "program": "target.exe", "ghidra_home": "...", "workdir": "rfsync-work", "marks": [["0x1000", "hot loop"]]}`. `--plan FILE` uses a plan JSON written by another producer (same shape: `prefix`, `names`, `comments`, `marks`), which is how a database with a different schema can reuse the backend.

Backends: `plan` (JSON out; `revfacts.sync.delta(plan, current)` computes the delta against a dump of the project, for clients that apply edits themselves, such as REA's MCP `set_addresses_names` / `set_comment`) and `ghidra-headless` (runs `RfSync.java` with `analyzeHeadless` on a saved project; the project must be idle). Note that REA's own Ghidra session is an ephemeral import unless its checkpoint directory is configured: edits made through its MCP are discarded on close, which is why the headless backend writes to the saved project.

## Tests

`python3 -m unittest discover -s tests`: 23 tests. Address parsing; schema and binary id; symbol upsert; fact id stability; promotion refused on one read or on the same read twice; F on creation only with a tool-observed provenance; negatives and address coverage; the question queue; a TSV round trip; the REA importer on a toy bundle (symbols, negative with coverage, provenance, idempotent, other binary ignored, wrong format refused); the CLI end to end, including REA detection by an MCP config entry and the refusal when REA is absent.

The fixture `tests/toy/toy-bundle.json` is a real evidence export of `tests/toy/toy.c` (compiled for x86-64 Linux, sha256 in the test), reduced to the records of that one binary and with the host path replaced. REA itself is **not** needed to run the tests.

## Limits

- `F` means "two independent reads agreed" or "a tool observed it", not "true". Independence is judged by `(tool, call)` being different: a human has to make sure the two reads do not share a flaw.
- Searching is substring matching on text, not full-text search.
- No merge between two databases of the same binary yet (export TSV and import).
- The REA importer reads search results only. Pseudo-code, cross-references and bytes are not imported on purpose.
- No data of any program is shipped: the schema, the tools, the guide and a toy example.

## Licence

MIT. See LICENSE.
