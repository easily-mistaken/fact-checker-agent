"""`run_vote_tasks` (spec 0009, AC-2): only the owed votes, each handed over as it lands, one exception out.

`FakeLLMClient` with no delay finishes a call without yielding, so tasks started together all run their first
step in the same loop pass. That is how two sibling failures are produced "at once" below.
"""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
import structlog
from structlog.testing import capture_logs
from verify_support import AID, PROMPT, answer, claim, claim_text_of, make, per_claim_responder

import factcheck.pipeline.verify as verify_module
from factcheck.llm.client import LLMRequestError, LLMTimeout
from factcheck.llm.fake import FakeCall, FakeLLMClient
from factcheck.models import Vote, VoteTask
from factcheck.pipeline.verify import run_vote_tasks
from factcheck.store import StoreUnavailable

A = "Claim number 0."
B = "Claim number 1."


def task(idx: int, sample_idx: int, *, article_id: str = AID) -> VoteTask:
    return VoteTask(claim=claim(idx, article_id=article_id), sample_idx=sample_idx)


class Saved:
    """An `on_vote` that records each vote, or raises for chosen (claim, sample) pairs."""

    def __init__(self, raises: dict[tuple[str, int], Exception] | None = None) -> None:
        self.votes: list[Vote] = []
        self.raises = raises or {}
        self.hook: Callable[[Vote], object] | None = None

    async def __call__(self, vote: Vote) -> bool:
        if self.hook is not None:
            self.hook(vote)
        error = self.raises.get((vote.claim_id, vote.sample_idx))
        if error is not None:
            raise error
        self.votes.append(vote)
        return True


async def test_runs_exactly_the_given_tasks_in_task_order() -> None:
    fake = FakeLLMClient({PROMPT: lambda _: answer("SUPPORTED")})
    saved = Saved()
    tasks = [task(1, 2), task(0, 0), task(0, 2)]
    votes = await run_vote_tasks(tasks, on_vote=saved, client=fake, settings=make())
    assert [(v.claim_id, v.sample_idx) for v in votes] == [("claim-1", 2), ("claim-0", 0), ("claim-0", 2)]
    assert all(v.status == "ok" for v in votes)
    assert len(fake.calls) == 3
    assert sorted((v.claim_id, v.sample_idx) for v in saved.votes) == sorted((v.claim_id, v.sample_idx) for v in votes)


async def test_no_tasks_makes_no_call() -> None:
    fake = FakeLLMClient({})
    saved = Saved()
    assert await run_vote_tasks([], on_vote=saved, client=fake, settings=make()) == []
    assert fake.calls == []
    assert saved.votes == []


async def test_a_repeated_pair_is_refused_before_any_call() -> None:
    fake = FakeLLMClient({PROMPT: lambda _: answer()})
    with pytest.raises(ValueError, match="repeat"):
        await run_vote_tasks([task(0, 1), task(0, 1)], on_vote=Saved(), client=fake, settings=make())
    assert fake.calls == []


async def test_tasks_from_two_articles_are_refused_before_any_call() -> None:
    fake = FakeLLMClient({PROMPT: lambda _: answer()})
    tasks = [task(0, 0), task(1, 0, article_id="b" * 64)]
    with pytest.raises(ValueError, match="one article"):
        await run_vote_tasks(tasks, on_vote=Saved(), client=fake, settings=make())
    assert fake.calls == []


async def test_renders_the_prompt_once_per_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    rendered: list[str] = []
    real = verify_module.render

    def counting(prompt_id: str, **kwargs: Any) -> Any:
        rendered.append(kwargs["claim_text"])
        return real(prompt_id, **kwargs)

    monkeypatch.setattr(verify_module, "render", counting)
    fake = FakeLLMClient({PROMPT: lambda _: answer()})
    tasks = [task(0, 0), task(0, 1), task(1, 0), task(0, 2)]
    await run_vote_tasks(tasks, on_vote=Saved(), client=fake, settings=make())
    assert sorted(rendered) == [A, B]


async def test_each_vote_is_handed_over_as_it_lands() -> None:
    """With one vote delayed, the others reach `on_vote` while it is still in flight."""

    def delay(call: FakeCall) -> float:
        return 0.2 if claim_text_of(call) == B else 0.0

    fake = FakeLLMClient({PROMPT: lambda _: answer()}, delay_s=delay)
    saved = Saved()
    in_flight_at_save: dict[str, int] = {}
    saved.hook = lambda vote: in_flight_at_save.setdefault(f"{vote.claim_id}/{vote.sample_idx}", fake.in_flight)
    # The slow task is first, so its call is in flight before the fast ones start.
    await run_vote_tasks([task(1, 0), task(0, 0), task(0, 1)], on_vote=saved, client=fake, settings=make())
    assert in_flight_at_save["claim-0/0"] == 1
    assert in_flight_at_save["claim-0/1"] == 1
    assert [f"{v.claim_id}/{v.sample_idx}" for v in saved.votes][-1] == "claim-1/0"


async def test_a_transient_failure_is_a_failed_vote() -> None:
    fake = FakeLLMClient({PROMPT: per_claim_responder({A: [LLMTimeout("slow")]}, default=answer())})
    saved = Saved()
    votes = await run_vote_tasks([task(0, 0), task(1, 0)], on_vote=saved, client=fake, settings=make())
    assert [v.status for v in votes] == ["failed", "ok"]
    assert votes[0].error_type == "LLMTimeout"
    assert [v.status for v in saved.votes] == ["failed", "ok"]


async def test_a_request_error_cancels_the_rest_and_is_raised_unwrapped() -> None:
    def respond(call: FakeCall) -> Any:
        return LLMRequestError("bad key") if claim_text_of(call) == A else answer()

    def delay(call: FakeCall) -> float:
        return 0.01 if claim_text_of(call) == A else 5.0

    fake = FakeLLMClient({PROMPT: respond}, delay_s=delay)
    saved = Saved()
    with pytest.raises(LLMRequestError, match="bad key"):
        await run_vote_tasks([task(0, 0), task(1, 0), task(1, 1)], on_vote=saved, client=fake, settings=make())
    assert saved.votes == []  # the slow siblings were cancelled, never saved


async def test_an_on_vote_failure_cancels_the_rest_and_is_raised_unwrapped() -> None:
    def delay(call: FakeCall) -> float:
        return 0.0 if claim_text_of(call) == A else 5.0

    fake = FakeLLMClient({PROMPT: lambda _: answer()}, delay_s=delay)
    saved = Saved(raises={("claim-0", 0): StoreUnavailable("down")})
    with pytest.raises(StoreUnavailable, match="down"):
        await run_vote_tasks([task(0, 0), task(1, 0)], on_vote=saved, client=fake, settings=make())
    assert saved.votes == []


async def test_a_request_error_wins_over_a_sibling_store_failure() -> None:
    """Both fail in the same loop pass; the store failure is earlier in task order, the request error still wins."""

    def respond(call: FakeCall) -> Any:
        return LLMRequestError("bad key") if claim_text_of(call) == B else answer()

    fake = FakeLLMClient({PROMPT: respond})
    saved = Saved(raises={("claim-0", 0): StoreUnavailable("down")})
    with pytest.raises(LLMRequestError):
        await run_vote_tasks([task(0, 0), task(1, 0)], on_vote=saved, client=fake, settings=make())


async def test_otherwise_the_earliest_task_in_order_wins() -> None:
    fake = FakeLLMClient({PROMPT: lambda _: answer()})
    saved = Saved(raises={("claim-1", 0): StoreUnavailable("second"), ("claim-0", 0): ValueError("first")})
    with pytest.raises(ValueError, match="first"):
        await run_vote_tasks([task(0, 0), task(1, 0)], on_vote=saved, client=fake, settings=make())


async def test_an_outside_cancel_propagates() -> None:
    fake = FakeLLMClient({PROMPT: lambda _: answer()}, delay_s=5.0)
    running = asyncio.create_task(run_vote_tasks([task(0, 0)], on_vote=Saved(), client=fake, settings=make()))
    await asyncio.sleep(0.01)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running


async def test_logs_and_binds_the_context() -> None:
    fake = FakeLLMClient({PROMPT: per_claim_responder({B: [LLMTimeout("slow")]}, default=answer())})
    saved = Saved()
    bound: list[dict[str, Any]] = []
    saved.hook = lambda _: bound.append(structlog.contextvars.get_contextvars())
    settings = make()
    with capture_logs() as logs:
        await run_vote_tasks([task(0, 0), task(0, 1), task(1, 0)], on_vote=saved, client=fake, settings=settings)
    started = next(e for e in logs if e["event"] == "verify.tasks_started")
    completed = next(e for e in logs if e["event"] == "verify.tasks_completed")
    assert (started["tasks"], started["claims"]) == (3, 2)
    assert (completed["ok"], completed["failed"]) == (2, 1)
    assert (completed["tokens_in"], completed["tokens_out"]) == (60, 14)
    assert all(
        b["article_id"] == AID and b["prompt_id"] == PROMPT and b["model"] == settings.verify.model for b in bound
    )
