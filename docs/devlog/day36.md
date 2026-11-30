# Day 36 · 补齐三个设计文档里标 ⏳ 的接口（2026-12-01）

> 起因：D35 交付时对「项目是否全部完成」如实盘点，发现设计文档 §6.1 / §6.4 里还有三个接口
> 标着「⏳ 未实现」。它们不在 §10.1 的 8 条验收里，但确实是「设计 ≠ 实现」。
> 本次补齐 + 补测试 + 端到端冒烟。

---

## 1. 交付物

| 文件 | 内容 |
|---|---|
| `app/api/kb.py` | `GET /api/kb/{kb_id}/documents`、`DELETE /api/documents/{doc_id}` |
| `app/api/eval.py` | **新建**：`POST /api/eval/run`、`GET /api/eval/report` |
| `app/index/vector_store.py` | `delete_chunks(kb_id, ids)` |
| `app/main.py` | 注册 eval 路由 |
| `tests/test_api_documents.py` | 6 条（列表统计/排序、404、删除级联+向量+经验标记、重复删 404、状态不被改、无 chunk 不碰 Chroma） |
| `tests/test_api_eval.py` | 5 条（打分+落库、无上下文跳过、双指标、参数校验、报告聚合与过滤） |
| `tests/test_index_delete.py` | 2 条（真实 Chroma：只删指定 id、幂等、空列表不碰集合） |

## 2. 三个设计决定

### 2.1 删除顺序：先删向量，再删 SQLite 行

Chroma 是**可重建的派生索引**（SQLite 是唯一事实源）。先删向量，最坏情况是「向量没了、行还在」，
跑一次 `rebuild_index.py` 就恢复；反过来则是孤儿向量——**唯一重建不出来的状态**。

删除后 `related_chunks` 引用过这些片段的已验证经验置 `needs_review`（复用 Day 29 的
`flag_related_experiences`，会同步经验集合 metadata）；**知识本身不删**，交人在审核台复核。
`candidate` 状态的经验不动（还没进库，谈不上依据失效）。

### 2.2 评测接口是「单次抽检」，不是批量实验

每题要「生成回答 + RAGAS 打分」约 5–10 秒，所以 `limit` 限定 1–5，一次请求控制在 1 分钟内。
批量仍走 `experiments/eval_faithfulness.py`（并发 4、落文件、可复现）。
`persist=False` 打分——不往 `qa_records` / `knowledge_gaps` 写，Day 9 定的「评估不污染数据库」没破。

### 2.3 分数存 `evaluations`，不新增表

`target_type="question"`（扩展取值）、`target_id=f"{kb_id}|{qid}"`（把库编进 id，报告能按库过滤）。
设计文档 §6.4 已注明这个取舍：加一列 `kb_id` 要一次迁移，而抽检接口的数据量很小。

没有上下文（检索为空）时 **faithfulness 不造 0 分**：不写行、响应里带原因——
和 Day 24 的「宁缺勿造假分」同一条纪律。

## 3. 端到端冒烟（真实 Chroma + 真实 RAGAS）

独立 run 目录 `experiments/runs/d36_smoke`，入 2 份文档（19 + 14 chunk），起真实服务，11 项全 PASS：

| 检查 | 结果 |
|---|---|
| `GET /documents` | 2 份、33 chunk（版本与状态统计正确） |
| 未知库 | 404 |
| `DELETE /documents/{id}` | 删 14 chunk，返回数与列表一致 |
| 重复删除 | 404 |
| 删后列表 | 只剩 1 份、19 chunk |
| 删后被检索 | 被删文档不再出现在引用里 |
| `POST /eval/run`（2 题） | 200，faithfulness 2/2 = 1.0（真实 RAGAS） |
| `GET /eval/report` | n=2、mean=1.0、按库过滤生效 |

## 4. 测试

- 新增 13 条 → 全量 **790** 通过（`ruff` 干净）
- 说明：`test_api_documents` 用假向量库（快、可断言调用参数），`test_index_delete` 用**真 Chroma**
  （验证 `collection.delete` 真的生效、幂等）；两层都要，缺一不可。

## 5. 文档同步

- 设计文档 **v1.8**：§6.1 / §6.4 三个接口标 ✅ 并写清语义与取舍；§12 加 v1.8 修订行；
  §10.1 测试数 777 → 790
- README：加「接口一览」表（12 组），测试数 777 → 790
- 实施计划 §1.3：加 Day 36 行

## 6. 遗留（与 D35 相同，仅少一项）

1. **演示视频待录**（唯一未完成项，脚本 `docs/demo_script.md`）
2. 批量评测仍在脚本里，没有做「任务队列 + 进度查询」——抽检够用，批量上 API 需要后台任务框架，
   属于非目标（单机 MVP）
3. 删除接口没有「逻辑删除/回收站」：删了就是删了（有 `rebuild_index` 能恢复向量，但恢复不了文档）。
   需要回收站的话得加软删列 + 一次迁移，本轮没做
