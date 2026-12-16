"""Eval scores (spec 0006): pure functions over stored results. Every number is computed here, never by an LLM.

Counts are pooled over the completed items (micro averaged). Each ratio keeps its numerator and denominator,
and its value is null when the denominator is 0.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, fields
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, NonNegativeInt, model_validator

from factcheck.evals.datasets import CATEGORIES, AdversarialCategory, Dataset, ExpectedClaim, Item, SeedKind
from factcheck.evals.judge import JudgeAnswer, JudgeRecord
from factcheck.models import ExtractionResult, Verdict, VerificationResult

type Outcome = Verdict | Literal["failed"]
type EvalStep = Literal["extract", "verify"]
type CallStep = Literal["extract", "judge", "verify"]
type MatchKind = Literal["expected", "trap", "extra"]

VERDICTS: tuple[Verdict, ...] = ("supported", "refuted", "unverifiable")
OUTCOMES: tuple[Outcome, ...] = ("supported", "refuted", "unverifiable", "failed")


class Ratio(BaseModel):
    """`num / den`, with `value` null when `den` is 0. Build it with `Ratio.of`."""

    model_config = ConfigDict(frozen=True)

    num: NonNegativeInt
    den: NonNegativeInt
    value: float | None

    @classmethod
    def of(cls, num: int, den: int) -> "Ratio":
        return cls(num=num, den=den, value=num / den if den else None)

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if self.num > self.den:
            raise ValueError(f"num {self.num} is above den {self.den}")
        if (self.value is None) != (self.den == 0):
            raise ValueError("value is null if and only if den is 0")
        return self


class StepError(BaseModel):
    """Why one step failed on one item, or why a run was aborted."""

    model_config = ConfigDict(frozen=True)

    step: CallStep
    error_type: str
    message: str


class ClaimMatch(BaseModel):
    """What one extracted claim was judged to state, plus the code computed atomicity and coreference."""

    model_config = ConfigDict(frozen=True)

    extracted_idx: int
    kind: MatchKind
    expected_keys: list[str]
    trap_index: int | None
    atomic: bool | None
    """One key exactly, for an `expected` match; null otherwise."""
    coref_ok: bool | None
    """Null unless a matched key has `must_mention`; then true only if the claim text holds every string."""


class ItemRun(BaseModel):
    """What one item's chosen steps produced. A step is completed when its result is set and its error is not.

    The extract step includes the judge: `judge` is null when extraction returned zero claims.
    """

    model_config = ConfigDict(frozen=True)

    item_id: str
    article_id: str
    category: AdversarialCategory | None
    extraction: ExtractionResult | None = None
    judge: JudgeRecord | None = None
    matches: list[ClaimMatch] = []
    extraction_error: StepError | None = None
    verification: VerificationResult | None = None
    verification_error: StepError | None = None

    @property
    def extract_completed(self) -> bool:
        return self.extraction is not None and self.extraction_error is None

    @property
    def verify_completed(self) -> bool:
        return self.verification is not None and self.verification_error is None


def match_claims(item: Item, extraction: ExtractionResult, answer: JudgeAnswer) -> list[ClaimMatch]:
    """One `ClaimMatch` per extracted claim, in `idx` order, from a judge answer that passed `answer_problems`."""
    labels = _labels(item)
    by_index = {m.extracted_index: m for m in answer.matches}
    matches: list[ClaimMatch] = []
    for claim in sorted(extraction.claims, key=lambda c: c.idx):
        judged = by_index[claim.idx]
        keys = list(judged.expected_keys)
        kind: MatchKind = "expected" if keys else "trap" if judged.trap_index is not None else "extra"
        mentions = [m for key in keys for m in labels[key].must_mention]
        matches.append(
            ClaimMatch(
                extracted_idx=claim.idx,
                kind=kind,
                expected_keys=keys,
                trap_index=judged.trap_index if kind == "trap" else None,
                atomic=len(keys) == 1 if kind == "expected" else None,
                coref_ok=all(m in claim.text for m in mentions) if mentions else None,
            )
        )
    return matches


class CategoryScores(BaseModel):
    """Extraction ratios and counts pooled over a group of completed items (spec 0006, AC-7)."""

    model_config = ConfigDict(frozen=True)

    recall: Ratio
    precision: Ratio
    trap_rate: Ratio
    atomicity: Ratio
    coreference: Ratio
    span_located_rate: Ratio
    extracted: int
    expected: int
    traps: int
    extras: int
    duplicate_matches: int
    required_keys: int
    optional_keys_matched: int
    items: int


class ExtractionScores(CategoryScores):
    by_category: dict[AdversarialCategory, CategoryScores] = {}
    """Per adversarial category (AC-8); empty for seeded."""


@dataclass
class _ExtractCounts:
    items: int = 0
    extracted: int = 0
    expected: int = 0
    traps: int = 0
    extras: int = 0
    duplicate_matches: int = 0
    required_keys: int = 0
    required_matched: int = 0
    optional_keys_matched: int = 0
    atomic: int = 0
    coref_ok: int = 0
    coref_checked: int = 0
    span_located: int = 0

    def add(self, other: "_ExtractCounts") -> None:
        for f in fields(self):
            setattr(self, f.name, getattr(self, f.name) + getattr(other, f.name))

    def scores(self) -> dict[str, Ratio | int]:
        return {
            "recall": Ratio.of(self.required_matched, self.required_keys),
            "precision": Ratio.of(self.expected, self.extracted),
            "trap_rate": Ratio.of(self.traps, self.extracted),
            "atomicity": Ratio.of(self.atomic, self.expected),
            "coreference": Ratio.of(self.coref_ok, self.coref_checked),
            "span_located_rate": Ratio.of(self.span_located, self.extracted),
            "extracted": self.extracted,
            "expected": self.expected,
            "traps": self.traps,
            "extras": self.extras,
            "duplicate_matches": self.duplicate_matches,
            "required_keys": self.required_keys,
            "optional_keys_matched": self.optional_keys_matched,
            "items": self.items,
        }


def _item_counts(item: Item, run: ItemRun) -> _ExtractCounts:
    assert run.extraction is not None  # only completed items are counted
    matched = Counter(key for m in run.matches if m.kind == "expected" for key in m.expected_keys)
    required = [c.key for c in item.claims if c.tier == "required"]
    optional = [c.key for c in item.claims if c.tier == "optional"]
    kinds = Counter(m.kind for m in run.matches)
    checked = [m.coref_ok for m in run.matches if m.coref_ok is not None]
    return _ExtractCounts(
        items=1,
        extracted=len(run.extraction.claims),
        expected=kinds["expected"],
        traps=kinds["trap"],
        extras=kinds["extra"],
        duplicate_matches=sum(n - 1 for n in matched.values() if n > 1),
        required_keys=len(required),
        required_matched=sum(1 for key in required if matched[key]),
        optional_keys_matched=sum(1 for key in optional if matched[key]),
        atomic=sum(1 for m in run.matches if m.atomic),
        coref_ok=sum(checked),
        coref_checked=len(checked),
        span_located=sum(1 for c in run.extraction.claims if c.span_match != "none"),
    )


def extraction_scores(items: Sequence[ItemRun], dataset: Dataset) -> ExtractionScores:
    """Pool the extract step over `items` whose extract step completed (micro averaged), with a per category split."""
    by_id = {i.id: i for i in dataset.items}
    total = _ExtractCounts()
    per_category: dict[AdversarialCategory, _ExtractCounts] = {}
    for run in items:
        if not run.extract_completed:
            continue
        counts = _item_counts(by_id[run.item_id], run)
        total.add(counts)
        if run.category is not None:
            per_category.setdefault(run.category, _ExtractCounts()).add(counts)
    return ExtractionScores.model_validate(
        {
            **total.scores(),
            "by_category": {
                c: CategoryScores.model_validate(per_category[c].scores()) for c in CATEGORIES if c in per_category
            },
        }
    )


class AgreementLevel(BaseModel):
    model_config = ConfigDict(frozen=True)

    level: str
    """`"<top>/<k>"`, e.g. `"3/3"`."""
    top: int
    k: int
    accuracy: Ratio


class VerificationScores(BaseModel):
    """Verification on the labelled claims of the completed items (spec 0006, AC-10)."""

    model_config = ConfigDict(frozen=True)

    accuracy: Ratio
    failure_rate: Ratio
    unverifiable_rate: Ratio
    labelled_unverifiable_rate: Ratio
    mean_agreement: float | None
    confusion: dict[Verdict, dict[Outcome, int]]
    """Rows are the label, columns the outcome."""
    by_agreement: list[AgreementLevel]
    refuted_by_seed_kind: dict[SeedKind, Ratio]
    items: int
    claims: int
    verified: int
    failed: int
    k: int


def _labels(item: Item) -> dict[str, ExpectedClaim]:
    return {c.key: c for c in item.claims}


def verification_scores(items: Sequence[ItemRun], dataset: Dataset, k: int) -> VerificationScores:
    """Pool the verify step over `items` whose verify step completed. Claim IDs are the label keys."""
    by_id = {i.id: i for i in dataset.items}
    confusion: dict[Verdict, dict[Outcome, int]] = {v: dict.fromkeys(OUTCOMES, 0) for v in VERDICTS}
    claims = verified = failed = correct = predicted_unverifiable = labelled_unverifiable = 0
    agreements: list[float] = []
    levels: dict[int, list[int]] = {}  # top -> [correct, verified]
    seeds: dict[SeedKind, list[int]] = {}  # kind -> [predicted refuted, verified]
    completed = [i for i in items if i.verify_completed]
    for run in completed:
        assert run.verification is not None  # narrowed by `verify_completed`
        labels = _labels(by_id[run.item_id])
        for verdict in run.verification.verdicts:
            label = labels[verdict.claim_id]
            claims += 1
            labelled_unverifiable += label.verdict == "unverifiable"
            seed = seeds.setdefault(label.seed.kind, [0, 0]) if label.seed is not None else None
            if verdict.status == "failed" or verdict.verdict is None or verdict.agreement is None:
                failed += 1
                confusion[label.verdict]["failed"] += 1
                continue
            verified += 1
            hit = verdict.verdict == label.verdict
            correct += hit
            predicted_unverifiable += verdict.verdict == "unverifiable"
            confusion[label.verdict][verdict.verdict] += 1
            agreements.append(verdict.agreement)
            level = levels.setdefault(round(verdict.agreement * k), [0, 0])
            level[0] += hit
            level[1] += 1
            if seed is not None:
                seed[0] += verdict.verdict == "refuted"
                seed[1] += 1
    return VerificationScores(
        accuracy=Ratio.of(correct, verified),
        failure_rate=Ratio.of(failed, claims),
        unverifiable_rate=Ratio.of(predicted_unverifiable, verified),
        labelled_unverifiable_rate=Ratio.of(labelled_unverifiable, claims),
        mean_agreement=sum(agreements) / len(agreements) if agreements else None,
        confusion=confusion,
        by_agreement=[
            AgreementLevel(level=f"{top}/{k}", top=top, k=k, accuracy=Ratio.of(*levels[top]))
            for top in sorted(levels, reverse=True)
        ],
        refuted_by_seed_kind={kind: Ratio.of(*seeds[kind]) for kind in sorted(seeds)},
        items=len(completed),
        claims=claims,
        verified=verified,
        failed=failed,
        k=k,
    )


def _ratio_fields(scores: BaseModel) -> dict[str, Ratio]:
    return {name: value for name, value in scores if isinstance(value, Ratio)}


def ratio_values(scores: BaseModel) -> dict[str, float | None]:
    """Every top level `Ratio` field's value, plus `mean_agreement` when the scores have it, in field order."""
    values: dict[str, float | None] = {name: r.value for name, r in _ratio_fields(scores).items()}
    if isinstance(scores, VerificationScores):
        values["mean_agreement"] = scores.mean_agreement
    return values


def deltas(run: BaseModel, baseline: BaseModel) -> dict[str, float | None]:
    """Run value minus baseline value per top level ratio (and `mean_agreement`); null when either side is null."""
    ours, theirs = ratio_values(run), ratio_values(baseline)
    out: dict[str, float | None] = {}
    for name, value in ours.items():
        other = theirs.get(name)
        out[name] = None if value is None or other is None else value - other
    return out
