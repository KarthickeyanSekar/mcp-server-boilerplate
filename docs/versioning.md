# Versioning and Release Policy

The server version (`version` in `pyproject.toml`, the single source) follows [Semantic Versioning](https://semver.org/). Every release gets an entry in [CHANGELOG.md](../CHANGELOG.md).

## What counts as a breaking change
Tool names, input schemas and output shapes are a **public API** for agents.

| Change | Version bump |
|---|---|
| Remove or rename a tool, argument or output field | **Major** |
| Make an optional argument required, narrow an enum, tighten a limit | **Major** |
| Add a tool, an optional argument or an output field | Minor |
| Change a tool description in a way that changes when it is chosen | Minor (and rerun evals) |
| Bug fix, internal refactor, ops change | Patch |

Before 1.0.0, minor versions may contain breaking changes, but they must be listed under **Breaking** in the changelog.

## Version at runtime
The running service reports its version in the MCP `serverInfo` and on `GET /healthz` (`{"status": "ok", "version": "0.11.1", "build": "<sha>"}`).

| Setting | Default | Use |
|---|---|---|
| `MCP_SERVICE_VERSION` | `version` in `pyproject.toml` | Override for release candidates (`0.5.0-rc.1`). Must be semver; the server refuses to start otherwise. |
| `MCP_BUILD_ID` | empty | Git SHA or image digest. Set at build time: `docker build --build-arg MCP_BUILD_ID=$(git rev-parse --short HEAD) .` |

## Deprecation
1. Mark it in the tool description ("Deprecated: use X instead") and in the changelog
2. Keep it working for at least one minor release or 30 days, whichever is longer
3. Remove it in the next major release

## Release checklist
- [ ] All tests pass, including `test_tools_list_contract`, `test_tool_schema_snapshot` and `test_architecture`
- [ ] No `Tool descriptions changed` warning in `pytest -q`, or the paid evals were rerun for this release
- [ ] Version bumped in `pyproject.toml` and the **Version** line in `README.md`
- [ ] `CHANGELOG.md`: move **Unreleased** into a `## [x.y.z] - YYYY-MM-DD` section with a one-line summary and Added / Changed / Fixed / Breaking sections; leave an empty **Unreleased** heading
- [ ] `docs/tool-catalog.md` updated if tools changed
- [ ] Roadmap: new row in the **Releases** table (in version order, linked to the changelog anchor), **Status** line and phase checkboxes updated
- [ ] Specs the release delivers (e.g. `docs/specs/`) have their status and release table updated
- [ ] Load test run for minor and major releases (record results in the runbook)
- [ ] Image tagged with the version: CI adds `:<version>` on the first `main` build after the bump (check the run summary)
