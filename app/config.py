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
    # **只做告警，不参与缺口判定**（相似度分不开缺口，见 ADR 0003）。
    #
    # Day 9 用 40 题学习集校准（原先的 62 取自 13 条样本，未校准）：
    #   学习集上 conf < 65 → 告警 17 题，其中 17 题确实答不上（partial/none），精确率 100%、召回 81%
    #   66 起精确率仍是 100% 但 67 就掉到 95%（开始误告警答对的题），所以取 65
    #   测试集（40 题，划阈值时未参与）验证：告警 22 题，其中 20 题答不上，精确率 91%、召回 91%
    #   ——学习集 100% → 测试集 91% 是正常的过拟合代价，别在测试集上回调这个数
    #
    # 注意它做不到什么：答错但自信的题（如凭旧文档答出过时的值，conf 66–77）不会被它抓到。
    # 那类问题靠回答状态 + 将来的过时机制，不靠 confidence。
    low_confidence_threshold: int = 65

    # 检索增强（Day 9 缺陷 A / B），两个开关可单独关，Day 31 做消融用
    # hybrid: 向量召回 + BM25 词面召回，RRF 融合。
    #   Day 10 实测（学习集 40 题）：可答 93%→100%（修复缺陷 A），
    #   缺口 15/15、无答案 5/5 拒答率不变。默认开。
    # expand_neighbors: 给前 retrieval_expand_top 条命中补相邻小节。
    #   Day 10 实测：学习集上 **0 题判定变化**（中性），且缺陷 B 在当前索引已无法复现，
    #   所以默认关——避免白花上下文 token，也避免「把邻段另一条规则当答案」的风险。
    #   等 Day 29 真出现过时/关联条款场景时再开并量化。
    retrieval_hybrid: bool = True
    retrieval_expand_neighbors: bool = False
    retrieval_expand_top: int = 3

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
