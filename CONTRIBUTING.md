# Contributing

## Set up
```bash
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements-dev.lock.txt
.venv/bin/pip install --no-deps -e .
cp .env.example .env
.venv/bin/pytest -q
```

## Before you open a pull request
- [ ] `ruff check .` passes
- [ ] `pytest -q` passes, including `test_architecture` (layer rules) and the tool contract tests
- [ ] Changed a tool on purpose? Run `python -m tests.update_tool_snapshots` and commit `tests/snapshots/` ([decision 0015](docs/decisions/0015-tool-schema-snapshot.md)). A description-only change passes with a warning: rerun the paid evals before release
- [ ] `python evals/run_evals.py --dry-run` and `--dry-run --suite redis` pass (free, offline)
- [ ] Changed `pyproject.toml` dependencies? Regenerate the lock files ([runbook](docs/runbook.md#update-dependencies-lock-files))
- [ ] `CHANGELOG.md` has an entry under **Unreleased**

## Rules that matter here
| Change | What's required |
|---|---|
| Tool name, argument or output field removed, renamed or narrowed | **Breaking**: major bump, changelog **Breaking** section ([versioning](docs/versioning.md)) |
| New tool | Row in [tool-catalog.md](docs/tool-catalog.md), contract test, eval cases including a "no tool" case, per-tool rate limit |
| Tool description or prompt wording | Rerun the paid evals before release; wording changes model behaviour |
| Any write tool | Not allowed before authentication (Phase 4) |
| New setting | Add it to `config.py`, `.env.example` and the README configuration table |
| Significant design choice | Short decision record in `docs/decisions/` |

Code follows the layered architecture in [architecture.md](docs/architecture.md): domain → application → infrastructure/interface, enforced by `tests/test_architecture.py`.
