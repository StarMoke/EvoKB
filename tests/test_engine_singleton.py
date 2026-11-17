"""共享引擎：嵌入模型在进程里只加载一次，并发首请求也只构造一个

背景：/api/ask 原来每个请求都 RAGEngine()，每次都重新加载嵌入模型
（进程里第一次约 40–50 秒，之后每次约 1–4 秒，见 ADR 0001 的更正说明）。
不加载真实模型：用计数的假类替换构造函数。
"""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.api import kb as kb_module
from app.api import qa as qa_api
from app.config import settings
from app.index import vector_store as vs_module
from app.main import app
from app.rag import qa as qa_module


class CountingFactory:
    """构造要花点时间（模拟加载模型），并记录被构造了几次"""

    def __init__(self, delay=0.0):
        self.count = 0
        self.delay = delay
        self._lock = threading.Lock()

    def __call__(self, *args, **kwargs):
        time.sleep(self.delay)
        with self._lock:
            self.count += 1
        return object()


@pytest.fixture(autouse=True)
def _reset_shared_instances():
    vs_module.reset_vector_store()
    qa_module.reset_engine()
    yield
    vs_module.reset_vector_store()
    qa_module.reset_engine()


def _hammer(getter, n=8):
    """n 个线程同时去取，返回各自拿到的对象"""
    results, barrier = [], threading.Barrier(n)

    def worker():
        barrier.wait()
        results.append(getter())

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_vector_store_is_built_once_and_shared(monkeypatch):
    factory = CountingFactory()
    monkeypatch.setattr(vs_module, "VectorStore", factory)
    a, b = vs_module.get_vector_store(), vs_module.get_vector_store()
    assert a is b
    assert factory.count == 1


def test_vector_store_concurrent_first_requests_build_only_one(monkeypatch):
    factory = CountingFactory(delay=0.2)  # 慢构造，让并发请求真的撞在一起
    monkeypatch.setattr(vs_module, "VectorStore", factory)
    objs = _hammer(vs_module.get_vector_store)
    assert factory.count == 1
    assert all(o is objs[0] for o in objs)


def test_engine_is_built_once_and_shared(monkeypatch):
    factory = CountingFactory()
    monkeypatch.setattr(qa_module, "RAGEngine", factory)
    a, b = qa_module.get_engine(), qa_module.get_engine()
    assert a is b
    assert factory.count == 1


def test_engine_concurrent_first_requests_build_only_one(monkeypatch):
    factory = CountingFactory(delay=0.2)
    monkeypatch.setattr(qa_module, "RAGEngine", factory)
    objs = _hammer(qa_module.get_engine)
    assert factory.count == 1
    assert all(o is objs[0] for o in objs)


def test_reset_allows_rebuilding(monkeypatch):
    factory = CountingFactory()
    monkeypatch.setattr(qa_module, "RAGEngine", factory)
    qa_module.get_engine()
    qa_module.reset_engine()
    qa_module.get_engine()
    assert factory.count == 2


def test_engine_uses_the_shared_vector_store_by_default(monkeypatch):
    shared = object()
    monkeypatch.setattr(qa_module, "get_vector_store", lambda: shared)
    monkeypatch.setattr(qa_module, "get_llm", lambda: "llm")
    engine = qa_module.RAGEngine()
    assert engine.vector_store is shared
    assert engine.llm == "llm"


def test_engine_accepts_injected_dependencies_without_loading_anything(monkeypatch):
    def boom():
        raise AssertionError("注入了依赖就不该再去构造默认的")

    monkeypatch.setattr(qa_module, "get_vector_store", boom)
    monkeypatch.setattr(qa_module, "get_llm", boom)
    engine = qa_module.RAGEngine(vector_store="my-store", llm="my-llm")
    assert (engine.vector_store, engine.llm) == ("my-store", "my-llm")


# ---------- 接口层真的用了共享实例 ----------


class FakeEngine:
    def __init__(self):
        self.calls = 0

    def ask(self, kb_id, question, top_k=5):
        self.calls += 1
        return {"answer": "500 元 [1]", "citations": [], "confidence": 71,
                "is_gap": False, "answer_status": "full", "record_id": "r-1"}


def test_ask_route_reuses_one_engine_across_requests(monkeypatch):
    factory = CountingFactory()
    fake = FakeEngine()
    monkeypatch.setattr(qa_module, "RAGEngine", lambda *a, **k: (factory(), fake)[1])
    client = TestClient(app)
    for _ in range(3):
        resp = client.post("/api/ask", json={"kb_id": "kb1", "question": "住宿标准？"})
        assert resp.status_code == 200
    assert factory.count == 1
    assert fake.calls == 3


def test_upload_route_uses_the_shared_vector_store(monkeypatch):
    calls = []

    class FakeStore:
        def add_document_chunks(self, kb_id, doc_id):
            calls.append((kb_id, doc_id))
            return 1

    monkeypatch.setattr(kb_module, "ingest_document", lambda *a, **k: "doc-1")
    monkeypatch.setattr(kb_module, "get_vector_store", lambda: FakeStore())
    resp = TestClient(app).post("/api/kb/kb1/documents", files={"file": ("a.md", b"# x")})
    assert resp.status_code == 200
    assert calls == [("kb1", "doc-1")]


def test_upload_route_is_a_plain_def_not_async():
    """async def 里做同步重活会卡住事件循环；普通 def 才会被放进线程池"""
    import inspect

    assert not inspect.iscoroutinefunction(kb_module.upload_document)
    assert not inspect.iscoroutinefunction(qa_api.ask)


# ---------- 启动预加载 ----------


def test_startup_preloads_engine_when_enabled(monkeypatch):
    loaded = []
    monkeypatch.setattr(settings, "preload_models", True)
    monkeypatch.setattr(main_module, "get_engine", lambda: loaded.append(1))
    with TestClient(app):
        assert loaded == [1]  # 请求还没来，模型已经在启动时加载了


def test_startup_skips_preload_when_disabled(monkeypatch):
    loaded = []
    monkeypatch.setattr(settings, "preload_models", False)
    monkeypatch.setattr(main_module, "get_engine", lambda: loaded.append(1))
    with TestClient(app):
        assert loaded == []


def test_tests_run_with_preload_disabled_by_default():
    assert settings.preload_models is False
