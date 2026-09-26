from fastapi.testclient import TestClient

from app.config import settings
from app.v2.main import app


def test_v2_liveness_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(settings, "v2_enable_workers", False)
    with TestClient(app) as client:
        response = client.get("/api/v2/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_model_profiles_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(settings, "v2_enable_workers", False)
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

