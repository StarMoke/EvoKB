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

    # 检索增强（Day 10 缺陷 A）
    # hybrid: 向量召回 + BM25 词面召回，RRF 融合。
    #   Day 10 实测（学习集 40 题）：可答 93%→100%，缺口 15/15、无答案 5/5 拒答率不变。
    #   关掉它即回到纯向量检索（Day 9 基线的行为），Day 31 消融用。
    # 另：曾实现过「邻段扩展」（按 sequence±1 补相邻小节），实测 7 个问法救援 0 例、
    #   学习集 0 题变化，已删除（见 ADR 0004 与 scripts/judge_defect_b.py）。
    retrieval_hybrid: bool = True

    # 双集合检索（Day 27）
    # 回答时叠加经验集合。默认开启；Day 31 的 C/D 对照实验靠它一键关掉，
    # 所以做成配置项而不是删掉 `ask(include_experiences=...)` 参数。
    retrieval_include_experiences: bool = True

    # 经验结果加权：等效相似度 × weight（计划 Day 27 的 w=1.2）。
    # 为什么不是「所有经验排最前」：经验集合里可能有与当前问题无关的条目，
    # 相似度 0.2 的无关经验不应当压过文档里 0.9 的相关段落。
    experience_weight: float = 1.2

    # needs_review=True（待复核）的经验降权。Day 29 的过时判断会写这个字段。
    needs_review_penalty: float = 0.8

    # 缺口去重（Day 12 两阶段：向量粗筛 + LLM 判重，见 ADR 0004）
    # tau_low：向量粗筛下限，相似度 < tau_low 的簇直接排除（视为不同问题）。
    #   Day 12 在 40 对标注数据上扫描定稿 0.65：同义召回 95%、different 通过粗筛 85%，
    #   端到端 F1 0.974（precision 1.000 / recall 0.950）。
    # candidate_k：LLM 判重候选上限（取相似度最高的 k 个簇，命中即停；见 Claude Day 12 意见 4）。
    dedup_tau_low: float = 0.65
    dedup_candidate_k: int = 3

    # 候选 ↔ 已验证经验 的比对（Day 15）
    # compare_tau_low 不能复用 dedup_tau_low：后者是「问题对问题」在 40 对上定的，
    # 而这里比的是「陈述句对陈述句」，分布不同。取偏低值：
    #   漏掉相关经验 → 误判成 new → 冲突被放过，这是最坏的错；
    #   多送几条给 LLM 只是多花一点调用（量很小）。
    # compare_candidate_k：送 LLM 的候选条数上限。与缺口去重不同，这里**命中不停**，
    #   全部判完再按 conflict > update > new 聚合（冲突优先暴露给人工）。
    compare_tau_low: float = 0.5
    compare_candidate_k: int = 3

    # 冲突检测（Day 22，自动预审第一步）
    # conflict_top_k：用候选内容对文档集合重新检索的条数。
    #   与 /api/ask 的 top_k=5 对齐，方便对比「当时检索到的」与「现在检索到的」。
    # conflict_max_chunks：送 LLM 的段落上限（历史 related_chunks ∪ 新检索，去重后截断）。
    #   Day 21 的候选平均带 5 条 related_chunks，不加上限会涨到 10 段：
    #   prompt 变长、模型更容易偷懒全标「无关」（见 ADR 0009）。
    conflict_top_k: int = 5
    conflict_max_chunks: int = 8


    # 存储位置：默认都在项目根目录下。
    # 做独立实验 / 测试时用环境变量覆盖（DATABASE_URL / CHROMA_PATH / UPLOAD_DIR），
    # 每组实验一套库，互不污染（设计文档 §9.7、实施计划 Day 31）。
    # 不要在代码里写绝对路径——tests/test_no_hardcoded_paths.py 会拦。
    database_url: str = f"sqlite:///{(PROJECT_ROOT / 'evokb.db').as_posix()}"
    chroma_path: str = (PROJECT_ROOT / "chroma_data").as_posix()
    upload_dir: str = (PROJECT_ROOT / "uploads").as_posix()

    # 上传限制（Day 41）
    # 为什么要卡：单机 MVP 没有队列，一个几百 MB 的 PDF 会把嵌入模型卡住几分钟，
    # 整个服务跟着不响应。默认 20MB 对「企业制度文档」已经富余。
    max_upload_mb: int = 20
    allowed_upload_ext: str = ".md,.txt,.docx,.pdf"

    # 最小鉴权（Day 41）：设了就要求请求头 `X-API-Key`；**默认空 = 不鉴权**。
    # 为什么不默认开：本地演示/实验脚本上百处调用，开了会把现成流程全打断；
    # 真要暴露到内网时再在 .env 里设一个。多用户/权限体系属非目标。
    api_key: str = ""

    # .env 按项目根目录定位，不依赖当前工作目录
    model_config = ConfigDict(env_file=str(PROJECT_ROOT / ".env"))


settings = Settings()
