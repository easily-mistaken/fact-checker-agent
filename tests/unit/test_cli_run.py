"""`factcheck run` (spec 0004, AC-11 to AC-14)."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner
from verify_support import answer, per_claim_responder

import factcheck.cli as cli
from factcheck.config import ConfigError, Settings
from factcheck.llm.client import LLMBadOutput, LLMError, LLMIncomplete, LLMRequestError, LLMTimeout
from factcheck.llm.fake import FakeLLMClient, Outcome, Responder, fake_result
from factcheck.models import ClaimList, ExtractedClaim, Report, SynthAnswer

runner = CliRunner()
ARTICLE = "Ada Lovelace was born in 1815. She wrote the first program in 1843."
BORN = "Ada Lovelace was born in 1815."
WROTE = "Ada Lovelace wrote the first program in 1843."
GOOD = "The 1843 program date was refuted, which is the article's central claim."
INVENTED = "The real year is 1842."


def synth(commentary: str) -> Outcome:
    return fake_result(SynthAnswer(commentary=commentary), prompt_id="synth@v1", model="snap-s", tokens_in=40)


class RunFactory:
    """Stands in for `build_llm_client`: one client scripted for extract, verify, and synth."""

    def __init__(self) -> None:
        self.extract: ClaimList | LLMError = ClaimList(claims=[])
        self.verify: list[Outcome] | Responder = []
        self.synth: list[Outcome] = []
        self.built: list[FakeLLMClient] = []
        self.closed = 0

    def calls(self, prompt_id: str) -> int:
        return sum(1 for f in self.built for c in f.calls if c.prompt_id == prompt_id)

    def __call__(self, settings: Settings) -> FakeLLMClient:
        extract = (
            self.extract
            if isinstance(self.extract, LLMError)
            else fake_result(self.extract, prompt_id="extract@v1", model="snap-x", tokens_in=100, tokens_out=50)
        )
        fake = FakeLLMClient({"extract@v1": [extract], "verify@v1": self.verify, "synth@v1": self.synth})
        factory = self

        async def aclose() -> None:
            factory.closed += 1

        fake.aclose = aclose  # pyright: ignore[reportAttributeAccessIssue] # counting stand in for the no op close
        self.built.append(fake)
        return fake


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RunFactory:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("FACTCHECK_LOG_FORMAT", "json")
    monkeypatch.setenv("FACTCHECK_ALLOW_UNLOCKED_PROMPTS", "true")
    factory = RunFactory()
    monkeypatch.setattr(cli, "build_llm_client", factory)
    return factory


def article(tmp_path: Path) -> str:
    path = tmp_path / "a.md"
    path.write_text(ARTICLE, encoding="utf-8")
    return str(path)


def two_claims(fakes: RunFactory) -> None:
    fakes.extract = ClaimList(
        claims=[
            ExtractedClaim(text=BORN, quote="Ada Lovelace was born in 1815"),
            ExtractedClaim(text=WROTE, quote="She wrote the first program in 1843"),
        ]
    )
    fakes.verify = per_claim_responder({WROTE: [answer("REFUTED")] * 3}, default=answer())


def test_table_summary_panel_and_four_line_footer(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-11, AC-12, AC-14 (exit 0)
    two_claims(fakes)
    fakes.synth = [synth(GOOD)]
    result = runner.invoke(cli.app, ["run", article(tmp_path)])

    assert result.exit_code == 0, result.stderr
    out = result.stdout
    assert out.index("verdicts (verify@v1)") < out.index("summary (synth@v1)") < out.index("2 claims · supported 1")
    assert "Checked 2 claims: 1 supported, 1 refuted, 0" in out
    assert "report llm · model snap-s · attempts 1 · tokens in/out 40/5 · latency" in out
    assert (len(fakes.built), fakes.closed, fakes.calls("synth@v1")) == (1, 1, 1)


def test_json_holds_the_report_and_a_null_error(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-13
    two_claims(fakes)
    fakes.synth = [synth(GOOD)]
    result = runner.invoke(cli.app, ["run", "--json", article(tmp_path)])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert set(payload) == {"extraction", "verification", "report", "report_error"}
    report = Report.model_validate(payload["report"])
    assert (report.source, report.commentary, payload["report_error"]) == ("llm", GOOD, None)


def test_a_retry_that_passes_shows_two_attempts(fakes: RunFactory, tmp_path: Path) -> None:
    two_claims(fakes)
    fakes.synth = [synth("Two of the claims were refuted."), synth(GOOD)]
    result = runner.invoke(cli.app, ["run", article(tmp_path)])
    assert result.exit_code == 0
    assert "attempts 2" in result.stdout


def test_double_check_failure_prints_the_table_and_exits_1(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-7, AC-13, AC-14 (no panel; stderr names each attempt; rejected text never printed)
    two_claims(fakes)
    fakes.synth = [synth("Two of the claims were refuted."), synth(INVENTED)]
    result = runner.invoke(cli.app, ["run", article(tmp_path)])

    assert result.exit_code == 1
    assert "verdicts (verify@v1)" in result.stdout
    assert "summary (" not in result.stdout
    assert "report llm" not in result.stdout
    assert "summary rejected twice: 2 check failures" in result.stderr
    assert "attempt 1: commentary states a claim count" in result.stderr
    assert "attempt 2: 1842 is not in any claim" in result.stderr
    assert INVENTED not in result.stderr + result.stdout


def test_double_check_failure_json_says_summary_check_failed(fakes: RunFactory, tmp_path: Path) -> None:
    two_claims(fakes)
    fakes.synth = [synth(INVENTED), synth(INVENTED)]
    result = runner.invoke(cli.app, ["run", "--json", article(tmp_path)])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert (payload["report"], payload["report_error"]) == (None, "summary_check_failed")


@pytest.mark.parametrize(
    ("error", "hint"),
    [
        (LLMTimeout("slow"), False),
        (LLMIncomplete("cap"), True),
        (LLMRequestError("no"), False),
        (LLMBadOutput("junk"), False),
    ],
)
def test_synth_llm_error_keeps_the_table_and_exits_1(
    fakes: RunFactory, tmp_path: Path, error: LLMError, hint: bool
) -> None:
    # covers: AC-11 (synth errors returned as data), AC-13, AC-14
    two_claims(fakes)
    fakes.synth = [error]
    result = runner.invoke(cli.app, ["run", "--json", article(tmp_path)])

    assert result.exit_code == 1
    assert json.loads(result.stdout)["report_error"] == type(error).__name__
    assert f"{type(error).__name__}: {error}" in result.stderr
    assert ("FACTCHECK_SYNTH__MAX_OUTPUT_TOKENS" in result.stderr) == hint


@pytest.mark.parametrize("json_out", [False, True])
def test_failed_claim_skips_synthesis(fakes: RunFactory, tmp_path: Path, json_out: bool) -> None:
    # covers: AC-11, AC-13, AC-14 (zero synth calls, shared failed notice, one extra line)
    two_claims(fakes)
    fakes.verify = per_claim_responder({BORN: [answer(), LLMIncomplete("cap"), LLMIncomplete("cap")]}, default=answer())
    args = ["run", "--json", article(tmp_path)] if json_out else ["run", article(tmp_path)]
    result = runner.invoke(cli.app, args)

    assert result.exit_code == 1
    assert fakes.calls("synth@v1") == 0
    assert "1 claim(s) failed" in result.stderr
    assert "FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS" in result.stderr
    assert result.stderr.rstrip().endswith("Summary skipped.")
    if json_out:
        payload = json.loads(result.stdout)
        assert (payload["report"], payload["report_error"]) == (None, "claims_failed")
    else:
        assert "summary (" not in result.stdout


def test_zero_claims_prints_the_template_summary_and_exits_0(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-2, AC-12
    result = runner.invoke(cli.app, ["run", article(tmp_path)])

    assert result.exit_code == 0
    assert "No claims found" in result.stderr
    assert "summary (template)" in result.stdout
    assert "No checkable factual claims were found in this article." in result.stdout
    assert "report template · model none · attempts 0 · tokens in/out 0/0 · latency 0 ms" in result.stdout
    assert fakes.calls("synth@v1") == 0


def test_extract_error_exits_1_with_no_table(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-11 (extract and verify errors propagate as in `verify`)
    fakes.extract = LLMIncomplete("cap")
    result = runner.invoke(cli.app, ["run", article(tmp_path)])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "FACTCHECK_EXTRACT__MAX_OUTPUT_TOKENS" in result.stderr
    assert fakes.closed == 1


@pytest.mark.parametrize("step", ["VERIFY", "SYNTH"])
def test_missing_prompt_exits_2_before_extract_is_paid_for(
    fakes: RunFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    # covers: AC-11 (both later prompts rendered up front)
    monkeypatch.setenv(f"FACTCHECK_{step}__PROMPT", "v99")
    result = runner.invoke(cli.app, ["run", article(tmp_path)])
    assert result.exit_code == 2
    assert f"{step.lower()}@v99" in result.stderr
    assert fakes.built == []


def test_unreadable_file_exits_2(fakes: RunFactory, tmp_path: Path) -> None:
    result = runner.invoke(cli.app, ["run", str(tmp_path / "missing.md")])
    assert result.exit_code == 2


def test_stdin_dash_works(fakes: RunFactory) -> None:
    two_claims(fakes)
    fakes.synth = [synth(GOOD)]
    result = runner.invoke(cli.app, ["run", "--json", "-"], input=ARTICLE)
    assert result.exit_code == 0
    assert json.loads(result.stdout)["report"]["source"] == "llm"


def test_markup_in_the_summary_prints_literally(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-12 (the summary is printed as Text, never as Rich markup)
    two_claims(fakes)
    fakes.synth = [synth("The [bold]1843[/bold] date matters.")]
    result = runner.invoke(cli.app, ["run", article(tmp_path)])
    assert result.exit_code == 0
    assert "[bold]1843[/bold]" in result.stdout


def test_zero_claims_json_holds_the_template_report(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-2, AC-13 (a template report still has a null report_error)
    result = runner.invoke(cli.app, ["run", "--json", article(tmp_path)])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert (payload["report"]["source"], payload["report"]["attempts"], payload["report_error"]) == (
        "template",
        0,
        None,
    )


def test_verify_request_error_exits_1_with_no_table_and_no_synth_call(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-11 (a verify LLMError propagates, as in `factcheck verify`)
    two_claims(fakes)
    fakes.verify = per_claim_responder({}, default=LLMRequestError("unknown model"))
    result = runner.invoke(cli.app, ["run", article(tmp_path)])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "LLMRequestError: unknown model" in result.stderr
    assert (fakes.calls("synth@v1"), fakes.closed) == (0, 1)


def test_synth_error_still_closes_the_one_client(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-11 (one client, one aclose in finally)
    two_claims(fakes)
    fakes.synth = [LLMTimeout("slow")]
    result = runner.invoke(cli.app, ["run", article(tmp_path)])
    assert result.exit_code == 1
    assert (len(fakes.built), fakes.closed) == (1, 1)


def test_empty_article_exits_2_with_no_client(fakes: RunFactory, tmp_path: Path) -> None:
    # covers: AC-11 (ArticleInputError exits 2)
    path = tmp_path / "empty.md"
    path.write_text("   \n", encoding="utf-8")
    result = runner.invoke(cli.app, ["run", str(path)])
    assert result.exit_code == 2
    assert fakes.calls("extract@v1") == 0


def test_missing_api_key_exits_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # covers: AC-11 (ConfigError exits 2)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FACTCHECK_LOG_FORMAT", "json")

    def no_key(settings: Settings) -> FakeLLMClient:
        raise ConfigError("OPENAI_API_KEY is not set.")

    monkeypatch.setattr(cli, "build_llm_client", no_key)
    result = runner.invoke(cli.app, ["run", article(tmp_path)])
    assert result.exit_code == 2
    assert "OPENAI_API_KEY is not set." in result.stderr


def test_unlocked_synth_prompt_exits_2_before_extract(
    fakes: RunFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # covers: AC-11 (the up front check also refuses an unlocked prompt)
    monkeypatch.setenv("FACTCHECK_ALLOW_UNLOCKED_PROMPTS", "false")
    real = cli.registry.load_lock()
    monkeypatch.setattr(cli.registry, "load_lock", lambda: {"verify@v1": real["verify@v1"]})
    result = runner.invoke(cli.app, ["run", article(tmp_path)])
    assert result.exit_code == 2
    assert "synth@v1 has no lock entry" in result.stderr
    assert fakes.built == []
