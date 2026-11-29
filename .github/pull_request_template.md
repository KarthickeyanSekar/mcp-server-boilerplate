## What and why

## Checklist
- [ ] Tests pass (`pytest -q`), including architecture and tool contract tests
- [ ] Eval sets still valid (`python evals/run_evals.py --dry-run`, plus `--suite redis`)
- [ ] `CHANGELOG.md` updated under **Unreleased**
- [ ] Tool surface changed? [tool-catalog.md](../docs/tool-catalog.md) updated; breaking changes marked
- [ ] New setting? `config.py`, `.env.example` and README table updated
- [ ] Dependencies changed? Lock files regenerated
- [ ] Threat model reviewed if exposure, data access or a tool changed
