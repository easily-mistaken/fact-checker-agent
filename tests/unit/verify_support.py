"""Shared builders for the verify tests (spec 0003): claims, votes, scripted answers, and a per claim responder.

`FakeLLMClient` keeps one FIFO queue per prompt ID, and every vote task shares `verify@v1`, so pop order depends
on scheduling. Scenarios aimed at one claim or one vote use `per_claim_responder` instead.
"""

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from factcheck.config import Settings
from factcheck.llm.fake import FakeCall, Outcome, Responder, fake_result
from factcheck.models import Claim, LLMVerdict, Verdict, VerifyAnswer, Vote

PROMPT = "verify@v1"
AID = "a" * 64
_CLAIM_TAG = re.compile(r"<claim>(.*?)</claim>", re.DOTALL)


def make(**kwargs: Any) -> Settings:
    """Offline settings that may render the verify prompt before it is locked."""
    kwargs.setdefault("allow_unlocked_prompts", True)
    # `_env_file` is a real pydantic-settings init argument that Pyright's model signature does not know.
    return Settings(_env_file=None, **kwargs)  # pyright: ignore[reportCallIssue]


def claim(idx: int, text: str | None = None, *, article_id: str = AID) -> Claim:
    return Claim(id=f"claim-{idx}", article_id=article_id, idx=idx, text=text or f"Claim number {idx}.", quote="q")


def answer(
    verdict: LLMVerdict = "SUPPORTED", *, confidence: float = 0.9, reasoning: str = "Because.", model: str = "snap-1"
) -> Outcome:
    parsed = VerifyAnswer(verdict=verdict, confidence=confidence, reasoning=reasoning)
    return fake_result(parsed, prompt_id=PROMPT, model=model, tokens_in=30, tokens_out=7, latency_ms=5)


def ok_vote(sample_idx: int, verdict: Verdict, *, claim_id: str = "claim-0", reasoning: str = "Because.") -> Vote:
    return Vote(
        claim_id=claim_id,
        sample_idx=sample_idx,
        status="ok",
        verdict=verdict,
        self_confidence=0.8,
        reasoning=reasoning,
        prompt_id=PROMPT,
        model="snap-1",
        tokens_in=30,
        tokens_out=7,
        latency_ms=5,
        raw_response="{}",
    )


def failed_vote(sample_idx: int, *, claim_id: str = "claim-0", attempts: Literal[1, 2] = 1) -> Vote:
    return Vote(
        claim_id=claim_id,
        sample_idx=sample_idx,
        status="failed",
        attempts=attempts,
        error_type="LLMTimeout",
        error="timed out",
        prompt_id=PROMPT,
        model="m",
        latency_ms=5,
    )


def claim_text_of(call: FakeCall) -> str:
    found = _CLAIM_TAG.search(call.messages[0].content)
    assert found is not None, "the verify prompt must wrap the claim in <claim> tags"
    return found.group(1)


def per_claim_responder(outcomes: Mapping[str, Sequence[Outcome]], *, default: Outcome | None = None) -> Responder:
    """Answer each call from the scripted outcomes for its claim text, in call order per claim.

    A claim with no script (or a used up one) gets `default`; with no default that is a test bug.
    """
    seen: defaultdict[str, int] = defaultdict(int)

    def respond(call: FakeCall) -> Outcome:
        text = claim_text_of(call)
        n = seen[text]
        seen[text] += 1
        script = outcomes.get(text, ())
        if n < len(script):
            return script[n]
        if default is None:
            raise LookupError(f"no scripted outcome #{n} for claim {text!r}")
        return default

    return respond
