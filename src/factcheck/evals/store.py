"""Run records and baselines on disk (spec 0006). No clock reads: callers pass the times in."""

from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from factcheck.evals.datasets import LockState
from factcheck.evals.scoring import EvalStep, ExtractionScores, ItemRun, StepError, VerificationScores

type SettingValue = str | int | float | None
type SettingsSnapshot = dict[str, dict[str, SettingValue]]
"""Per step (`extract`, `judge`, `verify`), the settings besides prompt and model that change results."""


class RunRecord(BaseModel):
    """Everything one `evals run` on one set produced, written even when incomplete or aborted."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    started_at: datetime
    finished_at: datetime
    dataset_ref: str
    fingerprint: str
    lock_state: LockState
    steps: list[EvalStep]
    item_filter: list[str] | None
    prompts: dict[str, str]
    """Step to prompt ID: the chosen steps, plus `judge` with extract."""
    models: dict[str, str]
    """Step to requested model, same keys as `prompts`."""
    settings: SettingsSnapshot
    k: int | None
    """`votes_k` when verify was chosen."""
    complete: bool
    filtered: bool
    aborted: StepError | None
    tokens_in: int
    tokens_out: int
    items: list[ItemRun]
    """Sorted by `item_id`."""
    extraction: ExtractionScores | None
    verification: VerificationScores | None


def _stamp(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def new_run_id(runs_dir: Path, set_name: str, now: datetime) -> str:
    """`<UTC start YYYYMMDDTHHMMSSZ>-<set>`, with `-2`, `-3`, ... appended while that record file exists."""
    base = f"{_stamp(now)}-{set_name}"
    run_id, n = base, 1
    while (runs_dir / f"{run_id}.json").exists():
        n += 1
        run_id = f"{base}-{n}"
    return run_id


def record_path(record: RunRecord, runs_dir: Path) -> Path:
    return runs_dir / f"{record.run_id}.json"


def write_record(record: RunRecord, runs_dir: Path) -> Path:
    """Write `<runs_dir>/<run_id>.json` (two space indent, trailing newline), creating folders. Raises `OSError`."""
    path = record_path(record, runs_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path
