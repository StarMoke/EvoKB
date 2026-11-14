"""LLM 客户端：temperature=0 + SQLite 缓存（实验可复现的前提，设计文档 §9.7）"""

import pytest
from langchain_core.globals import get_llm_cache, set_llm_cache
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.config import settings
from app.llm import client


@pytest.fixture()
def tmp_cache(tmp_path, monkeypatch):
    """每个测试用独立缓存文件，结束后清掉全局缓存，避免影响其他测试"""
    set_llm_cache(None)
    monkeypatch.setattr(settings, "llm_cache_enabled", True)
    monkeypatch.setattr(settings, "llm_cache_path", str(tmp_path / "c" / "llm.db"))
    yield tmp_path / "c" / "llm.db"
    set_llm_cache(None)


def test_default_temperature_is_zero():
    assert settings.llm_temperature == 0.0


def test_get_llm_uses_configured_temperature(tmp_cache):
    llm = client.get_llm()
    assert llm.temperature == 0.0


def test_cache_file_created(tmp_cache):
    client.ensure_llm_cache()
    assert get_llm_cache() is not None
    assert tmp_cache.exists()


def test_cache_disabled(monkeypatch):
    set_llm_cache(None)
    monkeypatch.setattr(settings, "llm_cache_enabled", False)
    client.ensure_llm_cache()
    assert get_llm_cache() is None


def test_same_prompt_hits_cache(tmp_cache):
    """同一个 prompt 第二次调用直接读缓存：假模型本来会依次返回 A、B，命中缓存则两次都是 A"""
    client.ensure_llm_cache()
    fake = FakeListChatModel(responses=["A", "B"])

    first = fake.invoke("一线城市住宿标准是多少？").content
    second = fake.invoke("一线城市住宿标准是多少？").content
    third = fake.invoke("另一个问题").content

    assert first == "A"
    assert second == "A"  # 命中缓存，没有真正调用模型
    assert third == "B"  # 不同 prompt 不命中
