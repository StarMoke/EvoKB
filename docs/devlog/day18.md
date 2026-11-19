# Day 18 · 审核台（M3 收尾）（2026-11-19）

> 目标：管理员能在页面上审核候选——列表 → 点开看证据 → 通过 / 驳回；每次动作落一行 `status_changes`。
> 本日**不做**回灌（Day 26）、**不做** trace（Day 19）、**不实现**真正的预审（Day 25）。

---

## 1. 产出

| 文件 | 说明 |
|---|---|
| `app/api/experiences.py` | 新增 `GET /api/experiences`（列表）、`GET /api/experiences/{id}`（审核包）、`POST .../approve`、`POST .../reject`；抽出 `build_review_packet()` 供 Day 19 复用 |
| `ui/client.py` | 新增 `list_experiences` / `get_experience` / `approve_experience` / `reject_experience` |
| `ui/view.py` | 新增 `RELATION_VIEW` / `PRE_REVIEW_VIEW` / `relation_markdown` / `pre_review_markdown` / `chunk_missing_label` |
| `ui/pages/3_审核台.py` | 新建审核台页面 |
| `tests/test_review_list.py` | 16 个列表接口用例 |
| `tests/test_review_api.py` | 13 个审核动作用例 |
| `tests/test_review_packet.py` | 13 个审核包用例 |
| `tests/test_ui_review_page.py` | 13 个 AppTest 页面用例 |
| `scripts/check_review.py` | 端到端验收（5 通过 + 3 驳回 = 8 条日志），不调真实 LLM，可进 CI |

---

## 2. 接口

```
GET  /api/experiences?kb_id=&status=candidate&include_blocked=false&limit=50&offset=0
GET  /api/experiences/{id}
POST /api/experiences/{id}/approve      body: {operator}
POST /api/experiences/{id}/reject       body: {operator, reason}
```

### 2.1 列表排序（三级 + 兜底）

```
pre_review_status: flag(0) → pass(1) → block(2) → 未知(9)
→ confidence 降序（NULL 最后）
→ created_at 升序
→ id 升序
```

- **block 排最后不是笔误**：block 已被自动拦截、默认不显示，展开时也不急；`flag` 是「可能有问题但没拦」，最需要人先看
- **NULL 用两段式元组**（`_confidence_sort_value`）：`None` 不能取负、也不能和数字比大小
- **后两级不是装饰**：只按前两级排，同分记录顺序不定，页面每次刷新都会跳（Day 13 踩过）

### 2.2 异常映射顺序（本日最大的坑）

```python
except ExperienceNotFound  → 404
except IllegalTransition   → 409   # 含 ConcurrentModification
except ValueError          → 400
```

`IllegalTransition` **继承自 `ValueError`**。顺序写反，「对已通过的经验再点通过」会返回 400
（参数错误），而验收要求是 409（状态冲突）。已用 `test_approving_twice_returns_409_not_400` 钉住，
并用变异检查验证过这条用例真的会红。

### 2.3 审核包对缺失数据宽容

| 缺失 | 返回 | 为什么不能 5xx |
|---|---|---|
| 关联 chunk 悬空（语料 reload 过） | `{"chunk_id": "gone", "missing": true}` | 一条脏数据不能让整页打不开 |
| 被比对的旧经验被删 | `{"experience_id": ..., "missing": true}` | 同上 |
| `evidence` 是坏 JSON / 不是对象 | `user_input=null`、`quotes=[]`、`compare=null` | 同上 |
| manual 路径没有问答记录 | `question=null`、`answer=null` | 不是错误，是正常情况 |

额外给 UI 一个计算字段 `compare.has_conflict`：比对部分失败时**已判出的冲突不能丢**
（否则审核人以为「系统没意见」就通过了）。

---

## 3. 页面（`ui/pages/3_审核台.py`）

- 侧边栏：后端地址、**审核人（必填）**、知识库、是否显示 block、每页条数
- 主区：候选下拉 → 审核包（原问题、用户原文、关系、预审状态、旧经验并排、关联片段原文）
- 通过：需勾选「我已核对证据，确认通过（不可撤销）」，按钮才可用
- 驳回：`st.form` + 必填原因

### 3.1 页面上的四个坑（都是测试逼出来的）

**① `st.rerun()` 会冲掉刚画的提示**
审核成功后要刷新列表，但 `st.success(...)` 紧接着 `st.rerun()` → 提示根本来不及显示。
改成 **flash 模式**：把提示存进 `session_state["review_flash"]`，rerun 后在页面顶部渲染并清除。
（这条是 AppTest 抓出来的：`assert any("已通过" in s.value for s in at.success)` 一开始是红的。）

**② 409 也要走 flash**
否则「这条已被处理」的提示同样会消失，用户看到的只是一个看起来没变化的列表。

**③ 没填审核人时按钮 `disabled`，且处理函数里再判一次**
`AppTest` 拒绝点击 disabled 控件（`AppTestError`），这反而证明禁用真的生效；
处理函数里再判一次是防「disabled 被绕过」的兜底。

**④ 驳回原因必须用 `st.form`**
Day 14 的坑：普通 `st.text_input` 每敲一个字就 rerun、输入框被清空，用户打不完一整句话。

---

## 4. 验收结果

```
uv run pytest -q tests/test_review_list.py    → 16 passed
uv run pytest -q tests/test_review_api.py     → 13 passed
uv run pytest -q tests/test_review_packet.py  → 13 passed
uv run pytest -q tests/test_ui_review_page.py → 13 passed
uv run pytest -q                              → 见文末全量
uv run ruff check .                           → All checks passed!
```

### 4.1 端到端验收（`scripts/check_review.py`）

```
[1] 创建候选 8/8
[2] 审核完成：5 通过 / 3 驳回
[3] status_changes
    总行数   : 8（期望 8）
    verified : 5（期望 5）
    rejected : 3（期望 3）
    operators: {'reviewer-alice'}
    triggers : {'verified': 'manual_review', 'rejected': 'reject'}
[4] verified_by/verified_at 齐备：True；reject_reason 非空：True
[5] fetch_verified 取到 5 条（期望 5）
[6] 重复通过 → 409（期望 409）
[7] 空 operator → 400；空驳回原因 → 400
✓ 验收通过
```

**第 5 项是重点**：这是项目里**第一次真正有 verified 数据**，Day 15 的比对链路从此能在线上跑通
（之前 `fetch_verified` 永远返回空）。

### 4.2 变异检查（3 条全部被捕获）

| 把实现改成 | 应变红的用例 | 结果 |
|---|---|---|
| 409 的捕获挪到 400 之后 | `test_approving_twice_returns_409_not_400` | ✓ 红（返回 400 而非 409） |
| block 默认不再隐藏 | `test_block_is_hidden_by_default_but_total_matches_filtered_count` | ✓ 红（`['e_pass','e_block'] != ['e_pass']`） |
| confidence 降序写反（NULL 跑到最前） | `test_confidence_desc_with_null_last` | ✓ 红（顺序全乱） |

---

## 5. 设计决策

| 决定 | 理由 |
|---|---|
| `operator` 必填、**不设默认 admin** | 有默认值，验收时 8 条日志 operator 全一样，等于没验证「谁审的」 |
| `relation=update/conflict` 也允许通过 | 旧经验的废弃要在 Day 26 回灌时处理；本日通过后新旧两条会同时 verified，属**已知中间态**，审核台并排显示旧经验 + 提示 |
| `include_blocked` 现在就实现 | Day 25 的要求就是「block 默认隐藏」，现在加改动最小，届时不用改契约 |
| 排序在 Python、不在 SQL | 业务优先级用 `CASE WHEN` 写可读性差、易与 Python 定义漂移；候选量小够用 |
| 审核包独立接口 + `build_review_packet()` | 列表只放摘要（长文本撑爆表格）；Day 19 的 trace 直接复用该函数 |
| 通过要勾选确认、驳回不要 | 通过后 `verified` 不可撤销（只能再转 deprecated），误点要人工修库；驳回虽也是终态但影响小 |

---

## 6. 已知限制（记录，不在本日处理）

| 项 | 说明 |
|---|---|
| **新旧经验可能同时 verified** | `relation=update` 的候选通过后，旧经验仍是 verified（废弃是 Day 26）。比对时两条都会被检索到，可能给出矛盾上下文 |
| 列表排序在 Python | 候选量大后要改成 SQL `ORDER BY CASE`；现在量级几十条，无影响 |
| manual 无去重 | 见 Day 17 §6；管理员重复提交会各存一条 |
| 没有撤回 / 撤销 | 通过后只能转 deprecated（且尚无接口）；驳回是终态 |
| 无并发锁 | 依赖 `transition()` 的「比较并更新」；页面层靠 409 + 刷新 |

---

## 7. 明天第一件事

- Day 19：trace 接口 `GET /api/experiences/{id}/trace` = 审核包（复用 `build_review_packet`）+
  `status_changes` 时间线；补 API 层集成测试（提问 → 纠正 → 审核通过 的完整链路）。
