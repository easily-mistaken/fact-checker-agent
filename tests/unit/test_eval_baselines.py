"""Baselines: naming, format, selection, and deltas (spec 0006, AC-14 and AC-15)."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from eval_run_support import full_script, load, two_item_root
from verify_support import make

from factcheck.cli import delta_text
from factcheck.evals.harness import run_eval
from factcheck.evals.scoring import Ratio, deltas
from factcheck.evals.store import (
    BaselineInvalid,
    ExtractBaseline,
    RunRecord,
    VerifyBaseline,
    baseline_filename,
    find_baseline,
    read_baseline,
    safe_model,
    save_baseline,
)
from factcheck.llm.fake import FakeLLMClient

DAY = date(2026, 12, 16)


async def complete_record(root: Path) -> RunRecord:
    record = await run_eval(
        load(two_item_root(root)),
        run_id="20261216T140512Z-seeded",
        started_at=datetime(2026, 12, 16, 14, 5, 12, tzinfo=UTC),
        steps=["extract", "verify"],
        item_ids=None,
        client=FakeLLMClient(full_script()),
        settings=make(),
    )
    assert record.complete
    return record


@pytest.fixture
async def record(tmp_path: Path) -> RunRecord:
    return await complete_record(tmp_path / "data")


def variant(
    record: RunRecord, *, extract: str = "extract@v1", judge_model: str = "gpt-6.2-sol", **update: object
) -> RunRecord:
    prompts = {**record.prompts, "extract": extract}
    models = {**record.models, "judge": judge_model}
    return record.model_copy(update={"prompts": prompts, "models": models, **update})


def test_model_names_are_made_safe_for_file_names() -> None:
    assert safe_model("ft:gpt-4o:org/x_y") == "ft-gpt-4o-org-x-y"
    assert safe_model("gpt-6.2-sol@2026") == "gpt-6.2-sol@2026"


def test_file_names_name_the_prompts_models_and_k(record: RunRecord) -> None:
    assert baseline_filename(record, "extract") == "extract__extract@v1_gpt-6.2-sol+judge@v1_gpt-6.2-sol.json"
    assert baseline_filename(record, "verify") == "verify__verify@v1_gpt-6-luna_k3.json"


def test_save_writes_sorted_json_and_reports_a_replace(record: RunRecord, tmp_path: Path) -> None:
    out = tmp_path / "baselines"
    path, replaced = save_baseline(record, "verify", out, DAY)
    assert path == out / "seeded@v1" / "verify__verify@v1_gpt-6-luna_k3.json"
    assert not replaced
    raw = path.read_text()
    assert raw.endswith("}\n")
    data = json.loads(raw)
    assert raw == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert data["step"] == "verify"
    assert data["prompts"] == {"verify": "verify@v1"}
    assert data["models"] == {"verify": "gpt-6-luna"}
    assert data["settings"] == {"verify": {"effort": "none", "max_output_tokens": 1000}}
    assert (data["k"], data["run_id"], data["saved_on"]) == (3, record.run_id, "2026-12-16")
    assert data["scores"]["accuracy"] == {"num": 7, "den": 7, "value": 1.0}
    assert save_baseline(record, "verify", out, DAY) == (path, True)


def test_an_extract_baseline_keeps_extract_and_judge(record: RunRecord, tmp_path: Path) -> None:
    path, _ = save_baseline(record, "extract", tmp_path, DAY)
    baseline = read_baseline(path)
    assert isinstance(baseline, ExtractBaseline)
    assert baseline.prompts == {"extract": "extract@v1", "judge": "judge@v1"}
    assert set(baseline.settings) == {"extract", "judge"}
    assert baseline.k is None
    assert baseline.scores == record.extraction


def test_an_incomplete_record_is_never_a_baseline(record: RunRecord, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="complete"):
        save_baseline(record.model_copy(update={"complete": False}), "verify", tmp_path, DAY)
    assert not any(tmp_path.rglob("*.json"))


def test_reading_a_missing_or_broken_file_raises(tmp_path: Path) -> None:
    with pytest.raises(BaselineInvalid, match="cannot read"):
        read_baseline(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text('{"step": "verify"}')
    with pytest.raises(BaselineInvalid, match="not a valid baseline"):
        read_baseline(broken)


def test_the_problem_count_reads_naturally(tmp_path: Path) -> None:
    one = tmp_path / "one.json"
    one.write_text("{")
    with pytest.raises(BaselineInvalid, match=r"\(1 problem; first"):
        read_baseline(one)
    many = tmp_path / "many.json"
    many.write_text('{"step": "verify"}')
    with pytest.raises(BaselineInvalid, match=r"\(\d+ problems; first"):
        read_baseline(many)


def test_selection_prefers_exact_then_newest_older_prompt(record: RunRecord, tmp_path: Path) -> None:
    out = tmp_path / "baselines"
    save_baseline(variant(record, extract="extract@v1"), "extract", out, DAY)
    other_judge, _ = save_baseline(variant(record, extract="extract@v2", judge_model="judge-b"), "extract", out, DAY)
    save_baseline(variant(record, extract="extract@v3"), "extract", out, DAY)
    save_baseline(variant(record, extract="extract@v2", fingerprint="f" * 64), "extract", out, DAY)
    run = variant(record, extract="extract@v2")

    found, warnings = find_baseline(run, "extract", out)
    assert warnings == []
    assert found is not None
    assert found.path == other_judge  # the exact name holds another fingerprint, so it is not a match
    other_judge.unlink()
    found, _ = find_baseline(run, "extract", out)
    assert found is not None
    assert found.baseline.prompts["extract"] == "extract@v1"  # never v3, which is newer than the run


def test_selection_takes_the_exact_match_first(record: RunRecord, tmp_path: Path) -> None:
    out = tmp_path / "baselines"
    exact, _ = save_baseline(record, "verify", out, date(2026, 1, 1))
    save_baseline(record.model_copy(update={"k": 5}), "verify", out, DAY)
    found, _ = find_baseline(record, "verify", out)
    assert found is not None
    assert found.path == exact


def test_selection_breaks_ties_by_latest_saved_on(record: RunRecord, tmp_path: Path) -> None:
    out = tmp_path / "baselines"
    save_baseline(variant(record, judge_model="judge-a"), "extract", out, date(2026, 1, 1))
    newer, _ = save_baseline(variant(record, judge_model="judge-b"), "extract", out, date(2026, 6, 1))
    found, _ = find_baseline(variant(record, judge_model="judge-c"), "extract", out)
    assert found is not None
    assert found.path == newer


def test_a_corrupt_file_is_skipped_with_a_warning(record: RunRecord, tmp_path: Path) -> None:
    out = tmp_path / "baselines"
    good, _ = save_baseline(record, "verify", out, DAY)
    (out / "seeded@v1" / "verify__broken.json").write_text("{")
    found, warnings = find_baseline(record, "verify", out)
    assert found is not None
    assert found.path == good
    (warning,) = warnings
    assert "verify__broken.json is not a valid baseline" in warning


@pytest.mark.parametrize(
    ("prompts", "problem"),
    [({}, "no verify prompt ID"), ({"verify": "verify-one"}, "bad prompt ID 'verify-one'")],
)
def test_a_baseline_without_a_usable_prompt_id_is_skipped_with_a_warning(
    record: RunRecord, tmp_path: Path, prompts: dict[str, str], problem: str
) -> None:
    # covers: AC-15 (files that cannot be used are skipped with a warning, never a crash)
    out = tmp_path / "baselines"
    good, _ = save_baseline(record, "verify", out, DAY)
    data = json.loads(good.read_text())
    data["prompts"] = prompts
    (out / "seeded@v1" / "verify__odd.json").write_text(json.dumps(data))
    run = record.model_copy(update={"k": 5})  # no exact match, so selection compares prompt versions
    found, warnings = find_baseline(run, "verify", out)
    assert found is not None
    assert found.path == good
    (warning,) = warnings
    assert "verify__odd.json" in warning
    assert problem in warning


def test_no_folder_means_no_baseline(record: RunRecord, tmp_path: Path) -> None:
    assert find_baseline(record, "verify", tmp_path) == (None, [])


def test_deltas_cover_top_level_ratios_and_mean_agreement(record: RunRecord) -> None:
    v = record.verification
    assert v is not None
    worse = v.model_copy(update={"accuracy": Ratio.of(5, 7), "mean_agreement": None})
    changes = deltas(v, worse)
    assert list(changes) == [
        "accuracy",
        "failure_rate",
        "unverifiable_rate",
        "labelled_unverifiable_rate",
        "mean_agreement",
    ]
    assert changes["accuracy"] == pytest.approx(2 / 7)
    assert changes["failure_rate"] == 0
    assert changes["mean_agreement"] is None
    e = record.extraction
    assert e is not None
    assert list(deltas(e, e)) == ["recall", "precision", "trap_rate", "atomicity", "coreference", "span_located_rate"]


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0.05, "+0.05"),
        (-0.1234, "-0.12"),
        (0.0, "+0.00"),
        (-0.0, "+0.00"),
        (0.004, "+0.00"),
        (-0.004, "-0.00"),  # a real drop keeps its sign though it rounds to zero
        (-1e-12, "+0.00"),  # float noise from equal ratios is no change
        (None, "n/a"),
    ],
)
def test_delta_text_has_a_forced_sign(value: float | None, text: str) -> None:
    assert delta_text(value) == text


def test_both_baseline_kinds_round_trip(record: RunRecord, tmp_path: Path) -> None:
    e_path, _ = save_baseline(record, "extract", tmp_path, DAY)
    v_path, _ = save_baseline(record, "verify", tmp_path, DAY)
    assert isinstance(read_baseline(e_path), ExtractBaseline)
    assert isinstance(read_baseline(v_path), VerifyBaseline)
