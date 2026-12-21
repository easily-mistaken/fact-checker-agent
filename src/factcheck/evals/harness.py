"""`run_eval` (spec 0006): run the chosen steps on every item of one set, concurrently, and score them.

The pipeline functions run unchanged. A failed step on one item is recorded on that item and never stops the
run; `LLMRequestError` (bad key, unknown model) aborts it. The LLM client's limiter paces and caps the calls.
"""

import asyncio
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import structlog

from factcheck.config import Settings, StepName
from factcheck.evals.datasets import Dataset, Item
from factcheck.evals.judge import JudgeInvalid, JudgeRecord, judge_item
from factcheck.evals.scoring import (
    CallStep,
    ClaimMatch,
    EvalStep,
    ItemRun,
    StepError,
    extraction_scores,
    match_claims,
    verification_scores,
)
from factcheck.evals.store import RunRecord, SettingsSnapshot
from factcheck.llm.client import LLMClient, LLMError, LLMRequestError
from factcheck.models import Claim, ExtractionResult, VerificationResult
from factcheck.pipeline.extract import ArticleInputError, extract_claims
from factcheck.pipeline.verify import verify_claims
from factcheck.prompts.registry import PromptError

log = structlog.get_logger(__name__)

EVAL_STEPS: tuple[EvalStep, ...] = ("extract", "verify")


@dataclass(frozen=True)
class Plan:
    """Upper bounds on the calls one run makes, before retries (spec 0006, AC-3)."""

    items: int
    extract: int
    judge: int
    verify: int
    k: int

    @property
    def total(self) -> int:
        return self.extract + self.judge + self.verify


def select_items(dataset: Dataset, item_ids: Collection[str] | None) -> list[Item]:
    """The set's items, limited to `item_ids` when given, in file order."""
    return [i for i in dataset.items if item_ids is None or i.id in item_ids]


def plan_for(dataset: Dataset, steps: Collection[EvalStep], item_ids: Collection[str] | None, k: int) -> Plan:
    items = select_items(dataset, item_ids)
    n = len(items) if "extract" in steps else 0
    claims = sum(len(i.claims) for i in items)
    return Plan(items=len(items), extract=n, judge=n, verify=claims * k if "verify" in steps else 0, k=k)


def used_steps(steps: Collection[EvalStep]) -> list[StepName]:
    """The settings steps the chosen eval steps call: extract also calls the judge."""
    used: list[StepName] = []
    if "extract" in steps:
        used.extend(("extract", "judge"))
    if "verify" in steps:
        used.append("verify")
    return used


def settings_snapshot(settings: Settings, steps: Collection[EvalStep]) -> SettingsSnapshot:
    """What else changes results besides prompt and model (spec 0006, AC-14)."""
    snapshot: SettingsSnapshot = {}
    for name in used_steps(steps):
        cfg = settings.step(name)
        snapshot[name] = {"effort": cfg.effort, "max_output_tokens": cfg.max_output_tokens}
    if "extract" in snapshot:
        snapshot["extract"]["fuzzy_min_score"] = settings.extract.fuzzy_min_score
        snapshot["extract"]["fuzzy_min_quote_chars"] = settings.extract.fuzzy_min_quote_chars
    return snapshot


def gold_claims(item: Item) -> list[Claim]:
    """One `Claim` per labelled claim (both tiers), in file order, with the gold span. The ID is the label key."""
    return [
        Claim(
            id=c.key,
            article_id=item.article_id,
            idx=idx,
            text=c.text,
            quote=c.quote,
            span_start=c.span_start,
            span_end=c.span_end,
            span_match="exact",
            span_score=100.0,
        )
        for idx, c in enumerate(item.claims)
    ]


class _Abort(Exception):
    """Carries an `LLMRequestError` out of the task group, with the call that raised it."""

    def __init__(self, step: CallStep, error: LLMRequestError) -> None:
        super().__init__(str(error))
        self.step: CallStep = step
        self.error = error


@dataclass
class _ItemState:
    item: Item
    extraction: ExtractionResult | None = None
    judge: JudgeRecord | None = None
    matches: list[ClaimMatch] = field(default_factory=list[ClaimMatch])
    extraction_error: StepError | None = None
    verification: VerificationResult | None = None
    verification_error: StepError | None = None
    finished: set[EvalStep] = field(default_factory=set[EvalStep])

    def to_run(self) -> ItemRun:
        return ItemRun(
            item_id=self.item.id,
            article_id=self.item.article_id,
            category=self.item.category,
            extraction=self.extraction,
            judge=self.judge,
            matches=self.matches,
            extraction_error=self.extraction_error,
            verification=self.verification,
            verification_error=self.verification_error,
        )


def _step_error(step: CallStep, exc: Exception) -> StepError:
    log.warning("evals.item_step_failed", step=step, error_type=type(exc).__name__)
    return StepError(step=step, error_type=type(exc).__name__, message=str(exc))


async def _extract(state: _ItemState, *, client: LLMClient, settings: Settings) -> None:
    """Extract with the real pipeline, then judge (skipped for zero claims) and match. A failure fails the step."""
    item = state.item
    with structlog.contextvars.bound_contextvars(item_id=item.id, article_id=item.article_id):
        try:
            extraction = await extract_claims(item.article_text, client=client, settings=settings)
        except LLMRequestError as exc:
            raise _Abort("extract", exc) from exc
        except (LLMError, ArticleInputError, PromptError) as exc:
            state.extraction_error = _step_error("extract", exc)
            state.finished.add("extract")
            return
        state.extraction = extraction
        if extraction.claims:
            try:
                judged = await judge_item(item, extraction, client=client, settings=settings)
            except LLMRequestError as exc:
                raise _Abort("judge", exc) from exc
            except (LLMError, JudgeInvalid, PromptError) as exc:
                state.extraction_error = _step_error("judge", exc)
                state.finished.add("extract")
                return
            state.judge = judged
            state.matches = match_claims(item, extraction, judged.answer)
        state.finished.add("extract")


async def _verify(state: _ItemState, *, client: LLMClient, settings: Settings) -> None:
    item = state.item
    with structlog.contextvars.bound_contextvars(item_id=item.id, article_id=item.article_id):
        try:
            state.verification = await verify_claims(
                item.article_id, gold_claims(item), client=client, settings=settings
            )
        except LLMRequestError as exc:
            raise _Abort("verify", exc) from exc
        except (LLMError, ValueError, PromptError) as exc:
            state.verification_error = _step_error("verify", exc)
        state.finished.add("verify")


def _tokens(run: ItemRun) -> tuple[int, int]:
    """Tokens the provider reported for one item's extraction, judge, and verification."""
    parts = [r for r in (run.extraction, run.judge, run.verification) if r is not None]
    return sum(r.tokens_in for r in parts), sum(r.tokens_out for r in parts)


def _first_abort(group: BaseExceptionGroup[_Abort]) -> _Abort:
    first = group.exceptions[0]
    return first if isinstance(first, _Abort) else _first_abort(first)


async def run_eval(
    dataset: Dataset,
    *,
    run_id: str,
    started_at: datetime,
    steps: Sequence[EvalStep],
    item_ids: Collection[str] | None,
    client: LLMClient,
    settings: Settings,
) -> RunRecord:
    """Run `steps` on the set's items (all, or `item_ids`) and return the record, not yet written.

    Never raises for an item failure. An `LLMRequestError` cancels the remaining work and is recorded as `aborted`.
    """
    chosen: list[EvalStep] = [s for s in EVAL_STEPS if s in steps]
    k = settings.votes_k
    plan = plan_for(dataset, chosen, item_ids, k)
    states = [_ItemState(item) for item in select_items(dataset, item_ids)]
    used = used_steps(chosen)
    clock = time.perf_counter()
    aborted: StepError | None = None

    with structlog.contextvars.bound_contextvars(run_id=run_id, dataset_ref=dataset.ref):
        log.info(
            "evals.run_started",
            items=plan.items,
            extract_calls=plan.extract,
            judge_calls=plan.judge,
            verify_calls=plan.verify,
        )
        try:
            async with asyncio.TaskGroup() as group:
                for state in states:
                    if "extract" in chosen:
                        group.create_task(_extract(state, client=client, settings=settings))
                    if "verify" in chosen:
                        group.create_task(_verify(state, client=client, settings=settings))
        except* _Abort as caught:
            abort = _first_abort(caught)
            aborted = StepError(step=abort.step, error_type=type(abort.error).__name__, message=str(abort.error))
            log.error("evals.run_aborted", step=abort.step, error_type=aborted.error_type)

        finished = [s for s in states if s.finished.issuperset(chosen)]
        items = sorted((s.to_run() for s in finished), key=lambda r: r.item_id)
        extraction = (
            extraction_scores(items, dataset)
            if "extract" in chosen and any(i.extract_completed for i in items)
            else None
        )
        verification = (
            verification_scores(items, dataset, k)
            if "verify" in chosen and any(i.verify_completed for i in items)
            else None
        )
        complete = (
            aborted is None
            and item_ids is None
            and len(items) == len(states)
            and all(i.extract_completed for i in items if "extract" in chosen)
            and all(i.verify_completed for i in items if "verify" in chosen)
        )
        tokens_in = sum(_tokens(i)[0] for i in items)
        tokens_out = sum(_tokens(i)[1] for i in items)
        log.info(
            "evals.run_finished",
            complete=complete,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=round((time.perf_counter() - clock) * 1000),
        )
        return RunRecord(
            run_id=run_id,
            started_at=started_at,
            finished_at=datetime.now(UTC),
            dataset_ref=dataset.ref,
            fingerprint=dataset.fingerprint,
            lock_state=dataset.lock_state,
            steps=chosen,
            item_filter=sorted(item_ids) if item_ids is not None else None,
            prompts={name: settings.prompt_id(name) for name in used},
            models={name: settings.step(name).model for name in used},
            settings=settings_snapshot(settings, chosen),
            k=k if "verify" in chosen else None,
            complete=complete,
            filtered=item_ids is not None,
            aborted=aborted,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            items=items,
            extraction=extraction,
            verification=verification,
        )
