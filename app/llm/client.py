from langchain_openai import ChatOpenAI
from langchain_community.embeddings import HuggingFaceEmbeddings

from app.config import settings


def get_llm():
    """获取 LLM 实例（DeepSeek，OpenAI 兼容接口）"""
    return ChatOpenAI(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        temperature=0.7,
    )


def get_embeddings():
    """获取嵌入模型实例（本地 HuggingFace 模型）"""
    return HuggingFaceEmbeddings(
        model_name=settings.embedding_model,
        model_kwargs={"device": "cpu"},
        encode_kwargs={"normalize_embeddings": True},
    )
