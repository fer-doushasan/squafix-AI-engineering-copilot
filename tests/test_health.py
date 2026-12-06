import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from squafix import __version__
from squafix.core.config import Settings
from squafix.main import create_app


def make_client(**overrides) -> TestClient:
    settings = Settings(_env_file=None, **overrides)
    return TestClient(create_app(settings))


def test_health_returns_ok():
    response = make_client(env="test").get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "app": "SQUAFIX",
        "version": __version__,
        "env": "test",
        "auth_required": False,
    }


def test_unknown_route_returns_404():
    response = make_client().get("/does-not-exist")
    assert response.status_code == 404


def test_invalid_log_level_is_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="LOUD")
