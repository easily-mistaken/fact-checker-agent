"""`factcheck` command line. Tables and JSON go to stdout; logs go to stderr.

Exit codes: 0 success, 1 run or LLM failure, 2 bad input or config.
"""

import asyncio
import json
import os
import re
import signal
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any, NoReturn

import structlog
import typer
from pydantic import ValidationError
from pydantic_settings import SettingsError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from factcheck.config import ConfigError, Settings, StepConfig, StepName, get_settings
from factcheck.db.migrate import MigrationError, current_revision, upgrade
from factcheck.db.store import PostgresStore
from factcheck.evals.datasets import DATASET_NAMES, Dataset, DatasetInvalid, DatasetName, check_datasets, lock_new
from factcheck.evals.harness import Plan, plan_for, run_eval, select_items, used_steps
from factcheck.evals.scoring import CategoryScores, EvalStep, ExtractionScores, Ratio, VerificationScores, deltas
from factcheck.evals.store import (
    BaselineInvalid,
    FoundBaseline,
    RunRecord,
    SettingsSnapshot,
    find_baseline,
    for_step,
    new_run_id,
    read_baseline,
    record_path,
    save_baseline,
    write_record,
)
from factcheck.llm import build_llm_client
from factcheck.llm.client import LLMClient, LLMError, LLMIncomplete, LLMRequestError, LLMResult
from factcheck.logging import configure_logging
from factcheck.models import (
    Article,
    ArticleResult,
    Claim,
    ClaimVerdict,
    ExtractionResult,
    PingResult,
    Report,
    VerdictCounts,
    VerificationResult,
)
from factcheck.pipeline.extract import ArticleInputError, canonical_article_text, extract_claims, validate_article
from factcheck.pipeline.synth import SummaryCheckError, synthesize_report
from factcheck.pipeline.verify import verify_claims
from factcheck.prompts.registry import PromptError, registry, render
from factcheck.store import StoreError, StoreIntegrityError
from factcheck.worker.loop import WorkerStop, run_worker
from factcheck.worker.plan import make_worker_id

app = typer.Typer(no_args_is_help=True, help="Fact check articles with LLM voting.")
prompts_app = typer.Typer(no_args_is_help=True, help="Manage versioned prompt files.")
app.add_typer(prompts_app, name="prompts")
evals_app = typer.Typer(no_args_is_help=True, help="Check, lock, and score against the hand labelled eval datasets.")
app.add_typer(evals_app, name="evals")
db_app = typer.Typer(no_args_is_help=True, help="Manage the Postgres schema (needs FACTCHECK_DATABASE_URL).")
app.add_typer(db_app, name="db")

out = Console()
err = Console(stderr=True)


def _settings() -> Settings:
    try:
        return get_settings()
    except (ValidationError, SettingsError) as exc:
        # SettingsError: an env value that is not valid JSON, e.g. a malformed FACTCHECK_LLM__MODEL_LIMITS.
        err.print(f"[red]Invalid configuration:[/red]\n{exc}")
        raise typer.Exit(2) from exc


@app.callback()
def main() -> None:
    settings = _settings()
    configure_logging(settings.log_format, settings.log_level)


@dataclass
class PingOutcome:
    steps: list[StepName]
    config: StepConfig
    result: LLMResult[PingResult] | None = None
    error: Exception | None = None


def ping_targets(settings: Settings, *, all_models: bool) -> list[tuple[list[StepName], StepConfig]]:
    """The ping step alone, or one target per distinct model across extract, verify, synth, and judge.

    With `all_models`, each model is pinged with the effort and output cap of the first step using it.
    """
    if not all_models:
        return [(["ping"], settings.step("ping"))]
    targets: dict[str, tuple[list[StepName], StepConfig]] = {}
    for name in ("extract", "verify", "synth", "judge"):
        cfg = settings.step(name)
        targets.setdefault(cfg.model, ([], cfg))[0].append(name)
    return list(targets.values())


async def run_pings(client: LLMClient, settings: Settings, *, all_models: bool) -> list[PingOutcome]:
    prompt_id = settings.prompt_id("ping")
    messages = registry.render(prompt_id, allow_unlocked=settings.allow_unlocked_prompts)

    async def one(steps: list[StepName], cfg: StepConfig) -> PingOutcome:
        outcome = PingOutcome(steps=steps, config=cfg)
        try:
            outcome.result = await client.complete(
                prompt_id=prompt_id,
                messages=messages,
                schema=PingResult,
                model=cfg.model,
                reasoning_effort=cfg.effort,
                max_output_tokens=cfg.max_output_tokens,
            )
        except LLMError as exc:
            outcome.error = exc
        return outcome

    async with asyncio.TaskGroup() as tg:
        tasks = [tg.create_task(one(steps, cfg)) for steps, cfg in ping_targets(settings, all_models=all_models)]
    return [t.result() for t in tasks]


@app.command()
def ping(
    all_models: bool = typer.Option(
        False, "--all-models", help="Ping every distinct model used by extract, verify, synth, and judge."
    ),
) -> None:
    """Make one typed call through the real adapter and show what came back."""
    settings = _settings()

    async def go() -> list[PingOutcome]:
        client = build_llm_client(settings)
        try:
            return await run_pings(client, settings, all_models=all_models)
        finally:
            await client.aclose()

    try:
        outcomes = asyncio.run(go())
    except (ConfigError, PromptError) as exc:
        err.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc

    table = Table(title=f"ping ({settings.prompt_id('ping')})")
    for column in ("steps", "model", "effort", "result", "snapshot", "parsed", "tokens in/out", "latency"):
        table.add_column(column, overflow="fold")
    for o in outcomes:
        r = o.result
        table.add_row(
            ", ".join(o.steps),
            o.config.model,
            o.config.effort or "(not sent)",
            "[green]pass[/green]" if r else f"[red]fail[/red] {type(o.error).__name__}: {o.error}",
            r.model if r else "",
            r.parsed.model_dump_json() if r else "",
            f"{r.tokens_in}/{r.tokens_out}" if r else "",
            f"{r.latency_ms} ms" if r else "",
        )
    out.print(table)
    if any(o.result is None for o in outcomes):
        raise typer.Exit(1)


def read_article(source: str) -> str:
    """Read UTF-8 text from a file path, or from stdin for `-`. A leading BOM is removed."""
    data = sys.stdin.buffer.read() if source == "-" else Path(source).read_bytes()
    return data.decode("utf-8-sig")


QUOTE_WIDTH = 60
EN_DASH = "\u2013"


def truncate(text: str, width: int = QUOTE_WIDTH) -> str:
    return text if len(text) <= width else text[: width - 1] + "\u2026"


def span_label(claim: Claim) -> str:
    """`exact 12<en dash>45`, `normalized ...`, `fuzzy 92.5 12<en dash>45`, or `none`."""
    if claim.span_match == "none":
        return "none"
    where = f"{claim.span_start}{EN_DASH}{claim.span_end}"
    if claim.span_match == "fuzzy":
        return f"fuzzy {claim.span_score:.1f} {where}"
    return f"{claim.span_match} {where}"


def extraction_footer(result: ExtractionResult) -> str:
    per_method = Counter(c.span_match for c in result.claims)
    spans = ", ".join(f"{m} {per_method[m]}" for m in ("exact", "normalized", "fuzzy", "none"))
    return "\n".join(
        [
            f"{len(result.claims)} claims · spans: {spans}",
            f"dropped: duplicates {result.duplicates_dropped}, invalid {result.invalid_dropped}"
            f" · flags: {', '.join(result.flags) or 'none'}",
            f"model {result.model} · prompt {result.prompt_id}"
            f" · tokens in/out {result.tokens_in}/{result.tokens_out} · latency {result.latency_ms} ms",
        ]
    )


def extraction_table(result: ExtractionResult) -> Table:
    table = Table(title=f"claims ({result.prompt_id})")
    for column in ("#", "claim", "quote", "span"):
        table.add_column(column, overflow="fold")
    for c in result.claims:
        # Text cells: markup in claim text (e.g. `[x]`) is printed literally, never interpreted.
        table.add_row(Text(str(c.idx)), Text(c.text), Text(truncate(c.quote)), Text(span_label(c)))
    return table


def exit_on_extract_llm_error(exc: LLMError) -> NoReturn:
    """An `LLMError` that ends a run before any table is printed: exit 1, with the extract cap hint."""
    err.print(Text(f"{type(exc).__name__}: {exc}"), style="red")
    if isinstance(exc, LLMIncomplete):
        err.print(Text("The output hit its token cap. Try raising FACTCHECK_EXTRACT__MAX_OUTPUT_TOKENS."))
    raise typer.Exit(1) from exc


def read_article_or_exit(source: str) -> str:
    try:
        return read_article(source)
    except (OSError, UnicodeDecodeError) as exc:
        err.print(Text(f"Cannot read the article from {source}: {exc}"), style="red")
        raise typer.Exit(2) from exc


def print_no_claims_notice() -> None:
    err.print(Text("No claims found: the model returned none, or every item was dropped."), style="yellow")


@app.command()
def extract(
    source: str = typer.Argument(..., metavar="PATH|-", help="Article file, or - to read stdin."),
    json_out: bool = typer.Option(False, "--json", help="Print only the ExtractionResult JSON on stdout."),
) -> None:
    """Extract the article's factual claims with one LLM call and show their spans."""
    settings = _settings()
    text = read_article_or_exit(source)

    async def go() -> ExtractionResult:
        client = build_llm_client(settings)
        try:
            return await extract_claims(text, client=client, settings=settings)
        finally:
            await client.aclose()

    try:
        result = asyncio.run(go())
    except (ArticleInputError, ConfigError, PromptError) as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc
    except LLMError as exc:
        exit_on_extract_llm_error(exc)

    if "no_claims" in result.flags:
        print_no_claims_notice()
    if json_out:
        typer.echo(result.model_dump_json(indent=2))
        return
    out.print(extraction_table(result))
    out.print(Text(extraction_footer(result)))


JUSTIFICATION_WIDTH = 80


def confidence_label(verdict: ClaimVerdict, k: int) -> str:
    """`high 3/3`, `medium 2/3`, `low 1/3`, or `n/a` for a failed claim."""
    if verdict.confidence is None or verdict.agreement is None:
        return "n/a"
    return f"{verdict.confidence} {round(verdict.agreement * k)}/{k}"


def votes_label(verdict: ClaimVerdict) -> str:
    c = verdict.counts
    return f"S{c.supported} R{c.refuted} U{c.unverifiable} F{c.failed}"


def justification_label(verdict: ClaimVerdict) -> str:
    """The justification, or for a failed claim the error types of its failed votes (display only)."""
    if verdict.status == "failed":
        return "; ".join(sorted({v.error_type for v in verdict.votes if v.error_type is not None}))
    return truncate(" ".join((verdict.justification or "").split()), JUSTIFICATION_WIDTH)


def verification_table(extraction: ExtractionResult, verification: VerificationResult) -> Table:
    table = Table(title=f"verdicts ({verification.prompt_id})")
    for column in ("#", "claim", "verdict", "confidence", "votes", "justification"):
        table.add_column(column, overflow="fold")
    texts = {c.id: (c.idx, c.text) for c in extraction.claims}
    for v in verification.verdicts:
        idx, text = texts[v.claim_id]
        table.add_row(
            Text(str(idx)),
            Text(text),
            Text(v.verdict if v.status == "verified" and v.verdict else "failed"),
            Text(confidence_label(v, verification.k)),
            Text(votes_label(v)),
            Text(justification_label(v)),
        )
    return table


def verification_footer(extraction: ExtractionResult, verification: VerificationResult) -> str:
    t = verification.totals
    snapshots = sorted({vote.model for v in verification.verdicts for vote in v.votes if vote.status == "ok"})
    return "\n".join(
        [
            f"{len(verification.verdicts)} claims · supported {t.supported} · refuted {t.refuted}"
            f" · unverifiable {t.unverifiable} · failed {t.failed} · k {verification.k}",
            f"models {extraction.model}; {', '.join(snapshots) or 'none'}"
            f" · prompts {extraction.prompt_id}, {verification.prompt_id}",
            f"tokens in/out {extraction.tokens_in + verification.tokens_in}"
            f"/{extraction.tokens_out + verification.tokens_out}"
            f" · latency {extraction.latency_ms + verification.latency_ms} ms",
        ]
    )


@app.command()
def verify(
    source: str = typer.Argument(..., metavar="PATH|-", help="Article file, or - to read stdin."),
    json_out: bool = typer.Option(False, "--json", help="Print only the extraction and verification JSON."),
) -> None:
    """Extract the article's claims, verify each with k votes, and show verdicts with their votes."""
    settings = _settings()
    text = read_article_or_exit(source)

    async def go() -> tuple[ExtractionResult, VerificationResult]:
        # Check the verify prompt first, so a missing or unlocked one costs no extract call.
        render(settings.prompt_id("verify"), allow_unlocked=settings.allow_unlocked_prompts, claim_text="x")
        client = build_llm_client(settings)
        try:
            extraction = await extract_claims(text, client=client, settings=settings)
            verification = await verify_claims(
                extraction.article_id, extraction.claims, client=client, settings=settings
            )
            return extraction, verification
        finally:
            await client.aclose()

    try:
        extraction, verification = asyncio.run(go())
    except (ArticleInputError, ConfigError, PromptError) as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc
    except LLMError as exc:
        exit_on_extract_llm_error(exc)

    if "no_claims" in extraction.flags:
        print_no_claims_notice()
    if json_out:
        payload = {
            "extraction": extraction.model_dump(mode="json"),
            "verification": verification.model_dump(mode="json"),
        }
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        out.print(verification_table(extraction, verification))
        out.print(Text(verification_footer(extraction, verification)))

    if verification.totals.failed:
        print_failed_notice(verification)
        raise typer.Exit(1)


def print_failed_notice(verification: VerificationResult) -> None:
    """The failed claims count on stderr, plus the verify cap hint when a failed vote hit its token cap."""
    failed = verification.totals.failed
    err.print(Text(f"{failed} claim(s) failed: too many votes failed to reach a verdict."), style="red")
    if any(v.error_type == "LLMIncomplete" for cv in verification.verdicts for v in cv.votes):
        err.print(Text("Try raising FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS."))


type SynthError = SummaryCheckError | LLMError


@dataclass
class RunOutcome:
    extraction: ExtractionResult
    verification: VerificationResult
    report: Report | None
    synth_error: SynthError | None


def report_error_code(outcome: RunOutcome) -> str | None:
    """`report_error` in the JSON: why the report is missing, or null when it exists."""
    if outcome.report is not None:
        return None
    if outcome.synth_error is None:
        return "claims_failed"
    if isinstance(outcome.synth_error, SummaryCheckError):
        return "summary_check_failed"
    return type(outcome.synth_error).__name__


def summary_panel(report: Report) -> Panel:
    title = f"summary ({report.prompt_id})" if report.source == "llm" else "summary (template)"
    return Panel(Text(report.summary), title=Text(title), title_align="left")


def report_footer_line(report: Report) -> str:
    return (
        f"report {report.source} · model {report.model or 'none'} · attempts {report.attempts}"
        f" · tokens in/out {report.tokens_in}/{report.tokens_out} · latency {report.latency_ms} ms"
    )


def print_synth_error(error: SynthError) -> None:
    """Stderr lines for a missing summary. Rejected commentary is never printed."""
    if isinstance(error, SummaryCheckError):
        err.print(Text(f"No summary: {error}."), style="red")
        for n, attempt in enumerate(error.attempts, start=1):
            err.print(Text(f"attempt {n}: {'; '.join(attempt.problems)}"))
        return
    err.print(Text(f"No summary: {type(error).__name__}: {error}"), style="red")
    if isinstance(error, LLMIncomplete):
        err.print(Text("Try raising FACTCHECK_SYNTH__MAX_OUTPUT_TOKENS."))


@app.command()
def run(
    source: str = typer.Argument(..., metavar="PATH|-", help="Article file, or - to read stdin."),
    json_out: bool = typer.Option(False, "--json", help="Print only the extraction, verification, and report JSON."),
) -> None:
    """Fact check an article end to end: extract claims, verify each with k votes, and write a summary."""
    settings = _settings()
    text = read_article_or_exit(source)

    async def go() -> RunOutcome:
        # Check both later prompts first, so a missing or unlocked one costs no extract call.
        allow = settings.allow_unlocked_prompts
        render(settings.prompt_id("verify"), allow_unlocked=allow, claim_text="x")
        render(settings.prompt_id("synth"), allow_unlocked=allow, article_text="x", verdicts_json="[]", problems=[])
        client = build_llm_client(settings)
        try:
            extraction = await extract_claims(text, client=client, settings=settings)
            verification = await verify_claims(
                extraction.article_id, extraction.claims, client=client, settings=settings
            )
            outcome = RunOutcome(extraction, verification, report=None, synth_error=None)
            if verification.totals.failed == 0:
                try:
                    outcome.report = await synthesize_report(
                        text, extraction, verification, client=client, settings=settings
                    )
                except (SummaryCheckError, LLMError) as exc:
                    outcome.synth_error = exc
            return outcome
        finally:
            await client.aclose()

    try:
        outcome = asyncio.run(go())
    except (ArticleInputError, ConfigError, PromptError) as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc
    except LLMError as exc:
        exit_on_extract_llm_error(exc)

    extraction, verification, report = outcome.extraction, outcome.verification, outcome.report
    if "no_claims" in extraction.flags:
        print_no_claims_notice()
    if json_out:
        payload = {
            "extraction": extraction.model_dump(mode="json"),
            "verification": verification.model_dump(mode="json"),
            "report": report.model_dump(mode="json") if report else None,
            "report_error": report_error_code(outcome),
        }
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        out.print(verification_table(extraction, verification))
        if report:
            out.print(summary_panel(report))
        footer = verification_footer(extraction, verification)
        out.print(Text(f"{footer}\n{report_footer_line(report)}" if report else footer))

    if verification.totals.failed:
        print_failed_notice(verification)
        err.print(Text("Summary skipped."))
        raise typer.Exit(1)
    if outcome.synth_error is not None:
        print_synth_error(outcome.synth_error)
        raise typer.Exit(1)


# The worker and its CLI companions (spec 0009)

log = structlog.get_logger(__name__)
WORKER_PROMPTS: tuple[StepName, ...] = ("extract", "verify", "synth")
ARTICLE_ID = re.compile(r"[0-9a-f]{64}")


def probe_prompts(settings: Settings, steps: Sequence[StepName]) -> None:
    """Render each step's prompt once with `PROBE_VARIABLES`, so a missing or unlocked one fails before any work."""
    for name in steps:
        render(settings.prompt_id(name), allow_unlocked=settings.allow_unlocked_prompts, **PROBE_VARIABLES[name])


def install_stop_handlers(loop: asyncio.AbstractEventLoop, stop: asyncio.Event) -> None:
    """SIGTERM and SIGINT set `stop`; a second signal while stopping exits at once.

    `os._exit(1)` skips closing the store and the client on purpose: the lease expires and the sweep recovers it.
    """

    def on_signal(sig: signal.Signals) -> None:
        if stop.is_set():
            os._exit(1)
        log.info("worker.stopping", signal=sig.name)
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, on_signal, sig)


@app.command()
def worker(
    once: bool = typer.Option(False, "--once", help="Stop when no article is claimable now, instead of polling."),
) -> None:
    """Work queued articles one at a time until stopped (SIGTERM or Ctrl+C). Makes paid LLM calls."""
    settings = _settings()
    try:
        settings.require_database_url()
        probe_prompts(settings, WORKER_PROMPTS)
    except (ConfigError, PromptError) as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc

    async def go() -> WorkerStop:
        client = build_llm_client(settings)  # checks the key before the database is touched
        try:
            store = await PostgresStore.connect(settings)
            try:
                stop = asyncio.Event()
                loop = asyncio.get_running_loop()
                install_stop_handlers(loop, stop)
                try:
                    return await run_worker(
                        store=store, client=client, settings=settings, stop=stop, once=once, worker_id=make_worker_id()
                    )
                finally:
                    for sig in (signal.SIGTERM, signal.SIGINT):
                        loop.remove_signal_handler(sig)
            finally:
                await store.aclose()
        finally:
            await client.aclose()

    try:
        asyncio.run(go())
    except (ConfigError, PromptError) as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc
    except (LLMRequestError, StoreError) as exc:
        err.print(Text(f"{type(exc).__name__}: {exc}"), style="red")
        raise typer.Exit(1) from exc
    except Exception as exc:  # a bug in the loop itself: logged with its traceback, then exit 1
        log.error("worker.crashed", error_type=type(exc).__name__, exc_info=exc)
        raise typer.Exit(1) from exc


def article_json(article: Article, *, created: bool) -> dict[str, object]:
    return {
        "article_id": article.id,
        "created": created,
        "status": article.status,
        "attempts": article.attempts,
        "k": article.k,
    }


@app.command()
def serve(
    host: str | None = typer.Option(None, "--host", help="Interface to listen on (default FACTCHECK_API__HOST)."),
    port: int | None = typer.Option(
        None, "--port", min=1, max=65535, help="Port to listen on (default FACTCHECK_API__PORT)."
    ),
) -> None:
    """Serve the HTTP API until SIGTERM or Ctrl+C. It makes no LLM calls; run `factcheck worker` beside it."""
    settings = _settings()
    try:
        settings.require_database_url()
    except ConfigError as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc
    api = settings.api.model_copy(
        update={
            "host": host if host is not None else settings.api.host,
            "port": port if port is not None else settings.api.port,
        }
    )
    settings = settings.model_copy(update={"api": api})
    # Imported here, so the other commands never load FastAPI or uvicorn (spec 0010, AC-15).
    import uvicorn

    from factcheck.api.app import create_app, stop_streams

    async def go() -> None:
        store = await PostgresStore.connect(settings)
        try:
            web = create_app(store=store, settings=settings)

            class StreamingServer(uvicorn.Server):
                """Ends every open event stream at once on SIGTERM or Ctrl+C (spec 0014, AC-17)."""

                def handle_exit(self, sig: int, frame: FrameType | None) -> None:
                    super().handle_exit(sig, frame)
                    stop_streams(web)

            config = uvicorn.Config(
                web,
                host=api.host,
                port=api.port,
                log_config=None,
                access_log=False,
                lifespan="on",
                timeout_graceful_shutdown=5,  # a backstop: streams end within one tick of the signal
            )
            await StreamingServer(config).serve()
        finally:
            await store.aclose()  # the lifespan closes it too; disposing twice is harmless

    try:
        asyncio.run(go())
    except StoreError as exc:
        err.print(Text(f"{type(exc).__name__}: {exc}"), style="red")
        raise typer.Exit(1) from exc


@app.command()
def openapi() -> None:
    """Print the API's OpenAPI document as JSON, the source of the frontend's types (spec 0015, AC-3).

    Needs no database and no API key. Commit it: `uv run factcheck openapi > web/openapi.json`.
    """
    # Imported here, so the other commands never load FastAPI (spec 0010, AC-15).
    from factcheck.api.app import openapi_document

    sys.stdout.write(json.dumps(openapi_document(), indent=2, ensure_ascii=False) + "\n")


@app.command()
def submit(
    source: str = typer.Argument(..., metavar="PATH|-", help="Article file, or - to read stdin."),
    json_out: bool = typer.Option(False, "--json", help="Print only the article JSON on stdout."),
    retry_failed: bool = typer.Option(False, "--retry-failed", help="Queue the article again if it has failed."),
) -> None:
    """Queue an article for the worker and print its ID. Resubmitting the same text returns the stored article."""
    settings = _settings()
    body = canonical_article_text(read_article_or_exit(source))
    try:
        validate_article(body, max_chars=settings.extract.max_article_chars)
    except ArticleInputError as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc
    if "\x00" in body:  # create_article refuses NUL with a ValueError, so check first (as the API does)
        err.print(Text("the article contains a NUL character"), style="red")
        raise typer.Exit(2)
    database_url_or_exit()

    async def go() -> tuple[Article, bool, bool]:
        store = await PostgresStore.connect(settings)
        try:
            article, created = await store.create_article(body, k=settings.votes_k)
            requeued = False
            if retry_failed and article.status == "failed":
                requeued = await store.requeue_failed(article.id)
                article = await store.get_article(article.id) or article
            return article, created, requeued
        finally:
            await store.aclose()

    try:
        article, created, requeued = asyncio.run(go())
    except ConfigError as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc
    except StoreIntegrityError as exc:  # the database refused the text itself, past the checks above
        err.print(Text(f"{type(exc).__name__}: {exc}"), style="red")
        raise typer.Exit(2) from exc
    except StoreError as exc:
        err.print(Text(f"{type(exc).__name__}: {exc}"), style="red")
        raise typer.Exit(1) from exc

    if json_out:
        typer.echo(json.dumps(article_json(article, created=created), indent=2))
    else:
        out.print(Text(article.id))
        out.print(
            Text(
                f"created {str(created).lower()} · status {article.status}"
                f" · attempts {article.attempts} · k {article.k}"
            )
        )
    if article.k != settings.votes_k:
        err.print(
            Text(
                f"note: this article was stored with k={article.k} and keeps it"
                f" (FACTCHECK_VOTES_K is {settings.votes_k})."
            )
        )
    if requeued:
        err.print(Text("Queued again after failing."))
    elif article.status == "failed":
        err.print(
            Text(f"This article failed ({article.last_error_type}). Run again with --retry-failed to queue it."),
            style="yellow",
        )


def status_lines(result: ArticleResult) -> list[str]:
    a = result.article
    lines = [
        f"status {a.status} · attempts {a.attempts} · available at {a.available_at.isoformat()}",
        f"lease owner {a.lease_owner or 'none'}",
    ]
    if a.last_error_type is not None:
        lines.append(f"last error {a.last_error_type}: {a.last_error or ''}")
    if result.extraction is None:
        lines.append("claims: not extracted yet")
    else:
        claims = len(result.extraction.claims)
        t = VerdictCounts.of_claims(result.verdicts)
        lines.append(
            f"claims {claims} · supported {t.supported} · refuted {t.refuted} · unverifiable {t.unverifiable}"
            f" · failed {t.failed} · pending {claims - len(result.verdicts)}"
        )
    return lines


@app.command()
def status(
    article_id: str = typer.Argument(..., help="The 64 character article ID that `submit` printed."),
    json_out: bool = typer.Option(False, "--json", help="Print the whole stored result as JSON."),
) -> None:
    """Show a stored article's status, attempts, last error, claim counts, and summary."""
    if not ARTICLE_ID.fullmatch(article_id):
        err.print(Text(f"Not an article ID (64 lowercase hex characters): {article_id}"), style="red")
        raise typer.Exit(2)
    settings = _settings()
    database_url_or_exit()

    async def go() -> ArticleResult | None:
        store = await PostgresStore.connect(settings)
        try:
            return await store.get_result(article_id)
        finally:
            await store.aclose()

    try:
        result = asyncio.run(go())
    except ConfigError as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc
    except StoreError as exc:
        err.print(Text(f"{type(exc).__name__}: {exc}"), style="red")
        raise typer.Exit(1) from exc
    if result is None:
        err.print(Text(f"No article with id {article_id}"), style="red")
        raise typer.Exit(2)

    if json_out:
        typer.echo(json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False))
        return
    for line in status_lines(result):
        out.print(Text(line))
    if result.report is not None:
        out.print(summary_panel(result.report))


@prompts_app.command("lock")
def prompts_lock() -> None:
    """Add lock entries for prompt files that have none. Existing entries are never rewritten."""
    problems = registry.check_lock()
    for problem in problems:
        err.print(f"[red]{problem}[/red]")
    added = registry.lock_new()
    for prompt_id in added:
        out.print(f"locked {prompt_id}")
    if not added:
        out.print("nothing to lock")
    if problems:
        raise typer.Exit(1)


def database_url_or_exit() -> str:
    try:
        return _settings().require_database_url()
    except ConfigError as exc:
        err.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc


def exit_on_migration_error(exc: MigrationError) -> NoReturn:
    err.print(Text(str(exc), style="red"))
    raise typer.Exit(1) from exc


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Bring the schema to the latest migration. Safe to run again."""
    url = database_url_or_exit()
    try:
        upgrade(url)
        revision = current_revision(url)
    except MigrationError as exc:
        exit_on_migration_error(exc)
    out.print(f"database at revision {revision or 'none'}")


@db_app.command("current")
def db_current() -> None:
    """Print the schema revision the database is at, or `none`."""
    url = database_url_or_exit()
    try:
        revision = current_revision(url)
    except MigrationError as exc:
        exit_on_migration_error(exc)
    out.print(revision or "none")


SET_HELP = "Only this set: seeded or adversarial. Default: every set present."


def dataset_names_or_exit(set_name: str | None) -> list[DatasetName] | None:
    if set_name is None:
        return None
    for name in DATASET_NAMES:
        if name == set_name:
            return [name]
    err.print(Text(f"Unknown set {set_name!r}; expected one of: {', '.join(DATASET_NAMES)}"), style="red")
    raise typer.Exit(2)


def dataset_table(dataset: Dataset) -> Table:
    table = Table(title=dataset.ref)
    columns = ("item", "category", "req", "opt", "sup", "ref", "unv", "seeded", "traps")
    for column in columns:
        table.add_column(column, justify="left" if column in ("item", "category") else "right")
    totals = [0] * 7
    for item in dataset.items:
        c = item.claims
        row = [
            sum(x.tier == "required" for x in c),
            sum(x.tier == "optional" for x in c),
            sum(x.verdict == "supported" for x in c),
            sum(x.verdict == "refuted" for x in c),
            sum(x.verdict == "unverifiable" for x in c),
            sum(x.seed is not None for x in c),
            len(item.traps),
        ]
        totals = [t + n for t, n in zip(totals, row, strict=True)]
        table.add_row(Text(item.id), Text(item.category or "-"), *(Text(str(n)) for n in row))
    table.add_section()
    table.add_row(Text("total"), Text(""), *(Text(str(n)) for n in totals))
    return table


def dataset_footer(dataset: Dataset) -> str:
    claims = sum(len(i.claims) for i in dataset.items)
    return (
        f"{dataset.ref} · {len(dataset.items)} items · {claims} claims"
        f" · labelled {dataset.labelled_on.isoformat()} · {dataset.lock_state}"
    )


def print_problems(problems: list[str]) -> None:
    for problem in problems:
        err.print(Text(problem, style="red"), soft_wrap=True)


@evals_app.command("check")
def evals_check(set_name: str | None = typer.Option(None, "--set", help=SET_HELP)) -> None:
    """Check every label against its article, and every locked set against lock.json. No LLM call."""
    settings = _settings()
    names = dataset_names_or_exit(set_name)
    root = settings.evals.datasets_dir
    datasets, problems = check_datasets(root, names, max_article_chars=settings.extract.max_article_chars)
    for dataset in datasets:
        out.print(dataset_table(dataset))
        out.print(Text(dataset_footer(dataset)))
    print_problems(problems)
    if problems:
        raise typer.Exit(2)
    if not datasets:
        err.print(Text(f"no datasets found in {root.resolve()}", style="red"))
        raise typer.Exit(2)


@evals_app.command("lock")
def evals_lock(set_name: str | None = typer.Option(None, "--set", help=SET_HELP)) -> None:
    """Freeze each checked set that has no lock entry yet. Existing entries are never rewritten."""
    settings = _settings()
    names = dataset_names_or_exit(set_name)
    try:
        added = lock_new(settings.evals.datasets_dir, names, max_article_chars=settings.extract.max_article_chars)
    except DatasetInvalid as exc:
        print_problems(exc.problems)
        raise typer.Exit(2) from exc
    except OSError as exc:
        err.print(Text(f"Cannot write the lock file: {exc}", style="red"))
        raise typer.Exit(1) from exc
    for ref, fingerprint in added:
        out.print(Text(f"locked {ref} (fingerprint {fingerprint[:8]})"))
    if not added:
        out.print("nothing to lock")


# `evals run` (spec 0006)

STEP_CHOICES: dict[str, list[EvalStep]] = {"extract": ["extract"], "verify": ["verify"], "all": ["extract", "verify"]}
PROBE_VARIABLES: dict[StepName, dict[str, Any]] = {
    "extract": {"article_text": "x"},
    # One entry per list (same shapes as `judge_messages`), so the traps branches render too.
    "judge": {
        "article_text": "x",
        "expected": [{"key": "k", "text": "x"}],
        "traps": [{"index": 0, "quote": "x"}],
        "extracted": [{"idx": 0, "text": "x"}],
    },
    "verify": {"claim_text": "x"},
    # One problem, so the retry branch renders too.
    "synth": {"article_text": "x", "verdicts_json": "[]", "problems": ["x"]},
}
"""Variables that render each prompt once before any spend, so a missing or stale prompt costs nothing.

`tests/unit/test_cli_evals_run.py` checks these cover every variable of every prompt file, so a new
template variable fails CI instead of failing a run.
"""


def eval_steps_or_exit(step: str) -> list[EvalStep]:
    steps = STEP_CHOICES.get(step)
    if steps is None:
        err.print(Text(f"Unknown step {step!r}; expected one of: {', '.join(STEP_CHOICES)}"), style="red")
        raise typer.Exit(2)
    return steps


def checked_datasets_or_exit(settings: Settings, names: list[DatasetName] | None) -> list[Dataset]:
    root = settings.evals.datasets_dir
    datasets, problems = check_datasets(root, names, max_article_chars=settings.extract.max_article_chars)
    print_problems(problems)
    if problems:
        raise typer.Exit(2)
    if not datasets:
        err.print(Text(f"no datasets found in {root.resolve()}", style="red"))
        raise typer.Exit(2)
    return datasets


def filter_datasets_or_exit(datasets: list[Dataset], item_ids: set[str] | None) -> list[Dataset]:
    """With `--item`, keep the sets holding at least one of them; an ID in none of the chosen sets exits 2."""
    if item_ids is None:
        return datasets
    known = {i.id for d in datasets for i in d.items}
    unknown = sorted(item_ids - known)
    if unknown:
        sets = ", ".join(d.ref for d in datasets)
        err.print(Text(f"--item {', '.join(unknown)}: not in the chosen sets ({sets})", style="red"))
        raise typer.Exit(2)
    return [d for d in datasets if select_items(d, item_ids)]


def eval_prompt_problems(settings: Settings, steps: list[EvalStep]) -> list[str]:
    """Problems with the prompts the chosen steps use: a changed locked file, a missing file, or an unlocked one."""
    used: dict[StepName, str] = {name: settings.prompt_id(name) for name in used_steps(steps)}
    problems = [p for p in registry.check_lock() if p.split(":", 1)[0] in used.values()]
    if problems:
        return problems
    for name, prompt_id in used.items():
        try:
            render(prompt_id, allow_unlocked=settings.allow_unlocked_prompts, **PROBE_VARIABLES[name])
        except PromptError as exc:
            problems.append(str(exc))
    return problems


def plan_line(ref: str, plan: Plan, steps: list[EvalStep]) -> str:
    parts: list[str] = []
    if "extract" in steps:
        parts += [f"{plan.extract} extract", f"{plan.judge} judge"]
    if "verify" in steps:
        parts.append(f"{plan.verify} verify at k={plan.k}")
    return f"{ref} · {plan.items} items · up to {plan.total} calls before retries ({', '.join(parts)})"


def ratio_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def fraction_text(ratio: Ratio) -> str:
    return f"{ratio.num}/{ratio.den}"


EXTRACTION_RATIOS = ("recall", "precision", "trap_rate", "atomicity", "coreference", "span_located_rate")


def with_fraction(ratio: Ratio) -> str:
    return f"{ratio_text(ratio.value)} ({fraction_text(ratio)})"


def metrics_table(title: str, rows: list[tuple[str, str, str]], changes: dict[str, float | None] | None) -> Table:
    """`(metric, value, n)` rows, plus a `delta` column when the run was compared with a baseline."""
    table = Table(title=title)
    columns = ["metric", "value", "n"] + (["delta"] if changes is not None else [])
    for column in columns:
        table.add_column(column, justify="left" if column == "metric" else "right")
    for name, value, n in rows:
        extra = [delta_text(changes.get(name))] if changes is not None else []
        table.add_row(name, value, n, *extra)
    return table


def extraction_tables(scores: ExtractionScores, changes: dict[str, float | None] | None = None) -> list[Table]:
    rows: list[tuple[str, str, str]] = []
    for name in EXTRACTION_RATIOS:
        ratio: Ratio = getattr(scores, name)
        rows.append((name, ratio_text(ratio.value), fraction_text(ratio)))
    metrics = metrics_table("extraction", rows, changes)
    tables = [metrics]
    if scores.by_category:
        categories = Table(title="extraction by category")
        categories.add_column("category")
        categories.add_column("items", justify="right")
        for name in EXTRACTION_RATIOS:
            categories.add_column(name, justify="right")
        for category, c in scores.by_category.items():
            ratios: list[Ratio] = [getattr(c, name) for name in EXTRACTION_RATIOS]
            categories.add_row(category, str(c.items), *(with_fraction(r) for r in ratios))
        tables.append(categories)
    return tables


def extraction_counts(scores: CategoryScores, selected: int) -> str:
    return (
        f"items {scores.items} of {selected} · extracted {scores.extracted} · expected {scores.expected}"
        f" · traps {scores.traps} · extras {scores.extras} · duplicate matches {scores.duplicate_matches}"
        f" · required keys {scores.required_keys} · optional keys matched {scores.optional_keys_matched}"
    )


def verification_tables(scores: VerificationScores, changes: dict[str, float | None] | None = None) -> list[Table]:
    rows: list[tuple[str, str, str]] = []
    for name in ("accuracy", "failure_rate", "unverifiable_rate", "labelled_unverifiable_rate"):
        ratio: Ratio = getattr(scores, name)
        rows.append((name, ratio_text(ratio.value), fraction_text(ratio)))
    rows.append(("mean_agreement", ratio_text(scores.mean_agreement), str(scores.verified)))
    metrics = metrics_table("verification", rows, changes)

    confusion = Table(title="confusion (rows: label, columns: outcome)")
    confusion.add_column("label")
    for outcome in ("supported", "refuted", "unverifiable", "failed"):
        confusion.add_column(outcome, justify="right")
    for label, row in scores.confusion.items():
        confusion.add_row(label, *(str(n) for n in row.values()))

    agreement = Table(title="accuracy by agreement")
    for column in ("agreement", "accuracy", "n"):
        agreement.add_column(column, justify="left" if column == "agreement" else "right")
    for level in scores.by_agreement:
        agreement.add_row(level.level, ratio_text(level.accuracy.value), fraction_text(level.accuracy))

    tables = [metrics, confusion, agreement]
    if scores.refuted_by_seed_kind:
        seeds = Table(title="seeded claims predicted refuted, by seed kind")
        for column in ("seed kind", "refuted", "n"):
            seeds.add_column(column, justify="left" if column == "seed kind" else "right")
        for kind, ratio in scores.refuted_by_seed_kind.items():
            seeds.add_row(kind, ratio_text(ratio.value), fraction_text(ratio))
        tables.append(seeds)
    return tables


def run_status(record: RunRecord, failed_steps: int) -> str:
    if record.aborted is not None:
        return "aborted"
    if record.complete:
        return "complete"
    if record.filtered and not failed_steps:
        return "partial (filtered)"
    return "incomplete"


def failed_item_steps(record: RunRecord) -> list[tuple[str, str]]:
    """`(item_id, "<step> <ErrorType>: <message>")` for every failed item step."""
    failed: list[tuple[str, str]] = []
    for item in record.items:
        for error in (item.extraction_error, item.verification_error):
            if error is not None:
                failed.append((item.item_id, f"{error.step} {error.error_type}: {error.message}"))
    return failed


@dataclass
class Comparison:
    """One step of one run compared with one baseline (spec 0006, AC-15)."""

    step: EvalStep
    found: FoundBaseline | None
    deltas: dict[str, float | None] = field(default_factory=dict[str, float | None])
    notes: list[str] = field(default_factory=list[str])

    def to_json(self) -> dict[str, Any] | None:
        if self.found is None:
            return None
        return {"path": str(self.found.path), "deltas": self.deltas}


@dataclass
class EvalOutcome:
    """What one run produced for the screen, the JSON, and the exit code."""

    record: RunRecord
    selected: int
    record_path: Path | None
    failed: list[tuple[str, str]]
    comparisons: dict[EvalStep, Comparison] = field(default_factory=dict[EvalStep, Comparison])
    write_failed: bool = False
    baseline_refused: bool = False
    baselines_saved: list[Path] = field(default_factory=list[Path])

    def to_json(self) -> dict[str, Any]:
        r = self.record
        compared = {step: c.to_json() for step, c in self.comparisons.items()}
        return {
            "run_id": r.run_id,
            "record_path": str(self.record_path) if self.record_path else None,
            "complete": r.complete,
            "filtered": r.filtered,
            "aborted": r.aborted.model_dump(mode="json") if r.aborted else None,
            "extraction": r.extraction.model_dump(mode="json") if r.extraction else None,
            "verification": r.verification.model_dump(mode="json") if r.verification else None,
            "compared": {"extract": compared.get("extract"), "verify": compared.get("verify")},
            "baselines_saved": [str(p) for p in self.baselines_saved],
        }


DELTA_NOISE = 1e-9
"""Below this a delta is float noise from subtracting equal ratios, not a change."""


def delta_text(value: float | None) -> str:
    """Two decimals with a forced sign (`+0.05`, `+0.00`), or `n/a`. No judgement of better or worse.

    The sign follows the real value: a small drop that rounds to zero reads `-0.00`; no change reads `+0.00`.
    """
    if value is None:
        return "n/a"
    if value < -DELTA_NOISE and round(value, 2) == 0:
        return "-0.00"
    return f"{round(value, 2) + 0.0:+.2f}"  # `+ 0.0` turns -0.0 into 0.0, so no change reads +0.00


def settings_notes(baseline: SettingsSnapshot, run: SettingsSnapshot) -> list[str]:
    changed: list[str] = []
    for step in sorted(baseline.keys() | run.keys()):
        ours, theirs = run.get(step, {}), baseline.get(step, {})
        for name in sorted(ours.keys() | theirs.keys()):
            if ours.get(name) != theirs.get(name):
                changed.append(f"{step}.{name} {theirs.get(name)} -> {ours.get(name)}")
    return changed


def compare_step(record: RunRecord, step: EvalStep, settings: Settings, against: FoundBaseline | None) -> Comparison:
    if against is not None:
        found = against
    else:
        found, warnings = find_baseline(record, step, settings.evals.baselines_dir)
        for warning in warnings:
            err.print(Text(f"warning: {warning}", style="yellow"), soft_wrap=True)
    if found is None:
        return Comparison(step, None)
    b = found.baseline
    scores = record.extraction if step == "extract" else record.verification
    comparison = Comparison(step, found, deltas(scores, b.scores) if scores is not None else {})
    if step == "verify" and b.k != record.k:
        comparison.notes.append(f"note: k differs (baseline {b.k}, run {record.k})")
    changed = settings_notes(b.settings, for_step(record.settings, step))
    if changed:
        comparison.notes.append(f"note: settings differ ({'; '.join(changed)})")
    if record.filtered:
        comparison.notes.append("note: deltas compare a subset with the full set")
    return comparison


def comparison_lines(record: RunRecord, comparison: Comparison) -> list[str]:
    if comparison.found is None:
        return [f"no baseline for {record.dataset_ref} {comparison.step}"]
    b = comparison.found.baseline
    header = (
        f"compared with {comparison.found.path.name} · prompts {', '.join(b.prompts.values())}"
        f" · models {', '.join(b.models.values())} · run {b.run_id}"
    )
    return [header, *comparison.notes]


def incomplete_reason(record: RunRecord, failed_steps: int) -> str:
    if record.aborted is not None:
        return f"aborted at {record.aborted.step}"
    if failed_steps:
        return f"{failed_steps} item step{'' if failed_steps == 1 else 's'} failed"
    return "filtered by --item"


def save_baselines(outcome: EvalOutcome, settings: Settings, *, json_out: bool) -> None:
    record = outcome.record
    if not record.complete:
        outcome.baseline_refused = True
        reason = incomplete_reason(record, len(outcome.failed))
        err.print(Text(f"{record.dataset_ref}: not saved as a baseline: run incomplete ({reason})", style="red"))
        return
    saved_on = datetime.now(UTC).date()
    for step in record.steps:
        try:
            path, replaced = save_baseline(record, step, settings.evals.baselines_dir, saved_on)
        except OSError as exc:
            outcome.write_failed = True
            err.print(Text(f"Cannot write the {step} baseline: {exc}", style="red"))
            continue
        outcome.baselines_saved.append(path)
        if not json_out:
            out.print(Text(f"{'replaced' if replaced else 'saved'} baseline {path}"))


def print_step_tables(
    record: RunRecord, step: EvalStep, tables: list[Table], heading: str, comparison: Comparison | None
) -> None:
    out.print(Text(heading, style="bold"))
    if comparison is not None:
        for line in comparison_lines(record, comparison):
            out.print(Text(line))
    for table in tables:
        out.print(table)


def finish_run(
    record: RunRecord,
    *,
    selected: int,
    settings: Settings,
    json_out: bool,
    save: bool,
    against: FoundBaseline | None,
) -> EvalOutcome:
    """Write the record, compare with baselines, print the tables (unless `--json`), then save baselines.

    Never raises for a write failure: it is recorded on the outcome and printed.
    """
    outcome = EvalOutcome(record=record, selected=selected, record_path=None, failed=failed_item_steps(record))
    try:
        outcome.record_path = write_record(record, settings.evals.runs_dir)
    except OSError as exc:
        outcome.write_failed = True
        err.print(Text(f"Cannot write the run record: {exc}", style="red"))
    if record.aborted is not None:
        a = record.aborted
        err.print(Text(f"{record.dataset_ref}: run aborted at {a.step}: {a.error_type}: {a.message}", style="red"))
    for step in record.steps:
        outcome.comparisons[step] = compare_step(record, step, settings, against)

    if not json_out:
        if record.extraction is not None:
            e = record.extraction
            comparison = outcome.comparisons.get("extract")
            heading = (
                f"extraction · {record.dataset_ref} ({record.prompts['extract']}, {record.models['extract']};"
                f" judge {record.prompts['judge']}, {record.models['judge']})"
            )
            tables = extraction_tables(e, comparison.deltas if comparison and comparison.found else None)
            print_step_tables(record, "extract", tables, heading, comparison)
            out.print(Text(extraction_counts(e, selected)))
        if record.verification is not None:
            v = record.verification
            comparison = outcome.comparisons.get("verify")
            heading = (
                f"verification · {record.dataset_ref} ({record.prompts['verify']}, {record.models['verify']}, k={v.k})"
            )
            tables = verification_tables(v, comparison.deltas if comparison and comparison.found else None)
            print_step_tables(record, "verify", tables, heading, comparison)
            out.print(
                Text(f"items {v.items} of {selected} · claims {v.claims} · verified {v.verified} · failed {v.failed}")
            )
        for item_id, error in outcome.failed:
            out.print(Text(f"failed {item_id}: {error}", style="red"))

    if save:
        save_baselines(outcome, settings, json_out=json_out)
    if not json_out:
        path = outcome.record_path or record_path(record, settings.evals.runs_dir)
        status = run_status(record, len(outcome.failed))
        written = "" if outcome.record_path else " (not written)"
        out.print(Text(f"run {record.run_id} · {status} · record {path}{written}"))
    return outcome


def eval_exit_code(outcomes: Sequence[EvalOutcome]) -> int:
    for o in outcomes:
        if o.failed or o.record.aborted is not None or o.write_failed or o.baseline_refused:
            return 1
    return 0


def baseline_problems(datasets: list[Dataset], settings: Settings, steps: list[EvalStep], filtered: bool) -> list[str]:
    """Why `--save-baseline` is refused before any spend: a filter, an unlocked set, or an unlocked prompt."""
    problems: list[str] = []
    if filtered:
        problems.append("--save-baseline needs a full run; drop --item")
    problems += [
        f"{d.ref} is unlocked; run `factcheck evals lock` before saving a baseline"
        for d in datasets
        if d.lock_state == "unlocked"
    ]
    lock = registry.load_lock()
    problems += [
        f"{prompt_id} is not in prompts/lock.json; run `factcheck prompts lock` before saving a baseline"
        for prompt_id in (settings.prompt_id(name) for name in used_steps(steps))
        if prompt_id not in lock
    ]
    return problems


def against_or_exit(path: Path, datasets: list[Dataset], steps: list[EvalStep]) -> FoundBaseline:
    """The `--against` baseline, checked before any spend: one set, one step, same ref, step, and fingerprint."""
    if len(datasets) != 1 or len(steps) != 1:
        err.print(
            Text("--against needs exactly one set and one step: add --set and --step extract or verify", style="red")
        )
        raise typer.Exit(2)
    try:
        baseline = read_baseline(path)
    except BaselineInvalid as exc:
        err.print(Text(str(exc), style="red"), soft_wrap=True)
        raise typer.Exit(2) from exc
    dataset, step = datasets[0], steps[0]
    problems = [
        f"--against {path}: {what} is {theirs}, the run's is {ours}"
        for what, theirs, ours in (
            ("dataset_ref", baseline.dataset_ref, dataset.ref),
            ("step", baseline.step, step),
            ("fingerprint", baseline.fingerprint[:8], dataset.fingerprint[:8]),
        )
        if theirs != ours
    ]
    if problems:
        print_problems(problems)
        raise typer.Exit(2)
    return FoundBaseline(path, baseline)


@evals_app.command("run")
def evals_run(
    set_name: str | None = typer.Option(None, "--set", help=SET_HELP),
    step: str = typer.Option("all", "--step", help="Which step to score: extract, verify, or all."),
    # Typer needs `list` to make a repeatable option; the default is None, never a shared list.
    item_ids: list[str] | None = typer.Option(None, "--item", help="Only this item ID (repeatable)."),  # noqa: B008
    save: bool = typer.Option(False, "--save-baseline", help="Save each step's scores as a baseline (full run)."),
    against: str | None = typer.Option(None, "--against", help="Compare with this baseline file instead."),
    json_out: bool = typer.Option(False, "--json", help="Print one JSON array, one object per run, on stdout."),
) -> None:
    """Score the pipeline on the eval datasets and save a run record. Makes paid LLM calls."""
    settings = _settings()
    if "log_level" not in settings.model_fields_set:
        # Hundreds of calls make info logs noise on a terminal; warnings (retries, failed items) still show.
        # Set FACTCHECK_LOG_LEVEL=INFO to see every event.
        configure_logging(settings.log_format, "WARNING")
    names = dataset_names_or_exit(set_name)
    steps = eval_steps_or_exit(step)
    wanted = set(item_ids) if item_ids else None
    datasets = filter_datasets_or_exit(checked_datasets_or_exit(settings, names), wanted)
    problems = eval_prompt_problems(settings, steps)
    if save:
        problems += baseline_problems(datasets, settings, steps, filtered=wanted is not None)
    if problems:
        print_problems(problems)
        raise typer.Exit(2)
    against_found = against_or_exit(Path(against), datasets, steps) if against is not None else None

    async def go() -> list[EvalOutcome]:
        client = build_llm_client(settings)
        outcomes: list[EvalOutcome] = []
        try:
            for dataset in datasets:
                err.print(Text(plan_line(dataset.ref, plan_for(dataset, steps, wanted, settings.votes_k), steps)))
                now = datetime.now(UTC)
                record = await run_eval(
                    dataset,
                    run_id=new_run_id(settings.evals.runs_dir, dataset.name, now),
                    started_at=now,
                    steps=steps,
                    item_ids=wanted,
                    client=client,
                    settings=settings,
                )
                selected = len(select_items(dataset, wanted))
                outcome = finish_run(
                    record, selected=selected, settings=settings, json_out=json_out, save=save, against=against_found
                )
                outcomes.append(outcome)
                if record.aborted is not None:
                    break
        finally:
            await client.aclose()
        return outcomes

    try:
        outcomes = asyncio.run(go())
    except ConfigError as exc:
        err.print(Text(str(exc)), style="red")
        raise typer.Exit(2) from exc
    if json_out:
        typer.echo(json.dumps([o.to_json() for o in outcomes], indent=2, ensure_ascii=False))
    code = eval_exit_code(outcomes)
    if code:
        raise typer.Exit(code)
