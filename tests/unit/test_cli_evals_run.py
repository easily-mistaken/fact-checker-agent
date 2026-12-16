"""`factcheck evals run` (spec 0006): checks before spend, plan line, tables, JSON, records, and exit codes."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from eval_run_support import full_script, two_item_root, verify_responder
from evals_support import SEEDED_LABELS, write_item
from typer.testing import CliRunner

from factcheck import cli
from factcheck.cli import app
from factcheck.config import ConfigError, Settings
from factcheck.evals.store import new_run_id
from factcheck.llm.client import LLMRequestError, LLMTimeout
from factcheck.llm.fake import FakeLLMClient, Responder
from factcheck.prompts.registry import PromptRegistry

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
