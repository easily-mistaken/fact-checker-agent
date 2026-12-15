import json
from pathlib import Path

import pytest
from evals_support import SEEDED_LABELS, adversarial_root, seeded_root, write_item
from typer.testing import CliRunner

from factcheck.cli import app

runner = CliRunner()


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty datasets folder the CLI points at, with no API key and no .env."""
    monkeypatch.chdir(tmp_path)
    datasets = tmp_path / "data"
    datasets.mkdir()
    monkeypatch.setenv("FACTCHECK_EVALS__DATASETS_DIR", str(datasets))
    monkeypatch.setenv("COLUMNS", "200")
    return datasets


def test_check_prints_table_and_footer(root: Path) -> None:
    seeded_root(root)
    adversarial_root(root)
    result = runner.invoke(app, ["evals", "check"])
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert out.index("seeded@v1") < out.index("adversarial@v1")
    assert "seeded@v1 · 1 items · 4 claims · labelled 2026-12-15 · unlocked" in out
    assert "adversarial@v1 · 1 items · 2 claims · labelled 2026-12-15 · unlocked" in out
    assert "opinion_as_fact" in out
    assert "total" in out
    assert result.stderr == ""


def test_check_one_set(root: Path) -> None:
    seeded_root(root)
    adversarial_root(root)
    result = runner.invoke(app, ["evals", "check", "--set", "adversarial"])
    assert result.exit_code == 0
    assert "seeded@v1" not in result.stdout


def test_check_problems_go_to_stderr_and_exit_2(root: Path) -> None:
    seeded_root(root)
    adversarial_root(root)
    write_item(root, labels=SEEDED_LABELS.replace('verdict = "refuted"', 'verdict = "nope"'))
    result = runner.invoke(app, ["evals", "check"])
    assert result.exit_code == 2
    assert "adversarial@v1" in result.stdout
    assert "seeded@v1 ·" not in result.stdout
    assert result.stderr.startswith("seeded/curie: claims[born-year].verdict: Input should be")
    assert len(result.stderr.strip().splitlines()) == 1


def test_check_with_no_sets(root: Path) -> None:
    result = runner.invoke(app, ["evals", "check"])
    assert result.exit_code == 2
    assert f"no datasets found in {root.resolve()}" in result.stderr


def test_check_with_a_missing_folder(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_EVALS__DATASETS_DIR", str(root / "missing"))
    result = runner.invoke(app, ["evals", "check"])
    assert result.exit_code == 2
    assert "FACTCHECK_EVALS__DATASETS_DIR" in result.stderr
    assert "no datasets found" not in result.stderr


def test_unknown_set_exits_2(root: Path) -> None:
    result = runner.invoke(app, ["evals", "check", "--set", "fever"])
    assert result.exit_code == 2
    assert "Unknown set 'fever'" in result.stderr


def test_lock_then_nothing_to_lock_then_edit(root: Path) -> None:
    seeded_root(root)
    result = runner.invoke(app, ["evals", "lock"])
    assert result.exit_code == 0
    fingerprint = json.loads((root / "lock.json").read_text(encoding="utf-8"))["seeded@v1"]["fingerprint"]
    assert result.stdout.strip() == f"locked seeded@v1 (fingerprint {fingerprint[:8]})"

    again = runner.invoke(app, ["evals", "lock"])
    assert again.exit_code == 0
    assert again.stdout.strip() == "nothing to lock"
    assert "· locked" in runner.invoke(app, ["evals", "check"]).stdout

    labels = root / "seeded" / "curie" / "labels.toml"
    labels.write_text(labels.read_text(encoding="utf-8") + "# edit\n", encoding="utf-8")
    before = (root / "lock.json").read_bytes()
    for command in ("check", "lock"):
        result = runner.invoke(app, ["evals", command])
        assert result.exit_code == 2
        assert "seeded@v1 changed after it was locked (items changed: curie)" in result.stderr
    assert (root / "lock.json").read_bytes() == before


def test_lock_one_set_and_write_failure(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seeded_root(root)
    adversarial_root(root)
    result = runner.invoke(app, ["evals", "lock", "--set", "adversarial"])
    assert result.stdout.startswith("locked adversarial@v1")
    assert "seeded" not in result.stdout

    def refuse(*_args: object, **_kwargs: object) -> int:
        raise PermissionError("read only disk")

    monkeypatch.setattr(Path, "write_text", refuse)
    failed = runner.invoke(app, ["evals", "lock"])
    assert failed.exit_code == 1
    assert "read only disk" in failed.stderr


def test_bad_lock_json_is_one_stderr_line_and_locks_nothing(root: Path) -> None:
    # covers: AC-1b, AC-12, AC-13 (regression: the Pydantic error used to span three lines)
    seeded_root(root)
    (root / "lock.json").write_text("{not json", encoding="utf-8")
    for command in ("lock", "check"):
        result = runner.invoke(app, ["evals", command])
        assert result.exit_code == 2
        assert result.stderr.splitlines() == ["lock.json: Invalid JSON: key must be a string at line 1 column 2"]
    assert "seeded@v1 · 1 items · 4 claims · labelled 2026-12-15 · unlocked" in result.stdout
    assert (root / "lock.json").read_text(encoding="utf-8") == "{not json"
