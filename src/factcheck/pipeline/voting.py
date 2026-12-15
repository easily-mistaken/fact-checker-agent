"""Turn one claim's k votes into its verdict (spec 0003, tally rule). Pure, no I/O.

A verdict needs a strict majority of all k votes, failed votes included in k. No majority with every vote
back is a real split (`unverifiable`, low confidence). No majority with a failed vote is `failed`: the missing
vote might have decided it, and `unverifiable` must stay a model judgment, never an outage.
"""

from collections.abc import Sequence

from factcheck.models import ClaimVerdict, Verdict, VerdictCounts, Vote

VERDICTS: tuple[Verdict, ...] = ("supported", "refuted", "unverifiable")
NO_REASONING = "No reasoning given."


def winning_verdict(counts: VerdictCounts, k: int) -> Verdict | None:
    """The verdict with more than k / 2 votes, if any (at most one can have that)."""
    return next((v for v in VERDICTS if counts.of(v) * 2 > k), None)


def justification_for(votes: Sequence[Vote], winner: Verdict) -> str:
    """Reasoning of the lowest `sample_idx` winning vote that has any; else a fixed placeholder."""
    for vote in sorted(votes, key=lambda v: v.sample_idx):
        if vote.status == "ok" and vote.verdict == winner and vote.reasoning and vote.reasoning.strip():
            return vote.reasoning.strip()
    return NO_REASONING


def split_text(counts: VerdictCounts) -> str:
    """`Votes split: 1 supported, 1 refuted, 1 unverifiable`, zero counts omitted."""
    parts = [f"{counts.of(v)} {v}" for v in VERDICTS if counts.of(v)]
    return "Votes split: " + ", ".join(parts)


def tally(claim_id: str, votes: Sequence[Vote], k: int) -> ClaimVerdict:
    """Decide one claim from exactly k votes. Raises `ValueError` on a wrong vote count or mixed claim IDs."""
    if k < 1 or len(votes) != k:
        raise ValueError(f"claim {claim_id} needs exactly k={k} votes, got {len(votes)}")
    if any(v.claim_id != claim_id for v in votes):
        raise ValueError(f"every vote must belong to claim {claim_id}")

    ordered = sorted(votes, key=lambda v: v.sample_idx)
    counts = VerdictCounts.of_votes(ordered)

    winner = winning_verdict(counts, k)
    if winner is not None:
        count = counts.of(winner)
        return ClaimVerdict(
            claim_id=claim_id,
            status="verified",
            verdict=winner,
            agreement=count / k,
            confidence="high" if count == k else "medium",
            justification=justification_for(ordered, winner),
            counts=counts,
            votes=ordered,
        )

    if counts.failed:
        return ClaimVerdict(claim_id=claim_id, status="failed", counts=counts, votes=ordered)

    return ClaimVerdict(
        claim_id=claim_id,
        status="verified",
        verdict="unverifiable",
        agreement=max(counts.of(v) for v in VERDICTS) / k,
        confidence="low",
        justification=split_text(counts),
        counts=counts,
        votes=ordered,
    )
