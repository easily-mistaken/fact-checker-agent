from pathlib import Path

import jinja2
import pytest

from factcheck.prompts.registry import (
    PromptLockMismatch,
    PromptNotLocked,
    PromptRegistry,
    UnknownPrompt,
    file_hash,
    registry,
    render,
)


def test_every_locked_package_prompt_is_unchanged() -> None:
    """Frozen prompt versions must never be edited. Unlocked files are allowed (still drafts)."""
    assert registry.check_lock() == []


def test_package_ping_prompt_is_locked_and_renders() -> None:
    assert "ping@v1" in registry.load_lock()
    messages = render("ping@v1")
    assert len(messages) == 1
    assert messages[0].role == "user"
    assert "pong" in messages[0].content


def test_extract_prompt_is_locked_and_renders_the_article_in_tags() -> None:
    assert "extract@v1" in registry.load_lock()
    (message,) = render("extract@v1", article_text="Ada was born in 1815.")
    assert message.role == "user"
    assert "<article>\nAda was born in 1815.\n</article>" in message.content
    assert "<example>" in message.content
    assert "character for character" in message.content


def test_verify_prompt_is_locked_and_renders_the_claim_in_tags() -> None:
    assert "verify@v1" in registry.load_lock()
    (message,) = render("verify@v1", claim_text="Ada was born in 1815.")
    assert message.role == "user"
    assert "<claim>Ada was born in 1815.</claim>" in message.content
    for verdict in ("SUPPORTED", "REFUTED", "UNVERIFIABLE"):
        assert f"- {verdict}:" in message.content
    assert "prefer UNVERIFIABLE" in message.content
    assert "Do not correct it into a nearby true claim." in message.content


@pytest.fixture
def reg(tmp_path: Path) -> PromptRegistry:
    (tmp_path / "greet").mkdir()
    (tmp_path / "greet" / "v1.j2").write_text("Hello {{ name }}.\n")
    return PromptRegistry(root=tmp_path)


def test_unlocked_prompt_refused_unless_allowed(reg: PromptRegistry) -> None:
    with pytest.raises(PromptNotLocked):
        reg.render("greet@v1", name="Ada")
    assert reg.render("greet@v1", allow_unlocked=True, name="Ada")[0].content == "Hello Ada."


def test_lock_new_adds_only_unlocked_and_never_rewrites(reg: PromptRegistry) -> None:
    assert reg.lock_new() == ["greet@v1"]
    first = reg.load_lock()["greet@v1"]
    (reg.root / "greet" / "v2.j2").write_text("Hi {{ name }}.")
    assert reg.lock_new() == ["greet@v2"]
    assert reg.load_lock()["greet@v1"] == first
    assert reg.lock_new() == []
    assert reg.render("greet@v2", name="Ada")[0].content == "Hi Ada."


def test_changed_locked_prompt_is_caught(reg: PromptRegistry) -> None:
    reg.lock_new()
    (reg.root / "greet" / "v1.j2").write_text("Hello {{ name }}!\n")
    problems = reg.check_lock()
    assert len(problems) == 1
    assert "changed" in problems[0]
    with pytest.raises(PromptLockMismatch):
        reg.render("greet@v1", name="Ada")
    with pytest.raises(PromptLockMismatch):
        reg.render("greet@v1", allow_unlocked=True, name="Ada")


def test_missing_locked_file_is_caught(reg: PromptRegistry) -> None:
    reg.lock_new()
    (reg.root / "greet" / "v1.j2").unlink()
    assert "missing" in reg.check_lock()[0]


def test_missing_variable_is_an_error(reg: PromptRegistry) -> None:
    with pytest.raises(jinja2.UndefinedError):
        reg.render("greet@v1", allow_unlocked=True)


def test_hash_ignores_line_endings(tmp_path: Path) -> None:
    lf, crlf = tmp_path / "lf.j2", tmp_path / "crlf.j2"
    lf.write_bytes(b"a\nb\n")
    crlf.write_bytes(b"a\r\nb\r\n")
    assert file_hash(lf) == file_hash(crlf)


@pytest.mark.parametrize("bad", ["greet", "greet@1", "Greet@v1", "greet@v0", "../x@v1"])
def test_bad_prompt_ids_are_rejected(reg: PromptRegistry, bad: str) -> None:
    with pytest.raises(UnknownPrompt):
        reg.render(bad, allow_unlocked=True)


def test_unknown_prompt_file(reg: PromptRegistry) -> None:
    with pytest.raises(UnknownPrompt):
        reg.render("greet@v9", allow_unlocked=True)
