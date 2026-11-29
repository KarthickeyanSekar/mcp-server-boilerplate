"""Regenerate tests/snapshots/*.json from the current tool surface (decision 0015).

Run: .venv/bin/python -m tests.update_tool_snapshots
Then review the diff, update CHANGELOG.md and, if descriptions changed, rerun the paid evals before release.
"""

from __future__ import annotations

import pytest

from tests.tool_surface import capture, save, surfaces


def main() -> None:
    for name, env in surfaces().items():
        with pytest.MonkeyPatch.context() as mp:
            save(name, capture(env, mp))
            print(f"wrote tests/snapshots/{name}.json")  # noqa: T201 - CLI output, not logging


if __name__ == "__main__":
    main()
