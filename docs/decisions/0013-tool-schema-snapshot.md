# 0013: Gate the tool surface with a schema snapshot

**Status:** Accepted · 2026-11-29

## Context
The tool surface (names, input schemas, output schemas, annotations and descriptions from `tools/list`) is the server's public API. [versioning.md](../versioning.md) says removing or narrowing any part of it is a major version bump, and CLAUDE.md says description changes need the paid evals rerun. Nothing enforced either rule: `test_tools_list_contract` checks tool names and a few properties, so a renamed argument, a tighter `maxLength` or a dropped output field could pass CI.

We considered running MCP Inspector's CLI against a live server in CI. It would test the real HTTP stack, but it adds Node and a slower, flakier job, and it still doesn't say whether a change is breaking.

## Decision
- `tests/snapshots/` holds the normalised `tools/list` output for three configurations: default (`tools.json`), with the read-only Redis tools (`tools_redis.json`), and with Redis writes, as an authenticated client with `redis:write` sees them (`tools_redis_readwrite.json`, [decision 0012](0012-guarded-redis-writes.md)). Any `MCP_*` variables in the developer's shell are cleared first, so they can't leak into a snapshot. Normalising sorts keys and drops the `title` keys pydantic generates, so SDK serialisation noise doesn't show up as a diff. Each snapshot records the `mcp` version it was made with.
- `tests/test_tool_schema_snapshot.py` compares the live surface with the snapshot and sorts each difference into one of three outcomes:

| Difference | Outcome |
|---|---|
| Tool removed or renamed; argument removed, newly required or narrowed (`type`, `enum`, length, range, `pattern`); output field removed, no longer required or widened; `readOnlyHint` lost or `destructiveHint` set | **Fail**: major bump and a **Breaking** changelog section |
| Anything else that isn't a description: a new tool, a new optional argument, widening, defaults, changes it can't classify | **Fail** until the snapshot is regenerated, so every change gets reviewed |
| Only tool or field descriptions | **Pass with a warning**: rerun the paid evals before release |

- `python -m tests.update_tool_snapshots` regenerates the snapshots. It lives under `tests/` because it is test tooling, not part of the server.

## Consequences
- Every intended tool change comes with a snapshot diff in the PR, which reviewers can read directly.
- Description edits don't block a merge. They do warn on every `pytest` run until the snapshot is regenerated, and the release checklist asks for no warning or a fresh eval run.
- The classifier uses heuristics. Unrecognised keyword changes and changes to the number of `anyOf` variants are reported as "review by hand" rather than guessed.
- Prompts and resources aren't covered yet. Their contract is smaller, and decision 0008 already treats prompt wording as reviewable.
- An `mcp` SDK upgrade may change serialisation. The failure message points this out when the snapshot's recorded version differs.
