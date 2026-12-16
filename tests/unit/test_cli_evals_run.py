"""`factcheck evals run` (spec 0006): checks before spend, plan line, tables, JSON, records, and exit codes."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jinja2
import jinja2.meta
import pytest
from eval_run_support import full_script, two_item_root, verify_responder
from evals_support import SEEDED_LABELS, write_item
from typer.testing import CliRunner

from factcheck import cli
from factcheck.cli import PROBE_VARIABLES, app
from factcheck.config import ConfigError, Settings, StepName, get_settings
from factcheck.evals.datasets import lock_new
from factcheck.evals.store import new_run_id
from factcheck.llm.client import LLMRequestError, LLMTimeout
from factcheck.llm.fake import FakeLLMClient, Responder
from factcheck.prompts.registry import PROMPTS_DIR, PromptRegistry, render

runner = CliRunner()

type FakeFactory = Callable[[dict[str, Responder]], FakeLLMClient]


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A datasets folder the CLI points at; records go to `<tmp>/evals/runs` (the default, relative)."""
    monkeypatch.chdir(tmp_path)
    datasets = tmp_path / "data"
    datasets.mkdir()
    monkeypatch.setenv("FACTCHECK_EVALS__DATASETS_DIR", str(datasets))
    monkeypatch.setenv("COLUMNS", "200")
    return datasets


@pytest.fixture
def use_fake(monkeypatch: pytest.MonkeyPatch) -> FakeFactory:
    """Install one fake client as `build_llm_client`; returns it so tests can count calls."""

    def install(script: dict[str, Responder]) -> FakeLLMClient:
        fake = FakeLLMClient(script)

        def factory(_settings: Settings) -> FakeLLMClient:
            return fake

        monkeypatch.setattr(cli, "build_llm_client", factory)
        return fake

    return install


def records(tmp_path: Path) -> list[dict[str, Any]]:
    return [json.loads(p.read_text()) for p in sorted((tmp_path / "evals" / "runs").glob("*.json"))]


def test_verify_run_prints_plan_tables_and_footer(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    two_item_root(root)
    fake = use_fake({"verify@v1": verify_responder()})
    result = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert result.exit_code == 0, result.output
    assert len(fake.calls) == 21
    assert "seeded@v1 · 2 items · up to 21 calls before retries (21 verify at k=3)" in result.stderr
    out = result.stdout
    assert "verification · seeded@v1 (verify@v1, gpt-6-luna, k=3)" in out
    assert "accuracy" in out
    assert "7/7" in out
    assert "confusion" in out
    assert "accuracy by agreement" in out
    assert "by seed kind" in out
    assert "items 2 of 2 · claims 7 · verified 7 · failed 0" in out
    (record,) = records(tmp_path)
    assert f"run {record['run_id']} · complete · record evals/runs/{record['run_id']}.json" in out
    assert record["run_id"].endswith("-seeded")
    assert record["complete"] is True
    raw = (tmp_path / "evals" / "runs" / f"{record['run_id']}.json").read_text()
    assert raw.endswith("}\n")
    assert raw.startswith('{\n  "run_id"')


def test_json_is_one_array_and_nothing_else(root: Path, use_fake: FakeFactory) -> None:
    two_item_root(root)
    use_fake({"verify@v1": verify_responder()})
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--json"])
    assert result.exit_code == 0, result.output
    (run,) = json.loads(result.stdout)
    assert set(run) == {
        "run_id",
        "record_path",
        "complete",
        "filtered",
        "aborted",
        "extraction",
        "verification",
        "compared",
        "baselines_saved",
    }
    assert run["record_path"] == f"evals/runs/{run['run_id']}.json"
    assert run["verification"]["accuracy"] == {"num": 7, "den": 7, "value": 1.0}
    assert run["compared"] == {"extract": None, "verify": None}
    assert "up to 21 calls" in result.stderr


def test_item_filter_is_partial_and_exits_0(root: Path, use_fake: FakeFactory) -> None:
    two_item_root(root)
    fake = use_fake({"verify@v1": verify_responder()})
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--item", "newton"])
    assert result.exit_code == 0, result.output
    assert len(fake.calls) == 9
    assert "1 items · up to 9 calls" in result.stderr
    assert "· partial (filtered) ·" in result.stdout


def test_a_failed_item_step_exits_1(root: Path, use_fake: FakeFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    import factcheck.evals.harness as harness

    two_item_root(root)
    use_fake({"verify@v1": verify_responder()})

    async def broken(*_args: object, **_kwargs: object) -> object:
        raise ValueError("bad claims")

    monkeypatch.setattr(harness, "verify_claims", broken)
    result = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert result.exit_code == 1
    assert "failed curie: verify ValueError: bad claims" in result.stdout
    assert "· incomplete ·" in result.stdout


def test_abort_writes_the_record_skips_later_sets_and_exits_1(
    root: Path, tmp_path: Path, use_fake: FakeFactory
) -> None:
    two_item_root(root, adversarial=True)
    fake = use_fake({"verify@v1": verify_responder({"Tobias Wren kept bees.": LLMRequestError("model not found")})})
    result = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert result.exit_code == 1
    assert "seeded@v1: run aborted at verify: LLMRequestError: model not found" in result.stderr
    assert "adversarial@v1" not in result.stderr
    assert not any("Lyon" in c.messages[0].content for c in fake.calls)
    (record,) = records(tmp_path)
    assert record["aborted"]["step"] == "verify"
    assert record["complete"] is False


def test_sets_run_in_order_one_record_each(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    two_item_root(root, adversarial=True)
    use_fake({"verify@v1": verify_responder()})
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--json"])
    assert result.exit_code == 0, result.output
    runs = json.loads(result.stdout)
    assert [r["run_id"].split("-", 1)[1] for r in runs] == ["seeded", "adversarial"]
    assert len(records(tmp_path)) == 2


def test_all_steps_is_the_default(root: Path, use_fake: FakeFactory) -> None:
    two_item_root(root, adversarial=True)
    fake = use_fake(full_script())
    result = runner.invoke(app, ["evals", "run"])
    assert result.exit_code == 0, result.output
    assert "seeded@v1 · 2 items · up to 25 calls before retries (2 extract, 2 judge, 21 verify at k=3)" in result.stderr
    assert "adversarial@v1 · 1 items · up to 8 calls before retries (1 extract, 1 judge, 6 verify at k=3)" in (
        result.stderr
    )
    assert {c.prompt_id for c in fake.calls} == {"extract@v1", "judge@v1", "verify@v1"}
    out = result.stdout
    assert "extraction · seeded@v1 (extract@v1, gpt-6.2-sol; judge judge@v1, gpt-6.2-sol)" in out
    assert "items 2 of 2 · extracted 7 · expected 6 · traps 0 · extras 1 · duplicate matches 1" in out
    assert "extraction by category" in out
    assert "opinion_as_fact" in out
    assert "0.33 (1/3)" in out
    assert out.count("· complete ·") == 2


def test_extract_step_json(root: Path, use_fake: FakeFactory) -> None:
    two_item_root(root)
    fake = use_fake(full_script())
    result = runner.invoke(app, ["evals", "run", "--step", "extract", "--json"])
    assert result.exit_code == 0, result.output
    (run,) = json.loads(result.stdout)
    assert run["verification"] is None
    assert run["extraction"]["recall"] == {"num": 6, "den": 7, "value": 6 / 7}
    assert run["extraction"]["by_category"] == {}
    assert all(c.prompt_id != "verify@v1" for c in fake.calls)


def test_a_failed_judge_is_listed_and_exits_1(root: Path, use_fake: FakeFactory) -> None:
    two_item_root(root)
    use_fake(full_script(extract={"Isaac Newton": LLMTimeout("slow")}))
    result = runner.invoke(app, ["evals", "run"])
    assert result.exit_code == 1
    assert "failed newton: extract LLMTimeout: slow" in result.stdout
    assert "items 1 of 2 · extracted" in result.stdout


# Refusals before any spend (AC-2): exit 2 and zero calls.


def test_unknown_item_exits_2_with_no_call(root: Path, use_fake: FakeFactory) -> None:
    two_item_root(root)
    fake = use_fake({"verify@v1": verify_responder()})
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--item", "nope"])
    assert result.exit_code == 2
    assert "--item nope: not in the chosen sets (seeded@v1)" in result.stderr
    assert fake.calls == []


def test_item_filter_skips_sets_without_those_items(root: Path, use_fake: FakeFactory) -> None:
    two_item_root(root, adversarial=True)
    use_fake({"verify@v1": verify_responder()})
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--item", "best-city", "--json"])
    assert result.exit_code == 0, result.output
    assert [r["run_id"].split("-", 1)[1] for r in json.loads(result.stdout)] == ["adversarial"]


def test_dataset_problem_exits_2_with_no_call(root: Path, use_fake: FakeFactory) -> None:
    two_item_root(root)
    write_item(root, labels=SEEDED_LABELS.replace('verdict = "refuted"', 'verdict = "nope"'))
    fake = use_fake({"verify@v1": verify_responder()})
    result = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert result.exit_code == 2
    assert "seeded/curie" in result.stderr
    assert fake.calls == []


def test_missing_key_exits_2(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    two_item_root(root)

    def no_key(_settings: Settings) -> FakeLLMClient:
        raise ConfigError("OPENAI_API_KEY is not set.")

    monkeypatch.setattr(cli, "build_llm_client", no_key)
    result = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert result.exit_code == 2
    assert "OPENAI_API_KEY" in result.stderr


def test_unknown_step_exits_2(root: Path) -> None:
    result = runner.invoke(app, ["evals", "run", "--step", "synth"])
    assert result.exit_code == 2
    assert "Unknown step 'synth'" in result.stderr


def test_stale_locked_prompt_exits_2_with_no_call(
    root: Path, tmp_path: Path, use_fake: FakeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_item_root(root)
    prompts = tmp_path / "prompts"
    (prompts / "verify").mkdir(parents=True)
    (prompts / "verify" / "v1.j2").write_text("Judge <claim>{{claim_text}}</claim>\n")
    stale = PromptRegistry(root=prompts)
    stale.lock_new()
    (prompts / "verify" / "v1.j2").write_text("Edited <claim>{{claim_text}}</claim>\n")
    monkeypatch.setattr("factcheck.prompts.registry.registry", stale)
    monkeypatch.setattr("factcheck.cli.registry", stale)
    fake = use_fake({"verify@v1": verify_responder()})
    result = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert result.exit_code == 2
    assert "verify@v1: locked file changed" in result.stderr
    assert fake.calls == []


def test_record_write_failure_exits_1(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    two_item_root(root)
    (tmp_path / "evals").mkdir()
    (tmp_path / "evals" / "runs").write_text("a file where the folder should be")
    use_fake({"verify@v1": verify_responder()})
    result = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert result.exit_code == 1
    assert "Cannot write the run record" in result.stderr
    assert "(not written)" in result.stdout


# Store helpers (AC-13).


def test_run_id_is_utc_start_plus_set_with_a_suffix_when_taken(tmp_path: Path) -> None:
    now = datetime(2026, 12, 16, 14, 5, 12, tzinfo=UTC)
    assert new_run_id(tmp_path, "seeded", now) == "20261216T140512Z-seeded"
    (tmp_path / "20261216T140512Z-seeded.json").write_text("{}")
    assert new_run_id(tmp_path, "seeded", now) == "20261216T140512Z-seeded-2"
    (tmp_path / "20261216T140512Z-seeded-2.json").write_text("{}")
    assert new_run_id(tmp_path, "seeded", now) == "20261216T140512Z-seeded-3"


def test_runs_folder_is_git_ignored() -> None:
    ignore = (Path(__file__).parents[2] / ".gitignore").read_text().splitlines()
    assert "evals/runs/" in ignore


# Baselines and comparison (AC-2, AC-14 to AC-17).


def locked_root(root: Path, *, adversarial: bool = False) -> Path:
    two_item_root(root, adversarial=adversarial)
    lock_new(root)
    return root


def baselines(tmp_path: Path) -> list[str]:
    return sorted(p.relative_to(tmp_path).as_posix() for p in (tmp_path / "evals" / "baselines").rglob("*.json"))


def test_save_baseline_then_compare_on_the_next_run(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    locked_root(root)
    use_fake(full_script())
    first = runner.invoke(app, ["evals", "run", "--set", "seeded", "--save-baseline"])
    assert first.exit_code == 0, first.output
    assert baselines(tmp_path) == [
        "evals/baselines/seeded@v1/extract__extract@v1_gpt-6.2-sol+judge@v1_gpt-6.2-sol.json",
        "evals/baselines/seeded@v1/verify__verify@v1_gpt-6-luna_k3.json",
    ]
    assert "no baseline for seeded@v1 extract" in first.stdout
    assert "saved baseline evals/baselines/seeded@v1/verify__verify@v1_gpt-6-luna_k3.json" in first.stdout

    use_fake(full_script(verify={"Tobias Wren kept bees.": "SUPPORTED"}))
    second = runner.invoke(app, ["evals", "run", "--set", "seeded", "--save-baseline"])
    assert second.exit_code == 0, second.output
    out = second.stdout
    assert "compared with verify__verify@v1_gpt-6-luna_k3.json · prompts verify@v1 · models gpt-6-luna · run" in out
    assert "delta" in out
    assert "-0.14" in out  # accuracy 6/7 against 7/7
    assert "+0.00" in out
    assert "replaced baseline evals/baselines/seeded@v1/verify__verify@v1_gpt-6-luna_k3.json" in out


def test_json_carries_deltas_and_saved_paths(root: Path, use_fake: FakeFactory) -> None:
    locked_root(root)
    use_fake(full_script())
    assert runner.invoke(app, ["evals", "run", "--set", "seeded", "--save-baseline"]).exit_code == 0
    result = runner.invoke(app, ["evals", "run", "--set", "seeded", "--json"])
    assert result.exit_code == 0, result.output
    (run,) = json.loads(result.stdout)
    assert run["baselines_saved"] == []
    verify = run["compared"]["verify"]
    assert verify["path"] == "evals/baselines/seeded@v1/verify__verify@v1_gpt-6-luna_k3.json"
    assert verify["deltas"]["accuracy"] == 0
    assert set(run["compared"]["extract"]["deltas"]) >= {"recall", "precision", "span_located_rate"}


def test_a_filtered_run_notes_the_subset(root: Path, use_fake: FakeFactory) -> None:
    locked_root(root)
    use_fake(full_script())
    assert runner.invoke(app, ["evals", "run", "--set", "seeded", "--save-baseline"]).exit_code == 0
    result = runner.invoke(app, ["evals", "run", "--item", "newton", "--step", "verify"])
    assert result.exit_code == 0, result.output
    assert "note: deltas compare a subset with the full set" in result.stdout
    assert "· partial (filtered) ·" in result.stdout


def test_a_k_change_is_noted(root: Path, use_fake: FakeFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    locked_root(root)
    use_fake(full_script())
    assert runner.invoke(app, ["evals", "run", "--step", "verify", "--save-baseline"]).exit_code == 0
    monkeypatch.setenv("FACTCHECK_VOTES_K", "5")
    monkeypatch.setenv("FACTCHECK_VERIFY__EFFORT", "low")
    get_settings.cache_clear()  # the first invoke cached the old settings
    result = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert result.exit_code == 0, result.output
    assert "note: k differs (baseline 3, run 5)" in result.stdout
    assert "note: settings differ (verify.effort none -> low)" in result.stdout


def test_an_incomplete_run_is_not_saved_and_exits_1(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    locked_root(root)
    use_fake(full_script(extract={"Isaac Newton": LLMTimeout("slow")}))
    result = runner.invoke(app, ["evals", "run", "--save-baseline"])
    assert result.exit_code == 1
    assert "seeded@v1: not saved as a baseline: run incomplete (1 item step failed)" in result.stderr
    assert baselines(tmp_path) == []


def test_save_refusals_before_spend(root: Path, use_fake: FakeFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    two_item_root(root)  # not locked
    monkeypatch.setenv("FACTCHECK_ALLOW_UNLOCKED_PROMPTS", "true")
    monkeypatch.setattr(cli.registry, "load_lock", lambda: {"extract@v1": "x", "verify@v1": "y"})
    fake = use_fake(full_script())
    result = runner.invoke(app, ["evals", "run", "--save-baseline", "--item", "curie"])
    assert result.exit_code == 2
    assert "--save-baseline needs a full run; drop --item" in result.stderr
    assert "seeded@v1 is unlocked; run `factcheck evals lock` before saving a baseline" in result.stderr
    assert "judge@v1 is not in prompts/lock.json" in result.stderr
    assert fake.calls == []


def test_against_is_refused_with_all_steps(root: Path, use_fake: FakeFactory) -> None:
    locked_root(root)
    fake = use_fake(full_script())
    result = runner.invoke(app, ["evals", "run", "--against", "x.json"])
    assert result.exit_code == 2
    assert "--against needs exactly one set and one step" in result.stderr
    assert fake.calls == []


def test_against_a_missing_or_mismatched_file_exits_2(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    locked_root(root)
    fake = use_fake(full_script())
    missing = runner.invoke(app, ["evals", "run", "--step", "verify", "--against", "nope.json"])
    assert missing.exit_code == 2
    assert "cannot read baseline nope.json" in missing.stderr

    assert runner.invoke(app, ["evals", "run", "--step", "verify", "--save-baseline"]).exit_code == 0
    path = tmp_path / "evals" / "baselines" / "seeded@v1" / "verify__verify@v1_gpt-6-luna_k3.json"
    data = json.loads(path.read_text())
    data["fingerprint"] = "0" * 64
    other = tmp_path / "other.json"
    other.write_text(json.dumps(data))
    calls = len(fake.calls)
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--against", str(other)])
    assert result.exit_code == 2
    assert "fingerprint is 00000000" in result.stderr
    wrong_step = runner.invoke(app, ["evals", "run", "--step", "extract", "--against", str(path)])
    assert wrong_step.exit_code == 2
    assert "step is verify, the run's is extract" in wrong_step.stderr
    assert len(fake.calls) == calls


def test_against_uses_that_file(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    locked_root(root)
    use_fake(full_script())
    assert runner.invoke(app, ["evals", "run", "--step", "verify", "--save-baseline"]).exit_code == 0
    path = tmp_path / "evals" / "baselines" / "seeded@v1" / "verify__verify@v1_gpt-6-luna_k3.json"
    moved = tmp_path / "kept.json"
    path.rename(moved)
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--against", str(moved), "--json"])
    assert result.exit_code == 0, result.output
    (run,) = json.loads(result.stdout)
    assert run["compared"]["verify"]["path"] == str(moved)


def test_a_corrupt_baseline_warns_but_the_run_goes_on(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    locked_root(root)
    use_fake(full_script())
    folder = tmp_path / "evals" / "baselines" / "seeded@v1"
    folder.mkdir(parents=True)
    (folder / "verify__broken.json").write_text("{")
    result = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert result.exit_code == 0, result.output
    assert "warning: skipped" in result.stderr
    assert "no baseline for seeded@v1 verify" in result.stdout


# Gaps found at /check verify: more AC-2 refusals, a failed baseline write, and the aborted JSON shape.


def saved_verify_baseline(tmp_path: Path) -> Path:
    path = tmp_path / "evals" / "baselines" / "seeded@v1" / "verify__verify@v1_gpt-6-luna_k3.json"
    assert path.exists(), "save a verify baseline first"
    return path


def test_against_a_baseline_of_another_set_exits_2(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    # covers: AC-2 (`--against` whose dataset_ref differs)
    locked_root(root)
    fake = use_fake(full_script())
    assert runner.invoke(app, ["evals", "run", "--step", "verify", "--save-baseline"]).exit_code == 0
    data = json.loads(saved_verify_baseline(tmp_path).read_text())
    data["dataset_ref"] = "adversarial@v1"
    other = tmp_path / "other.json"
    other.write_text(json.dumps(data))
    calls = len(fake.calls)
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--against", str(other)])
    assert result.exit_code == 2
    assert "dataset_ref is adversarial@v1, the run's is seeded@v1" in result.stderr
    assert len(fake.calls) == calls


def test_against_with_two_sets_and_one_step_exits_2(root: Path, use_fake: FakeFactory) -> None:
    # covers: AC-2 (`--against` needs exactly one chosen set as well as one step)
    locked_root(root, adversarial=True)
    fake = use_fake(full_script())
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--against", "x.json"])
    assert result.exit_code == 2
    assert "--against needs exactly one set and one step" in result.stderr
    assert fake.calls == []


def test_against_a_corrupt_file_is_strict(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    # covers: AC-2, AC-15 (only `--against` is strict; folder selection just warns)
    locked_root(root)
    fake = use_fake(full_script())
    broken = tmp_path / "broken.json"
    broken.write_text("{")
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--against", str(broken)])
    assert result.exit_code == 2
    assert "broken.json" in result.stderr
    assert "warning: skipped" not in result.stderr
    assert fake.calls == []


def test_a_stale_prompt_the_chosen_step_does_not_use_does_not_block(
    root: Path, tmp_path: Path, use_fake: FakeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    # covers: AC-2 (the lock check is limited to the prompts the chosen steps use)
    two_item_root(root)
    prompts = tmp_path / "prompts"
    for name in ("extract", "verify"):
        (prompts / name).mkdir(parents=True)
    (prompts / "verify" / "v1.j2").write_text("Judge <claim>{{claim_text}}</claim>\n")
    (prompts / "extract" / "v1.j2").write_text("Extract from {{article_text}}\n")
    registry = PromptRegistry(root=prompts)
    registry.lock_new()
    (prompts / "extract" / "v1.j2").write_text("Edited extract prompt {{article_text}}\n")
    monkeypatch.setattr("factcheck.prompts.registry.registry", registry)
    monkeypatch.setattr("factcheck.cli.registry", registry)
    fake = use_fake({"verify@v1": verify_responder()})

    verify_only = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert verify_only.exit_code == 0, verify_only.output
    assert len(fake.calls) == 21

    calls = len(fake.calls)
    extract = runner.invoke(app, ["evals", "run", "--step", "extract"])
    assert extract.exit_code == 2
    assert "extract@v1: locked file changed" in extract.stderr
    assert len(fake.calls) == calls


def test_a_baseline_that_cannot_be_written_exits_1(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    # covers: AC-17 (a baseline write that fails is printed and exits 1), AC-13 (the record is still written)
    locked_root(root)
    (tmp_path / "evals").mkdir()
    (tmp_path / "evals" / "baselines").write_text("a file where the folder should be")
    use_fake(full_script())
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--save-baseline", "--json"])
    assert result.exit_code == 1
    assert "Cannot write the verify baseline" in result.stderr
    (run,) = json.loads(result.stdout)
    assert run["complete"] is True
    assert run["baselines_saved"] == []
    assert len(records(tmp_path)) == 1


def test_json_reports_an_abort(root: Path, tmp_path: Path, use_fake: FakeFactory) -> None:
    # covers: AC-12, AC-16, AC-17 (the aborted object in --json, exit 1)
    two_item_root(root)
    use_fake({"verify@v1": verify_responder({"Tobias Wren kept bees.": LLMRequestError("model not found")})})
    result = runner.invoke(app, ["evals", "run", "--step", "verify", "--json"])
    assert result.exit_code == 1
    (run,) = json.loads(result.stdout)
    assert run["complete"] is False
    assert run["aborted"] == {"step": "verify", "error_type": "LLMRequestError", "message": "model not found"}
    assert "newton" not in [i["item_id"] for i in records(tmp_path)[0]["items"]]


# The probe that renders each prompt before spend (AC-2), and the quieter log default.


@pytest.mark.parametrize("step", sorted(PROBE_VARIABLES))
def test_probe_variables_cover_every_prompt_version(step: StepName) -> None:
    env = jinja2.Environment()
    files = sorted((PROMPTS_DIR / step).glob("v*.j2"))
    assert files, f"no prompt files for {step}"
    for path in files:
        needed = jinja2.meta.find_undeclared_variables(env.parse(path.read_text(encoding="utf-8")))
        missing = needed - set(PROBE_VARIABLES[step])
        assert not missing, f"{path.name} uses {sorted(missing)}; add them to PROBE_VARIABLES[{step!r}]"


def test_the_judge_probe_renders_the_traps_branch() -> None:
    (message,) = render("judge@v1", **PROBE_VARIABLES["judge"])
    assert "<traps>\nT0: x\n</traps>" in message.content
    assert "k: x" in message.content
    assert "E0: x" in message.content


def test_evals_run_hides_info_logs_unless_a_level_is_set(
    root: Path, use_fake: FakeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_item_root(root)
    use_fake({"verify@v1": verify_responder()})
    quiet = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert quiet.exit_code == 0, quiet.output
    assert "seeded@v1 · 2 items" in quiet.stderr
    assert "evals.run_started" not in quiet.stderr

    monkeypatch.setenv("FACTCHECK_LOG_LEVEL", "INFO")
    get_settings.cache_clear()
    loud = runner.invoke(app, ["evals", "run", "--step", "verify"])
    assert loud.exit_code == 0, loud.output
    assert "evals.run_started" in loud.stderr
