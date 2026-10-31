from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


def test_liveness_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(settings, "enable_workers", False)
    with TestClient(app) as client:
        response = client.get("/api/v2/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_model_profiles_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(settings, "enable_workers", False)
    monkeypatch.setattr(settings, "allow_anonymous_default_user", True)
    with TestClient(app) as client:
        response = client.get("/api/v2/settings/models")
    assert response.status_code == 200
    assert set(response.json()["profiles"]) == {
        "search",
        "read",
        "analyse",
        "writing",
        "default",
    }


def test_protected_endpoint_requires_auth(monkeypatch) -> None:
    monkeypatch.setattr(settings, "enable_workers", False)
    monkeypatch.setattr(settings, "allow_anonymous_default_user", False)
    with TestClient(app) as client:
        response = client.get("/api/v2/threads")
    assert response.status_code == 401

