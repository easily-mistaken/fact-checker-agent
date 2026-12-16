"""The eval judge (spec 0006, AC-4 and AC-5): one `judge@v1` call maps each extracted claim to labels.

The judge only says which labelled claim an extracted claim states. Its answer is checked strictly against the
item and is never repaired: an invalid answer (or `LLMBadOutput`) gets one retry with the problems fed back,
and a second rejection raises `JudgeInvalid`. Every other `LLMError` propagates unchanged.
"""

import time
from collections import Counter
from typing import Literal

import structlog
from pydantic import BaseModel, ConfigDict

from factcheck.config import Settings
from factcheck.evals.datasets import Item
from factcheck.llm.client import LLMBadOutput, LLMClient, LLMError, LLMResult, Message
from factcheck.models import ExtractionResult
from factcheck.prompts.registry import render

log = structlog.get_logger(__name__)

_ATTEMPTS: tuple[Literal[1, 2], ...] = (1, 2)


# LLM schema for `judge@v1`. The docstrings reach the model as schema descriptions. Every field is required and
# unconstrained (strict Structured Outputs); the rules are checked in code by `answer_problems`.
class JudgeMatch(BaseModel):
    """What one extracted claim states: labelled keys, a trap, or neither."""

    model_config = ConfigDict(frozen=True, use_attribute_docstrings=True)

    extracted_index: int
    """The number after E of the extracted claim."""
    expected_keys: list[str]
    """Every labelled key whose whole fact this claim states; empty if none."""
    trap_index: int | None
    """The number after T of the trap this claim restates, or null."""


class JudgeAnswer(BaseModel):
    """One entry per extracted claim."""

    model_config = ConfigDict(frozen=True)

    matches: list[JudgeMatch]


class JudgeRecord(BaseModel):
    """A validated judge answer and what it cost, summed over both attempts."""

    model_config = ConfigDict(frozen=True)

    prompt_id: str
    model: str
    """Provider snapshot of the accepted attempt."""
    attempts: Literal[1, 2]
    tokens_in: int
    tokens_out: int
    latency_ms: int
    """Wall time from the first call's start to the last call's end."""
    raw_response: str
    answer: JudgeAnswer


class JudgeInvalid(Exception):
    """Both judge attempts were rejected. `problems` lists why the last one was."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("judge answer rejected twice: " + "; ".join(problems))
        self.problems = problems


def answer_problems(answer: JudgeAnswer, *, extracted: int, keys: list[str], traps: int) -> list[str]:
    """Every reason `answer` is invalid for an item with these extracted claims, keys, and traps. Empty if valid."""
    problems: list[str] = []
    indexes = Counter(m.extracted_index for m in answer.matches)
    wanted = set(range(extracted))
    missing = sorted(wanted - indexes.keys())
    if missing:
        problems.append(f"no entry for extracted claims {', '.join(f'E{i}' for i in missing)}")
    unknown = sorted(i for i in indexes if i not in wanted)
    if unknown:
        problems.append(f"extracted_index {', '.join(map(str, unknown))} is not between 0 and {extracted - 1}")
    repeated = sorted(i for i, n in indexes.items() if n > 1 and i in wanted)
    if repeated:
        problems.append(f"more than one entry for extracted claims {', '.join(f'E{i}' for i in repeated)}")
    known = set(keys)
    for m in answer.matches:
        where = f"E{m.extracted_index}"
        for key, n in Counter(m.expected_keys).items():
            if key not in known:
                problems.append(f"{where}: {key!r} is not one of the labelled keys")
            if n > 1:
                problems.append(f"{where}: key {key!r} is listed {n} times")
        if m.trap_index is not None and not 0 <= m.trap_index < traps:
            allowed = f"0 to {traps - 1}" if traps else "this item has no traps"
            problems.append(f"{where}: trap_index {m.trap_index} is out of range ({allowed})")
        if m.expected_keys and m.trap_index is not None:
            problems.append(f"{where}: has both expected_keys and trap_index; set one or neither")
    return problems


def judge_messages(item: Item, extraction: ExtractionResult, settings: Settings) -> list[Message]:
    """The `judge@v1` prompt: article, labelled claims as `key: text`, traps as `T<i>: quote`, claims as `E<idx>`."""
    return render(
        settings.prompt_id("judge"),
        allow_unlocked=settings.allow_unlocked_prompts,
        article_text=item.article_text,
        expected=[{"key": c.key, "text": c.text} for c in item.claims],
        traps=[{"index": i, "quote": t.quote} for i, t in enumerate(item.traps)],
        extracted=[{"idx": c.idx, "text": c.text} for c in sorted(extraction.claims, key=lambda c: c.idx)],
    )


def feedback_message(problems: list[str]) -> Message:
    lines = "\n".join(f"- {p}" for p in problems)
    return Message(
        role="user",
        content=(
            f"Your previous answer was rejected for these reasons:\n{lines}\n"
            "Answer again: exactly one entry per extracted claim, using only the labelled keys and trap numbers given."
        ),
    )


async def judge_item(item: Item, extraction: ExtractionResult, *, client: LLMClient, settings: Settings) -> JudgeRecord:
    """Map the item's extracted claims (at least one) to its labels with up to two `judge@v1` calls.

    Raises `PromptError` before any call, `JudgeInvalid` after two rejected answers, and any `LLMError` other
    than `LLMBadOutput` unchanged.
    """
    if not extraction.claims:
        raise ValueError("the judge needs at least one extracted claim")
    cfg = settings.judge
    prompt_id = settings.prompt_id("judge")
    keys = [c.key for c in item.claims]
    messages = judge_messages(item, extraction, settings)

    with structlog.contextvars.bound_contextvars(prompt_id=prompt_id, model=cfg.model):
        started = time.perf_counter()
        tokens_in = tokens_out = 0
        problems: list[str] = []
        for attempt in _ATTEMPTS:
            sent = messages if attempt == 1 else [*messages, feedback_message(problems)]
            try:
                result: LLMResult[JudgeAnswer] = await client.complete(
                    prompt_id=prompt_id,
                    messages=sent,
                    schema=JudgeAnswer,
                    model=cfg.model,
                    reasoning_effort=cfg.effort,
                    max_output_tokens=cfg.max_output_tokens,
                )
            except LLMBadOutput as exc:
                problems = [f"the output was not valid for the schema: {exc}"]
            except LLMError:
                raise
            else:
                tokens_in += result.tokens_in
                tokens_out += result.tokens_out
                problems = answer_problems(
                    result.parsed, extracted=len(extraction.claims), keys=keys, traps=len(item.traps)
                )
                if not problems:
                    return JudgeRecord(
                        prompt_id=result.prompt_id,
                        model=result.model,
                        attempts=attempt,
                        tokens_in=tokens_in,
                        tokens_out=tokens_out,
                        latency_ms=round((time.perf_counter() - started) * 1000),
                        raw_response=result.raw_response,
                        answer=result.parsed,
                    )
            if attempt < _ATTEMPTS[-1]:
                log.info("evals.judge_retry", problem_count=len(problems))
        raise JudgeInvalid(problems)
