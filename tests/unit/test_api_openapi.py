"""The results page's backend contract (spec 0015): the health limit, the OpenAPI document, and its drift check."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from api_support import DownStore
from typer.testing import CliRunner

from factcheck.api.app import create_app, openapi_document
from factcheck.cli import app as cli_app
from factcheck.config import Settings
from factcheck.store import StoreError, StoreUnavailable

WEB_OPENAPI = Path(__file__).parents[2] / "web" / "openapi.json"
EVENT_SCHEMAS = ("StatusEvent", "ExtractionEvent", "EndEvent")

runner = CliRunner()


class UpStore(DownStore):
    """A store whose `ping` answers; every other method still raises."""

    def __init__(self) -> None:
        super().__init__(StoreError("not scripted"))

    async def ping(self) -> None:
        return None


async def test_health_reports_the_article_limit_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: spec 0015 AC-1
    monkeypatch.setenv("FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS", "1234")
    app = create_app(store=UpStore(), settings=Settings(_env_file=None))  # pyright: ignore[reportCallIssue]  -- real init arg
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "max_article_chars": 1234}


async def test_health_reports_the_default_limit_when_none_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: spec 0015 AC-1
    monkeypatch.delenv("FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS", raising=False)
    app = create_app(store=UpStore(), settings=Settings(_env_file=None))  # pyright: ignore[reportCallIssue]  -- real init arg
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        body = (await client.get("/health")).json()
    assert body == {"status": "ok", "max_article_chars": 50_000}


async def test_health_is_still_503_when_the_store_is_down() -> None:
    # covers: spec 0015 AC-1 (every other health behaviour unchanged)
    store = DownStore(StoreUnavailable("refused"))
    app = create_app(store=store, settings=Settings(_env_file=None))  # pyright: ignore[reportCallIssue]  -- real init arg
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def _refs(node: Any) -> Iterator[str]:
    """Every `$ref` in a parsed JSON value, at any depth."""
    if isinstance(node, dict):
        for key, value in cast(dict[str, Any], node).items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from _refs(value)
    elif isinstance(node, list):
        for item in cast(list[Any], node):
            yield from _refs(item)


def test_the_document_lists_the_stream_schemas_and_every_ref_resolves() -> None:
    # covers: spec 0015 AC-2
    document = openapi_document()
    schemas: dict[str, Any] = document["components"]["schemas"]
    for name in EVENT_SCHEMAS:
        assert name in schemas
    assert {"ClaimOut", "ArticleResource"} <= set(schemas)
    assert not [name for name in schemas if name.endswith(("-Output", "-Input"))]
    refs = set(_refs(document))
    assert "#/components/schemas/ClaimOut" in refs
    for ref in refs:
        assert ref.startswith("#/components/schemas/")
        assert ref.removeprefix("#/components/schemas/") in schemas, ref
    extraction = schemas["ExtractionEvent"]["properties"]
    assert extraction["claims"]["items"] == {"$ref": "#/components/schemas/ClaimOut"}
    assert extraction["extraction"] == {"$ref": "#/components/schemas/ExtractionInfo"}


def test_the_events_route_names_each_event_schema() -> None:
    # covers: spec 0015 AC-2
    raw: str = openapi_document()["paths"]["/articles/{article_id}/events"]["get"]["description"]
    description = " ".join(raw.split())
    for event, schema in [
        ("snapshot", "ArticleResource"),
        ("status", "StatusEvent"),
        ("extraction", "ExtractionEvent"),
        ("claim", "ClaimOut"),
        ("report", "ReportOut"),
        ("end", "EndEvent"),
    ]:
        assert f"`{event}` {'an' if schema[0] in 'AEIOU' else 'a'} `{schema}`" in description


async def test_the_served_document_is_the_function_s_document() -> None:
    # covers: spec 0015 AC-2
    app = create_app(store=UpStore(), settings=Settings(_env_file=None))  # pyright: ignore[reportCallIssue]  -- real init arg
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        served = (await client.get("/openapi.json")).json()
    assert served == openapi_document()
    assert served["info"] == {
        "title": "factcheck",
        "summary": "Fact check articles with LLM voting (spec 0010).",
        "version": "0.1.0",
    }


def test_the_app_builds_its_document_once() -> None:
    # covers: spec 0015 AC-2 (built once, cached)
    app = create_app(store=UpStore(), settings=Settings(_env_file=None))  # pyright: ignore[reportCallIssue]  -- real init arg
    first = app.openapi()
    assert app.openapi() is first
    assert first == openapi_document()


def test_the_cli_prints_the_document_without_a_database_or_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: spec 0015 AC-3
    monkeypatch.delenv("FACTCHECK_DATABASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    result = runner.invoke(cli_app, ["openapi"])
    assert result.exit_code == 0
    assert result.stdout.endswith("}\n")
    assert result.stdout == json.dumps(openapi_document(), indent=2, ensure_ascii=False) + "\n"


def test_the_committed_web_openapi_json_is_current() -> None:
    # covers: spec 0015 AC-3
    committed = json.loads(WEB_OPENAPI.read_text(encoding="utf-8"))
    assert committed == openapi_document(), "web/openapi.json is stale: run uv run factcheck openapi > web/openapi.json"
