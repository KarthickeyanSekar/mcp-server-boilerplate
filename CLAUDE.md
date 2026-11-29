# CLAUDE.md

Rules for Claude Code working in this repo. Read-only product catalog MCP server (Python 3.11+, stateless Streamable HTTP). Human-facing detail lives in [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/](docs/); this file is the short version.

## Commands
- Install: `.venv/bin/pip install --require-hashes -r requirements-dev.lock.txt && .venv/bin/pip install --no-deps -e .`
- Test: `.venv/bin/pytest -q` (must pass before any commit)
- Lint: `.venv/bin/ruff check .` (must pass; CI runs it). `ruff check --fix` for safe autofixes
- Evals (free, offline): `.venv/bin/python evals/run_evals.py --dry-run` and `--dry-run --suite redis`
- Run: `.venv/bin/mcp-server` → `http://127.0.0.1:8000/mcp`; health at `/healthz`
- Image: `docker build .`

Never run the paid evals (without `--dry-run`) unless asked; they call the Anthropic API and cost money.

## Architecture (enforced by `tests/test_architecture.py`)
`src/mcp_server/` is layered: `domain` → `application` → `infrastructure` / `interface`, wired in `bootstrap.py`.
- `domain`: pure models, ports, errors. No frameworks (`mcp`, `starlette`, `pydantic`, `redis`, `prometheus_client`, `opentelemetry`) and no outer layers.
- `application`: services; depends on domain ports only. No `redis`, `mcp`, metrics or tracing imports.
- `infrastructure`: adapters (Redis, rate limiting, observability). Never imports `application`, `interface` or `mcp`.
- `interface`: MCP tools, prompts, resources, HTTP middleware. Never imports `redis` or `bootstrap`.
Put new code in the innermost layer that can hold it. Don't loosen `FORBIDDEN` in the test to make an import work.

## Coding standards
- **Formatting**: 4-space indent, LF, UTF-8, final newline ([.editorconfig](.editorconfig)). Keep lines under ~120 characters. Lint rules are in `[tool.ruff]` in `pyproject.toml` (E, W, F, I, UP, B, SIM). `ruff format` is not enforced: match the surrounding code and don't reformat files you didn't change.
- **Module header**: every module starts with a one-line docstring saying what it is and which layer rules apply, then `from __future__ import annotations` in modules that use annotations.
- **Types**: annotate every function signature and return. Use modern syntax (`str | None`, `list[Product]`), not `Optional`/`List`.
- **Data**: domain entities and value objects are `@dataclass(frozen=True)`. Pydantic is allowed only outside `domain`.
- **Ports and adapters**: define interfaces in `domain/ports.py`; implement them in `infrastructure`; inject them through `bootstrap.py`. No module-level globals holding clients or connections.
- **Errors**: raise subclasses of `DomainError` (in `domain/errors.py`) for failures the caller can fix, with a message that says what to do next (e.g. "Use redis_scan_keys to find existing keys."). Retryable infrastructure failures raise `DownstreamUnavailable`. The interface layer maps errors to MCP tool errors; never let raw exceptions or stack traces reach a client. Don't use bare `except:`; catch specific exceptions.
- **Logging**: use a module-level `log = logging.getLogger("mcp_server.<area>")` (e.g. `mcp_server.tools`); never `print`. Log with a short constant message and structured fields in `extra={...}` (e.g. `log.warning("agent loop detected", extra={"client": key, "tool": tool})`). No secrets, tokens or full payloads in logs.
- **Async**: tool handlers and I/O are async. Don't call blocking I/O inside async code; wrap downstream calls with the timeout, retry and circuit-breaker helpers in `infrastructure/resilience.py`.
- **Config**: read settings only in `config.py` (`MCP_*` env vars) and pass values in; don't call `os.environ` elsewhere (the standard `OTEL_*` variables read by `infrastructure/observability.py` are the one exception).
- **Tools**: tool names are `snake_case` verbs (`get_product`, `find_products`); descriptions say when to use the tool and when not to; outputs are small, bounded and paginated.
- **Naming**: `snake_case` functions and modules, `PascalCase` classes, `UPPER_CASE` constants, `_leading_underscore` for module-private helpers.
- **Comments**: explain why, not what. Reference the threat ID (e.g. `threat T10`) when code exists for a security reason.
- **Tests**: add or update tests with every behaviour change, in the `tests/test_<layer or feature>.py` file that matches. Use `fakeredis` for Redis, never a real server or network. Tests must run offline and quickly.

## Rules
- **Write tools follow decision 0012.** Only the Redis write tools exist; any new write tool needs auth (a write scope), an allow-list, the two-step dry run + signed confirmation, idempotent retries (nginx retries POSTs, decision 0009) and an audit line. Never add multi-key, pattern or generic exec tools.
- **New tool** needs: a row in [docs/tool-catalog.md](docs/tool-catalog.md), a contract test, eval cases (including a "no tool should be called" case) and a per-tool rate limit.
- **Breaking changes**: removing, renaming or narrowing a tool name, argument or output field is a major version bump with a **Breaking** changelog section ([docs/versioning.md](docs/versioning.md)).
- **Tool descriptions and prompt wording** change model behaviour: flag that the paid evals should be rerun before release.
- **New setting**: add it to `config.py`, `.env.example` and the README configuration table.
- **Dependencies**: change `pyproject.toml`, then regenerate both hashed lock files (`requirements.lock.txt`, `requirements-dev.lock.txt`) per [docs/runbook.md](docs/runbook.md#update-dependencies-lock-files). Never hand-edit the lock files or install without `--require-hashes`.
- **Security**: read [docs/threat-model.md](docs/threat-model.md) before touching auth, rate limits, host/origin checks, Redis access or logging. Never log secrets or full request payloads ([docs/data-handling.md](docs/data-handling.md)). Never commit `.env`.
- **Significant design choices** get a short record in `docs/decisions/`.
- Every user-visible change gets an entry under **Unreleased** in [CHANGELOG.md](CHANGELOG.md).
- **On each release**, update the release docs together, following the checklist in [docs/versioning.md](docs/versioning.md#release-checklist):
  - Bump `version` in `pyproject.toml` (semver per the versioning table) and the **Version** line in `README.md`.
  - Release notes: move **Unreleased** in `CHANGELOG.md` into `## [x.y.z] - YYYY-MM-DD` with a one-line summary; keep an empty **Unreleased**.
  - Roadmap: add the release to the **Releases** table in [docs/mcp-server-roadmap.md](docs/mcp-server-roadmap.md) in version order; update its **Status** line and checkboxes.
  - Specs and `docs/tool-catalog.md`: update status and release tables for what shipped.

## Git and GitHub
- `main` is protected: work on a branch and open a pull request; `test` and `image` checks must pass and the branch must be up to date.
- Don't push to `main` directly, force-push, or merge a pull request unless the user asks.
- Keep commits focused; match the existing short imperative commit style.
