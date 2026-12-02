from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app

client = TestClient(app)


def test_health_reports_ok() -> None:
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"
    assert res.json()["service"] == "agents"


def test_health_never_exposes_service_token(monkeypatch) -> None:
    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", "super-secret-value")
    get_settings.cache_clear()
    try:
        assert "super-secret-value" not in client.get("/health").text
    finally:
        get_settings.cache_clear()


class FakeTags:
    def __init__(self, names, fail=False):
        self.names, self.fail = names, fail

    def __call__(self, url, timeout):
        import httpx

        assert url.endswith("/api/tags")
        if self.fail:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"models": [{"name": n} for n in self.names]},
                              request=httpx.Request("GET", url))  # fmt: skip


def test_ready_is_ok_when_ollama_has_both_models_and_mongo_answers(monkeypatch):
    import httpx

    import app.main as main

    monkeypatch.setattr(httpx, "get", FakeTags(["llama3.1:8b", "nomic-embed-text:latest", "gemma3:4b"]))
    monkeypatch.setattr(main, "_check_mongo", lambda uri: {"ok": True})
    monkeypatch.setattr(main, "_check_tools", lambda: {"ok": True, "tools": 12})  # TS-E4-02
    res = client.get("/ready")
    assert res.status_code == 200 and res.json()["status"] == "ok"
    assert res.json()["checks"]["ollama"]["models"] == {"llama3.1:8b": True, "nomic-embed-text": True}


def test_ready_reports_a_missing_model_or_ollama_down_without_secrets(monkeypatch):
    import httpx

    import app.main as main

    monkeypatch.setattr(main, "_check_mongo", lambda uri: {"ok": True})
    monkeypatch.setattr(httpx, "get", FakeTags(["llama3.1:8b"]))
    res = client.get("/ready")
    assert res.status_code == 503 and res.json()["checks"]["ollama"]["models"]["nomic-embed-text"] is False
    monkeypatch.setattr(httpx, "get", FakeTags([], fail=True))
    assert client.get("/ready").json()["checks"]["ollama"] == {
        "ok": False, "url": get_settings().ollama_url, "error": "ConnectError"}  # fmt: skip


def test_ready_never_shows_the_mongo_password(monkeypatch):
    import httpx

    monkeypatch.setattr(httpx, "get", FakeTags(["llama3.1:8b", "nomic-embed-text"]))
    monkeypatch.setenv(
        "AGENTS_MONGODB_URI", "mongodb://u:pw-secret-123@127.0.0.1:1/?serverSelectionTimeoutMS=100"
    )
    get_settings.cache_clear()
    try:
        res = client.get("/ready")
        assert res.status_code == 503 and "pw-secret-123" not in res.text
    finally:
        get_settings.cache_clear()
