# Day 11 · 缺口记录与 LangGraph 图 1（2026-11-16）

## 完成

- `GapReason` 枚举改成与回答状态一一对应：`none / partial / wrong_answer`，删掉已作废的 `low_confidence`（confidence 不参与缺口判定，ADR 0003）；`models.py` 注释与设计文档 §5.1 同步。
- 新建 `app/gaps/detect.py`：`reason_from_answer_status()`（full 抛 ValueError）+ `normalize_question()`（精确匹配去重用，不复用 content_hash）。
- 新建 `app/graphs/gap_graph.py`：图 1 `qa_answered_poorly → dedup_gaps → save_gap → END`，无 checkpointer；`dedup_gaps` 精确匹配占位；`save_gap` 每次出现记一行。
- `RAGEngine.ask()` 接上图 1：写完 qa_record 后 `is_gap and record_gap` 时同步触发，`try/except` + 日志，失败不影响返回；`_handle_no_context`（检索空）也进图（reason=none）。新增 `record_gap: bool = True` 参数。
- `rule_version` 纳入检索配置：`compute_rule_version` 增加 `retrieval` 入参（hybrid/vector），`RULE_LABEL` 升 `status-v3 → status-v4`。
- `eval_baseline.py` 传 `record_gap=False`（离线评测不往缺口表写）。
- L-N-05（停车位，KP-NA-07）标签更正：`knowledge_points.csv` 改 excluded、`learn.jsonl` 换成 KP-NA-08（工装），README §5 同步。

## 验收结果

- `uv run pytest -q`：**290 passed**（原 274，新增 16：图 1 / reason 映射 / 触发隔离 / 版本哈希含检索）
- `uv run ruff check .`：clean
- `uv run python scripts/check_questions.py`：✓ 全部通过（excluded=7 / learn=40 / spare=23 / test_new=8）
- `uv run python scripts/check_gaps.py`（独立临时库）：跑 learn 集 15 道 gap 题 →
  **knowledge_gaps 15 行，reason 全 none、partial=0，15 个簇；同题再问一次 → 1 簇 2 行** ✓

## 遇到的问题与解决

- 问题：`qa.py ↔ gap_graph ↔ detect` 的循环 import。
- 原因：detect 要映射 answer_status，而 status 常量定义在 `app.rag.qa`。
- 解决：detect 用字符串字面量（`"none"/"partial"`）不 import qa，方向变为 `qa → gap_graph → detect` 单向；再用 `test_reason_matches_qa_status_constants` 把 detect 的映射与 qa 的 `STATUS_*` 钉在一起防漂移。

- 问题：L-N-05（KP-NA-07 停车位）在 hybrid 下被判 partial，但题目标成 no_answer。
- 原因：Day 9 只 grep 了「车位/停车位」，漏了「停车」——HR-2024-001 §5.3 有「停车费凭票报销」。这是题目标错，不是判分器误判（与交接简报第 7 节的 L-N-05 是同一现象）。
- 解决：KP-NA-07 改 excluded，learn.jsonl 换 KP-NA-08（工装），只改学习集、测试集不动；devlog 记一笔。

## 决策

- ★ **存法 = 每次出现记一行**，同簇共享 cluster_id；`count` 列恒为 1 占位，真值 = `GROUP BY cluster_id`。理由：Day 14 纠正要拿「那一次」的 qa_record_id 取 related_chunks，每簇一行会丢后续检索证据。
- **reason 与回答状态一一对应**：none/partial/wrong_answer，low_confidence 不再写入新数据。
- **「是不是缺口」只有 resolve_status/is_gap 一个出口**：图 1 入口直接读 is_gap，图内只做 reason 映射 + 规范化，不重判。
- **rule_version 纳入检索配置**（推荐方案而非单独记 retrieval_config）：开/关 hybrid 会改变判定（L-N-05 none→partial），必须能区分。
- **缺口写入失败不影响问答**：图内不吞异常，ask 里 try/except + 日志；`record_gap=False` 供评测显式关闭。

## 明天第一件事

- Day 12 缺口聚类：把 `dedup_gaps` 的精确匹配换成「向量粗筛 + LLM 结构化判重」两阶段，构造 40 对标注问题对并扫 τ_low。
