"""Number scanning and the commentary check (spec 0004, AC-5 and AC-6)."""

from decimal import Decimal

import pytest

from factcheck.pipeline.numbers import commentary_problems, numbers_in


def d(*values: str) -> set[Decimal]:
    return {Decimal(v) for v in values}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1867", d("1867")),
        ("1,867", d("1867")),
        ("3.0", d("3")),
        ("60%", d("60")),
        ("Three", d("3")),
        ("COVID-19", d("19")),
        ("1891\u20131895", d("1891", "1895")),
        ("B12", d()),
        ("1890s", d()),
        ("20th", d()),
        ("second", d()),
        ("half", d()),
        ("1, 2", d("1", "2")),
        ("twenty-one", d("20", "1")),
        ("It ended in 9.", d("9")),
        ("someone, often, tone", d()),
        ("v1.2.3", d()),
    ],
)
def test_numbers_in_matches_the_spec_table(text: str, expected: set[Decimal]) -> None:
    # covers: AC-5
    assert numbers_in(text) == expected


def test_decimal_values_compare_by_value() -> None:
    assert Decimal("3") in numbers_in("3.0")
    assert numbers_in("1,867.5") == d("1867.5")


CLAIMS = ["Marie Curie was born in Warsaw in 1867.", "She won two Nobel Prizes in 1903 and 1911."]


@pytest.mark.parametrize(
    "commentary",
    [
        "The 1867 birth year is the key refuted detail.",
        "The 1903 and 1911 prizes held up, and the two prizes matter most.",
        "The checked claims held up.",
        "It cites 1,867 rather than 1867.0, which is the same figure.",
    ],
)
def test_good_commentary_has_no_problems(commentary: str) -> None:
    # covers: AC-6 (numbers quoted from any claim are allowed)
    assert commentary_problems(commentary, CLAIMS) == []


@pytest.mark.parametrize(
    "commentary",
    ["2 refuted claims matter.", "Two of the claims were wrong.", "Only one claim held.", "ONE CLAIM failed."],
)
def test_a_number_near_claim_is_a_count(commentary: str) -> None:
    # covers: AC-6 (count phrase: a number with claim or claims within the next three words)
    assert "commentary states a claim count" in commentary_problems(commentary, ["2 1"])


def test_claim_four_words_away_is_not_a_count() -> None:
    # covers: AC-6 (only the next three words count)
    assert commentary_problems("The 1867 date in the article claim matters.", CLAIMS) == []
    assert commentary_problems("In 1867 she was in a city with many claims.", CLAIMS) == []


def test_problems_come_in_order_and_numbers_ascend() -> None:
    # covers: AC-6 (empty first, then the count phrase once, then each unknown number ascending)
    problems = commentary_problems("Two claims cite 1868, 3.50 and 1868 again, plus 1 claim.", CLAIMS)
    assert problems == [
        "commentary states a claim count",
        "1 is not in any claim",
        "3.5 is not in any claim",
        "1868 is not in any claim",
    ]


@pytest.mark.parametrize("commentary", ["", "   \n "])
def test_empty_commentary_skips_other_checks(commentary: str) -> None:
    assert commentary_problems(commentary, CLAIMS) == ["commentary is empty"]


def test_unknown_numbers_print_normalized() -> None:
    assert commentary_problems("It says 60% and 1,200.", []) == [
        "60 is not in any claim",
        "1200 is not in any claim",
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (".5", d()),
        ("3rd", d()),
        ("x_1", d()),
        ("1_000", d()),
        ("TWENTY", d("20")),
        ("Zero", d("0")),
        ("twentyone", d()),
        ("1,867,000", d("1867000")),
        ("12,34", d("12", "34")),
        ("", d()),
    ],
)
def test_numbers_in_edges(text: str, expected: set[Decimal]) -> None:
    # covers: AC-5 (boundaries: a leading dot, suffixes, underscores, word case, comma grouping)
    assert numbers_in(text) == expected


@pytest.mark.parametrize("commentary", ["Born in 1867, she claimed a prize.", "The 1867 claimant held up."])
def test_claim_like_words_are_not_a_count(commentary: str) -> None:
    # covers: AC-6 (only the words claim and claims)
    assert commentary_problems(commentary, CLAIMS) == []


def test_count_phrase_is_reported_once_even_when_repeated() -> None:
    problems = commentary_problems("Two claims failed and two claims held.", CLAIMS)
    assert problems.count("commentary states a claim count") == 1


def test_no_claims_allows_no_numbers() -> None:
    assert commentary_problems("It happened in 1867.", []) == ["1867 is not in any claim"]
