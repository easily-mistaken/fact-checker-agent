"""`factcheck verify` (spec 0003, AC-14)."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner
from verify_support import answer, failed_vote, ok_vote, per_claim_responder

import factcheck.cli as cli
from factcheck.config import Settings
from factcheck.llm.client import LLMError, LLMIncomplete, LLMRequestError, LLMTimeout
from factcheck.llm.fake import FakeLLMClient, Outcome, Responder, fake_result
from factcheck.models import ClaimList, ExtractedClaim, ExtractionResult, Verdict, VerificationResult
from factcheck.pipeline.voting import tally

runner = CliRunner()
ARTICLE = "Ada Lovelace was born in 1815. She wrote the first program in 1843."
BORN = "Ada Lovelace was born in 1815."
WROTE = "Ada Lovelace wrote the first program [x] in 1843."


class FakeFactory:
    """Stands in for `build_llm_client`: one client scripted for both the extract and the verify call."""

    def __init__(self) -> None:
        self.extract: ClaimList | LLMError = ClaimList(claims=[])
        self.verify: list[Outcome] | Responder = []
        self.built: list[FakeLLMClient] = []

    def calls(self, prompt_id: str) -> int:
        return sum(1 for f in self.built for c in f.calls if c.prompt_id == prompt_id)

    def __call__(self, settings: Settings) -> FakeLLMClient:
        extract = (
            self.extract
            if isinstance(self.extract, LLMError)
            else fake_result(self.extract, prompt_id="extract@v1", model="snap-x", tokens_in=100, tokens_out=50)
        )
        fake = FakeLLMClient({"extract@v1": [extract], "verify@v1": self.verify})
        self.built.append(fake)
        return fake


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeFactory:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("FACTCHECK_LOG_FORMAT", "json")
    monkeypatch.setenv("FACTCHECK_ALLOW_UNLOCKED_PROMPTS", "true")
    factory = FakeFactory()
    monkeypatch.setattr(cli, "build_llm_client", factory)
    return factory


def article(tmp_path: Path) -> str:
    path = tmp_path / "a.md"
    path.write_text(ARTICLE, encoding="utf-8")
    return str(path)


def two_claims() -> ClaimList:
    return ClaimList(
        claims=[
            ExtractedClaim(text=BORN, quote="Ada Lovelace was born in 1815"),
            ExtractedClaim(text=WROTE, quote="She wrote the first program in 1843"),
        ]
    )


def test_table_and_footer_print_and_markup_is_literal(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.extract = two_claims()
    fakes.verify = per_claim_responder(
        {WROTE: [answer("REFUTED", reasoning="It was\n  1843,   per\tsources."), answer("REFUTED"), answer()]},
        default=answer(model="snap-v"),
    )
    result = runner.invoke(cli.app, ["verify", article(tmp_path)])

    assert result.exit_code == 0, result.stderr
    out = result.stdout
    assert "verdicts (verify@v1)" in out
    assert "[x]" in out
    assert "high 3/3" in out
    assert "medium 2/3" in out
    assert "S3 R0 U0 F0" in out
    assert "S1 R2 U0 F0" in out
    assert "2 claims · supported 1 · refuted 1 · unverifiable 0 · failed 0 · k 3" in out
    assert "prompts extract@v1, verify@v1" in out
    assert "snap-1, snap-v" in out
    assert fakes.calls("verify@v1") == 6


def test_justification_label_collapses_whitespace_and_truncates() -> None:
    votes = [ok_vote(i, "refuted", reasoning="It was\n  1843,   per\tsources. " + "x" * 100) for i in range(3)]
    label = cli.justification_label(tally("claim-0", votes, 3))
    assert label.startswith("It was 1843, per sources. x")
    assert len(label) == 80
    assert label.endswith("\u2026")


def test_failed_claim_label_lists_its_error_types() -> None:
    votes = [ok_vote(0, "supported"), failed_vote(1), ok_vote(2, "refuted")]
    verdict = tally("claim-0", votes, 3)
    assert cli.justification_label(verdict) == "LLMTimeout"
    assert cli.confidence_label(verdict, 3) == "n/a"


def test_failed_claim_prints_everything_then_exits_1(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.extract = two_claims()
    fakes.verify = per_claim_responder({BORN: [answer(), answer("REFUTED"), LLMIncomplete("cap")]}, default=answer())
    result = runner.invoke(cli.app, ["verify", article(tmp_path)])

    assert result.exit_code == 1
    assert "failed" in result.stdout
    assert "LLMIncomplete" in result.stdout
    assert "n/a" in result.stdout
    assert "1 claim(s) failed" in result.stderr
    assert "FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS" in result.stderr


def test_failed_claim_without_incomplete_has_no_token_hint(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.extract = two_claims()
    fakes.verify = per_claim_responder({BORN: [answer(), answer("REFUTED"), LLMTimeout("t")]}, default=answer())
    result = runner.invoke(cli.app, ["verify", article(tmp_path)])
    assert result.exit_code == 1
    assert "MAX_OUTPUT_TOKENS" not in result.stderr


def test_json_holds_both_results(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.extract = two_claims()
    fakes.verify = [answer()] * 6
    result = runner.invoke(cli.app, ["verify", "--json", article(tmp_path)])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    extraction = ExtractionResult.model_validate(payload["extraction"])
    verification = VerificationResult.model_validate(payload["verification"])
    assert [v.claim_id for v in verification.verdicts] == [c.id for c in extraction.claims]
    assert verification.article_id == extraction.article_id


def test_zero_claims_json_has_an_empty_verification_and_no_verify_calls(fakes: FakeFactory, tmp_path: Path) -> None:
    result = runner.invoke(cli.app, ["verify", "--json", article(tmp_path)])
    assert result.exit_code == 0
    verification = VerificationResult.model_validate(json.loads(result.stdout)["verification"])
    assert (verification.verdicts, verification.totals.total) == ([], 0)
    assert "No claims found" in result.stderr
    assert fakes.calls("verify@v1") == 0


def test_zero_claims_table_prints_notice_empty_table_and_footer(fakes: FakeFactory, tmp_path: Path) -> None:
    result = runner.invoke(cli.app, ["verify", article(tmp_path)])
    assert result.exit_code == 0
    assert "No claims found" in result.stderr
    assert "0 claims · supported 0" in result.stdout


def test_request_error_exits_1(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.extract = two_claims()
    fakes.verify = per_claim_responder({}, default=LLMRequestError("unknown model"))
    result = runner.invoke(cli.app, ["verify", article(tmp_path)])
    assert result.exit_code == 1
    assert "LLMRequestError: unknown model" in result.stderr


def test_extract_incomplete_exits_1_with_the_extract_hint(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.extract = LLMIncomplete("cap")
    result = runner.invoke(cli.app, ["verify", article(tmp_path)])
    assert result.exit_code == 1
    assert "FACTCHECK_EXTRACT__MAX_OUTPUT_TOKENS" in result.stderr


def test_missing_verify_prompt_exits_2_before_extract_is_paid_for(
    fakes: FakeFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTCHECK_VERIFY__PROMPT", "v99")
    result = runner.invoke(cli.app, ["verify", article(tmp_path)])
    assert result.exit_code == 2
    assert "verify@v99" in result.stderr
    assert fakes.built == []


def test_unreadable_file_exits_2(fakes: FakeFactory, tmp_path: Path) -> None:
    result = runner.invoke(cli.app, ["verify", str(tmp_path / "missing.md")])
    assert result.exit_code == 2


def test_stdin_dash_works(fakes: FakeFactory) -> None:
    fakes.extract = two_claims()
    fakes.verify = [answer()] * 6
    result = runner.invoke(cli.app, ["verify", "--json", "-"], input=ARTICLE)
    assert result.exit_code == 0
    assert len(json.loads(result.stdout)["verification"]["verdicts"]) == 2


@pytest.mark.parametrize(
    ("spec", "k", "label"),
    [
        (("supported", "refuted", "unverifiable"), 3, "low 1/3"),
        (("supported", "supported", "refuted"), 3, "medium 2/3"),
        (("refuted", "refuted", "refuted", "supported", "unverifiable"), 5, "medium 3/5"),
        (("supported",) * 5, 5, "high 5/5"),
    ],
)
def test_confidence_label_shows_the_agreement_out_of_k(spec: tuple[Verdict, ...], k: int, label: str) -> None:
    # covers: AC-14 (confidence cell from confidence plus round(agreement * k))
    verdict = tally("claim-0", [ok_vote(i, v) for i, v in enumerate(spec)], k)
    assert cli.confidence_label(verdict, k) == label


class ClosingFactory(FakeFactory):
    def __init__(self) -> None:
        super().__init__()
        self.closed = 0

    def __call__(self, settings: Settings) -> FakeLLMClient:
        fake = super().__call__(settings)
        factory = self

        async def aclose() -> None:
            factory.closed += 1

        fake.aclose = aclose  # pyright: ignore[reportAttributeAccessIssue] # counting stand in for the no op close
        return fake


@pytest.mark.parametrize("abort", [False, True])
def test_one_client_serves_both_steps_and_is_closed_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, abort: bool
) -> None:
    # covers: AC-14 (one build_llm_client, one aclose in finally, on success and on an abort)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FACTCHECK_LOG_FORMAT", "json")
    monkeypatch.setenv("FACTCHECK_ALLOW_UNLOCKED_PROMPTS", "true")
    factory = ClosingFactory()
    factory.extract = two_claims()
    factory.verify = per_claim_responder({}, default=LLMRequestError("no") if abort else answer())
    monkeypatch.setattr(cli, "build_llm_client", factory)

    result = runner.invoke(cli.app, ["verify", article(tmp_path)])

    assert result.exit_code == (1 if abort else 0)
    assert (len(factory.built), factory.closed) == (1, 1)


def test_failed_claim_stderr_is_exactly_the_shared_notice(fakes: FakeFactory, tmp_path: Path) -> None:
    # covers: spec 0004 AC-14 (verify keeps its stderr after the move to print_failed_notice)
    fakes.extract = two_claims()
    fakes.verify = per_claim_responder({BORN: [answer(), answer("REFUTED"), LLMIncomplete("cap")]}, default=answer())
    result = runner.invoke(cli.app, ["verify", article(tmp_path)])

    notice = [line for line in result.stderr.splitlines() if not line.startswith("{")]
    assert notice == [
        "1 claim(s) failed: too many votes failed to reach a verdict.",
        "Try raising FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS.",
    ]
