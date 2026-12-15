"""Report synthesis (spec 0004): a code written count sentence plus 1 to 3 sentences of checked LLM commentary.

The model never writes a count. Its commentary is checked by `commentary_problems`; one retry, with the
problems fed back, is shared between a malformed answer and a failed check. A second rejection raises
`SummaryCheckError`. Every other `LLMError` propagates unchanged.
"""

import json
import time
from dataclasses import dataclass
from typing import Literal

import structlog

from factcheck.config import Settings
from factcheck.llm.client import LLMBadOutput, LLMClient, LLMError, LLMResult, Message
from factcheck.models import (
    NO_CLAIMS_SUMMARY,
    ExtractionResult,
    Report,
    SynthAnswer,
    VerificationResult,
    count_sentence,
)
from factcheck.pipeline.extract import article_id_for, normalize_line_endings
from factcheck.pipeline.numbers import commentary_problems
from factcheck.prompts.registry import render

log = structlog.get_logger(__name__)

_ATTEMPTS: tuple[Literal[1, 2], ...] = (1, 2)


@dataclass(frozen=True)
class SynthAttemptFailure:
    """One rejected attempt. Holds model text, so it is never logged, printed, or dumped to JSON."""

    commentary: str | None
    """The stripped commentary, or None for `LLMBadOutput`."""
    error_type: str | None
    """`"LLMBadOutput"`, or None for a check failure."""
    problems: tuple[str, ...]
    """`commentary_problems` output; empty for `LLMBadOutput`."""


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


class SummaryCheckError(Exception):
    """Both synthesis attempts were rejected. The message holds counts only, never model text."""

    def __init__(self, attempts: list[SynthAttemptFailure]) -> None:
        bad = sum(1 for a in attempts if a.error_type is not None)
        checks = len(attempts) - bad
        super().__init__(f"summary rejected twice: {_plural(checks, 'check failure')}, {_plural(bad, 'bad output')}")
        self.attempts = attempts


def _check_inputs(article_text: str, extraction: ExtractionResult, verification: VerificationResult) -> None:
    """Caller bugs, caught before any spend."""
    if extraction.article_id != verification.article_id:
        raise ValueError("extraction and verification belong to different articles")
    if article_id_for(article_text) != extraction.article_id:
        raise ValueError("article_text does not match the extraction's article_id")
    if {v.claim_id for v in verification.verdicts} != {c.id for c in extraction.claims}:
        raise ValueError("verification verdicts must cover exactly the extracted claims")
    if verification.totals.failed:
        raise ValueError("cannot synthesise over failed claims; skip synthesis when totals.failed > 0")


def verdict_rows(extraction: ExtractionResult, verification: VerificationResult) -> list[dict[str, object]]:
    """One row per claim in `idx` order: what the model sees about each verdict, and nothing more."""
    verdicts = {v.claim_id: v for v in verification.verdicts}
    return [
        {
            "idx": c.idx,
            "claim": c.text,
            "verdict": verdicts[c.id].verdict,
            "confidence": verdicts[c.id].confidence,
        }
        for c in sorted(extraction.claims, key=lambda c: c.idx)
    ]


def _elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


async def synthesize_report(
    article_text: str,
    extraction: ExtractionResult,
    verification: VerificationResult,
    *,
    client: LLMClient,
    settings: Settings,
) -> Report:
    """Build the article's `Report`.

    Raises `ValueError` (caller bug) or `PromptError` before any call, `SummaryCheckError` when both attempts
    are rejected, and any `LLMError` other than `LLMBadOutput` unchanged.
    """
    _check_inputs(article_text, extraction, verification)
    cfg = settings.synth
    prompt_id = settings.prompt_id("synth")
    totals = verification.totals

    with structlog.contextvars.bound_contextvars(
        article_id=extraction.article_id, prompt_id=prompt_id, model=cfg.model
    ):
        if totals.total == 0:
            log.info("synth.template")
            return Report(
                article_id=extraction.article_id,
                summary=NO_CLAIMS_SUMMARY,
                source="template",
                totals=totals,
                attempts=0,
            )

        rows = verdict_rows(extraction, verification)
        claim_texts = [str(r["claim"]) for r in rows]
        variables = {
            "article_text": normalize_line_endings(article_text).strip(),
            "verdicts_json": json.dumps(rows, ensure_ascii=False, indent=2),
        }

        def messages_for(problems: list[str]) -> list[Message]:
            return render(prompt_id, allow_unlocked=settings.allow_unlocked_prompts, problems=problems, **variables)

        messages = messages_for([])
        log.info("synth.started", claims=len(rows))
        started = time.perf_counter()
        failures: list[SynthAttemptFailure] = []
        tokens_in = tokens_out = 0

        for attempt in _ATTEMPTS:
            if attempt > 1:
                messages = messages_for(list(failures[-1].problems))
            try:
                result: LLMResult[SynthAnswer] = await client.complete(
                    prompt_id=prompt_id,
                    messages=messages,
                    schema=SynthAnswer,
                    model=cfg.model,
                    reasoning_effort=cfg.effort,
                    max_output_tokens=cfg.max_output_tokens,
                )
            except LLMBadOutput:
                failures.append(SynthAttemptFailure(commentary=None, error_type="LLMBadOutput", problems=()))
                reason = "bad_output"
            except LLMError as exc:
                log.error("synth.failed", error_type=type(exc).__name__, attempt=attempt)
                raise
            else:
                tokens_in += result.tokens_in
                tokens_out += result.tokens_out
                commentary = result.parsed.commentary.strip()
                problems = commentary_problems(commentary, claim_texts)
                if not problems:
                    report = Report(
                        article_id=extraction.article_id,
                        summary=f"{count_sentence(totals)} {commentary}",
                        commentary=commentary,
                        source="llm",
                        totals=totals,
                        prompt_id=result.prompt_id,
                        model=result.model,
                        attempts=attempt,
                        tokens_in=tokens_in,
                        tokens_out=tokens_out,
                        latency_ms=_elapsed_ms(started),
                        raw_response=result.raw_response,
                    )
                    log.info(
                        "synth.completed",
                        source=report.source,
                        attempts=report.attempts,
                        tokens_in=report.tokens_in,
                        tokens_out=report.tokens_out,
                        latency_ms=report.latency_ms,
                    )
                    return report
                failures.append(SynthAttemptFailure(commentary=commentary, error_type=None, problems=tuple(problems)))
                reason = "check_failed"
            if attempt < _ATTEMPTS[-1]:
                log.info("synth.retry", reason=reason, problem_count=len(failures[-1].problems))

        log.warning("synth.check_failed", attempts=len(failures))
        raise SummaryCheckError(failures)
