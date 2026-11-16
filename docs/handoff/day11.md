# Day 11 交接简报（新会话从这里开始）

> 写给接手的新会话：你看不到之前的对话，这份文件是唯一上下文。读完这份 + `docs/devlog/day10.md` 就能开工。
> 生成时间：Day 10 收尾。仓库状态：干净，`m1-static-rag` 已打标。

---

## 1. 项目是什么（30 秒版）

**EvoKB**：企业知识库 + 经验进化闭环。RAG 答不上/答错的 → 进「知识缺口」池 → 用户纠正或管理员补充 → 自动预审（冲突检测）+ 人工确认 → 回灌为「已验证经验」→ 下次优先命中。

- 设计文档（权威）：桌面 `EvoKB_项目技术文档.md`（v1.0 定稿）
- 每日计划：桌面 `EvoKB_每日实施计划.md`
- **代码与 devlog 在仓库里，权威性高于文档**（文档可能滞后）

## 2. 现在到哪了

| 里程碑 | 状态 |
|---|---|
| M0 工程地座 | ✅ Day 1–3 |
| M1 静态 RAG | ✅ **已完成并打 tag `m1-static-rag`**（Day 4–10） |
| M2 缺口检测 | 🔜 **Day 11 开始**（Day 11–13） |

**A 组基线（测试集 40 题，正式数字，存档 `experiments/results/A_baseline.json`）**

```
可答 13/15 (87%) | 缺口 15/15 | 过时 0/5 | 无答案 5/5 | 总体 33/40 = 82%
可答类被误判成缺口：测试集 2/15 (13%)
```

## 3. 当前技术状态（已实现且验证过）

```
索引：9 份文档 / 135 chunks / cosine / 一致性 PASS
检索：hybrid = 向量 + BM25（RRF 融合），开关 settings.retrieval_hybrid
      （邻段扩展已评估并删除，见 ADR 0004——别再实现一版）
问答：/api/ask，返回 answer / citations / confidence / is_gap / answer_status
判定：answer_status ∈ {full, partial, none}，由模型首行自报 + 关键词兜底；
      is_gap = (answer_status != full)；confidence 只做告警，不参与判定
题库：78 知识点 + 80 题（learn 40 / test 40），check_questions.py 全过
温度：temperature=0 + SQLite 缓存（.cache/llm_cache.db），实验可复现
测试：274 passed / ruff clean
```

## 4. Day 11 要做什么（照计划）

**目标**：答不好的问答自动进 `knowledge_gaps`。

1. 缺口信号：`answer_status in (partial, none)`；**不要用相似度阈值**（ADR 0003 已证明分不开）
2. `reason` 要能区分 `none` 与 `partial` → `GapReason` 枚举补一个 `partial`
3. LangGraph **图 1**（§4.8）：`qa_answered_poorly → dedup_gaps → save_gap → END`
   - 不带 checkpointer，不跨天（生命周期归数据库，见 ADR/设计文档 §3.2）
   - `dedup_gaps` 本日先用**精确匹配**占位，Day 12 换成聚类
4. 缺口记录要带 `qa_record_id`、`kb_id`、`reason`

**产出物**：`app/graphs/gap_graph.py`、`app/gaps/detect.py`、`tests/test_gap_graph.py`

**验收**：跑学习集 15 道缺口题 → `knowledge_gaps` 新增 15 条，`reason` 正确。

## 5. 必须遵守的硬规则

- **测试集（`test.jsonl`）不许打开**。`eval_baseline.py` 有三道栅栏：必须 `--confirm-final`、禁 `--limit`、禁覆盖已有结果。调参只用 `--split learn`
- `temperature` 必须 0，缓存已开；改 prompt 会让 `rule_version` 变，旧记录不可比
- SQLite 是唯一事实源，Chroma 是可重建派生索引；改索引走 `rebuild_index` / `reingest`
- 缺口 ≠ 候选：缺口不产生知识；候选只来自用户纠正 / 管理员补充
- 升 `Verified` 唯一通道是人工确认，**不做自动升级**
- 改完必须跑：`uv run pytest -q && uv run ruff check .`（**tag/commit 前也必须绿**）
- 别遍历整个仓库；只读你需要的文件

## 6. 常用命令

```powershell
uv run pytest -q
uv run ruff check . --fix
uv run python scripts/check_manifest.py        # 语料 vs MANIFEST
uv run python scripts/check_questions.py       # 题库一致性
uv run python scripts/check_qa.py <kb_id>      # 问答验收（18 题）
uv run python scripts/check_retrieval_boost.py # 检索增强验收
uv run python scripts/reingest.py <kb_id>      # 重建索引
uv run uvicorn app.main:app --reload
```

知识库 id（开发库）：`3218b7fe-cb18-44b7-a9e4-48b748f0950d`
实验库 kb_id（A 组）：`3c96ecf5-5d59-427d-9c1c-63b1bb744caf`

## 7. 已知坑（踩过的，别再踩）

| 坑 | 规避 |
|---|---|
| 语料头部只能有一个 `#`，多个会让 `header_path` 根节点被覆盖 | 已修 + `splitter._normalize_header_block` 兜底 |
| Chroma 1.5.9 用 `configuration={"hnsw":{"space":"cosine"}}`，`metadata` 里的 `hnsw:space` 无效 | 已统一 |
| Windows 控制台 GBK，脚本打印 `✓` 会崩 | `from app.utils.console import ensure_utf8_stdout` |
| 脚本直跑要注入项目根到 `sys.path` | `sys.path.insert(0, str(Path(__file__).parents[1]))` |
| 字节数统计要按 LF 归一化 | `check_manifest.py` 已处理 |
| **tests/ 里没有 `db` fixture**，只有 `_guard_real_data_untouched` + 临时目录环境变量 | 照 `test_content_hash.py` 的 `ingest_env` 模式写 |
| 判分器会误判（`L-N-05`：答案引用语料里真实存在的内容被判「编造」） | 已知缺陷，Day 24 处理；别随手改判分提示词（会让基线不可比） |

## 8. Day 9 留下的两个检索缺陷（供参考，别重复调查）

- **缺陷 A**：数字/表格类问题漏召回 → 已用 hybrid 修好（§6.3 从第 9 名进 top-5）
- **缺陷 B**：关联条款被结构切分切开 → **当前语料复现不了**；邻段扩展方案实测救援 0 例，已删除（ADR 0004）。若 Day 29 重现，用 `scripts/judge_defect_b.py` 重新判决
