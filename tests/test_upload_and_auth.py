"""Day 41：上传限制与最小鉴权。

守住三条：
1. 扩展名不在白名单 → **415**（不是 400：文件名没问题，是类型不支持）；
2. 超过 `max_upload_mb` → **413**，且**不把文件留在磁盘上**；
3. `api_key` 设了才要求 `X-API-Key`；`/api/health` 永远放行（探活用），默认空 = 不鉴权。

为什么要测「不留残文件」：超限时先落盘再检查的写法很常见，结果是每次攻击都往磁盘扔垃圾。
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import kb as kb_module
from app.config import settings
from app.db.models import Base
from app.main import app

client = TestClient(app)


@pytest.fixture()
def kb_db(tmp_path, monkeypatch):
    """/api/kb 会真的查库；给一个建过表的内存外临时库。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'auth.db'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(kb_module, "SessionLocal", sessionmaker(bind=engine))
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def tmp_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    return tmp_path / "uploads"


def upload(name: str, content: bytes = b"# ok\n"):
    return client.post(
        "/api/kb/kb-x/documents",
        files={"file": (name, content, "text/markdown")},
    )


def test_rejects_unknown_extension(tmp_upload):
    resp = upload("evil.exe", b"MZ")
    assert resp.status_code == 415
    assert "不支持的文件类型" in resp.json()["detail"]


def test_rejects_missing_extension(tmp_upload):
    assert upload("README").status_code == 415


def test_rejects_oversized_file_and_leaves_no_file(tmp_upload, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 1)   # 1MB 上限
    resp = upload("big.md", b"x" * (1024 * 1024 + 10))
    assert resp.status_code == 413
    assert "MB 限制" in resp.json()["detail"]
    leftovers = list(tmp_upload.glob("*")) if tmp_upload.exists() else []
    assert leftovers == [], f"超限文件没被清掉：{leftovers}"


def test_allows_whitelisted_extension_and_passes_size_limit(tmp_upload, monkeypatch):
    """合法文件不该被限制挡住：走到「入库」之前的那一步即可（这里只验证不返回 415/413）。"""
    monkeypatch.setattr(settings, "max_upload_mb", 1)

    def fake_ingest(kb_id, path, name):
        raise RuntimeError("停在这里：类型/大小已通过")

    monkeypatch.setattr(kb_module, "ingest_document", fake_ingest)
    resp = upload("制度.md", b"y" * 1024)
    assert resp.status_code == 500          # ingest 被我们的假函数打断
    assert "类型/大小已通过" in resp.json()["detail"]


# ---------- 最小鉴权 ----------


def test_no_api_key_means_open(monkeypatch, kb_db):
    monkeypatch.setattr(settings, "api_key", "")
    assert client.get("/api/kb").status_code == 200


def test_api_key_required_when_configured(monkeypatch, kb_db):
    monkeypatch.setattr(settings, "api_key", "secret-1")
    assert client.get("/api/kb").status_code == 401
    assert client.get("/api/kb", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/api/kb", headers={"X-API-Key": "secret-1"}).status_code == 200


def test_health_is_exempt_from_api_key(monkeypatch, kb_db):
    monkeypatch.setattr(settings, "api_key", "secret-1")
    assert client.get("/api/health").status_code == 200


def test_ui_client_sends_header_from_env(monkeypatch):
    """前端只走 HTTP：设了 EVOKB_API_KEY 就得带上，否则开了鉴权后页面全 401。"""
    from ui.client import EvoKBClient

    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return []

    class FakeHttp:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def request(self, method, path, **kwargs):
            captured["kwargs"] = kwargs
            return FakeResponse()

    monkeypatch.setenv("EVOKB_API_KEY", "secret-1")
    monkeypatch.setattr("ui.client.httpx.Client", FakeHttp)
    EvoKBClient("http://127.0.0.1:8000").list_kbs()
    assert captured["kwargs"]["headers"] == {"X-API-Key": "secret-1"}
