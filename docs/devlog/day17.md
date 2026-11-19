# Day 17 · LangGraph 图 2 + 管理员补充入口（2026-11-18）

> 目标：把「提取 → 比对 → 预审（占位）→ 落库」串成图 2，用户纠正和管理员补充两个入口走同一张图。
> 本日**不接** `transition()`（审核是 Day 18），**不实现**真正的预审（Day 25 替换），**不做** UI。

---

## 1. 产出

| 文件 | 说明 |
|---|---|
| `app/graphs/candidate_graph.py` | 图 2：`CandidateState` + 5 个节点 + `run_candidate_graph` + `find_active_correction` + `TITLE_MAX` |
| `app/api/correct.py` | **重写**：只剩「查记录 → 幂等短路 → 取 related_chunks/gap_id → 调图 → 异常映射」 |
| `app/api/experiences.py` | **新增** `POST /api/experiences`（manual） |
| `app/main.py` | 注册 experiences 路由 |
| `app/experiences/compare.py` | 抽出 `verified_experiences(db, kb_id)`，`fetch_verified` 复用它 |
| `app/experiences/lifecycle.py` | 补注释：`db.rollback()` 会回滚调用方整个事务 |
| `tests/test_candidate_graph.py` | 17 个用例（5 个用户写 + 12 个本轮补） |
| `tests/test_api_experiences.py` | 8 个接口层用例 |
| `tests/test_correct.py` | 3 处 monkeypatch 目标迁移 + 1 处断言升级（经用户批准） |

---

## 2. 图的结构

```
START → new_source → extract_candidate → compare_existing → auto_pre_review → save_candidate → END
```

| 节点 | 职责 |
|---|---|
| `new_source` | 校验 `source ∈ {correction, manual}`、原文非空；manual 的「补充原文」从 `manual_content` 派生 |
| `extract_candidate` | **双路**：correction 调 LLM 提取 + `ensure_extractable`；manual **直接透传**，不调 LLM |
| `compare_existing` | 取本库 verified 经验（复用图中 session）→ `compare_against` → 拆成列字段 + `compare` 子对象 |
| `auto_pre_review` | 占位：`pass` + `pre_review_reason="占位:Day 25 替换"` |
| `save_candidate` | 落库 `status=candidate`；撞部分唯一索引 → 回滚 → 回查返回已有那条 |

---

## 3. 关键决策

### 3.1 manual 不走 LLM 提取（本轮拍板）

管理员给的是**结构化字段**，再让模型「提取」一遍：
- 没有必要（字段已经是结构化的）
- 多一个编造面（`extract_candidate` 的防编造 prompt 是为**用户自由文本**设计的）

所以 `source=manual` 时 `extract_version=None`、`quotes=[]`，`evidence.user_input` 就是 `manual_content` 原文。

### 3.2 幂等留在接口层，save 保留并发兜底

- 接口层：`find_active_correction()` 命中 → 直接返回，**不进图**（省一次 LLM 调用）
- 图里：`save_candidate` 捕获 `IntegrityError` → `rollback` → 回查 → `created=False`

两层都要，因为「先查」和「写入」之间仍有并发窗口（Day 14 的教训）。

### 3.3 失败语义（图不吞异常）

| 节点失败 | 结果 |
|---|---|
| extract 抛异常 | 向上抛 → API 500，不写库 |
| extract 判不可提取 | `NothingExtractable` 向上 → API 422，不写库 |
| compare 失败 | **不抛出**，`relation=None` + `compare_failed=True` 写进 evidence，候选照常保存 |
| pre_review | 恒 `pass`（占位） |
| save 撞唯一索引 | 回滚 → 返回已有那条，`created=False` |

### 3.4 evidence 结构一次定好（Day 19/23/25 要读）

```json
{
  "extract_version": "extract-v1:xxxxxxxx 或 null（manual）",
  "user_input": "用户纠正 / 管理员补充原文（strip 后）",
  "quotes": ["LLM 摘录；manual 为 []"],
  "submitted_by": "user / admin / 请求里传的值",
  "compare": {
    "compare_version": "compare-v1:xxxxxxxx",
    "similarity": 0.97,
    "reason": "...",
    "compare_failed": false,
    "matches": [{"experience_id", "similarity", "relation", "same_item", "content_relation", "reason"}]
  }
}
```

`relation` / `target_experience_id` **不放进 `compare`**——它们已有独立列，不重复存。
Day 25 只**新增** `pre_review` 键，不改已有键。

### 3.5 创建不写 `status_changes`、不调 `transition()`

创建不是迁移。Day 18 的验收是「5 条通过 + 3 条驳回 → `status_changes` 里 8 条记录」，
创建也写一行 `None → candidate` 这个数就对不上了。有测试钉住。

---

## 4. 验收结果

```
uv run pytest -q tests/test_candidate_graph.py  → 17 passed
uv run pytest -q tests/test_api_experiences.py  → 8 passed
uv run pytest -q tests/test_correct.py          → 16 passed（Day 14 回归）
uv run pytest -q                                → 439 passed
uv run ruff check .                             → All checks passed!
```

### 4.1 测试构成

| 组 | 数量 | 内容 |
|---|---|---|
| 计划验收（用户写） | 5 | 两个入口各产生 `status=candidate`；manual 不调 LLM 提取；scope 默认「全员」；两入口同一张图同一结论 |
| 失败路径（本轮） | 4 | extract 抛异常→无写入；不可提取→无写入；compare 失败→已保存且 `relation IS NULL`；撞唯一索引→返回已有 |
| evidence 结构（本轮） | 3 | 键集合精确匹配；manual 无 `extract_version`；`related_chunks` 存 JSON |
| 占位预审（本轮） | 1 | `pre_review_reason == "占位:Day 25 替换"` |
| 与 Day 16 边界（本轮） | 1 | 创建不写 `status_changes` |
| 入口校验（本轮） | 3 | 未知 source；空 user_input；manual 缺 title/content |
| 接口层（本轮） | 8 | 成功（字段去空白）、scope/submitted_by 默认、空字段 400、kb 不存在 404、不写日志、相同内容两条（已知限制钉住） |

### 4.2 变异检查（4 条全部被捕获）

| 把实现改成 | 应变红的用例 | 结果 |
|---|---|---|
| `except IntegrityError` → `except ZeroDivisionError` | `test_integrity_error_returns_existing_candidate` | ✓ 红（`UNIQUE constraint failed`） |
| 比对失败时 `relation=None` → `"new"` | `test_compare_failure_still_saves_candidate_with_null_relation` | ✓ 红（`'new' is None`） |
| manual 分支短路（也走 LLM 提取） | `test_manual_entry_never_calls_llm_extract` | ✓ 红（`1 == 0`） |
| 去掉 `ensure_extractable` 这道闸门 | `test_nothing_extractable_writes_nothing` | ✓ 红（DID NOT RAISE） |

---

## 5. 搬迁对 Day 14 契约的影响（重要）

`correct.py` 重写后，对外契约（响应字段 / 状态码 / 错误文案）**一字未改**，16 个用例全过。但有 **4 处测试侧改动**：

| 改动 | 性质 |
|---|---|
| `_mock_extract` 的 monkeypatch 目标：`correct_module.extract_candidate` → `candidate_graph.extract_with_llm` | 机械（缝随逻辑移动），断言未动 |
| `test_extraction_returning_none_returns_500` 同上 | 机械 |
| 删掉失效的 `correct_module.get_llm` 补丁 | 机械（图里已无该符号） |
| `test_correction_creates_candidate_with_full_related_chunks`：`assert exp.relation is None` → `== "new"` | **断言升级（经用户批准）**：Day 17 起 relation 由比对填写，空库 → `new` |

---

## 6. 已知限制（记录，不在本日处理）

| 项 | 说明 |
|---|---|
| **manual 无去重** | 部分唯一索引只覆盖 `source='correction'`；管理员连续提交两条相同内容会各存一条。已用 `test_same_content_twice_creates_two_rows` 钉住当前行为，以后加去重会提示同步改 Day 18 预期 |
| **manual 经验永远进不了「待复核」** | manual 路径的 `related_chunks` 是 `[]`（管理员补充没有关联问答，这是对的）。但 Day 29 的过时判断**只靠 `related_chunks` 命中经验**，所以管理员补充的经验不会因为文档更新而被标 `needs_review`。属设计上的限制；若要覆盖，得让管理员补充时手选关联文档片段（不在 MVP 范围） |
| compare 线上几乎总返回 `new` | 库里的 verified 经验要 Day 26 回灌才有；联调想看冲突，得手工插一条 verified（**用 `transition()` 改状态**，不要直接改库，否则 `status_changes` 缺一行） |
| DB session 在 LLM 调用期间被持有 | Day 14 的 D-1，Day 28 改异步时一并处理 |
| `pre_review` 是占位 | Day 25 替换，届时 evidence 只加键不改键 |

---

## 7. 明天第一件事

- Day 18：审核台。`GET /api/experiences?status=candidate`（按 `pre_review_status` + 分数排序）、
  `POST /api/experiences/{id}/approve`（调 Day 16 的 `transition()` 写日志）、
  `POST /api/experiences/{id}/reject`（驳回必填原因）、Streamlit 审核台页面。
  验收：页面上完成 5 条通过 + 3 条驳回，`status_changes` 里 8 条记录且 `operator` 正确。
