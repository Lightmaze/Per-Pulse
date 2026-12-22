"""Unit and protocol tests never inherit credentials from a live workspace."""
import pytest


@pytest.fixture(autouse=True)
def isolate_model_configuration(monkeypatch, request):
    if request.node.get_closest_marker("real"):
        return
    for name in ("OPENAI_API_KEY", "openai_api_key", "OPENAI_BASE_URL", "INTENTIDE_MODEL", "OPENAI_MODEL"):
        monkeypatch.delenv(name, raising=False)
