"""`factcheck serve` hands out the built frontend (spec 0013, AC-14), on a temp dir with a fake build."""

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from api_support import AID, DownStore
from structlog.testing import capture_logs
from structlog.typing import EventDict
from typer.testing import CliRunner

from factcheck.api.app import create_app
from factcheck.api.web import ASSET_CACHE, CSP, NOT_BUILT, prefers_json
from factcheck.cli import app as cli_app
from factcheck.config import ApiConfig, Settings
from factcheck.store import StoreUnavailable

INDEX = "<!doctype html><title>factcheck</title>"
ASSET = "console.log('hi')"


def _settings(web_dir: Path) -> Settings:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]  -- real init arg
    return settings.model_copy(update={"api": ApiConfig(web_dir=web_dir)})


@asynccontextmanager
async def _client(web_dir: Path) -> AsyncGenerator[httpx.AsyncClient]:
    app = create_app(store=DownStore(StoreUnavailable("down")), settings=_settings(web_dir))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
def built(tmp_path: Path) -> Path:
    web = tmp_path / "web" / "dist"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text(INDEX)
    (web / "assets" / "app-abc123.js").write_text(ASSET)
    (tmp_path / "secret.txt").write_text("outside web_dir")
    return web


@pytest.fixture
async def site(built: Path) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(built) as client:
        yield client


def _request_lines(logs: list[EventDict]) -> list[tuple[str, str, int]]:
    return [(e["method"], e["route"], e["status_code"]) for e in logs if e["event"] == "api.request"]


# --- Assets ---


async def test_an_asset_is_served_with_its_type_and_an_immutable_cache(site: httpx.AsyncClient) -> None:
    # covers: AC-14
    response = await site.get("/assets/app-abc123.js")
    assert response.status_code == 200
    assert response.text == ASSET
    assert "javascript" in response.headers["content-type"]
    assert response.headers["cache-control"] == ASSET_CACHE
    assert "content-security-policy" not in response.headers


@pytest.mark.parametrize("path", ["/assets/missing.js", "/assets/", "/assets"])
async def test_a_missing_asset_is_404_json_never_the_page(site: httpx.AsyncClient, path: str) -> None:
    # covers: AC-14
    response = await site.get(path)
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


@pytest.mark.parametrize(
    "raw_path",
    [b"/assets/%2e%2e/%2e%2e/secret.txt", b"/assets/%2e%2e/%2e%2e/%2e%2e/secret.txt", b"/%2e%2e/%2e%2e/secret.txt"],
)
async def test_a_path_that_leaves_web_dir_never_returns_the_file(site: httpx.AsyncClient, raw_path: bytes) -> None:
    # covers: AC-14 (raw %2e%2e, since httpx cleans up a plain ../)
    request = site.build_request("GET", "http://test")
    request.url = request.url.copy_with(raw_path=raw_path)
    response = await site.send(request)
    assert "outside web_dir" not in response.text
    assert response.status_code in (200, 404)
    if response.status_code == 200:  # a frontend path gets the page, never the file
        assert response.text == INDEX


async def test_an_asset_path_out_of_web_dir_is_404(site: httpx.AsyncClient) -> None:
    # covers: AC-14
    request = site.build_request("GET", "http://test")
    request.url = request.url.copy_with(raw_path=b"/assets/%2e%2e/%2e%2e/secret.txt")
    response = await site.send(request)
    assert response.status_code == 404


async def test_a_directory_inside_assets_is_404_not_a_listing(built: Path) -> None:
    # covers: AC-14 (only a regular file is served from /assets)
    (built / "assets" / "chunks").mkdir()
    async with _client(built) as client:
        response = await client.get("/assets/chunks")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


# --- The page fallback ---


@pytest.mark.parametrize("path", ["/", "/design", "/check/abc/def"])
async def test_a_frontend_path_gets_the_page_with_no_cache_and_the_csp(site: httpx.AsyncClient, path: str) -> None:
    # covers: AC-14
    response = await site.get(path, headers={"accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
    assert response.status_code == 200
    assert response.text == INDEX
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["content-security-policy"] == CSP


async def test_head_on_a_frontend_path_answers_headers_only(site: httpx.AsyncClient) -> None:
    # covers: AC-14 (the fallback declares GET and HEAD)
    response = await site.head("/design")
    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["content-security-policy"] == CSP


@pytest.mark.parametrize("path", ["/articles/abc/extra", f"/articles/{AID}/votes", "/health/deep", "/articles/"])
async def test_an_unknown_api_path_stays_404_json(site: httpx.AsyncClient, path: str) -> None:
    # covers: AC-14
    response = await site.get(path, headers={"accept": "text/html"})
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


async def test_a_client_that_prefers_json_gets_404_json_not_the_page(site: httpx.AsyncClient) -> None:
    # covers: AC-14
    response = await site.get("/design", headers={"accept": "application/json"})
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
async def test_a_write_to_a_frontend_path_is_405(site: httpx.AsyncClient, method: str) -> None:
    # covers: AC-14
    response = await site.request(method, "/design")
    assert response.status_code == 405
    assert response.headers["allow"] == "GET, HEAD"


@pytest.mark.parametrize(
    ("accept", "expected"),
    [
        (None, False),
        ("", False),
        ("*/*", False),
        ("application/json", True),
        ("application/json, text/plain, */*", True),
        ("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", False),
        ("text/html;q=0.5, application/json", True),
        ("application/json;q=0.5, text/html", False),
        ("application/*", True),
        ("application/json;q=bad", False),
    ],
)
def test_prefers_json_ranks_json_against_html(accept: str | None, expected: bool) -> None:
    # covers: AC-14
    assert prefers_json(accept) is expected


# --- API routes unchanged ---


async def test_api_routes_answer_as_before_and_docs_carry_no_csp(site: httpx.AsyncClient) -> None:
    # covers: AC-14
    assert (await site.get("/health")).status_code == 503
    assert (await site.get(f"/articles/{AID}")).status_code == 503
    assert (await site.get("/articles/nothex")).json() == {"detail": "no article with id nothex"}
    docs = await site.get("/docs")
    assert docs.status_code == 200
    assert "content-security-policy" not in docs.headers
    assert "swagger" in docs.text.lower()
    assert (await site.get("/redoc")).status_code == 200
    spec = await site.get("/openapi.json")
    api_paths = {
        "/articles",
        "/articles/{article_id}",
        "/articles/{article_id}/retry",
        "/articles/{article_id}/events",  # spec 0014
        "/health",
    }
    assert set(spec.json()["paths"]) == api_paths


# --- Missing build ---


async def test_a_missing_build_warns_once_and_the_api_still_works(tmp_path: Path) -> None:
    # covers: AC-14
    missing = tmp_path / "nowhere"
    with capture_logs() as logs:
        async with _client(missing) as client:
            root = await client.get("/")
            design = await client.get("/design")
            health = await client.get("/health")
    warnings = [e for e in logs if e["event"] == "api.web_missing"]
    assert [e["path"] for e in warnings] == [str(missing.resolve())]
    assert root.status_code == 404
    assert root.json() == {"detail": NOT_BUILT}
    assert design.json() == {"detail": NOT_BUILT}
    assert health.status_code == 503


async def test_a_dir_without_index_counts_as_missing(tmp_path: Path) -> None:
    # covers: AC-14
    (tmp_path / "assets").mkdir()
    with capture_logs() as logs:
        async with _client(tmp_path) as client:
            root = await client.get("/")
    assert [e["event"] for e in logs if e["event"] == "api.web_missing"] == ["api.web_missing"]
    assert root.json() == {"detail": NOT_BUILT}


async def test_a_build_removed_after_start_answers_not_built(built: Path) -> None:
    # covers: AC-14 (index.html is checked per request, so a rebuild in progress never serves a stale page)
    async with _client(built) as client:
        before = await client.get("/design")
        (built / "index.html").unlink()
        after = await client.get("/design")
    assert before.status_code == 200
    assert after.status_code == 404
    assert after.json() == {"detail": NOT_BUILT}


def test_serve_flags_keep_the_configured_web_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # covers: AC-14 (--host and --port override only host and port; FACTCHECK_API__WEB_DIR survives)
    import uvicorn

    import factcheck.api.app as app_module

    web_dirs: list[Path] = []
    real_create_app = app_module.create_app

    def spy_create_app(*, store: DownStore, settings: Settings) -> object:
        web_dirs.append(settings.api.web_dir)
        return real_create_app(store=store, settings=settings)

    async def connect(settings: Settings) -> DownStore:
        return DownStore(StoreUnavailable("down"))

    async def serve(self: uvicorn.Server) -> None:
        return None

    monkeypatch.setenv("FACTCHECK_DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("FACTCHECK_API__WEB_DIR", str(tmp_path))
    monkeypatch.setattr("factcheck.cli.PostgresStore.connect", connect)
    monkeypatch.setattr(app_module, "create_app", spy_create_app)
    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    result = CliRunner().invoke(cli_app, ["serve", "--host", "127.0.0.1", "--port", "8125"])
    assert result.exit_code == 0, result.output
    assert web_dirs == [tmp_path]


def test_web_dir_defaults_to_web_dist_and_reads_the_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: AC-14
    assert Settings(_env_file=None).api.web_dir == Path("web/dist")  # pyright: ignore[reportCallIssue]  -- real init arg
    monkeypatch.setenv("FACTCHECK_API__WEB_DIR", "/app/web/dist")
    assert Settings(_env_file=None).api.web_dir == Path("/app/web/dist")  # pyright: ignore[reportCallIssue]  -- real init arg


async def test_a_relative_web_dir_resolves_against_the_working_directory(
    built: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # covers: AC-14
    monkeypatch.chdir(built.parent.parent)
    async with _client(Path("web/dist")) as client:
        response = await client.get("/design")
    assert response.text == INDEX


# --- Request log labels ---


async def test_the_request_log_labels_assets_static_and_the_page_spa(site: httpx.AsyncClient) -> None:
    # covers: AC-14 (route_of learns `static` and `spa`)
    with capture_logs() as logs:
        await site.get("/assets/app-abc123.js")
        await site.get("/assets/missing.js")
        await site.get("/design")
        await site.get("/articles/abc/extra")
        await site.post("/design")
    assert _request_lines(logs) == [
        ("GET", "static", 200),
        ("GET", "static", 404),
        ("GET", "spa", 200),
        ("GET", "spa", 404),
        ("POST", "spa", 405),
    ]
