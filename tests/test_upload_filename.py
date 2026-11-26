"""上传文件名来自客户端，不可信：不能用它拼出目录之外的路径，同名并发上传不能互相覆盖

接口用假的 ingest / 向量库，不联网、不加载模型。
"""

from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api import kb as kb_module
from app.api.kb import safe_upload_name
from app.config import settings
from app.main import app


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a.md", "a.md"),
        ("报销制度.md", "报销制度.md"),
        ("../../evil.md", "evil.md"),
        ("..\\..\\evil.md", "evil.md"),
        ("C:\\Users\\x\\evil.md", "evil.md"),
        ("/etc/passwd", "passwd"),
        ("dir/sub/file.docx", "file.docx"),
        ("a\x00b.md", "ab.md"),  # 控制字符
        ("  spaced.md  ", "spaced.md"),
    ],
)
def test_safe_upload_name_keeps_only_the_file_name(raw, expected):
    assert safe_upload_name(raw) == expected


@pytest.mark.parametrize("raw", ["", None, ".", "..", "../", "..\\", "/", "   ", "\x00"])
def test_safe_upload_name_rejects_invalid(raw):
    with pytest.raises(HTTPException) as exc:
        safe_upload_name(raw)
    assert exc.value.status_code == 400


@pytest.fixture()
def upload_env(monkeypatch):
    calls = []

    def fake_ingest(kb_id, file_path, file_name):
        calls.append({"kb_id": kb_id, "path": Path(file_path), "name": file_name,
                      "existed_during_ingest": Path(file_path).exists()})
        return "doc-1"

    class FakeStore:
        def add_document_chunks(self, kb_id, doc_id):
            return 3

    monkeypatch.setattr(kb_module, "ingest_document", fake_ingest)
    monkeypatch.setattr(kb_module, "get_vector_store", lambda: FakeStore())
    # Day 28：上传后会起后台任务（重问缺口/冲突检测），这里挡掉 ——
    # 否则会加载嵌入模型、查询真实 DB、真调 LLM，一条用例就变成几分钟
    monkeypatch.setattr(kb_module, "_post_ingest_handlers", lambda **kwargs: None)
    return calls, TestClient(app)


def _post(client, filename, content=b"# x"):
    return client.post("/api/kb/kb1/documents", files={"file": (filename, content)})


def test_path_traversal_filename_is_sanitized_and_stays_in_upload_dir(upload_env):
    calls, client = upload_env
    resp = _post(client, "../../evil.md")

    assert resp.status_code == 200
    call = calls[0]
    assert call["name"] == "evil.md"  # 文档名用清理后的原名
    assert call["path"].parent == Path(settings.upload_dir)  # 落盘位置没跑出上传目录
    assert call["path"].name.endswith("_evil.md")
    assert call["existed_during_ingest"] is True


def test_temp_file_is_removed_after_request(upload_env):
    calls, client = upload_env
    _post(client, "ok.md")
    assert not calls[0]["path"].exists()


def test_same_filename_uploads_do_not_collide(upload_env):
    calls, client = upload_env
    _post(client, "same.md")
    _post(client, "same.md")
    assert calls[0]["path"] != calls[1]["path"]
    assert calls[0]["name"] == calls[1]["name"] == "same.md"


def test_invalid_filename_is_rejected_with_400_and_never_ingested(upload_env):
    calls, client = upload_env
    resp = _post(client, "..")
    assert resp.status_code == 400
    assert calls == []


def test_ingest_failure_still_cleans_up_and_returns_500(upload_env, monkeypatch):
    seen = {}

    def boom(kb_id, file_path, file_name):
        seen["path"] = Path(file_path)
        raise RuntimeError("解析失败")

    monkeypatch.setattr(kb_module, "ingest_document", boom)
    _, client = upload_env
    resp = _post(client, "bad.md")

    assert resp.status_code == 500
    assert not seen["path"].exists()
