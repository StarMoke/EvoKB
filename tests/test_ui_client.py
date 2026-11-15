"""前端客户端：错误都要转成「写给用户看的话」，页面才能直接显示，不会冒出一屏堆栈

用 httpx.MockTransport，不起服务、不联网。
"""

import json

import httpx
import pytest

from ui.client import DEFAULT_API_URL, ApiError, EvoKBClient, default_api_url


def _client(handler, **kwargs):
    return EvoKBClient("http://backend:8000", transport=httpx.MockTransport(handler), **kwargs)


def test_ask_posts_the_expected_payload_and_returns_json():
    seen = {}

    def handler(request):
        seen["method"], seen["url"] = request.method, str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"answer": "500 元", "answer_status": "full"})

    out = _client(handler).ask("kb1", "住宿标准？", top_k=3)

    assert out["answer"] == "500 元"
    assert seen["method"] == "POST"
    assert seen["url"] == "http://backend:8000/api/ask"
    assert seen["body"] == {"kb_id": "kb1", "question": "住宿标准？", "top_k": 3}


def test_ask_default_top_k_is_5():
    body = {}
    _client(lambda r: (body.update(json.loads(r.content)), httpx.Response(200, json={}))[1]) \
        .ask("kb1", "q")
    assert body["top_k"] == 5


def test_list_kbs_and_health():
    def handler(request):
        if request.url.path == "/api/kb":
            return httpx.Response(200, json=[{"kb_id": "k", "name": "n"}])
        return httpx.Response(200, json={"status": "ok", "version": "0.1.0"})

    c = _client(handler)
    assert c.list_kbs() == [{"kb_id": "k", "name": "n"}]
    assert c.health()["status"] == "ok"


def test_base_url_trailing_slash_and_spaces_are_normalized():
    seen = {}
    c = EvoKBClient("  http://backend:8000/  ", transport=httpx.MockTransport(
        lambda r: (seen.update(url=str(r.url)), httpx.Response(200, json={}))[1]))
    c.health()
    assert seen["url"] == "http://backend:8000/api/health"


def test_connection_refused_tells_the_user_how_to_start_the_backend():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(ApiError) as exc:
        _client(handler).ask("kb1", "q")
    msg = str(exc.value)
    assert "连不上后端" in msg and "http://backend:8000" in msg and "uvicorn" in msg


def test_timeout_is_reported_in_plain_language():
    def handler(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ApiError) as exc:
        _client(handler, timeout=7).ask("kb1", "q")
    assert "7 秒" in str(exc.value) and "没有响应" in str(exc.value)


def test_http_error_with_string_detail():
    with pytest.raises(ApiError) as exc:
        _client(lambda r: httpx.Response(500, json={"detail": "解析失败"})).ask("kb1", "q")
    assert str(exc.value) == "后端返回 500：解析失败"


def test_validation_error_422_joins_messages():
    detail = [{"loc": ["body", "kb_id"], "msg": "Field required"},
              {"loc": ["body", "question"], "msg": "String too short"}]
    with pytest.raises(ApiError) as exc:
        _client(lambda r: httpx.Response(422, json={"detail": detail})).ask("", "")
    assert "422" in str(exc.value)
    assert "Field required" in str(exc.value) and "String too short" in str(exc.value)


def test_error_with_non_json_body_falls_back_to_text():
    with pytest.raises(ApiError) as exc:
        _client(lambda r: httpx.Response(502, text="Bad Gateway from proxy")).ask("kb1", "q")
    assert "502" in str(exc.value) and "Bad Gateway" in str(exc.value)


def test_error_with_empty_body():
    with pytest.raises(ApiError) as exc:
        _client(lambda r: httpx.Response(503)).health()
    assert "503" in str(exc.value) and "没有错误说明" in str(exc.value)


def test_success_with_non_json_body():
    with pytest.raises(ApiError) as exc:
        _client(lambda r: httpx.Response(200, text="<html>not json</html>")).health()
    assert "无法解析" in str(exc.value)


def test_unexpected_transport_error_does_not_leak_a_traceback():
    def handler(request):
        raise httpx.ReadError("connection reset")

    with pytest.raises(ApiError) as exc:
        _client(handler).health()
    assert "请求后端失败" in str(exc.value) and "ReadError" in str(exc.value)


def test_default_url_comes_from_environment(monkeypatch):
    monkeypatch.delenv("EVOKB_API_URL", raising=False)
    assert default_api_url() == DEFAULT_API_URL
    monkeypatch.setenv("EVOKB_API_URL", "http://example:9000")
    assert default_api_url() == "http://example:9000"
    assert EvoKBClient().base_url == "http://example:9000"
