# Day 7.5 · 评审遗留修复：版本编号、评分精度、可复现性、检索留痕（2026-11-14）

> 不是计划内的一天。Day 7 后做了一次全项目评审，列出 10 条问题。其中 4 条（第 8、9、4、5 条）属于「现在改最便宜、以后改要返工」，先处理；其余放到 Day 9 之后。

## 完成

### 1. 第 8 条：`documents.doc_key`（为 Day 29 版本对齐做准备）

**问题**：`documents` 只有 `name` 和 `version`，没有跨版本不变的编号。上传 v2 会变成一份全新文档，Day 29 无法把 v1/v2 的 chunk 按「文档 + header_path + sequence」对齐。表里还没有业务数据，现在加列成本最低。

**做法**：

- 新增 `app/ingest/doc_key.py` 的 `parse_doc_key()`：
  - 文件名以企业编号开头 → 取编号：`HR-2024-001-差旅管理制度v1.md` → `HR-2024-001`
  - 否则去掉末尾版本号：`员工手册_v3.md` → `员工手册`
- `documents` 新增 `doc_key` 列 + `(kb_id, doc_key)` 索引
- `ingest_document()`：同一 kb 内已有相同 `doc_key` → `version = max + 1`
- 旧版本 chunk 仍为 active，**过时处理按计划留到 Day 29**

### 2. 第 9 条：评分字段改 Float

`evaluations.score`、`experiences.confidence`：`Integer(0–100)` → `Float(0–1)`，RAGAS 分数不再被截断。

`qa_records.confidence` 暂不改（Day 7 的阈值分析和 API 都按 0–100 口径），Day 8/9 调阈值时统一决定。

### 3. 迁移 `b7e1c2d9a4f0_doc_key_and_float_scores`

- `batch_alter_table`（SQLite 不支持直接改列类型）
- 回填已有 9 份文档的 `doc_key`；回填规则在迁移脚本里**内联一份**，不 import 业务代码，保证迁移脚本不随业务代码变化
- 改之前备份数据库：`evokb.db.bak-before-day7.5`

### 4. 第 4 条：`temperature=0` + LLM 缓存

**问题**：`temperature=0.7`，同一个问题每次回答、是否判缺口都可能不同，实验无法复现（设计文档 §9.7）。

**做法**：

- `config.py` 新增 `llm_temperature=0.0`、`llm_cache_enabled=True`、`llm_cache_path=.cache/llm_cache.db`
- `get_llm()` 首次调用时 `set_llm_cache(SQLiteCache(...))`
- `.cache/` 加入 `.gitignore`

### 5. 第 5 条：`qa_records` 保存全部 top-k

**问题**：`retrieved_chunks` 里的 `retrieved` 一直是 `[]`。Day 14 的 `related_chunks` = 「被纠正那次问答检索到的全部 chunk」，不存的话到时候要回头补数据。

**做法**：新增纯函数 `summarize_retrieved()`，每条存 `rank / chunk_id / similarity / source / document_id / header_path`，不存正文（正文在 `chunks` 表）。答「我不知道」时也保存。

### 6. 顺手修复

`ingest_document()` 在创建 `doc` 之前出错时，`except` 分支引用未定义的 `doc` → 改为先 `doc = None`。

## 验收结果

### 迁移

```
alembic upgrade head      → 083de58ca132 -> b7e1c2d9a4f0
documents.doc_key         → 9/9 回填正确（FIN-2024-001 … IT-2024-002）
evaluations.score         → FLOAT
alembic downgrade -1 → upgrade head 来回一次 → doc_key 列删除后重新回填 9 条
alembic check             → No new upgrade operations detected（模型与库一致）
```

### 真实调用（DeepSeek）

| 次数 | 耗时 | 结果 |
|---|---|---|
| 第 1 次 | 2.50s | 一线城市员工级住宿标准为 500 元/晚 [1] |
| 第 2 次（同一问题） | **0.03s** | 完全相同（命中缓存） |

落库：`retrieved` 5 条，`citations` 1 条，首条为 `差旅管理制度 > 第四章 住宿标准 > 4.1 国内住宿`，sim=0.7155。

### pytest / ruff

```
39 passed, 2 warnings
All checks passed!
```

新增 17 个用例（均不联网、不碰真实数据）：

| 文件 | 验证点 |
|---|---|
| `test_doc_key.py` | 8 种文件名解析；v1/v2 得到同一编号 |
| `test_llm_client.py` | 默认 temperature=0；缓存文件创建；关闭缓存不生效；**同一 prompt 第二次命中缓存**（假模型依次返回 A/B，命中则两次都是 A） |
| `test_qa_retrieved.py` | 只引用 1 条也保存全部 top-k；答「我不知道」也保存；无检索结果时保存空列表 |

## 遇到的问题与解决

- **SQLite 不能直接 ALTER COLUMN 类型** → Alembic `batch_alter_table`（建新表 → 拷数据 → 换名）
- **迁移里要不要 import `parse_doc_key`** → 不 import。业务函数以后可能改规则，历史迁移必须保持当时的行为，所以内联一份
- **缓存测试怎么证明「真的没调模型」** → 用 `FakeListChatModel(responses=["A","B"])`：不走缓存第二次会返回 B，返回 A 即证明命中
- **测试之间缓存串味** → fixture 里 `set_llm_cache(None)` 前后各清一次，每个测试独立缓存文件

## 决策

- ★ `doc_key` 从文件名解析，而非让用户手填：语料命名已规范（只差版本号，也满足 KnowEval「信息冲突」题型要求），自动解析最省事；非规范文件名退化为「去版本号的文件名」
- ★ 版本号由系统递增（同 kb 同 doc_key 取 max+1），不信任文件名里的 `v1/v2`
- `qa_records.confidence` 保持 0–100 整数，避免和 Day 7 的阈值分析口径不一致
- 缓存默认开启：改 prompt 会自然失效；需要强制重新请求时删除 `.cache/llm_cache.db`

## 遗留（按评审清单，放到 Day 9 之后）

- 第 1 条：留出文档仅约 5700 字，缺口知识点估计只有 15–20 个，**Day 9 出题前需扩到 5–6 份**
- 第 3 条：补 Day 3 技术 spike（结构化输出、RAGAS + DeepSeek、LangGraph）
- 第 6 条：数据库 / Chroma 路径写死，`test_models.py` 直接写真实库（Day 31 每组实验要独立库，必须可配置）
- 第 7 条：每次请求重建 `RAGEngine` 重新加载 embedding 模型；`upload_document` 是 `async def` 却做同步重活
- 第 10 条：设计文档 §6.2（缺口判定改为引用把关）、embedding 选型（bge-small-zh）未同步，需补 ADR
- 小问题：引用正则不认 `【1】`/`[1,2]`；`content_hash` 未规范化空白；上传文件名路径穿越；`.idea/` 被追踪；`src/evokb`、根目录 `__init__.py` 残留；ruff `select` 配置位置
- `SQLiteCache` 只在已停止维护的 `langchain-community` 里，迁移 PDF loader 时一起处理

## 知识点

- **Alembic batch 模式**：SQLite 改列 = 重建表；`render_as_batch` 或 `op.batch_alter_table()`
- **迁移脚本要「冻结」**：历史迁移描述的是当时的变更，不应依赖会演进的业务代码
- **LLM 缓存键**：模型名 + 全部调用参数 + prompt，任何一项变化都不命中；所以 temperature 等参数必须固定
- **`RAGEngine.__new__` 跳过 `__init__`**：单测里绕开真实模型加载，再手动注入假依赖

## 明天第一件事

- 合并 `day7.5-fixes` 到 `master`
- 扩充留出文档（第 1 条），列知识点清单，确认缺口知识点 ≥ 30，再进入 Day 9 出题
