"""`factcheck extract` (spec 0002, AC-5, AC-8, AC-10, AC-12)."""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import factcheck.cli as cli
from factcheck.config import Settings
from factcheck.llm.client import LLMError, LLMIncomplete, LLMRateLimited
from factcheck.llm.fake import FakeLLMClient, fake_result
from factcheck.models import Claim, ClaimList, ExtractedClaim, ExtractionResult
from factcheck.pipeline.extract import article_id_for

runner = CliRunner()
PROMPT = "extract@v1"
ARTICLE = "Ada Lovelace was born in 1815. She wrote the first program in 1843."


class FakeFactory:
    """Stands in for `build_llm_client`: each build pops the next scripted outcome (default: no claims)."""

    def __init__(self) -> None:
        self.outcomes: list[ClaimList | LLMError] = []
        self.built: list[FakeLLMClient] = []

    def script(self, *outcomes: ClaimList | LLMError) -> None:
        self.outcomes.extend(outcomes)

    def calls(self) -> int:
        return sum(len(f.calls) for f in self.built)

    def __call__(self, settings: Settings) -> FakeLLMClient:
        parsed = self.outcomes.pop(0) if self.outcomes else ClaimList(claims=[])
        outcome = parsed if isinstance(parsed, LLMError) else fake_result(parsed, prompt_id=PROMPT, model="snap-9")
        fake = FakeLLMClient({PROMPT: [outcome]})
        self.built.append(fake)
        return fake


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeFactory:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("FACTCHECK_LOG_FORMAT", "json")
    factory = FakeFactory()
    monkeypatch.setattr(cli, "build_llm_client", factory)
    return factory


def claim_list(*pairs: tuple[str, str]) -> ClaimList:
    return ClaimList(claims=[ExtractedClaim(text=t, quote=q) for t, q in pairs])


def write(tmp_path: Path, data: bytes, name: str = "a.md") -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def test_table_and_footer_print_and_markup_is_literal(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.script(
        claim_list(
            ("Ada Lovelace wrote the first program [x] in 1843.", "She wrote the first program in 1843"),
            ("Ada Lovelace was born in 1815.", "Ada Lovelace was born in 1815"),
            ("A made up claim.", "a passage that is not in the article"),
        )
    )
    result = runner.invoke(cli.app, ["extract", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "[x]" in out
    assert "exact 0\u201329" in out
    assert "none" in out
    assert "3 claims" in out
    assert "exact 2, normalized 0, fuzzy 0, none 1" in out
    assert "snap-9" in out
    assert PROMPT in out
    assert "{" not in out  # logs stay on stderr
    assert "extract.completed" in result.stderr


def test_truncate_keeps_60_chars_with_an_ellipsis() -> None:
    assert cli.truncate("x" * 60) == "x" * 60
    assert cli.truncate("x" * 61) == "x" * 59 + "\u2026"
    assert len(cli.truncate("y" * 500)) == 60


def test_span_labels() -> None:
    base: dict[str, Any] = {"id": "i", "article_id": "a" * 64, "idx": 0, "text": "t", "quote": "q"}
    exact = Claim(**base, span_start=12, span_end=45, span_match="exact", span_score=100.0)
    fuzzy = Claim(**base, span_start=12, span_end=45, span_match="fuzzy", span_score=92.5)
    assert cli.span_label(exact) == "exact 12\u201345"
    assert cli.span_label(fuzzy) == "fuzzy 92.5 12\u201345"
    assert cli.span_label(Claim(**base)) == "none"


def test_json_parses_back_even_with_zero_claims(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.script(claim_list())
    result = runner.invoke(cli.app, ["extract", "--json", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 0
    parsed = ExtractionResult.model_validate_json(result.stdout)
    assert parsed.flags == ["no_claims"]
    assert parsed.raw_response
    assert "No claims found" in result.stderr
    assert "No claims found" not in result.stdout


def test_zero_claims_table_mode_prints_notice_and_exits_0(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.script(claim_list())
    result = runner.invoke(cli.app, ["extract", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 0
    assert "No claims found" in result.stderr
    assert fakes.calls() == 1


def test_stdin_dash_works(fakes: FakeFactory) -> None:
    fakes.script(claim_list(("Ada Lovelace was born in 1815.", "Ada Lovelace was born in 1815")))
    result = runner.invoke(cli.app, ["extract", "--json", "-"], input=ARTICLE)
    assert result.exit_code == 0
    parsed = ExtractionResult.model_validate_json(result.stdout)
    assert parsed.article_id == article_id_for(ARTICLE)
    assert parsed.claims[0].span_match == "exact"


def test_bom_file_gives_the_same_article_id(fakes: FakeFactory, tmp_path: Path) -> None:
    plain = runner.invoke(cli.app, ["extract", "--json", write(tmp_path, ARTICLE.encode(), "a.md")])
    bom = runner.invoke(cli.app, ["extract", "--json", write(tmp_path, b"\xef\xbb\xbf" + ARTICLE.encode(), "b.md")])
    assert plain.exit_code == bom.exit_code == 0
    a = json.loads(plain.stdout)["article_id"]
    b = json.loads(bom.stdout)["article_id"]
    assert a == b == article_id_for(ARTICLE)


@pytest.mark.parametrize("data", [b"", b"   \n\t "], ids=["empty", "whitespace"])
def test_empty_file_exits_2_with_zero_calls(fakes: FakeFactory, tmp_path: Path, data: bytes) -> None:
    result = runner.invoke(cli.app, ["extract", write(tmp_path, data)])
    assert result.exit_code == 2
    assert "empty" in result.stderr
    assert fakes.calls() == 0


def test_whitespace_stdin_exits_2(fakes: FakeFactory) -> None:
    result = runner.invoke(cli.app, ["extract", "-"], input="  \n  ")
    assert result.exit_code == 2
    assert fakes.calls() == 0


def test_one_char_over_the_limit_exits_2(fakes: FakeFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS", "10")
    result = runner.invoke(cli.app, ["extract", write(tmp_path, b"x" * 11)])
    assert result.exit_code == 2
    assert "limit" in result.stderr
    assert fakes.calls() == 0


def test_non_utf8_and_missing_files_exit_2(fakes: FakeFactory, tmp_path: Path) -> None:
    bad = runner.invoke(cli.app, ["extract", write(tmp_path, b"caf\xe9 au lait")])
    missing = runner.invoke(cli.app, ["extract", str(tmp_path / "nope.md")])
    directory = runner.invoke(cli.app, ["extract", str(tmp_path)])
    assert bad.exit_code == missing.exit_code == directory.exit_code == 2
    assert "Cannot read" in bad.stderr
    assert fakes.built == []


def test_missing_key_exits_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(cli.app, ["extract", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 2
    assert "OPENAI_API_KEY" in result.stderr


def test_incomplete_exits_1_with_the_token_hint(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.script(LLMIncomplete("hit max_output_tokens"))
    result = runner.invoke(cli.app, ["extract", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 1
    assert "LLMIncomplete: hit max_output_tokens" in result.stderr
    assert "FACTCHECK_EXTRACT__MAX_OUTPUT_TOKENS" in result.stderr


def test_rate_limited_exits_1_without_the_hint(fakes: FakeFactory, tmp_path: Path) -> None:
    fakes.script(LLMRateLimited("slow down"))
    result = runner.invoke(cli.app, ["extract", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 1
    assert "LLMRateLimited: slow down" in result.stderr
    assert "MAX_OUTPUT_TOKENS" not in result.stderr


def test_normalized_span_label() -> None:
    base: dict[str, Any] = {"id": "i", "article_id": "a" * 64, "idx": 0, "text": "t", "quote": "q"}
    claim = Claim(**base, span_start=3, span_end=9, span_match="normalized", span_score=100.0)
    assert cli.span_label(claim) == "normalized 3\u20139"


def test_footer_reports_counts_drops_flags_and_provenance() -> None:
    # covers: AC-12
    base: dict[str, Any] = {"article_id": "a" * 64, "text": "t", "quote": "q"}
    result = ExtractionResult(
        article_id="a" * 64,
        claims=[
            Claim(**base, id="1", idx=0, span_start=0, span_end=2, span_match="fuzzy", span_score=91.0),
            Claim(**base, id="2", idx=1),
        ],
        flags=["many_claims"],
        duplicates_dropped=3,
        invalid_dropped=2,
        prompt_id=PROMPT,
        model="snap-7",
        tokens_in=111,
        tokens_out=22,
        latency_ms=333,
        raw_response="{}",
    )
    footer = cli.extraction_footer(result)
    assert "2 claims" in footer
    assert "exact 0, normalized 0, fuzzy 1, none 1" in footer
    assert "duplicates 3, invalid 2" in footer
    assert "flags: many_claims" in footer
    assert "model snap-7" in footer
    assert f"prompt {PROMPT}" in footer
    assert "tokens in/out 111/22" in footer
    assert "latency 333 ms" in footer


def test_long_quote_is_truncated_in_the_table(fakes: FakeFactory, tmp_path: Path) -> None:
    # covers: AC-12
    long_quote = "a passage that the model claims to quote but which runs far past sixty characters"
    fakes.script(claim_list(("A claim.", long_quote)))
    result = runner.invoke(cli.app, ["extract", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 0
    assert "…" in result.stdout
    assert "sixty characters" not in result.stdout


def test_json_with_claims_prints_no_notice(fakes: FakeFactory, tmp_path: Path) -> None:
    # covers: AC-12
    fakes.script(claim_list(("Ada Lovelace was born in 1815.", "Ada Lovelace was born in 1815")))
    result = runner.invoke(cli.app, ["extract", "--json", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 0
    assert len(ExtractionResult.model_validate_json(result.stdout).claims) == 1
    assert "No claims found" not in result.stderr


def test_missing_prompt_version_exits_2_with_zero_calls(
    fakes: FakeFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTCHECK_EXTRACT__PROMPT", "v99")
    result = runner.invoke(cli.app, ["extract", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 2
    assert "extract@v99" in result.stderr
    assert fakes.calls() == 0


def test_invalid_extract_config_exits_2_before_building_a_client(
    fakes: FakeFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTCHECK_EXTRACT__FUZZY_MIN_SCORE", "0")
    result = runner.invoke(cli.app, ["extract", write(tmp_path, ARTICLE.encode())])
    assert result.exit_code == 2
    assert "Invalid configuration" in result.stderr
    assert fakes.built == []


class ClosingFake(FakeLLMClient):
    closed = False

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("outcome", [ClaimList(claims=[]), LLMRateLimited("slow down")], ids=["ok", "llm-error"])
def test_client_is_closed_on_success_and_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: ClaimList | LLMError
) -> None:
    monkeypatch.chdir(tmp_path)
    scripted = outcome if isinstance(outcome, LLMError) else fake_result(outcome, prompt_id=PROMPT)
    fake = ClosingFake({PROMPT: [scripted]})

    def build(settings: Settings) -> FakeLLMClient:
        return fake

    monkeypatch.setattr(cli, "build_llm_client", build)
    runner.invoke(cli.app, ["extract", write(tmp_path, ARTICLE.encode())])
    assert fake.closed
