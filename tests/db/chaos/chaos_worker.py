"""A chaos worker process (spec 0012, AC-6): the real `run_worker` with `FaultyLLM`, killed by `test_chaos_kill.py`.

Run as `sys.executable chaos_worker.py --database-url ... --seed N --worker-id ID --call-log PATH`. It runs until
SIGTERM (exit 0) or SIGKILL. Every request goes to the call log as a flushed JSON line before it is answered,
faulted, held, or killed on; structlog writes JSON lines to stderr. It refuses a database whose name lacks `test`
(exit 2), reads no `.env`, and never builds the OpenAI client, so it needs no key.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]  # `tests/` has no packages: reach the support modules by path


def main(argv: list[str]) -> int:
    import argparse
    import asyncio
    import logging
    import signal
    from collections import Counter

    import structlog
    from chaos_support import (
        VICTIM_LLM_ATTEMPTS,
        FaultLog,
        FaultPlan,
        FaultyLLM,
        FileCallLog,
        HoldGate,
        chaos_fake,
        chaos_settings,
    )
    from sqlalchemy.engine import make_url

    from factcheck.db.store import PostgresStore
    from factcheck.llm.limiter import RateLimiter
    from factcheck.llm.retry import RetryingLLMClient
    from factcheck.worker.loop import run_worker

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--call-log", type=Path, required=True)
    parser.add_argument("--fault-rate", type=float, default=0.10)
    parser.add_argument("--die-on", choices=("extract", "synth"))
    parser.add_argument("--hold-claims", type=int, help="answer every verify request of claims below this index")
    parser.add_argument("--hold-partial", type=int, default=0, help="answer this many of the next claim's requests")
    parser.add_argument("--hold-after", type=int, help="answer this many verify requests, then hold the rest")
    args = parser.parse_args(argv)  # exits 2 on bad arguments

    database = make_url(args.database_url).database or ""
    if "test" not in database:
        print(f"chaos_worker: refusing database {database!r}: its name must contain 'test'", file=sys.stderr)
        return 2

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(sys.stderr),
    )
    counts_votes = args.hold_claims is not None or args.hold_after is not None
    # A victim killed at a count of ok votes must not lose a vote to exhausted retries, or its stage never comes.
    settings = chaos_settings(args.database_url, llm_max_attempts=VICTIM_LLM_ATTEMPTS if counts_votes else None)
    gate = HoldGate(
        die_on=args.die_on, hold_claims=args.hold_claims, hold_partial=args.hold_partial, hold_after=args.hold_after
    )

    async def run(calls: FileCallLog) -> int:
        store = await PostgresStore.connect(settings)
        inner = FaultyLLM(
            chaos_fake(),
            plan=FaultPlan(args.seed, args.fault_rate),
            worker_id=args.worker_id,
            counts=Counter(),
            calls=calls,
            faults=FaultLog(),
            gate=gate,
        )
        client = RetryingLLMClient(inner=inner, limiter=RateLimiter.from_config(settings.llm), config=settings.llm)
        stop = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
        try:
            await run_worker(
                store=store, client=client, settings=settings, stop=stop, once=False, worker_id=args.worker_id
            )
        finally:
            await client.aclose()
            await store.aclose()
        return 0

    with args.call_log.open("a", encoding="utf-8") as handle:
        return asyncio.run(run(FileCallLog(handle)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
