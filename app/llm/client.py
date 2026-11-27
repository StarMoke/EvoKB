import logging
from pathlib import Path
from typing import Any, List

from langchain_core.globals import get_llm_cache, set_llm_cache
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_openai import ChatOpenAI

from app.config import settings

# 借用 uvicorn 已配置好的日志器：普通命名的日志器在 uvicorn 下默认没有 handler，INFO 看不到
SERVER_LOG = logging.getLogger("uvicorn.error")


def ensure_llm_cache() -> None:
    """开启全局 LLM 缓存（SQLite），只在第一次调用时生效。

    作用：
    - 相同请求（模型 + 参数 + prompt 完全一致）第二次直接读缓存，不再计费
    - 配合 temperature=0，重跑实验 / 验收脚本结果完全一致
    注意：改了 prompt 或参数会自然失效；想强制重新请求就删掉缓存文件。
    """
    if not settings.llm_cache_enabled or get_llm_cache() is not None:
        return
    # SQLiteCache 目前只在 langchain-community 里提供
    from langchain_community.cache import SQLiteCache

    cache_path = Path(settings.llm_cache_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    set_llm_cache(SQLiteCache(database_path=str(cache_path)))


# ---------- 用量统计钩子（Day 31 实验用）----------
# 实验要报 token 用量，但调用 LLM 的地方散布在问答链路、候选图、预审、回灌 worker 里，
# 各自接口都不一样。统一在构造处挂 callback，各模块就不用为统计改签名。
# 注意：命中 SQLite 缓存时不会发起真实请求，也就不会触发 on_llm_end ——
# 统计的是「真实计费的调用」，这正好是实验要报的数（缓存命中本来就免费）。
_usage_handlers: List[Any] = []


def register_usage_handler(handler: Any) -> None:
    """注册一个 LangChain callback，之后每个 get_llm() 构造的模型都会带上它。"""
    if handler not in _usage_handlers:
        _usage_handlers.append(handler)


def clear_usage_handlers() -> None:
    """清空钩子（测试/多次实验之间要换计数器）。"""
    _usage_handlers.clear()


def get_usage_handlers() -> List[Any]:
    return list(_usage_handlers)


def get_llm():
    """获取 LLM 实例（DeepSeek，OpenAI 兼容接口）"""
    ensure_llm_cache()
    return ChatOpenAI(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        temperature=settings.llm_temperature,
        callbacks=get_usage_handlers(),
    )


def get_embeddings():
    """获取嵌入模型实例（本地 HuggingFace 模型）

    每调用一次就真的加载一次模型：进程里第一次约 40–50 秒（含 torch 等库的导入），
    之后每次约 1–4 秒。所以日志里留一行，冒烟测试靠数这行来确认「只加载了一次」。
    """
    SERVER_LOG.info("加载嵌入模型 %s", settings.embedding_model)
    return HuggingFaceEmbeddings(
        model_name=settings.embedding_model,
        model_kwargs={"device": "cpu"},
        encode_kwargs={"normalize_embeddings": True},
    )
