"""Real API run of `factcheck evals run` on one seeded item, per step (spec 0006, AC-21).

Opt in: `uv run pytest -m live`.

Run from the repo root, so `.env` and `evals/datasets` are found. Records go to a temp folder, never `evals/runs`.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factcheck.cli import app
from factcheck.config import Settings, get_settings

pytestmark = pytest.mark.live

ROOT = Path(__file__).parents[2]
ITEM = "marie-curie"


@pytest.mark.parametrize("step", ["extract", "verify"])
def test_one_item_writes_a_record_with_scores_in_range(
    step: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if Settings().openai_api_key is None:
        pytest.fail("OPENAI_API_KEY is not set (environment or .env); the live test needs it")
    monkeypatch.setenv("FACTCHECK_EVALS__DATASETS_DIR", str(ROOT / "evals" / "datasets"))
    monkeypatch.setenv("FACTCHECK_EVALS__RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("FACTCHECK_EVALS__BASELINES_DIR", str(tmp_path / "baselines"))
    get_settings.cache_clear()

    result = CliRunner().invoke(app, ["evals", "run", "--set", "seeded", "--step", step, "--item", ITEM, "--json"])
    assert result.exit_code == 0, result.output
    (run,) = json.loads(result.stdout)
    record: dict[str, Any] = json.loads(Path(run["record_path"]).read_text())
    assert record["items"][0]["item_id"] == ITEM
    assert record["filtered"] is True
    scores: dict[str, Any] = record["extraction" if step == "extract" else "verification"]
    assert scores["items"] == 1
    ratios: list[dict[str, Any]] = [v for v in scores.values() if isinstance(v, dict) and "den" in v]
    assert ratios
    for ratio in ratios:
        assert ratio["value"] is None or 0 <= ratio["value"] <= 1
    if step == "extract":
        judge = record["items"][0]["judge"]
        assert judge is not None
        assert judge["attempts"] in (1, 2)
        print(f"\nrecall {scores['recall']} precision {scores['precision']}")
    else:
        print(f"\naccuracy {scores['accuracy']}")
