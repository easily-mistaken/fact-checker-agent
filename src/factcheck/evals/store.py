"""Run records and baselines on disk (spec 0006). No clock reads: callers pass the times in."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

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


# Baselines (AC-14, AC-15)

_UNSAFE = re.compile(r"[^A-Za-z0-9.@-]")
_VERSION = re.compile(r"@v([1-9][0-9]*)$")
BASELINE_STEPS: dict[EvalStep, tuple[str, ...]] = {"extract": ("extract", "judge"), "verify": ("verify",)}
"""The settings steps a baseline for each eval step names: extract scores depend on the judge too."""


class BaselineInvalid(Exception):
    """A baseline file is missing, unreadable, or not a valid baseline."""


class _BaselineBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_ref: str
    fingerprint: str
    prompts: dict[str, str]
    models: dict[str, str]
    settings: SettingsSnapshot
    k: int | None
    run_id: str
    saved_on: date


class ExtractBaseline(_BaselineBase):
    step: Literal["extract"] = "extract"
    scores: ExtractionScores


class VerifyBaseline(_BaselineBase):
    step: Literal["verify"] = "verify"
    scores: VerificationScores


type Baseline = Annotated[ExtractBaseline | VerifyBaseline, Field(discriminator="step")]
_BASELINE = TypeAdapter[ExtractBaseline | VerifyBaseline](Baseline)


@dataclass(frozen=True)
class FoundBaseline:
    path: Path
    baseline: ExtractBaseline | VerifyBaseline


def safe_model(model: str) -> str:
    """Every character outside `[A-Za-z0-9.@-]` becomes `-`, so `_`, `__`, and `+` stay free as separators."""
    return _UNSAFE.sub("-", model)


def prompt_version(prompt_id: str) -> int:
    found = _VERSION.search(prompt_id)
    if found is None:
        raise ValueError(f"bad prompt ID {prompt_id!r}")
    return int(found.group(1))


def _part(record_or_baseline: RunRecord | _BaselineBase, name: str) -> str:
    return f"{record_or_baseline.prompts[name]}_{safe_model(record_or_baseline.models[name])}"


def baseline_filename(source: RunRecord | _BaselineBase, step: EvalStep) -> str:
    """`extract__<prompt>_<model>+<judge prompt>_<judge model>.json` or `verify__<prompt>_<model>_k<k>.json`."""
    if step == "extract":
        return f"extract__{_part(source, 'extract')}+{_part(source, 'judge')}.json"
    return f"verify__{_part(source, 'verify')}_k{source.k}.json"


def for_step[V](mapping: dict[str, V], step: EvalStep) -> dict[str, V]:
    return {name: mapping[name] for name in BASELINE_STEPS[step] if name in mapping}


def baseline_of(record: RunRecord, step: EvalStep, saved_on: date) -> ExtractBaseline | VerifyBaseline:
    """The baseline a complete record makes for one step. Raises `ValueError` for an incomplete record."""
    if not record.complete:
        raise ValueError("only a complete run can become a baseline")
    common = {
        "dataset_ref": record.dataset_ref,
        "fingerprint": record.fingerprint,
        "prompts": for_step(record.prompts, step),
        "models": for_step(record.models, step),
        "settings": for_step(record.settings, step),
        "run_id": record.run_id,
        "saved_on": saved_on,
    }
    if step == "extract":
        if record.extraction is None:
            raise ValueError("the record has no extraction scores")
        return ExtractBaseline.model_validate({**common, "k": None, "scores": record.extraction})
    if record.verification is None:
        raise ValueError("the record has no verification scores")
    return VerifyBaseline.model_validate({**common, "k": record.k, "scores": record.verification})


def save_baseline(record: RunRecord, step: EvalStep, baselines_dir: Path, saved_on: date) -> tuple[Path, bool]:
    """Write the step's baseline (sorted keys, two space indent, trailing newline). Returns the path and whether
    a file was replaced. Raises `ValueError` for an incomplete record and `OSError` when the write fails."""
    baseline = baseline_of(record, step, saved_on)
    path = baselines_dir / record.dataset_ref / baseline_filename(record, step)
    replaced = path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(baseline.model_dump(mode="json"), indent=2, sort_keys=True, ensure_ascii=False)
    path.write_text(payload + "\n", encoding="utf-8")
    return path, replaced


def read_baseline(path: Path) -> ExtractBaseline | VerifyBaseline:
    try:
        return _BASELINE.validate_json(path.read_bytes())
    except OSError as exc:
        raise BaselineInvalid(f"cannot read baseline {path}: {exc}") from exc
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        count = exc.error_count()
        problems = f"{count} problem{'' if count == 1 else 's'}"
        raise BaselineInvalid(f"{path} is not a valid baseline ({problems}; first: {where}: {first['msg']})") from exc


def is_exact(record: RunRecord, step: EvalStep, baseline: _BaselineBase) -> bool:
    """Same prompt IDs, models, and (for verify) k as the run."""
    k = record.k if step == "verify" else None
    return (
        baseline.prompts == for_step(record.prompts, step)
        and baseline.models == for_step(record.models, step)
        and baseline.k == k
    )


def find_baseline(record: RunRecord, step: EvalStep, baselines_dir: Path) -> tuple[FoundBaseline | None, list[str]]:
    """Pick the baseline to compare a run's step with, and warn about files that failed to parse.

    Among this step's baselines with the run's fingerprint: the exact match, else the newest main prompt version
    not above the run's, then the latest `saved_on`, then the file name. Never a newer prompt than the run's.
    """
    folder = baselines_dir / record.dataset_ref
    if not folder.is_dir():
        return None, []
    warnings: list[str] = []
    candidates: list[FoundBaseline] = []
    for path in sorted(folder.glob(f"{step}__*.json")):
        try:
            baseline = read_baseline(path)
        except BaselineInvalid as exc:
            warnings.append(f"skipped {exc}")
            continue
        same_data = baseline.dataset_ref == record.dataset_ref and baseline.fingerprint == record.fingerprint
        if baseline.step != step or not same_data:
            continue
        # The shape check allows any `prompts` map; selection needs this step's ID with a version.
        if step not in baseline.prompts:
            warnings.append(f"skipped {path}: no {step} prompt ID in prompts")
            continue
        try:
            prompt_version(baseline.prompts[step])
        except ValueError as exc:
            warnings.append(f"skipped {path}: {exc}")
            continue
        candidates.append(FoundBaseline(path, baseline))
    exact = [c for c in candidates if is_exact(record, step, c.baseline)]
    if exact:
        return exact[0], warnings
    ours = prompt_version(record.prompts[step])
    older = [c for c in candidates if prompt_version(c.baseline.prompts[step]) <= ours]
    older.sort(key=lambda c: (prompt_version(c.baseline.prompts[step]), c.baseline.saved_on), reverse=True)
    return (older[0] if older else None), warnings
