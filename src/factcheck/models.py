"""Domain models, pure Pydantic. The one home for domain types (Claim, Vote, Verdict, ...)."""

from pydantic import BaseModel


class PingResult(BaseModel):
    """Schema for the `ping@v1` prompt: proves Structured Outputs work end to end."""

    answer: str
    ok: bool
