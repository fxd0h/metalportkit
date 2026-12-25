# Working with REA and revfacts

**Requires REA.** This guide describes how to use REA, a third-party reverse-engineering tool server, together with revfacts. REA is not part of revfacts and is not included in it: install it from its own project (see "Dependencies" in the README). revfacts works without REA (add, query and TSV import by hand); only the steps marked *REA* below need it.

The examples use a made-up toy program (`tests/toy/toy.c`: a checksum, a small function `add_scaled`, one string) and nothing else.

## The loop

1. **Ask the database first.** `revfacts q add_scaled`, `revfacts q --at 0x101191`. A symbol, a fact or a negative may already answer it. Cheapest step; skipping it is how the same question gets analysed twice.
2. **Write the question down.** `revfacts queue add "what does add_scaled do with its second argument?"`. Questions wait in the queue until a batch is sent.
3. **Send questions in batches of three or four per agent (REA).** One agent opening the binary once and answering four questions costs much less than four agents each opening it. More than about four questions per agent and answers get shallow; fewer and you pay the open cost for little.
4. **Store every finding, including the empty ones.** An empty search is information: it saves the next person from searching the same thing. Section "What to store" below.
5. **Verify before calling it proven.** A fact starts as `H` (hypothesis). It becomes `F` after two independent reads: different tool calls that do not share a path, for example the decompiled function and the raw bytes plus the call sites. `revfacts promote` refuses with fewer than two.
6. **Close the question.** `revfacts queue answer 1 <fact-id>`. The answer is a fact id, not prose.
7. **Let the fix cite the fact.** In a commit or a ticket write the fact id and its status. If the fact is `H`, say so in the change, and say what would show it wrong.

## What to store

| Finding | Where | Status |
|---|---|---|
| A name or kind seen in the program (a function, a string) | `symbol` | `F` if a tool observed it, `H` if you inferred the role |
| A statement about behaviour ("`add_scaled` returns `a + 3*b`") | `fact`, with an address range | `H` until two independent reads agree |
| "I searched X in Y and found nothing" | `negative`, with scope and what the search cannot see | not a status: it is a record of a search |
| How you know | `provenance`: tool, the call, address range, session or evidence id, date, confidence `F`/`H` | |

A negative must say **what the search could not see**. A string search over defined strings does not show the text is absent: it may be packed or built at run time. The importer copies the tool's own statement of that limit into the `coverage` column.

## Importing from REA *(REA)*

REA keeps what it has seen as Evidence and can write it out with its `export_evidence_bundle` tool. revfacts reads that file:

```sh
revfacts init toy.revfacts.sqlite --binary ./toy        # the binary id is its sha256 plus its name
revfacts --db toy.revfacts.sqlite import-rea toy-bundle.json
# {"records_total": 6, "records_for_binary": 6, "symbols": 2, "negatives": 1, "skipped": {"health": 2}}
```

- Only records of **this database's binary** are read. A bundle holding several targets cannot mix them.
- A search that found something becomes symbols (`search_procedures` gives kind `fn`, `search_strings` gives kind `string`), status `F` because a tool observed them. A search that found nothing becomes a negative.
- Every row points to a provenance row with the tool, the parameters, REA's evidence id and the provider and version.
- Other operations (pseudo-code, cross-references, bytes) are counted and skipped on purpose: they are material for a human or an agent to turn into **facts**, with an address and a statement. Importing them as rows would fill the database with unreviewed text.
- Importing the same file twice changes nothing.

## Names and facts back into the project

`revfacts sync-rea` goes the other way: names, facts with an address (as comments) and bookmarks go into a saved reverse-engineering project, so
that the next session sees them. Without a config it only prints the plan. It writes what is missing and never replaces a name that somebody
else gave; `--dry-run` shows the changes first. Config and backends: [tools/revfacts/README.md](../../tools/revfacts/README.md).

```sh
revfacts --db toy.revfacts.sqlite sync-rea                                  # the plan, as JSON
revfacts --db toy.revfacts.sqlite sync-rea --config sync.json --dry-run     # what the ghidra-headless backend would change
```

## Running the heavy analysis elsewhere

Decompiling a large program needs a lot of memory and time. Keep REA on a separate machine with enough RAM (any x86 or ARM Linux or macOS box will do) and reach it over ssh; the MCP client just sees a command:

```json
{ "mcpServers": { "rea-remote": {
    "command": "/usr/bin/ssh",
    "args": ["-o", "BatchMode=yes", "-o", "ServerAliveInterval=30", "analysis-host", "/opt/tools/rea-mcp.sh"] } } }
```

where `rea-mcp.sh` on the remote box sets its environment and ends with `exec npx -y rea-agents@<version> mcp`. Use a pinned version. The bundle is written on the remote box; copy it back with `scp` and import it locally. `import-rea` looks for REA on this
machine first (`revfacts rea-check` shows what it finds) and ends with exit 4 without it: with only the remote one, add `--assume-rea`. The database lives next to the notes, not on the analysis box.

## Mistakes and the rule each one leaves

- **One REA session is one open binary, for everyone connected to it.** Two investigations sharing one server instance replace each other's open target. Give each target its own server instance (or its own box) and say in the brief which one it may touch.
- **Do not list every name in a huge binary.** Whole-binary name listings of a program with millions of symbols exceed any result budget and stall the session. Search by pattern, by address range, or from a known address (callers, callees, cross-references).
- **An empty result is not proof of absence.** Store it as a negative with its coverage, and do not write "does not exist" in a fact unless two different searches agree.
- **Questions embedded in a result are not tracked for you.** Put them in the queue yourself.
- **A fact without an address range cannot be found by address.** Give it one even if rough.

## A worked session on the toy program

```sh
revfacts init toy.revfacts.sqlite --binary ./toy
revfacts --db toy.revfacts.sqlite queue add "is there a licence check string?"
# REA: search_strings "licence" -> nothing
revfacts --db toy.revfacts.sqlite add negative "search_strings literal: licence" --tool rea:search_strings --coverage "only strings Ghidra defined"
revfacts --db toy.revfacts.sqlite add fact "add_scaled returns a + 3*b" --scope math --addr 0x101191+24 --tool rea:procedure_pseudo_code
# second, independent read: the disassembly of the same function
revfacts --db toy.revfacts.sqlite evidence <id> --tool rea:procedure_assembly --call "0x101191"
revfacts --db toy.revfacts.sqlite evidence <id> --tool rea:procedure_pseudo_code --call "0x101191"
revfacts --db toy.revfacts.sqlite promote <id>
revfacts --db toy.revfacts.sqlite q --at 0x1011a0
```
