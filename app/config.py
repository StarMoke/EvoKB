from pathlib import Path

from pydantic import ConfigDict
from pydantic_settings import BaseSettings

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    """从 .env 文件读取配置"""
    app_name: str = "EvoKB"
    version: str = "0.1.0"

    # LLM 配置
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-chat"
    # temperature=0：同一输入得到同一输出，实验才可复现（设计文档 §9.7）
    llm_temperature: float = 0.0
    # LLM 响应缓存：相同请求不重复计费，重跑实验结果一致
    llm_cache_enabled: bool = True
    llm_cache_path: str = str(PROJECT_ROOT / ".cache" / "llm_cache.db")

    # 嵌入模型
    embedding_model: str = "BAAI/bge-small-zh-v1.5"

    # Chroma 存储路径
    chroma_path: str = "D:/evokb/chroma_data"

    model_config = ConfigDict(env_file=".env")


settings = Settings()
