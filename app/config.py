from pydantic_settings import BaseSettings
from pydantic import ConfigDict


class Settings(BaseSettings):
    """从 .env 文件读取配置"""
    app_name: str = "EvoKB"
    version: str = "0.1.0"

    # LLM 配置
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-chat"

    # 嵌入模型
    embedding_model: str = "BAAI/bge-small-zh-v1.5"

    # Chroma 存储路径
    chroma_path: str = "D:/evokb/chroma_data"

    model_config = ConfigDict(env_file=".env")


settings = Settings()
