"""健康/就绪探针与受保护端点测试。"""
import pytest

import apps.api.main as main_module


def test_health_ok_without_auth(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ping_requires_auth(client):
    resp = client.get("/api/v1/ping")
    assert resp.status_code == 401


def test_ping_with_valid_token(client):
    resp = client.get(
        "/api/v1/ping",
        headers={"Authorization": "Bearer test-token-phase1"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"pong": True}


def test_ready_ok_when_db_connected(client, monkeypatch):
    async def fake_check():
        return {"connected": True, "pgvector_enabled": True}

    monkeypatch.setattr(main_module, "check_database", fake_check)
    resp = client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["database"]["connected"] is True
    assert body["database"]["pgvector_enabled"] is True


def test_ready_503_when_db_down(client, monkeypatch):
    async def failing_check():
        raise ConnectionError("db unreachable")

    monkeypatch.setattr(main_module, "check_database", failing_check)
    resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.json()["status"] == "not_ready"


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_api_docs_endpoints_not_exposed_by_default(client, path):
    # 安全回归：默认配置下 Swagger UI 与 OpenAPI 描述不得对外开放，防止接口结构泄露与反射型 XSS 利用面。
    assert main_module.settings.enable_api_docs is False
    resp = client.get(path)
    assert resp.status_code == 404
