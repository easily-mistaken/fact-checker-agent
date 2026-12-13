import os

import pytest

from factcheck.config import get_settings


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Offline tests never see your real environment or key. Live tests keep them."""
    if request.node.get_closest_marker("live"):
        return
    for name in list(os.environ):
        if name.startswith("FACTCHECK_") or name == "OPENAI_API_KEY":
            monkeypatch.delenv(name)
    get_settings.cache_clear()
