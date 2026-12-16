"""Eval scores (spec 0006): pure functions over stored results. Every number is computed here, never by an LLM.

Counts are pooled over the completed items (micro averaged). Each ratio keeps its numerator and denominator,
and its value is null when the denominator is 0.
"""

from collections.abc import Sequence
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, NonNegativeInt, model_validator

from factcheck.evals.datasets import Dataset, ExpectedClaim, Item, SeedKind
from factcheck.models import ExtractionResult, Verdict, VerificationResult

type Outcome = Verdict | Literal["failed"]
type EvalStep = Literal["extract", "verify"]
type CallStep = Literal["extract", "judge", "verify"]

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


class ItemRun(BaseModel):
    """What one item's chosen steps produced. A step is completed when its result is set and its error is not."""

    model_config = ConfigDict(frozen=True)

    item_id: str
    article_id: str
    category: str | None
    extraction: ExtractionResult | None = None
    extraction_error: StepError | None = None
    verification: VerificationResult | None = None
    verification_error: StepError | None = None

    @property
    def verify_completed(self) -> bool:
        return self.verification is not None and self.verification_error is None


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
