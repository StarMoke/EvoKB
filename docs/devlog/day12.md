# Day 12 · 缺口聚类去重（两阶段）（2026-11-16）

## 完成

- 把 Day 11 的精确匹配去重升级为**两阶段**：精确匹配(第0阶段，保留) → 向量粗筛 → LLM 结构化判重。
  - `app/gaps/cluster.py`：`dedup_decision()`（粗筛对簇内全部问题取最大相似度、LLM 只跟最高那条比）、`judge_same_question()`（`with_structured_output(method="function_calling")`）、`cosine_similarity()`。
  - `app/graphs/gap_graph.py`：`dedup_gaps` 节点接入两阶段，整条图**共用 1 个 db session**（修 Day 11 遗留的并发建簇窗口）。
- `knowledge_gaps` 加 `dedup_evidence` 列（判重留痕：stage/similarity/against/reason/dedup_failed），迁移 `d12e0f1a2b3c`。
- 配置：`dedup_tau_low=0.65`、`dedup_candidate_k=3`（候选上限，命中即停）。
- 判重失败降级：当新簇 + 标 `dedup_failed`，不丢缺口。
- 数据：`dedup_pairs.jsonl`（40 对：20 同义 + 20 相近不同）、`dedup_clusters.jsonl`（20 问题 / gold 8 簇）。
- 测试集 `T-G-04` 标准答案修正：`当前职级满 1.5 年` → `满 1 年`（标注错误：从 P5 升 P6 当前职级 P5 < P6，按原文应满 1 年；P6 及以上才满 1.5 年）。

## 验收结果

- `uv run pytest -q`：**298 passed**（新增 8 个 `test_cluster.py`）
- `uv run ruff check .`：clean
- `uv run python scripts/check_questions.py`：✓
- `experiments/tune_dedup.py`（关缓存，真实判重）：

```
同义对相似度 0.602–0.942，相近不同对 0.558–0.966（范围重叠，印证两阶段必要）
选定 τ_low = 0.65（同义召回 95% 的最大值）
端到端 40 对：TP=19 FP=0 FN=1 TN=20  precision=1.000 recall=0.950 F1=0.974
顺序不一致（(A,B)≠(B,A)）：0/36
```

- `experiments/eval_dedup_e2e.py`（20 问题按到达顺序真跑图 1）：

```
正序：实际簇数 8（gold 8），pairwise F1=1.000
逆序：实际簇数 8（gold 8），pairwise F1=1.000（到达顺序无关）
```

## 遇到的问题与解决

- 问题：端到端聚类首跑 F1 只有 0.857（recall 0.75），实际簇数 10。
- 原因：不是算法错，是 20 簇数据口径不一致——`C5-02`（缺「日常」）、`C7-03`（只问几年）、`C8-03`（只问社保）是「包含关系」，按三要素口径本就该 different，被 LLM 正确拆开了。
- 解决：按口径修正 20 簇（严格三要素一致），重跑 F1=1.000。

- 问题：tune 脚本首跑 F1 虚高到 1.000。
- 原因：F1 只统计了 ≥τ_low 的候选对，漏算「粗筛排除掉的同义对」（FN 少算 1）。
- 解决：F1 改为基于全部 40 对，粗筛漏掉的 same 对计入 FN → F1=0.974。

## 决策

- ★ **标注口径（用户 Day 12 修正）**：同一缺口 = 主体/属性/适用条件三要素完全一致；「答案文字相同」不算（两个「3 个工作日」可能问不同事实），「包含关系」不算（Day 26 用代表问题重问会关不掉）。人工标注用标准答案核对（相互完整回答），LLM 判重看三要素（线上拿不到答案）。README §9 已写明理由。
- **候选上限 k=3、簇内取最大相似度**：召回不受簇大小影响，LLM 调用量不随簇线性增长。
- **判重失败 = 当新簇 + dedup_failed**，不丢缺口；Day 13 页面支持人工合并兜底。
- **τ_low=0.65 的代价**：S04 这类说法差异极大的同义改写（「加班太多了还能都换成调休吗」相似度 0.602）会被粗筛漏掉、各自成簇——精确匹配第0阶段 + 人工合并兜底，如实记录。
- **稳定性只测顺序无关 + 关缓存**：不报「重复调用一致率」（缓存命中是假稳定）。

## 明天第一件事

- Day 13 缺口接口与页面：`GET /api/gaps`（按簇聚合、count 降序）、`ui/pages/2_知识缺口.py`、`resolved` 人工关闭。
