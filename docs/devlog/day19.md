# Day 19 · trace 接口与端到端集成测试（2026-11-19）

> 目标：任意一条知识的来龙去脉都能查到（`GET /api/experiences/{id}/trace`），
> 并用一条端到端集成测试证明「提问 → 纠正 → 审核 → 时间线」这条链路是通的、且时间线与数据库一致。

---

## 1. 产出

| 文件 | 说明 |
|---|---|
| `app/api/experiences.py` | 新增 `StatusChangeRef` / `GapRef` / `TraceResponse` + `GET /api/experiences/{id}/trace` |
| `tests/test_e2e_review.py` | 10 个端到端用例（假 LLM / 假引擎，不联网） |
| `docs/devlog/day19.md` | 本文件 |

**无迁移**：现有表够用。**只读接口**：不改任何数据、不修复悬空引用。

---

## 2. trace 的结构

```json
{
  "packet": { ...Day 18 的审核包，原样复用... },
  "timeline": [
    {"from_status": "candidate", "to_status": "verified",
     "trigger": "manual_review", "operator": "alice", "created_at": "..."}
  ],
  "gap": {"gap_id": "...", "question": "...", "reason": "none",
          "status": "open", "cluster_id": "...", "missing": false}
}
```

对应计划里「来源问答、关联缺口、证据、预审结果、全部状态变更」五项：

| 计划要求 | 落在哪 |
|---|---|
| 来源问答 | `packet.question` / `packet.answer`（manual 为 null） |
| 关联缺口 | `gap` + `packet.gap_id`（缺口被删 → `missing=true`） |
| 证据 | `packet.user_input` / `quotes` / `related_chunks`（含原文） |
| 预审结果 | `packet.pre_review_status` / `pre_review_reason` |
| 全部状态变更 | `timeline` |

### 2.1 三个决定

**① 复用 `build_review_packet()`，不复制组装逻辑**
Day 18 那个函数的 docstring 就写了「Day 19 的 trace 直接复用」。复制一份的话，
以后改审核包字段要改两处，早晚漂移。

**② 时间线用稳定次级键排序**
`created_at` 升序，同一时刻按 `id`。和 Day 13/18 的页面排序同一个道理：
没有稳定次级键，顺序取决于数据库返回顺序，页面会跳。

**③ 新建候选的 `timeline` 是空列表，不伪造日志**
创建不是迁移（Day 16 约定，Day 18 的验收「5 通过 + 3 驳回 = 8 条日志」依赖这一点）。
想看「什么时候创建的」用 `packet.created_at`，**不要**补一行假的 `None → candidate`。

---

## 3. 端到端集成测试（本日核心）

`POST /api/ask` → `POST /api/ask/{id}/correct` → `GET /api/experiences`
→ `POST /api/experiences/{id}/approve` → `GET /api/experiences/{id}/trace`

### 3.1 纪律：期望值不能来自被测对象

- 时间线的期望值**直接查 `status_changes` 表**（`db_rows()`），逐字段对比
  `from_status` / `to_status` / `trigger` / `operator` / `created_at`
- 如果只断言「timeline 有 1 条」，那么 trigger 写错、顺序倒过来、字段漏掉都抓不到
- 这条纪律在变异检查里被证明有效（见 §4）

### 3.2 测试构成（10 条）

| 用例 | 验什么 |
|---|---|
| `test_full_chain_from_question_to_verified` | 整条链路：record_id → candidate → 列表可见（含原问题/用户原文）→ verified |
| `test_trace_timeline_matches_database` | **逐字段**与 `status_changes` 对比（本日核心判据） |
| `test_trace_includes_gap_and_evidence` | 原问题/原回答/用户原文/全部 top-k chunk（不是 citations）都在 |
| `test_new_candidate_has_empty_timeline` | 空时间线合法；`created_at` 在 packet 里；manual 无 question、无 gap |
| `test_trace_unknown_experience_returns_404` | 不存在的 id → 404 |
| `test_second_approve_is_409_and_does_not_grow_timeline` | 409 且时间线不增加、operator 仍是第一个人 |
| `test_timeline_is_sorted_by_created_at_then_id` | 故意乱序插入两行，断言按时间升序返回 |
| `test_trace_includes_related_gap` | 关联缺口的 reason/status/cluster_id/question 全带上 |
| `test_trace_marks_missing_gap` | 缺口被删 → `missing=true`，不 500 |
| `test_reject_path_is_traced` | 驳回路径的 trigger=reject、reject_reason 都在 |

### 3.3 测试替身

| 替身 | 做法 |
|---|---|
| RAG 引擎 | `FakeEngine`：写一条**真实的** `qa_records`（含 `retrieved` 两条 chunk），返回接口要的字段 |
| 提取器 | monkeypatch `candidate_graph.extract_with_llm` 返回固定 `CorrectionCandidate` |
| 嵌入 | **不需要造假**：库里没有 verified 经验，Day 15 的比对提前返回、根本不加载模型 |

---

## 4. 验收结果

```
uv run pytest -q tests/test_e2e_review.py  → 10 passed
uv run pytest -q                           → 见文末
uv run ruff check .                        → All checks passed!
```

### 4.1 变异检查（4 条全部被捕获）

| 把实现改成 | 应变红的用例 | 结果 |
|---|---|---|
| 时间线不排序（依赖数据库返回顺序） | `test_timeline_is_sorted_by_created_at_then_id` | ✓ 红（12:00 排到 10:00 前） |
| 时间线漏掉 `operator` 字段 | `test_trace_timeline_matches_database` | ✓ 红（`None != 'alice'`） |
| 不返回关联缺口 | `test_trace_includes_related_gap` | ✓ 红（`None` 不能下标） |
| 给新建候选伪造一行「创建」日志 | `test_new_candidate_has_empty_timeline` | ✓ 红（`[...] != []`） |

**说明**：本日的实现与测试都由 AI 完成（用户要求代写）。按计划 §4「不能让同一个角色同时写实现和判卷」的
精神，用变异检查作为补偿手段：**测试确实会因为实现被改坏而变红**，不是自己给自己打分。
用户仍需逐条审定 §3.2 里的断言是否覆盖了真正想验的东西。

---

## 5. 已知限制

| 项 | 说明 |
|---|---|
| 时间线只覆盖 `status_changes` | 不含「候选被创建」这个事件（有意为之），也不含 `injection_tasks` 的执行历史（Day 26 以后如有需要再加） |
| 关联缺口只到缺口本身 | 不带同簇的其他缺口（`cluster_id` 已给出，需要时可再查 `GET /api/gaps`） |
| trace 不修复悬空引用 | 只读接口；`missing=true` 只是提示，修数据是运维的事 |

---

## 6. 明天第一件事

- Day 20：M3 验收 + 缓冲。写 ADR「流程用 LangGraph、生命周期用数据库」。
  ⚠️ **ADR 编号冲突**：计划里写的 `0004-流程用LangGraph生命周期用数据库.md` 与已有的
  `docs/adr/0004-混合检索.md` 撞号，且 `0007` 已被嵌入模型占用 → Day 20 用 **`0008`**，
  不要覆盖 0004。
- 打 tag `m3-review`。
