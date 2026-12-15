"""Shared builders for the synthesis tests (spec 0004): a real extraction and verification pair, and synth answers."""

from collections.abc import Sequence

from verify_support import failed_vote, ok_vote

from factcheck.llm.fake import Outcome, fake_result
from factcheck.models import Claim, ExtractionResult, SynthAnswer, Verdict, VerdictCounts, VerificationResult
from factcheck.pipeline.extract import article_id_for
from factcheck.pipeline.voting import tally

PROMPT = "synth@v1"
TEXT = "Marie Curie was born in Warsaw in 1867.\r\nShe won the Nobel Prize in Physics in 1903.\n"
AID = article_id_for(TEXT)
CLAIM_TEXTS = (
    "Marie Curie was born in Warsaw in 1867.",
    "Marie Curie won the Nobel Prize in Physics in 1903.",
    "Marie Curie won two Nobel Prizes.",
)


def results(outcomes: Sequence[Verdict | None]) -> tuple[ExtractionResult, VerificationResult]:
    """One claim per outcome, in `idx` order; `None` makes that claim `failed`. Every vote agrees."""
    claims = [
        Claim(id=f"claim-{i}", article_id=AID, idx=i, text=CLAIM_TEXTS[i % len(CLAIM_TEXTS)], quote="q")
        for i in range(len(outcomes))
    ]
    verdicts = [
        tally(
            c.id,
            [failed_vote(s, claim_id=c.id) if o is None else ok_vote(s, o, claim_id=c.id) for s in range(3)],
            3,
        )
        for c, o in zip(claims, outcomes, strict=True)
    ]
    ok = [v for cv in verdicts for v in cv.votes if v.status == "ok"]
    extraction = ExtractionResult(
        article_id=AID,
        claims=claims,
        prompt_id="extract@v1",
        model="snap-x",
        tokens_in=100,
        tokens_out=50,
        latency_ms=10,
        raw_response="{}",
    )
    verification = VerificationResult(
        article_id=AID,
        verdicts=verdicts,
        totals=VerdictCounts.of_claims(verdicts),
        k=3,
        prompt_id="verify@v1",
        model="m",
        tokens_in=sum(v.tokens_in for v in ok),
        tokens_out=sum(v.tokens_out for v in ok),
        latency_ms=20,
    )
    return extraction, verification


def synth(commentary: str, *, model: str = "snap-s", tokens_in: int = 40, tokens_out: int = 12) -> Outcome:
    return fake_result(
        SynthAnswer(commentary=commentary), prompt_id=PROMPT, model=model, tokens_in=tokens_in, tokens_out=tokens_out
    )
