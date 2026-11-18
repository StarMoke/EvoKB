# Day 16 · 生命周期状态机服务（2026-11-18）

> 目标：状态迁移只能走设计文档 §2.2 允许的路径，每次迁移都留记录。
> 本日只做**服务层**，不加 API、不做审核台、不接图 2。**无新迁移**（`status_changes` 表在初始迁移里已有）。

---

## 1. 产出

| 文件 | 说明 |
|---|---|
| `app/db/enums.py` | 新增 `Trigger` 枚举（`manual_review` / `reject` / `document_update`） |
| `app/experiences/lifecycle.py` | `LifecycleError` / `ExperienceNotFound` / `IllegalTransition` / `ConcurrentModification` + `ALLOWED_TRANSITIONS` + `transition()` |
| `tests/test_lifecycle.py` | 39 个用例（18 个手写 4×4 表 + 21 个原子性/并发/事务边界/索引释放/参数校验） |
| `docs/devlog/day16.md` | 本文件 |

---

## 2. 合法迁移只有三条

```
candidate → verified
candidate → rejected
verified  → deprecated
```

其余 **13 种组合全部拒绝**（含自己到自己）。用一张表做单一事实来源：

```python
ALLOWED_TRANSITIONS = {
    ExperienceStatus.CANDIDATE: {ExperienceStatus.VERIFIED, ExperienceStatus.REJECTED},
    ExperienceStatus.VERIFIED:  {ExperienceStatus.DEPRECATED},
}
```

两个刻意的判断：

| 拒绝的迁移 | 理由 |
|---|---|
| `verified → rejected` | `rejected` 的定义是「从来不成立」，`verified` 后来发现问题属「曾正确、现过时」→ 应走 `deprecated`。§2.2 明确两者都是终态、不互转 |
| `candidate → deprecated` | 候选从没被确认过，谈不上「过时」→ 应走 `rejected` |

`rejected` / `deprecated` 在表里**没有条目**，所以「终态不可转出」不需要写任何额外代码。

---

## 3. 关键设计决策

### 3.1 用「比较并更新」防并发，不用先查后改

```python
affected = (
    db.query(Experience)
    .filter(
        Experience.id == experience_id,
        Experience.status == current.value,   # ← 读到的旧状态当 WHERE 条件
    )
    .update(values, synchronize_session=False)
)
if affected != 1:
    raise ConcurrentModification(...)
```

**为什么**：两个管理员同时对同一条候选点「通过」和「驳回」，先查再改会让两者都成功，
最后状态是后写的那一个，而日志里两条迁移看着都「合法」——审计不可信。
把旧状态放进 WHERE，被抢先修改时影响 0 行 → 报错。

（Day 14 的 D-2 就是「先查后写」出的问题，这里不再犯。）

### 3.2 状态字段只有一个写入口，`status_changes` 只许追加

模块不提供 `status` 的任何其他写函数，也不提供 `status_changes` 的修改/删除。
一旦有第二处能改状态，「升 Verified 必须人工确认」这条红线就形同虚设。

### 3.3 `commit` 参数（计划签名之外的小扩展）

```python
transition(db, experience_id, to_status, trigger, operator,
           reason=None, commit=True)
```

`commit=False` 时只 `flush()`，由调用方提交/回滚。**Day 26 需要**
在「approve + 写 `injection_tasks`」的同一事务里复用；现在不加这个口子，到时要回头改签名。

`db` 由调用方传入，函数**不负责关闭它**——同上原因。

### 3.4 附带字段在同一事务里填好

| 迁移 | 写入 |
|---|---|
| → `verified` | `verified_by = operator`、`verified_at = now` |
| → `rejected` | `reject_reason = reason`（**必填**，Day 18 要求驳回填原因） |
| → `deprecated` | `deprecated_at = now` |

`needs_review` **完全不碰**：设计文档 §4.6 明确它不是状态，有 3 条用例锁住。

### 3.5 异常分类（Day 18 的映射依据）

| 异常 | 继承 | Day 18 映射 |
|---|---|---|
| `ExperienceNotFound` | `LifecycleError, LookupError` | 404 |
| `IllegalTransition` | `LifecycleError, ValueError` | 409 |
| `ConcurrentModification` | `IllegalTransition` | 409（但日志/告警能与「本来就不允许」分开） |
| 参数错（空 operator、驳回缺原因、未知状态/trigger） | 原生 `ValueError` | 400 |

**为什么参数错不用 `IllegalTransition`**：那是「状态机拒绝」，语义上 409；
驳回没填原因是**请求参数不合法**，应 400。混在一起会让前端提示错乱。

### 3.6 创建候选时不写 `status_changes`

创建不是「迁移」。Day 18 验收是「5 条通过 + 3 条驳回 → `status_changes` 里 8 条记录」，
创建时也写一行 `None → candidate` 这个数就对不上了。

---

## 4. 与部分唯一索引的关系（预期行为，已用测试钉住）

`uq_exp_qa_record_active` 只覆盖 `candidate` / `verified`。所以：

- `candidate → rejected`：候选退出索引 → 用户可以对同一条回答**重新纠正**
- `verified → deprecated`：同理

两条用例分别验证：迁移前插入同 `qa_record_id` 的候选会撞 `IntegrityError`，迁移后可以插入。

这一条同时和第 5 节有关：`fetch_verified`（Day 15）依赖 `status='verified'`，
经验一旦变 `deprecated` 就自动退出比对，**不需要额外改动**。

---

## 5. 验收结果

```
uv run pytest -q tests/test_lifecycle.py   → 39 passed
uv run ruff check .                        → All checks passed!
uv run pytest -q                           → 见文末（全量）
```

### 5.1 测试构成

| 组 | 数量 | 内容 |
|---|---|---|
| 手写 4×4 表（人写） | 18 | 表覆盖 16 种组合；表 vs 实现一致；16 条 parametrize（合法：状态+日志+字段；非法：抛错+状态不变+日志不增） |
| 原子性（AI 写） | 1 | monkeypatch `StatusChange` 插入失败 → 状态回滚、无日志 |
| 并发（AI 写） | 2 | engine 事件模拟「读到后被抢改」→ `ConcurrentModification`；异常继承关系 |
| 事务边界（AI 写） | 2 | `commit=False` 别的会话看不到、回滚后无痕；`commit=True` 立即可见（对照组） |
| `needs_review` 不变 | 3 | 三条合法迁移各一条 |
| 附带字段 | 4 | verified_by/at、reject_reason（去空白）、deprecated_at、trigger 落库 |
| 参数校验 | 6 | 驳回缺原因/空白原因/空 operator/未知状态/未知 trigger/找不到经验 |
| 枚举兼容 | 1 | `to_status`/`trigger` 传枚举 |
| 索引释放 | 2 | rejected / deprecated 后可以重新建同 `qa_record_id` 的候选 |

### 5.2 变异检查（5 条全部被捕获）

| 把实现改成 | 应变红的用例 | 结果 |
|---|---|---|
| 去掉 UPDATE 的 `status` 条件（无条件更新） | `test_concurrent_modification_is_detected` | ✓ 红（DID NOT RAISE） |
| 失败时不 `db.rollback()` | `test_status_change_insert_failure_rolls_back_status` | ✓ 红（`'verified' != 'candidate'`） |
| 驳回不校验原因 | `test_reject_without_reason_is_rejected` | ✓ 红（DID NOT RAISE） |
| 迁移时顺手把 `needs_review` 改成 0 | `test_needs_review_is_not_touched` | ✓ 红（`0 != 1`） |
| 白名单偷偷放开 `candidate → deprecated` | `test_table_agrees_with_implementation` | ✓ 红 |

**说明**：并发用例用 SQLAlchemy 的 `before_cursor_execute` 事件，在 `UPDATE experiences`
执行前先把同一行的状态改成 `rejected`，模拟「另一个事务抢先提交」。因为 SQLite 写锁的关系，
竞争对手的写入放在同一事务/同一连接里；这条用例验证的是「影响 0 行就必须报错」这个守卫，
不是锁行为本身。监听器触发与否也有断言（`state["competed"]`），防止用例空跑。

---

## 6. 未做（有意）

| 项 | 说明 |
|---|---|
| API 接口 | `approve` / `reject` 是 Day 18 |
| 审核台页面 | Day 18 |
| 图 2 接线 | Day 17 |
| `relation=update` 时废弃旧经验 | Day 26（需要 `Trigger.SYSTEM`，届时再加） |
| 状态变更的通知 / 回调 | 不在 MVP 范围 |

---

## 7. 明天第一件事

- Day 17：LangGraph 图 2 `new_source → extract_candidate → compare_existing → auto_pre_review → save_candidate`，
  `auto_pre_review` 本日先放返回 `pass` 的占位节点（Day 25 替换）；
  管理员补充入口 `POST /api/experiences`（`source = manual`）走同一张图。
  Day 15 的 `compare_candidate()` 与 Day 14 的 `extract_candidate()` 在这一步接进去，
  结果（`relation` / `target_experience_id` / `compare_version`）写进 `evidence`。
