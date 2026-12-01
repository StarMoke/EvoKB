"""MCP 工具的测试：不打网络、不依赖真实后端。

守三件事：
1. 参数与路径传对了（`kb_id` 缺省时取第一个库；`top_k` / `limit` 会被夹到合法区间）；
2. 返回给 Agent 的字段是**裁剪过的**（完整响应里的 retrieved_chunks 很占 token）；
3. 出错时返回**可执行的中文提示**，不是堆栈——MCP 客户端只会把它当工具输出显示。
"""

import asyncio
import json

import httpx
import pytest

from app import mcp_server


class FakeResponse:
    def __init__(self, payload, status_code=200, text=""):
        self._payload = payload
        self.status_code = status_code
        self.text = text or json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("GET", "http://test")
            response = httpx.Response(self.status_code, request=request, text=self.text)
            raise httpx.HTTPStatusError("boom", request=request, response=response)


class FakeClient:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, path, params=None):
        self.calls.append(("GET", path, params))
        return self.routes[path] if path in self.routes else self.routes.get("*")

    def post(self, path, json=None):
        self.calls.append(("POST", path, json))
        return self.routes[path]


KBS = [{"kb_id": "kb-1", "name": "库一", "document_count": 3},
       {"kb_id": "kb-2", "name": "库二", "document_count": 1}]


@pytest.fixture()
def fake(monkeypatch):
    def install(routes):
        client = FakeClient(routes)
        monkeypatch.setattr(mcp_server, "_client", lambda: client)
        return client

    return install


def test_list_knowledge_bases(fake):
    client = fake({"/api/kb": FakeResponse(KBS)})
    out = json.loads(mcp_server.list_knowledge_bases())
    assert out[0]["kb_id"] == "kb-1"
    assert client.calls[0][:2] == ("GET", "/api/kb")


def test_ask_uses_explicit_kb_and_trims_payload(fake):
    client = fake({
        "/api/ask": FakeResponse({
            "answer": "一线城市 500 元/晚 [1]。",
            "answer_status": "full",
            "is_gap": False,
            "confidence": 71,
            "low_confidence": False,
            "record_id": "r-1",
            "citations": [{
                "ref": 1, "doc_name": "HR-2024-001.md", "header_path": "第四章",
                "source": "document", "experience_id": None, "similarity": 0.72,
                "snippet": "500 元/晚", "extra_field_should_be_dropped": "x",
            }],
            "retrieved_chunks": [{"huge": "不该出现在工具输出里"}],
        }),
    })
    out = json.loads(mcp_server.ask_knowledge_base("住宿标准？", kb_id="kb-2", top_k=99))

    method, path, payload = client.calls[0]
    assert (method, path) == ("POST", "/api/ask")
    assert payload == {"kb_id": "kb-2", "question": "住宿标准？", "top_k": 10}  # top_k 夹到 10
    assert out["answer_status"] == "full" and out["record_id"] == "r-1"
    assert "retrieved_chunks" not in out
    assert "extra_field_should_be_dropped" not in out["citations"][0]


def test_ask_without_kb_id_uses_first_kb(fake):
    client = fake({
        "/api/kb": FakeResponse(KBS),
        "/api/ask": FakeResponse({"answer": "ok", "answer_status": "full", "citations": []}),
    })
    mcp_server.ask_knowledge_base("随便问问")
    assert client.calls[0][:2] == ("GET", "/api/kb")
    assert client.calls[1][2]["kb_id"] == "kb-1"


def test_ask_without_any_kb_says_how_to_import(fake):
    fake({"/api/kb": FakeResponse([])})
    out = mcp_server.ask_knowledge_base("住宿标准？")
    assert "还没有知识库" in out and "upload_corpus" in out


def test_connect_error_is_actionable(monkeypatch):
    class Down:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, *a, **k):
            raise httpx.ConnectError("refused")

    monkeypatch.setattr(mcp_server, "_client", lambda: Down())
    out = mcp_server.list_knowledge_bases()
    assert "连不上后端" in out and "uvicorn app.main:app" in out


def test_http_error_is_reported(fake):
    fake({"/api/kb": FakeResponse({}, status_code=500, text="内部错误")})
    out = mcp_server.list_knowledge_bases()
    assert "后端返回 500" in out and "内部错误" in out


def test_gaps_params_and_status_validation(fake):
    client = fake({"/api/gaps": FakeResponse({"total": 1, "items": [{"cluster_id": "c1"}]})})
    out = json.loads(mcp_server.list_knowledge_gaps("kb-1", "open", limit=999))
    method, path, params = client.calls[0]
    assert (method, path) == ("GET", "/api/gaps")
    assert params == {"kb_id": "kb-1", "status": "open", "limit": 200}  # limit 夹到 200
    assert out["total"] == 1

    assert "status 只能是" in mcp_server.list_knowledge_gaps("kb-1", "weird")


def test_trace_path(fake):
    client = fake({"/api/experiences/e1/trace": FakeResponse({"packet": {}, "timeline": []})})
    out = json.loads(mcp_server.get_experience_trace("e1"))
    assert client.calls[0][:2] == ("GET", "/api/experiences/e1/trace")
    assert "timeline" in out


def test_registered_tools():
    """工具名是给 Agent 看的契约，改名等于破坏调用方。"""
    tools = asyncio.run(mcp_server.server.list_tools())
    names = {t.name for t in tools}
    assert names == {
        "list_knowledge_bases", "ask_knowledge_base",
        "list_knowledge_gaps", "get_experience_trace",
    }
