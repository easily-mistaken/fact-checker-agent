"""`factcheck` command line. Tables and JSON go to stdout; logs go to stderr.

Exit codes: 0 success, 1 run or LLM failure, 2 bad input or config.
"""

import asyncio
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table
from rich.text import Text

from factcheck.config import ConfigError, Settings, StepConfig, StepName, get_settings
from factcheck.llm import build_llm_client
from factcheck.llm.client import LLMClient, LLMError, LLMIncomplete, LLMResult
from factcheck.logging import configure_logging
from factcheck.models import Claim, ClaimVerdict, ExtractionResult, PingResult, VerificationResult
from factcheck.pipeline.extract import ArticleInputError, extract_claims
from factcheck.pipeline.verify import verify_claims
from factcheck.prompts.registry import PromptError, registry, render

app = typer.Typer(no_args_is_help=True, help="Fact check articles with LLM voting.")
prompts_app = typer.Typer(no_args_is_help=True, help="Manage versioned prompt files.")
app.add_typer(prompts_app, name="prompts")

out = Console()
err = Console(stderr=True)


def _settings() -> Settings:
    try:
        return get_settings()
    except ValidationError as exc:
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
    """The ping step alone, or one target per distinct model across extract, verify, and synth.

    With `all_models`, each model is pinged with the effort and output cap of the first step using it.
    """
    if not all_models:
        return [(["ping"], settings.step("ping"))]
    targets: dict[str, tuple[list[StepName], StepConfig]] = {}
    for name in ("extract", "verify", "synth"):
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
        False, "--all-models", help="Ping every distinct model used by extract, verify, and synth."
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


def print_no_claims_notice() -> None:
    err.print(Text("No claims found: the model returned none, or every item was dropped."), style="yellow")


@app.command()
def extract(
    source: str = typer.Argument(..., metavar="PATH|-", help="Article file, or - to read stdin."),
    json_out: bool = typer.Option(False, "--json", help="Print only the ExtractionResult JSON on stdout."),
) -> None:
    """Extract the article's factual claims with one LLM call and show their spans."""
    settings = _settings()
    try:
        text = read_article(source)
    except (OSError, UnicodeDecodeError) as exc:
        err.print(Text(f"Cannot read the article from {source}: {exc}"), style="red")
        raise typer.Exit(2) from exc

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
        err.print(Text(f"{type(exc).__name__}: {exc}"), style="red")
        if isinstance(exc, LLMIncomplete):
            err.print(Text("The output hit its token cap. Try raising FACTCHECK_EXTRACT__MAX_OUTPUT_TOKENS."))
        raise typer.Exit(1) from exc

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
    try:
        text = read_article(source)
    except (OSError, UnicodeDecodeError) as exc:
        err.print(Text(f"Cannot read the article from {source}: {exc}"), style="red")
        raise typer.Exit(2) from exc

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
        err.print(Text(f"{type(exc).__name__}: {exc}"), style="red")
        if isinstance(exc, LLMIncomplete):
            err.print(Text("The output hit its token cap. Try raising FACTCHECK_EXTRACT__MAX_OUTPUT_TOKENS."))
        raise typer.Exit(1) from exc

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

    failed = verification.totals.failed
    if failed:
        err.print(Text(f"{failed} claim(s) failed: too many votes failed to reach a verdict."), style="red")
        if any(v.error_type == "LLMIncomplete" for cv in verification.verdicts for v in cv.votes):
            err.print(Text("Try raising FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS."))
        raise typer.Exit(1)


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
