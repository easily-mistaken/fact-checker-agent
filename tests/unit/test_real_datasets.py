"""The real eval datasets load clean, locked, and meet their content targets (spec 0005, AC-16 to AC-18).

Runs in the default offline suite, so CI fails on a broken label or an edit to a locked version.
"""

from collections import Counter
from pathlib import Path

import pytest

from factcheck.evals.datasets import CATEGORIES, Dataset, check_datasets

DATASETS_DIR = Path(__file__).resolve().parents[2] / "evals" / "datasets"


@pytest.fixture(scope="module")
def datasets() -> dict[str, Dataset]:
    loaded, problems = check_datasets(DATASETS_DIR)
    assert problems == []
    return {d.name: d for d in loaded}


def test_both_sets_load_clean_and_locked(datasets: dict[str, Dataset]) -> None:
    assert sorted(datasets) == ["adversarial", "seeded"]
    assert {d.ref: d.lock_state for d in datasets.values()} == {
        "seeded@v1": "locked",
        "adversarial@v1": "locked",
    }


def test_seeded_content_targets(datasets: dict[str, Dataset]) -> None:
    seeded = datasets["seeded"]
    assert len(seeded.items) == 12
    for item in seeded.items:
        required = [c for c in item.claims if c.tier == "required"]
        seeds = sum(c.seed is not None for c in required)
        unverifiable = sum(c.verdict == "unverifiable" for c in required)
        assert 8 <= len(required) <= 12, item.id
        assert 2 <= seeds <= 3, item.id
        assert 1 <= unverifiable <= 2, item.id


def test_adversarial_has_two_items_per_category(datasets: dict[str, Dataset]) -> None:
    counts = Counter(item.category for item in datasets["adversarial"].items)
    assert counts == dict.fromkeys(CATEGORIES, 2)
