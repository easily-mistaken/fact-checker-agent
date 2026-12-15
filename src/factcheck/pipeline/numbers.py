"""Pure number scanning for the synthesis commentary check (spec 0004, AC-5 and AC-6).

Counts are written by code, so the commentary must state none, and may hold only numbers that appear in a claim.
"""

import re
from collections.abc import Collection, Iterator
from decimal import Decimal

_DIGITS = re.compile(r"(?<![\w.])(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?!\w|\.\d)")
_WORD_VALUES = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
]
_WORDS = re.compile(rf"\b(?:{'|'.join(_WORD_VALUES)})\b", re.IGNORECASE)
_CLAIM_AHEAD = re.compile(r"(?:\W+\w+){0,2}?\W+claims?\b", re.IGNORECASE)
"""After a number: `claim` or `claims` as one of the next three words."""

EMPTY = "commentary is empty"
STATES_COUNT = "commentary states a claim count"


def _numbers(text: str) -> Iterator[tuple[Decimal, int]]:
    """Every number in `text` with the index just past it."""
    for m in _DIGITS.finditer(text):
        yield Decimal(m.group().replace(",", "")), m.end()
    for m in _WORDS.finditer(text):
        yield Decimal(_WORD_VALUES.index(m.group().lower())), m.end()


def numbers_in(text: str) -> set[Decimal]:
    """Digit numbers (thousands commas dropped) and the words zero to twenty, compared as `Decimal`."""
    return {value for value, _ in _numbers(text)}


def _states_count(text: str) -> bool:
    return any(_CLAIM_AHEAD.match(text, end) for _, end in _numbers(text))


def commentary_problems(commentary: str, claim_texts: Collection[str]) -> list[str]:
    """Why a commentary is rejected, in a fixed order. Empty means it passes."""
    text = commentary.strip()
    if not text:
        return [EMPTY]
    problems: list[str] = []
    if _states_count(text):
        problems.append(STATES_COUNT)
    allowed = set[Decimal]().union(*(numbers_in(t) for t in claim_texts))
    problems.extend(f"{format(n.normalize(), 'f')} is not in any claim" for n in sorted(numbers_in(text) - allowed))
    return problems
