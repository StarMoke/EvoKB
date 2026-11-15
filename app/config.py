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
    # 服务启动时预加载嵌入模型（冷加载约 48 秒），省得第一个请求白等；测试里关掉
    preload_models: bool = True

    # 检索置信度（最大相似度 ×100）低于它时，接口返回 low_confidence=true，页面显示提示。
    # 只做告警，不参与缺口判定。初值 62 取自 Day 7 的 13 条样本（可答 66–76、不可答 42–61），
    # 后来 18 题验收里最低的可答题是 64——样本很小，**未校准**，Day 9 用 80 题再定。
    low_confidence_threshold: int = 62

    # 存储位置：默认都在项目根目录下。
    # 做独立实验 / 测试时用环境变量覆盖（DATABASE_URL / CHROMA_PATH / UPLOAD_DIR），
    # 每组实验一套库，互不污染（设计文档 §9.7、实施计划 Day 31）。
    # 不要在代码里写绝对路径——tests/test_no_hardcoded_paths.py 会拦。
    database_url: str = f"sqlite:///{(PROJECT_ROOT / 'evokb.db').as_posix()}"
    chroma_path: str = (PROJECT_ROOT / "chroma_data").as_posix()
    upload_dir: str = (PROJECT_ROOT / "uploads").as_posix()

    # .env 按项目根目录定位，不依赖当前工作目录
    model_config = ConfigDict(env_file=str(PROJECT_ROOT / ".env"))


settings = Settings()
