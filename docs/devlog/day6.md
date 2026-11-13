# Day 6 · Chroma 双集合与索引同步（2026-11-13）

## 完成

### 1. VectorStore 补齐（`app/index/vector_store.py` 重写）

| 能力 | 方法 | 说明 |
|---|---|---|
| 双集合 | `ensure_collections(kb_id)` | 同时建 `{kb_id}_documents` 与 `{kb_id}_experiences`（经验集合先占位） |
| 余弦距离 | `get_or_create_collection()` | `configuration={"hnsw": {"space": "cosine"}}`（Chroma 1.5.9 新 API，不再用 metadata 传 `hnsw:space`） |
| vector_id 回写 | `add_document_chunks(kb_id, doc_id)` | 写向量库后把 `chunks.vector_id = chunk.id` 落库，SQLite ↔ Chroma 建立双向链接 |
| metadata 完整 | 同上 | 写入 `document_id / header_path / status / sequence`（原来缺 `header_path`，Day 7 引用溯源需要） |
| 检索 | `search()` | 结果新增 `similarity`（= 1 − cosine distance）与 `header_path` 字段；`n_results` 自动夹到集合实际条数 |
| 重建 | `rebuild_index(kb_id)` | 丢弃集合 → 从 SQLite 全量重建 → 回写 vector_id，只索引 `active` 的 chunk |
| 一致性 | `consistency_check(kb_id)` | 返回 `{sqlite, chroma, missing_vector_id, ok}`，`ok` 要求条数相等且 vector_id 无缺失 |

### 2. 脚本

- `scripts/rebuild_index.py`：遍历所有 KB 重建 + 一致性检查
- `scripts/test_consistency.py`：**Day 6 核心验收**，丢弃集合 → 重建 → 对比检索结果
- `scripts/clean_junk.py`：清理空壳 KB 与 failed 文档（带 `--dry-run`）
- `scripts/drop_dup_docs.py`：删除与 HR/FIN/IT 那套重叠的 6 份早期语料
- `scripts/upload_corpus.py`：改为走 `add_document_chunks()`，上传即回写 vector_id

### 3. 语料去重（Day 5 遗留问题）

`ingest/` 里曾并存两套近重复文档：

- `01-06` 编号 6 份（Day 4 首版）
- `HR/FIN/IT-2024-xxx` 9 份（MANIFEST 记录版，覆盖 9 个主题）

保留后者（主题更全、编号体系更接近真实企业），前者移入 `data/corpus/_archive_dup/`（git mv，未删文件）并从索引删除。v2 三份也按新基线重写，文件名与 v1 只差版本号。

| 项 | 改前 | 改后 |
|---|---|---|
| 入库文档 | 15 份 | **9 份** |
| chunks | 270 | **153** |
| 知识库 | 4 个（3 空壳） | **1 个** |
| failed 文档 | 16 | **0** |

## 验收结果

### pytest

```
uv run pytest -q
11 passed, 1 warning in 5.88s
```

新增 `tests/test_index.py` 9 个用例（临时 Chroma 目录 + 假 embedding，不联网、不碰真实数据）：

| 用例 | 验证点 |
|---|---|
| `test_ensure_two_collections` | 文档集合与经验集合同时存在 |
| `test_collection_uses_cosine` | `configuration_json["hnsw"]["space"] == "cosine"` |
| `test_add_document_chunks_writes_vector_id` | 写向量库后 `vector_id` 全部回写 |
| `test_consistency_check` | 只写 SQLite 时 fail，补齐后 ok |
| `test_search_returns_similarity` | similarity 在 [0,1]，header_path 非空 |
| `test_experience_collection_is_separate` | 经验集合为 0 时不串到文档结果 |
| `test_rebuild_is_idempotent` | 连续重建两次条数不变 |
| `test_rebuild_restores_search_results` | **删 Chroma → 重建 → 检索结果完全一致** |
| `test_rebuild_skips_deprecated_chunks` | 重建只索引 active |

### 真实数据验收（`scripts/test_consistency.py`）

```
[KB] Day5 实验 (3218b7fe…)
[Step 1] 重建前：SQLite/Chroma = 153 条
  出差住宿费超标了怎么办？        → d21df15a… sim=0.7531
  怎么申请 IT 账号？              → 7dea1d5a… sim=0.6929
  一线城市员工住宿标准是多少？    → f13500a4… sim=0.7155
  年假有几天？                    → 05fdaf21… sim=0.6973
  采购金额超过多少需要总经理审批？→ f51dd663… sim=0.7516

[Step 2] 丢弃 Chroma 集合 → 条数 0
[Step 3] 从 SQLite 重建 → 153 条
[Step 4] [Consistency] sqlite=153 chroma=153 missing_vector_id=0 - ✓ PASS
[Step 5] 重建后检索 → top-3 chunk id 与排序全部相同

✓ PASS：重建后检索结果与重建前完全一致
```

### ruff

```
uv run ruff check .
All checks passed!
```

## 遇到的问题与解决

**1. Chroma 1.5.9 改了距离度量的传参方式**

旧写法 `metadata={"hnsw:space": "cosine"}` 在 1.5.9 上不生效——查 `collections` 表确认集合实际是 `space: l2`。新 API 要传 `configuration={"hnsw": {"space": "cosine"}}`。

影响：L2 下 `1 - distance` 算出的"相似度"不是真实余弦相似度，数值系统性偏低（同一问题 0.506 vs 余弦下 0.753）。因为 bge 向量已归一化，**排序不受影响**，但 Day 8 的 `confidence = max_similarity` 会用到绝对数值，阈值校准前必须先修正。

**2. 重建后相似度变了，但检索结果没变**

第一次跑验收脚本时误把相似度也纳入比对，报 FAIL。实际是 `rebuild_index()` 用 cosine 重建了集合，距离度量从 L2 换成 cosine，相似度绝对值必然变。chunk id 和排序完全一致。

**修正**：验收判据改为「chunk id 与排序一致」，相似度变化单独提示。这也反过来证明了 cosine 修复确实生效了。

**3. SQLAlchemy `DetachedInstanceError`**

`tests/test_index.py` 里先 `db.add(doc)` 再在 commit 后读 `doc.id`，session 关闭后对象已 detached。改为提前生成 `doc_id` 变量。

**4. 写坏了一个文件**

生成 `scripts/reset_db.py` 时模板出错，写进了 `QA_Record if False else KnowledgeBase` 这种非法语法，ruff 报 5 个 invalid-syntax。直接删除该文件，改用范围收窄的 `clean_junk.py`（只删空壳 KB 和 failed 文档，不整体清库）。

**5. MANIFEST 数字与实际不符**

表格列 9 份，小结写"11 份文档，约 32600 字"。核实实际是 9 份 / 25073 字节，已改正，并加注说明去重情况。

## 决策

- **距离度量统一 cosine**：`confidence` 要用绝对相似度，L2 下的 `1 - distance` 数值没有意义
- **vector_id 与 chunk.id 用同一个值**：不另造映射表，Chroma 里 id 就是 chunk 主键，天然幂等（upsert 可重复执行）
- **经验集合 Day 6 就建占位**：避免 Day 26 回灌时还要处理"集合不存在"的分支
- **重复语料移入 `_archive_dup/` 而非删除**：保留可追溯性，面试被问"语料怎么设计的"能拿出演进过程
- **验收脚本不真删 Chroma 目录**：用 `drop_collections()` 达到等价效果，避免误删持久化目录

## 明天第一件事

Day 7：`POST /api/ask` + 引用溯源

- LCEL 链：检索 top-k → 组装带编号的上下文 → prompt → LLM
- 引用解析：把答案里的 `[1][2]` 映射回 chunk，返回 `citations`（文档名 + header_path + 片段）
- 写 `qa_records`
- 验收：10 个可答问题至少 8 个答对且引用正确；3 个库里没有的问题回答"我不知道"

**前置**：Day 5 发现的「缺口靠相似度区分不可靠」问题还在（正常问题 0.399 vs 缺口 0.228/0.469），Day 8 做 confidence 时要结合 LLM 的「我不知道」判定，不能只靠阈值。

## 知识点

- Chroma 1.x：`get_or_create_collection(configuration={"hnsw": {"space": "cosine"}})`，metadata 里的 `hnsw:space` 已废弃
- `collection.query()` 的 `n_results` 不能超过集合实际条数，否则报错——要先 `count()` 再夹
- 归一化向量的 L2 距离与余弦相似度排序等价，但绝对数值不同：`sim_cos = 1 - d_l2²/2`
- SQLAlchemy 对象在 session 关闭后进入 detached 状态，再访问未加载的属性会抛 `DetachedInstanceError`；主键在 flush 后可用，但 safest 是提前生成
- 「SQLite 是唯一事实源」的验收怎么写：不是比对相似度，而是**丢弃派生索引 → 重建 → 检索结果一致**

## 疑问点

- bge-small-zh-v1.5 的相似度到了 0.69–0.75，比之前的 0.39–0.50 合理多了。但这个量级是否还要换 `bge-base-zh` 提升区分度，等 Day 9 问题集出来用数据说话
- `chroma_data/` 和 `evokb.db` 还没进 `.gitignore`，Day 7 提交前一并处理
