"""`factcheck` command line. Tables and JSON go to stdout; logs go to stderr.

Exit codes: 0 success, 1 run or LLM failure, 2 bad input or config.
"""

import asyncio
from dataclasses import dataclass

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from factcheck.config import ConfigError, Settings, StepConfig, StepName, get_settings
from factcheck.llm import build_llm_client
from factcheck.llm.client import LLMClient, LLMError, LLMResult
from factcheck.logging import configure_logging
from factcheck.models import PingResult
from factcheck.prompts.registry import PromptError, registry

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
