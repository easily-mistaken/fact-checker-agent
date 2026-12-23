"""Typed settings: env vars with the `FACTCHECK_` prefix, nested groups joined by `__`.

Values are validated when `Settings` is built, before any LLM spend. The OpenAI key is
optional here and checked lazily by `build_llm_client`, so offline commands run without it.
"""

from functools import cache
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, Field, PositiveFloat, PositiveInt, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

type Effort = Literal["none", "low", "medium", "high"]
type StepName = Literal["extract", "verify", "synth", "judge", "ping"]
type PromptVersion = Annotated[str, Field(pattern=r"^v[1-9][0-9]*$")]

STEPS: tuple[StepName, ...] = ("extract", "verify", "synth", "judge", "ping")
DATABASE_URL_PREFIX = "postgresql+psycopg://"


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


class ModelLimits(BaseModel):
    """One model's limits for this process. A `None` falls back to the `LLMConfig` default."""

    rpm: PositiveInt | None = None
    tpm: PositiveInt | None = None


class LLMConfig(BaseModel):
    """The shared rate limit and retry policy for every LLM call (spec 0011)."""

    max_in_flight: PositiveInt = 16
    """Requests in flight per process. Size it at least `rpm * typical latency in seconds / 60`, so the window,
    not this cap, is what binds."""
    timeout_s: PositiveFloat = 60.0
    """Per request timeout."""
    rpm: PositiveInt = 500
    """Default requests per minute for any model, as this process's share of the API key's limit."""
    tpm: PositiveInt = 200_000
    """Default tokens per minute for any model, as this process's share of the API key's limit."""
    model_limits: dict[str, ModelLimits] = {}
    """Overrides keyed by the requested model string, set from env as JSON."""
    max_attempts: PositiveInt = Field(default=4, le=10)
    """Requests per call, all retry kinds together."""
    backoff_base_s: PositiveFloat = 1.0
    """Full jitter backoff: the cap of the first random wait."""
    backoff_max_s: PositiveFloat = 20.0
    """Full jitter backoff: the largest cap of any random wait."""
    max_retry_after_s: PositiveFloat = 60.0
    """Longest `Retry-After` a call will wait; a longer one gives up."""

    @model_validator(mode="after")
    def _backoff_base_within_max(self) -> Self:
        if self.backoff_base_s > self.backoff_max_s:
            raise ValueError(
                "FACTCHECK_LLM__BACKOFF_BASE_S must be at most FACTCHECK_LLM__BACKOFF_MAX_S, "
                f"got backoff_base_s={self.backoff_base_s}, backoff_max_s={self.backoff_max_s}"
            )
        return self

    def limits_for(self, model: str) -> tuple[int, int]:
        """`(rpm, tpm)` for a requested model, after the fallback to the defaults."""
        override = self.model_limits.get(model)
        if override is None:
            return self.rpm, self.tpm
        return override.rpm or self.rpm, override.tpm or self.tpm


class EvalsConfig(BaseModel):
    datasets_dir: Path = Path("evals/datasets")
    """Where the hand labelled eval sets live, relative to the working directory (spec 0005)."""
    runs_dir: Path = Path("evals/runs")
    """Where `evals run` writes one JSON record per run (git ignored, spec 0006)."""
    baselines_dir: Path = Path("evals/baselines")
    """Where `evals run --save-baseline` writes committed baseline scores, one folder per dataset ref."""


class QueueConfig(BaseModel):
    """Job queue leases (spec 0008). The worker (spec 0009) reads `heartbeat_s` and `poll_interval_s`."""

    lease_s: PositiveInt = Field(default=60, le=86400)
    """How long a claim lasts without a heartbeat."""
    heartbeat_s: PositiveInt = 20
    """How often the worker renews its lease."""
    poll_interval_s: PositiveFloat = 2.0
    """How long an idle worker sleeps after `claim_next` finds nothing."""
    max_attempts: PositiveInt = Field(default=3, le=100)
    """Claims per article before the sweep marks it failed."""

    @model_validator(mode="after")
    def _two_heartbeats_per_lease(self) -> Self:
        if self.heartbeat_s * 2 > self.lease_s:
            raise ValueError(
                "FACTCHECK_QUEUE__HEARTBEAT_S times 2 must be at most FACTCHECK_QUEUE__LEASE_S "
                f"(at least two heartbeats per lease), got heartbeat_s={self.heartbeat_s}, lease_s={self.lease_s}"
            )
        return self


class WorkerConfig(BaseModel):
    """Retry backoff for the worker (spec 0009): the delay doubles per attempt, up to `retry_max_s`."""

    retry_base_s: PositiveFloat = 15.0
    """Delay before the first retry."""
    retry_max_s: PositiveFloat = Field(default=300.0, le=86400)
    """Longest delay between retries."""

    @model_validator(mode="after")
    def _base_within_max(self) -> Self:
        if self.retry_base_s > self.retry_max_s:
            raise ValueError(
                "FACTCHECK_WORKER__RETRY_BASE_S must be at most FACTCHECK_WORKER__RETRY_MAX_S, "
                f"got retry_base_s={self.retry_base_s}, retry_max_s={self.retry_max_s}"
            )
        return self


class ApiConfig(BaseModel):
    """The HTTP API that `factcheck serve` runs (spec 0010)."""

    host: str = "127.0.0.1"
    """Interface to listen on. Localhost by default: the API has no auth (spec 0010, security model)."""
    port: int = Field(default=8000, ge=1, le=65535)
    web_dir: Path = Path("web/dist")
    """The built frontend `serve` hands out (spec 0013). A relative path is resolved against the working
    directory once, when the app is built. Missing is fine: the API still runs and warns `api.web_missing`."""
    stream_poll_s: PositiveFloat = Field(default=0.5, le=10)
    """How often an open event stream asks the store for new events (spec 0014)."""
    stream_max_s: PositiveFloat = Field(default=600, le=86400)
    """How long one event stream stays open before the server closes it, with no `end` event."""
    stream_outage_s: PositiveFloat = Field(default=30, le=3600)
    """How long polls may keep failing before the server closes the stream, with no `end` event."""
    max_streams: PositiveInt = Field(default=100, le=10000)
    """Open event streams per API process; one more is refused with 503."""

    @model_validator(mode="after")
    def _poll_inside_the_stream_limits(self) -> Self:
        if self.stream_poll_s >= self.stream_max_s or self.stream_poll_s >= self.stream_outage_s:
            raise ValueError(
                "FACTCHECK_API__STREAM_POLL_S must be below both FACTCHECK_API__STREAM_MAX_S and "
                f"FACTCHECK_API__STREAM_OUTAGE_S, got stream_poll_s={self.stream_poll_s}, "
                f"stream_max_s={self.stream_max_s}, stream_outage_s={self.stream_outage_s}"
            )
        return self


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
    queue: QueueConfig = QueueConfig()
    worker: WorkerConfig = WorkerConfig()
    api: ApiConfig = ApiConfig()

    allow_unlocked_prompts: bool = False
    log_format: Literal["auto", "pretty", "json"] = "auto"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: SecretStr | None = None
    """`postgresql+psycopg://` DSN (spec 0007). A secret, so it never shows in logs or reprs."""
    db_pool_size: PositiveInt = 10

    @model_validator(mode="after")
    def _ping_inherits_verify(self) -> "Settings":
        if not self.ping.model:
            self.ping.model = self.verify.model
        if "effort" not in self.ping.model_fields_set:
            self.ping.effort = self.verify.effort
        return self

    def require_database_url(self) -> str:
        """The database URL, checked before any connection is opened. Raises `ConfigError` if unset or not psycopg."""
        url = self.database_url.get_secret_value() if self.database_url is not None else ""
        if not url:
            raise ConfigError(f"FACTCHECK_DATABASE_URL is not set; expected a URL starting with {DATABASE_URL_PREFIX}")
        if not url.startswith(DATABASE_URL_PREFIX):
            raise ConfigError(f"FACTCHECK_DATABASE_URL must start with {DATABASE_URL_PREFIX}")
        return url

    def step(self, name: StepName) -> StepConfig:
        return getattr(self, name)

    def prompt_id(self, name: StepName) -> str:
        """Full prompt ID for a step, e.g. `extract@v1`."""
        return f"{name}@{self.step(name).prompt}"


@cache
def get_settings() -> Settings:
    """One cached instance for the CLI and services. Tests and evals build `Settings(...)` directly."""
    return Settings()
