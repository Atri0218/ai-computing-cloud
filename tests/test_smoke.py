"""冒烟测试：验证应用可装配、统一响应结构生效、鉴权拦截生效、接口路径符合设计文档。"""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_healthz(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["status"] == "ok"


def test_unauthorized_without_token(client: TestClient) -> None:
    """未携带 token 访问业务接口必须被拦成 401，且错误体结构统一。

    断言写死 401：之前用 `in (401, 403, 404)` 会让"路径打错、根本没注册路由"
    的 404 也通过，等于没测。
    """
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
    body = response.json()
    assert body["code"] == 401
    assert body["data"] is None


def test_error_envelope_on_unknown_route(client: TestClient) -> None:
    """任何 HTTP 错误都收敛成 {code, message, data}，前端只需判 code !== 0。"""
    response = client.get("/api/v1/not-a-real-route")
    assert response.status_code == 404
    assert set(response.json()) == {"code", "message", "data"}


def test_design_doc_routes_registered(client: TestClient) -> None:
    """设计文档 3.2 的接口清单必须逐条存在（路径写错 = 前端 404，属于回归）。"""
    paths = client.get("/openapi.json").json()["paths"]
    doc_endpoints = {
        ("post", "/api/v1/auth/login"),
        ("post", "/api/v1/auth/refresh"),
        ("post", "/api/v1/devices"),
        ("get", "/api/v1/devices"),
        ("get", "/api/v1/devices/{device_id}/status"),
        ("post", "/api/v1/pools"),
        ("get", "/api/v1/pools/{pool_id}"),
        ("post", "/api/v1/jobs"),
        ("get", "/api/v1/jobs"),
        ("post", "/api/v1/jobs/{job_id}/cancel"),
        ("post", "/api/v1/energy/report"),
        ("get", "/api/v1/energy/pue"),
        ("post", "/api/v1/billing/orders"),
        ("get", "/api/v1/billing/statements"),
        ("get", "/api/v1/dashboard/overview"),
    }
    missing = [f"{m.upper()} {p}" for m, p in sorted(doc_endpoints) if m not in paths.get(p, {})]
    assert not missing, f"设计文档要求的接口缺失: {missing}"


def test_kb_routes_registered(client: TestClient) -> None:
    """知识库的读写操作必须全部在册：漏注册只会让前端拿到 404。"""
    paths = client.get("/openapi.json").json()["paths"]
    kb_operations = {
        ("get", "/api/v1/kb/stats"),
        ("get", "/api/v1/kb/documents"),
        ("get", "/api/v1/kb/documents/{document_id}"),
        ("get", "/api/v1/kb/documents/{document_id}/chunks"),
        ("post", "/api/v1/kb/documents"),
        ("post", "/api/v1/kb/documents/upload"),
        ("post", "/api/v1/kb/documents/{document_id}/reprocess"),
        ("delete", "/api/v1/kb/documents/{document_id}"),
        ("post", "/api/v1/kb/search"),
        ("post", "/api/v1/kb/ask"),
    }
    missing = [f"{m.upper()} {p}" for m, p in sorted(kb_operations) if m not in paths.get(p, {})]
    assert not missing, f"知识库接口缺失: {missing}"


def test_chat_routes_registered(client: TestClient) -> None:
    """对话助手（第 11 个模块）的会话与提问接口必须全部在册。"""
    paths = client.get("/openapi.json").json()["paths"]
    chat_operations = {
        ("get", "/api/v1/chat/sessions"),
        ("post", "/api/v1/chat/sessions"),
        ("get", "/api/v1/chat/sessions/{session_id}"),
        ("patch", "/api/v1/chat/sessions/{session_id}"),
        ("delete", "/api/v1/chat/sessions/{session_id}"),
        ("get", "/api/v1/chat/sessions/{session_id}/messages"),
        ("post", "/api/v1/chat/sessions/{session_id}/messages"),
    }
    missing = [f"{m.upper()} {p}" for m, p in sorted(chat_operations) if m not in paths.get(p, {})]
    assert not missing, f"对话助手接口缺失: {missing}"


def test_chroma_path_keeps_leading_dot_of_hidden_dir() -> None:
    """相对路径按项目根解析、绝对路径原样保留、以点开头的目录名不能被吃掉。

    曾经用 lstrip("./") 归一化 "./chroma_db"，结果 ".verify_chroma" 被削成
    "verify_chroma"：索引写到第二个目录，检索却读第一个，两边都"正常"但没有命中。
    """
    from pathlib import Path

    from app.core.config import BASE_DIR, Settings

    settings = Settings()
    assert settings.chroma_path == str(BASE_DIR / settings.chroma_db_path)
    assert Settings(chroma_db_path=".hidden").chroma_path.endswith(".hidden")
    absolute = Settings(chroma_db_path="D:/abs/chroma").chroma_path
    assert Path(absolute) == Path("D:/abs/chroma")
