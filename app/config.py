from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """从 .env 文件读取配置"""
    app_name: str = "EvoKB"
    version: str = "0.1.0"

    class Config:
        env_file = ".env"


settings = Settings()