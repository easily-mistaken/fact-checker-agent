"""Typed settings: env vars with the `FACTCHECK_` prefix, nested groups joined by `__`.

Values are validated when `Settings` is built, before any LLM spend. The OpenAI key is
optional here and checked lazily by `build_llm_client`, so offline commands run without it.
"""

from functools import cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, PositiveFloat, PositiveInt, SecretStr, model_validator
from pydantic.types import NonNegativeInt
from pydantic_settings import BaseSettings, SettingsConfigDict

type Effort = Literal["none", "low", "medium", "high"]
type StepName = Literal["extract", "verify", "synth", "judge", "ping"]
type PromptVersion = Annotated[str, Field(pattern=r"^v[1-9][0-9]*$")]

STEPS: tuple[StepName, ...] = ("extract", "verify", "synth", "judge", "ping")


class ConfigError(Exception):
    """Configuration is missing or invalid for the command being run (CLI exit code 2)."""


class StepConfig(BaseModel):
    """Model, reasoning effort, prompt version, and output cap for one pipeline step."""

    model: str
    effort: Effort | None
    prompt: PromptVersion = "v1"
    max_output_tokens: PositiveInt


# Each step has its own class so a partial env override (e.g. only `FACTCHECK_VERIFY__MODEL`)
# keeps that step's other defaults.
class ExtractStep(StepConfig):
    model: str = "gpt-6.2-sol"
    effort: Effort | None = "low"
    max_output_tokens: PositiveInt = 8000
    max_article_chars: PositiveInt = 50_000
    """Longer input is refused before any LLM call (chunking is a later decision)."""
    max_claims_warn: PositiveInt = 50
    """More claims than this adds the `many_claims` flag; every claim is kept."""
    fuzzy_min_score: float = Field(default=90.0, ge=1, le=100)
    """rapidfuzz score a fuzzy span needs to be accepted (0 would accept anything)."""
    fuzzy_min_quote_chars: PositiveInt = 20
    """Shortest normalized quote eligible for fuzzy matching."""


class VerifyStep(StepConfig):
    model: str = "gpt-6-luna"
    effort: Effort | None = "none"
    max_output_tokens: PositiveInt = 1000


class SynthStep(StepConfig):
    model: str = "gpt-6.1-terra"
    effort: Effort | None = "none"
    max_output_tokens: PositiveInt = 1000


class JudgeStep(StepConfig):
    """The eval judge that maps extracted claims to labelled ones (spec 0006). Never used by the pipeline."""

    model: str = "gpt-6.2-sol"
    effort: Effort | None = "low"
    max_output_tokens: PositiveInt = 4000


class PingStep(StepConfig):
    """Model and effort default to the verify step's (filled in by `Settings`)."""

    model: str = ""
    effort: Effort | None = None
    max_output_tokens: PositiveInt = 200


class LLMConfig(BaseModel):
    max_in_flight: PositiveInt = 16
    timeout_s: PositiveFloat = 60.0
    sdk_max_retries: NonNegativeInt = 2


class EvalsConfig(BaseModel):
    datasets_dir: Path = Path("evals/datasets")
    """Where the hand labelled eval sets live, relative to the working directory (spec 0005)."""
    runs_dir: Path = Path("evals/runs")
    """Where `evals run` writes one JSON record per run (git ignored, spec 0006)."""
    baselines_dir: Path = Path("evals/baselines")
    """Where `evals run --save-baseline` writes committed baseline scores, one folder per dataset ref."""


def _is_odd(value: int) -> int:
    if value % 2 == 0:
        raise ValueError(f"votes_k must be odd so a vote cannot tie, got {value}")
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FACTCHECK_",
        env_nested_delimiter="__",
        env_file=".env",
        extra="ignore",
        validate_by_name=True,
    )

    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")

    extract: ExtractStep = ExtractStep()
    verify: VerifyStep = VerifyStep()
    synth: SynthStep = SynthStep()
    judge: JudgeStep = JudgeStep()
    ping: PingStep = PingStep()

    votes_k: Annotated[PositiveInt, AfterValidator(_is_odd)] = 3
    llm: LLMConfig = LLMConfig()
    evals: EvalsConfig = EvalsConfig()

    allow_unlocked_prompts: bool = False
    log_format: Literal["auto", "pretty", "json"] = "auto"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: str | None = None

    @model_validator(mode="after")
    def _ping_inherits_verify(self) -> "Settings":
        if not self.ping.model:
            self.ping.model = self.verify.model
        if "effort" not in self.ping.model_fields_set:
            self.ping.effort = self.verify.effort
        return self

    def step(self, name: StepName) -> StepConfig:
        return getattr(self, name)

    def prompt_id(self, name: StepName) -> str:
        """Full prompt ID for a step, e.g. `extract@v1`."""
        return f"{name}@{self.step(name).prompt}"


@cache
def get_settings() -> Settings:
    """One cached instance for the CLI and services. Tests and evals build `Settings(...)` directly."""
    return Settings()
