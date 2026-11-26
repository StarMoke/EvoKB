# Day 28 · 新文档入库的三件事（2026-11-30）

> 目标：按 §4.6，新文档入库后触发三个处理器 —— ①重问 open 缺口 ②新内容与 Verified 经验
> 冲突检测（矛盾则 `needs_review=true`）③触发过时判断（Day 29 实现，本日留接口）。
> 本篇 §1–§3 是**动手前**的现状与口径，§4 之后是实施与验收结果。

---

## 1. 现状核对（动手前，2026-11-30）

| 项 | 实际情况 |
|---|---|
| `app/docupdate/` | 目录存在但**完全为空**（连 `__init__.py` 都没有） |
| 上传接口 | 同步：`ingest_document()` → `add_document_chunks()` → 返回 `{document_id, status:"ready", chunks}`；**无任何 post-ingest hook** |
| 缺口 | `open` **5** 条；`resolved / experience_injected` 6 条 |
| 经验 | `verified` 6 条、`candidate` 4 条；`needs_review` 全为 0 |
| 文档 | 9 份，全 `ready`、`version=1` |
| 既有上传测试 | `tests/test_upload_filename.py` 用 `monkeypatch` 替掉 `ingest_document` / `get_vector_store`，**没有**挡后处理器 |

## 2. 六个口径（动手前定，按 Day 27 的两条教训来）

### 2.1 异步范围：只把「后处理」异步，上传仍同步

计划写的是「入库改为异步：上传接口返回任务 id，处理完成后更新文档状态」。本轮**不做**，
只用 FastAPI `BackgroundTasks` 让三个处理器在响应之后跑：

- 验收点只是「上传一份留出文档后，相关缺口自动变为 resolved」，后处理异步已满足；
- 真异步（job 表 + `Document.status` 流转 + UI 轮询）要动 `ingest_document`、上传测试与问答页；
- 记为偏差，Day 30 缓冲期评估。**Day 31 之前若要做演示，后处理异步足够。**

### 2.2 重问缺口：全 KB 的 open 缺口，但封顶 10 条

`MAX_GAP_RECHECKS_ON_UPLOAD = 10`，按 `created_at` 升序（最老的先问），超出的记日志跳过。

- 为什么不是「全部」：一个 KB 攒到 50 个 open 缺口时，一次上传 = 50 次 LLM，不可接受；
- 为什么按最老：老缺口更可能是「一直等一份文档」的那批，新缺口往往还能等下次上传。

### 2.3 冲突检测：相似度门槛 0.5 + 每文档 8 个 chunk 上限

- 每个 chunk 先在经验集合里检索（`top_k=3`），**最高相似度 < 0.5 直接跳过**（不送 LLM）。
  阈值沿用 Day 15 的 `compare_tau_low=0.5`；
- 每文档最多检查 `MAX_CHUNKS_FOR_CONFLICT = 8` 个 chunk（与 `conflict_max_chunks` 对齐）；
- 不设门槛的代价：9 节文档 = 9 次 LLM，上传 10 份就是 90 次，且绝大多数 chunk 与经验无关。

### 2.4 `needs_review=True` 必须同步到 Chroma metadata

Day 27 的降权与 prompt 标记读的都是**经验集合里的 metadata**。只改
`experiences.needs_review` 而不重写向量，检索侧完全不知道 —— 待复核经验照样压着文档给答案，
等于这一整天的处理器白做。所以置标记后**必须 `upsert_experiences()` 重写该条经验**。

### 2.5 三个处理器互相独立，各自吞异常

一个处理器失败只记日志：

- 冲突检测挂了不该影响缺口重问；
- 任何后处理失败都不该让上传返回 500（文档已经入库且可检索，这是既成事实）。

### 2.6 不写 `qa_records`、不再生成缺口

重问缺口用 `ask(persist=False, include_experiences=True, record_gap=False)`（沿用 Day 26 的
`_default_ask` 模式）。内部检查写进问答记录会污染 Day 31 的统计与 confidence 分布。

## 3. 步骤

| 步 | 内容 |
|---|---|
| 1 | 现状核对 + 六个口径（本文 §1–§2） |
| 2 | `app/docupdate/__init__.py` + `handlers.py`：处理器 1 重问缺口 |
| 3 | `VectorStore.search_experiences()` + 处理器 2（冲突检测 + `needs_review` 同步 upsert） |
| 4 | 处理器 3 占位 + `_post_ingest_handlers` 总装 + 上传接口接 `BackgroundTasks` + 修既有上传测试 |
| 5 | `tests/test_new_doc.py`（8 条） |
| 6 | 真实验收 + 收尾（devlog §4–§8、commit） |

---

## 4. 实施记录

### 4.1 新建

| 文件 | 内容 |
|---|---|
| `app/docupdate/__init__.py` | 模块说明：三个处理器、后处理异步的原因 |
| `app/docupdate/handlers.py` | 处理器 1 `recheck_gaps_for_new_doc`、处理器 2 `check_new_chunks_against_experiences`、处理器 3 `trigger_stale_check`（占位）、总装 `run_post_ingest_handlers` |
| `tests/test_new_doc.py` | 12 条（处理器 1 五条、处理器 2 六条、总装一条） |
| `experiments/verify_day28_mutations.py` | 3 个变异自动验证 |
| `scripts/check_new_doc.py` | 真实验收脚本（造缺口 → 上传 → 轮询缺口状态） |
| `experiments/results/new_doc_d28.json` | 验收结果报告 |

### 4.2 修改

| 文件 | 改了什么 |
|---|---|
| `app/api/kb.py` | `upload_document(..., background_tasks)`；`_post_ingest_handlers()` 用**独立 session** + 全吞异常 + `finally: db.close()` |
| `app/docupdate/handlers.py` | `_mark_resolved_if_answerable()` 的**归因修正**（见 §4.4） |
| `tests/test_upload_filename.py` | fixture 里 patch 掉 `_post_ingest_handlers`（否则后台任务会加载 bge / 查真库 / 调真 LLM） |
| `tests/test_new_doc.py` | `FakeAsk` 增加 `citations`，用来验归因 |

### 4.3 三个实现细节

1. **处理器 2 的方向是反的**：Day 22 是「候选 vs 文档片段」，Day 28 把**新 chunk 当候选、把相似经验当参照片段**。`_reference_chunks()` 里 `chunk_id` 放**经验 id**（不是 chunk id）—— `contradicting[].chunk_id` 会原样回传，我们靠它定位该标哪条经验。
2. **`needs_review` 是「两处写、一处读」**：DB 列 + Chroma metadata 都要写（`_sync_needs_review` 里 `upsert_experiences` 重写该经验），检索侧只读 metadata。
3. **三道成本闸**：每文档 8 个 chunk、每次 3 条经验、最高相似度 < 0.5 不送 LLM。实测上传 10–16 chunk 的文档，后处理只花一次嵌入 + 少量 LLM。

### 4.4 真实验收发现的归因问题（已修）

第一次真实跑（上传 `heldout_05` 股权激励）：2 条新缺口 resolved，**但同时把 5 条历史重复缺口也标成了 `new_document`** —— 那 5 条问的是加班/远程办公/实习补贴，跟股权激励文档毫无关系，它们其实**早已被 Day 27 回灌的经验答上**，只是重复缺口还 open。

原因：重问用 `include_experiences=True`（口径 2.6），一条缺口可能是被**经验**答上的，而 `resolved_by` 只记了「哪件事触发」。

修法：`resolved_by == "new_document"` 但答案引用里**没有新文档 chunk** 时，改标 `experience_injected`。语义变成「知识来自哪里」，而不是「哪次事件触发」。

> 历史那 5 行不回溯（没有存当时的 cites，回溯只能猜），从本次修完之后的新行开始准。

## 5. 测试

| 文件 | 条数 | 覆盖 |
|---|---|---|
| `tests/test_new_doc.py` | 12 | 缺口 resolved / 仍 open / 单条异常隔离 / 上限 / 矛盾标 `needs_review` / **metadata 同步** / 无矛盾不动 / **相似度低不调 LLM** / 幂等 / 每文档 chunk 上限 / 总装隔离 / **归因** |
| `tests/test_upload_filename.py` | 6（不变） | 后台任务被挡，耗时不变 |

全量：**683 passed**（Day 27 基线 671，+12），`ruff check .` 干净。

变异验证（`experiments/verify_day28_mutations.py`）：

| 变异 | 结果 |
|---|---|
| `_sync_needs_review` 不重写向量 | 红 |
| 去掉相似度阈值 | 红 |
| 去掉总装层 try/except | 红 |
| 复原 | 12 passed |

> 第一次跑 M3 时**仍然是绿的**：我的用例让 `ask` 抛异常，但那个异常早在
> `_mark_resolved_if_answerable` 里被吞了 —— 测到的是「单条缺口的隔离」，不是「总装层」。
> 改成 monkeypatch **处理器函数本身**抛错后才真红。**测异常隔离时，异常必须从被测的那一层抛出。**

## 6. 真实验收（真 LLM + 真 Chroma + 真上传）

服务与后处理必须同进程（Day 27 的 Chroma 跨进程教训），脚本走 HTTP 上传、直接查库里缺口状态。

### 6.1 第一次：`heldout_05_股权激励计划摘要(机密).md`（定稿）

| 阶段 | 结果 |
|---|---|
| 造缺口 | 「归属期几年/每年多少比例」「行权价怎么定」两问均 `none` → 2 个 open 缺口 |
| 上传 | `ready`，13 chunks，0.8s |
| 后处理 | 2/2 条 resolved；另外把 5 条历史重复缺口一并关闭（即 §4.4 的归因问题） |
| `resolved_by` 统计 | `new_document 8`（含归因误标的 5 条）+ `experience_injected 6` |

### 6.2 第二次：`heldout_01_加班补偿办法(讨论版).md`（讨论版）

| 阶段 | 结果 |
|---|---|
| 造缺口 | 两问均 `partial`（该文档已在库，属重复缺口） |
| 上传 | `ready`，10 chunks，0.6s |
| 后处理 | **1/2 条 resolved**；另一条保持 open |

**为什么允许 1/2**：那份文档自称「内部讨论版，尚未正式发布」，模型的答案因此带保留意见（"…但该文件为内部讨论版…"），`resolve_status` 判 `partial` → 缺口不关。**这是正确行为**：讨论版不该被当成确定性依据关掉缺口。所以脚本的核心断言改成「至少一条被新文档答复并关闭」，而不是「全部关闭」——不为了跑绿改判据。

### 6.3 阶段 C：上传 `FIN-2024-001-费用报销管理制度v2.md`

- 上传 `ready`，16 chunks，1.5s；文档 `version=2`（同一 `doc_key` 自动升版）。
- **经验 `needs_review` 变化：0 条**。
- 这不算失败：v2 与现有 6 条经验（住宿/加班/远程办公/实习补贴）内容不重叠，冲突检测按阈值跳过是预期。真实世界里「上传改版文档必须触发待复核」本来就不成立。

### 6.4 终态

`knowledge_gaps`：`new_document 9` / `experience_injected 6` / `open 2`（两条讨论版题）。
`documents`：9 → 13（多出 heldout_05、FIN v2、heldout_01 v1/v2）。`experiences.needs_review`：0。

## 7. 遗留

1. **上传仍同步**（口径 2.1 的偏差）：只做了后处理异步。真异步（任务 id + `Document.status` 流转）留 Day 30 评估。
2. **`resolved_by` 历史数据不回溯**：第一次验收的 5 行仍是 `new_document`（实际知识来自经验）。
3. **处理器 1 会顺带关掉「已被经验解决但没关」的重复缺口**：这是 `include_experiences=True` 的必然结果，语义上没问题（缺口确实补上了），但意味着一次上传可能改动多条与本文档无关的缺口 —— 日志里要能看到（已记 `resolved_by` 与 gap id）。
4. **dev 库多了 4 份文档**（含两份 heldout + FIN v2 + 一份重复 heldout_01）。要清时按 `documents.name` 删 + `drop_collections` 重建。
5. **冲突检测判据只在单测里严谨**：真实验收没制造出「必矛盾」的改版，`needs_review` 的真实触发仍未被真 LLM 过一遍。Day 29 做文档版本更新时会自然覆盖（v1 vs v2 同段对比）。

## 8. 明天（Day 29）

文档版本更新与精准过时：`chunk` 稳定标识 + `content_hash` 对比 → 只把**内容真的变了**的 chunk 关联经验置 `needs_review`；接上今天的 `trigger_stale_check` 占位（它的签名 `(db, kb_id, doc_id)` 就是为明天留的）。计划要求写 ADR 0006（过时判断）。
