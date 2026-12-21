import os

import pytest

from factcheck.config import get_settings

DEFAULT_CHAOS_RUNS = 5
"""Seeds the in process chaos layer runs by default (spec 0012, AC-8). The `chaos` marked layer runs 1."""


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("chaos", "fault injection suite (spec 0012)")
    group.addoption(
        "--chaos-seed", type=int, default=None, help="run only this chaos seed, or start --chaos-runs at it"
    )
    group.addoption("--chaos-runs", type=int, default=None, help="run this many chaos seeds, from --chaos-seed or 1")


def pytest_configure(config: pytest.Config) -> None:
    runs: int | None = config.getoption("--chaos-runs")
    if runs is not None and runs < 1:
        raise pytest.UsageError(f"--chaos-runs must be at least 1, got {runs}")


def chaos_seeds(config: pytest.Config, *, default_runs: int) -> list[int]:
    """`--chaos-seed N` alone runs N; `--chaos-runs M` runs M seeds from N (or 1); else 1 to `default_runs`."""
    base: int | None = config.getoption("--chaos-seed")
    runs: int | None = config.getoption("--chaos-runs")
    if runs is None:
        runs = 1 if base is not None else default_runs
    start = 1 if base is None else base
    return list(range(start, start + runs))


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Give every test that asks for `chaos_seed` one case per seed, with the id `seed=N`."""
    if "chaos_seed" not in metafunc.fixturenames:
        return
    default_runs = 1 if metafunc.definition.get_closest_marker("chaos") else DEFAULT_CHAOS_RUNS
    seeds = chaos_seeds(metafunc.config, default_runs=default_runs)
    metafunc.parametrize("chaos_seed", seeds, ids=[f"seed={s}" for s in seeds])


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Offline tests never see your real environment or key. Live tests keep them."""
    if request.node.get_closest_marker("live"):
        return
    for name in list(os.environ):
        if name.startswith("FACTCHECK_") or name == "OPENAI_API_KEY":
            monkeypatch.delenv(name)
    get_settings.cache_clear()
