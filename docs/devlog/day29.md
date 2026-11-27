# Day 29 · 文档版本更新与精准过时（2026-12-01）

> 目标（§4.7）：文档改了，**只影响相关经验**。新旧 chunk 按「稳定标识」对齐、比较
> `content_hash`，只有内容真的变了的旧 chunk 才标 `pending_review`，其
> `related_chunks` 关联的经验标 `needs_review`；审核台能对经验「维持 Verified」或「转 Deprecated」。
> 本篇 §1–§3 是动手前的现状与口径，§4 之后是实施与验收结果。

---

## 1. 现状核对（动手前，2026-12-01）

| 项 | 实际情况 |
|---|---|
| 验收前置 `scripts/check_manifest.py` | ✅ 全 PASS，末行「MANIFEST 与语料实际完全一致」（不用重新生成） |
| v2 文档 | `HR-2024-001`(4244B)、`HR-2024-003`(3602B)、`FIN-2024-001`(3601B) 都在 `data/corpus/v2/` |
| `trigger_stale_check` | Day 28 的 stub，签名 `(db, kb_id, doc_id)`，调用链已通、有测试守着 |
| `Chunk.document` 关系 | 有（`models.py:69`），可直接取 `doc_key` |
| 6 条 verified 经验 | **每条 5 个 `related_chunks`**，指向 v1 的 `HR-2024-001 §住宿/§交通`、`HR-2024-003 §考勤`、`FIN-2024-001 §预算/§办公用品` 等 → 上传这三份 v2 确实能命中经验 |
| 检索侧是否过滤 chunk 状态 | **不过滤**：`_query_collection()` 的 `collection.query()` 没有 `where`；`Chunk.status == ACTIVE` 只出现在写/重建/BM25 建索引处 |
| 审核 API | 只有 `approve` / `reject`；**没有**「列待复核」「维持 Verified」「转 Deprecated」 |

### 1.1 dev 库已被 Day 28 验收污染（必须先清理）

Day 28 真实验收往库里上传了 4 份文档，`documents` 变成 13 份、`chunks` 184 条全 active：

| doc_key | 版本 | 来源 |
|---|---|---|
| `FIN-2024-001` | v1 + **v2** | Day 28 阶段 C（上传了 v2） |
| `heldout_01_加班补偿办法(讨论版)` | v1 + **v2** | Day 28 阶段 B 跑了两次 |
| `heldout_05_股权激励计划摘要(机密)` | v1 | Day 28 阶段 B |

**影响**：Day 29 要测「上传 FIN v2 → 旧 chunk 标待复核」，但库里 v2 已经在、且它的 chunk 是 active。
现在再传一份只会变成 v3 与 v2 比（内容相同 → 0 处变化），验收会得出「什么都没变」的假结论。

**做法**：Day 29 验收前把库恢复到「9 份 v1」基线 —— 删掉这 4 份文档、它们的 chunk 与**文档集合里的对应向量**
（不能用 `rebuild_index()`，它会连经验集合一起清掉）。

## 2. 六个口径（动手前定）

### 2.1 旧 chunk 怎么退出检索：加 `where={"status": "active"}`，不删向量

`_query_collection()` 目前不过滤状态。只把 `chunks.status` 改成 `pending_review`，旧 chunk
照样被检索到，新旧两版内容同时进 prompt——比不标更糟。两条路：

| 方案 | 评价 |
|---|---|
| 从 Chroma 删旧 chunk 向量 | 不可逆：人工判「其实没过时」要重建索引才能恢复检索 |
| **查询时 `where={"status": "active"}`** | **采纳**：SQLite 是事实源，改回 active 即恢复；不产生删除操作 |

注意：经验集合 metadata 里也有 `status` 字段（值是 `verified`），**过滤只能加在文档集合上**，
不能加到 `search_experiences()`。

### 2.2 上一版按 `version` 取，不按时间

`heldout_01` 已经出现过「同一 doc_key 两个版本」的实例；按 `created_at` 取「上一个」在重传/并发下会错。
查 `Document.version == 当前.version - 1`，没有就说明是首次上传，直接返回。

### 2.3 对齐键 = `(doc_key, header_path, 小节内序号)`

`chunks.sequence` 是**整篇**顺序号，上游多一节会让后面全偏移（ADR 0002）。
小节内序号 = 按 `header_path` 分组、组内按 `sequence` 排序后的第几个（从 0 开始）。

### 2.4 `related_chunks` 只有纠正类经验才有

Day 14 只在用户纠正路径写它（取 `qa_records` 的 top-k），manual 补充是空列表。
所以「文档变了 → 经验待复核」天然只覆盖纠正类经验（§4.7 已说明）。
当前 6 条 verified 全是 correction，都有 5 个 chunk，够本日验收用。

### 2.5 审核台：三个端点 + 一个新 trigger

| 动作 | 端点 | 语义 |
|---|---|---|
| 列出待复核 | `GET /api/experiences?status=verified&needs_review=1` | 复用现有列表，加一个过滤参数 |
| 维持 Verified | `POST /api/experiences/{id}/confirm` | `needs_review=0` **并同步经验向量 metadata**（不改状态） |
| 转 Deprecated | `POST /api/experiences/{id}/deprecate` | `transition(verified→deprecated)` + 从经验集合删向量 |

新增 `Trigger.MANUAL_DEPRECATE = "manual_deprecate"`：`SYSTEM` 是回灌自动废弃、
`DOCUMENT_UPDATE` 表示文档更新自动触发，人工点按钮两者都不准。

### 2.6 小节内 chunk 数变化 → 整节判为变化

v2 某小节变长被切成 3 段、v1 是 2 段 → 小节内序号全部错位 → 该小节所有位置都判「变了」。
这是 ADR 0002 的已知局限，方向是**宁可多标不可漏标**，写进 ADR 0006。

## 3. 步骤

| 步 | 内容 |
|---|---|
| 1 | 现状核对 + 六个口径（本文 §1–§2） |
| 2 | `app/docupdate/versioning.py`：`compute_intra_section_seq` / `find_changed_chunks` + 单测 |
| 3 | `flag_related_experiences`（Python 侧过滤 JSON + 同步向量 metadata）+ 单测 |
| 4 | 检索侧排除 `pending_review`（文档集合 where 过滤）+ 测试 |
| 5 | 填 `trigger_stale_check` + 清理 dev 库回到 9 份 v1 基线 |
| 6 | 审核台：list 过滤 + `confirm` / `deprecate` + UI + 测试 |
| 7 | 真实验收（3 份 v2 对照 MANIFEST）+ ADR 0006 + devlog 收尾 + commit |

---

## 4. 实施记录

### 4.1 新建

| 文件 | 内容 |
|---|---|
| `app/docupdate/versioning.py` | `compute_intra_section_seq`（小节内序号）、`find_changed_chunks`、`flag_related_experiences` |
| `tests/test_versioning.py` | 11 条：对齐算法 5 条 + 经验传导 6 条 |
| `scripts/cleanup_acceptance_docs.py` | 清 Day 28 验收写入的文档（dry-run 默认） |
| `scripts/check_stale_docs.py` | 真实验收：3 份 v2 对照 MANIFEST |
| `experiments/verify_day29_mutations.py` | 3 个变异自动验证 |
| `experiments/results/stale_docs_d29.json` | 验收结果报告 |
| `docs/adr/0006-过时判断.md` | ADR |

### 4.2 修改

| 文件 | 改了什么 |
|---|---|
| `app/docupdate/handlers.py` | 填充 `trigger_stale_check`（版本对比 → 标 chunk → 标经验）；总装共用同一个 `vector_store` |
| `app/index/vector_store.py` | `update_chunk_status()`（metadata 同步）、`_query_collection(where=...)`、`search()` 传 `where=active`、`consistency_check` 改比 active 数 |
| `app/api/experiences.py` | 列表加 `needs_review` 过滤；`ChunkRef.status`；`POST /confirm`、`POST /deprecate` |
| `app/db/enums.py` | `Trigger.MANUAL_DEPRECATE` |
| `ui/client.py` / `ui/pages/3_审核台.py` | 待复核模式：列表、已变更片段标记、维持 / 弃用 |

## 5. 测试

全量：**703 passed**（Day 28 基线 683，+20），`ruff check .` 干净。

变异验证（`experiments/verify_day29_mutations.py`）：

| 变异 | 期望 | 实测 |
|---|---|---|
| 对齐改成 `sequence` | 红 | 红 |
| 不同步经验向量 metadata | 红 | 红 |
| 检索不按 `status=active` 过滤 | 红 | 红 |
| 复原 | 全绿 | 26 passed |

## 6. 真实验收（真 LLM + 真 Chroma + 真上传）

### 6.1 基线

清库后：文档 **9** 份、chunk **135** 全 active、待复核经验 **0**。

### 6.2 逐份上传 v2

| 文档 | v1 chunk 数 | 标 `pending_review` | MANIFEST 改动处数 |
|---|---|---|---|
| HR-2024-001 | 19 | **10** | 13 |
| HR-2024-003 | 14 | **7** | 10 |
| FIN-2024-001 | 16 | **9** | 15 |

- 差异是预期的：多处改动常落在同一 chunk 内（住宿/餐饮/交通同属一节），
  也可能让某小节拆分数变化而多标；关键是**远小于整篇**（10/19、7/14、9/16）。
- 被标的 `header_path` 全部落在 MANIFEST 的改动范围内（住宿、餐饮、市内交通、高铁、
  报销时限 / 年假、病假、迟到、工作时间 / 招待费、办公用品、培训费、付款时间等），
  **未改动的小节没有被误标**。
- ⚠️ 文档头（版本号/生效日期）与「附则」也会被标：它们确实变了（v1→v2 元信息），
  但不会命中任何经验的 `related_chunks`，属 chunk 层噪声（ADR 0006 局限 2）。

### 6.3 经验侧

上传完三份后：**5 条经验待复核**（共 6 条 verified）：

| 经验 | 触发文档 |
|---|---|
| 周末加班 2.0 倍 | HR-2024-003 |
| 加班调休 3 个月 | HR-2024-003 |
| 年会差旅报销 | FIN-2024-001 |
| 远程办公天数上限 | FIN-2024-001 |
| 远程办公补贴 30 元/天 | FIN-2024-001 |

第 6 条（实习补贴）没被标 —— 它的 `related_chunks` 与三份 v2 的变化 chunk 无交集，
**这正是「只影响相关经验」的证据**。

### 6.4 终态

文档 **12** 份（9 v1 + 3 v2）｜chunk **184**（active 158 / pending_review **26**）
｜待复核经验 **5**。报告：`experiments/results/stale_docs_d29.json`。

## 7. 遗留

1. **`status_changes` 没有 reason 列**：人工转 Deprecated 的原因只进日志。要落库得加列 + 迁移，Day 30 缓冲评估。
2. **元信息小节（文档头/附则）会被标 pending_review**：属噪声，可加 header 白名单，本轮不做（宁可多标）。
3. **没人处理 pending_review 的 chunk**：只有经验侧有人工出口（维持/弃用）；chunk 侧没有「确认过时」的端点，重建索引时这些 chunk 会自然消失（`rebuild_index` 只索引 active）。
4. **冲突检测的「必矛盾」路径仍未真跑**：三份 v2 与现有经验语义不冲突（只是依据片段变了），所以 `needs_review` 都是过时判断标的，不是冲突检测标的。
5. dev 库现有 3 份 v2 与 26 个 pending chunk；要恢复基线再跑一次 `cleanup_acceptance_docs.py`（记得同步扩 TARGETS）。

## 8. 明天（Day 30 · M5 验收 + 缓冲）

- 对照 §10.1 第 5、6 条；录完整闭环演示（答不上 → 纠正 → 预审 → 审核 → 回灌 → 再问答对 → 上传 v2 → 经验待复核）。
- `scripts/rebuild_index.py` 重建索引后回答结果不变（验证「SQLite 是唯一事实源」）。
- **只写 ADR 0006**（已完成）—— 0005 已在 Day 26 写好，计划里「写 0005、0006」那条要按实际调整。
- 打 tag `m5-loop`。