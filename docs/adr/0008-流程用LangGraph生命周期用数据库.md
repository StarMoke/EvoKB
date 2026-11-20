# ADR 0008 · 流程用 LangGraph，生命周期用数据库

- 状态：已采纳（Day 11 图 1、Day 17 图 2 起生效；Day 18 审核台落地）
- 日期：2026-11-20
- 关联：设计文档 §3.2 / §4.8 / §2.2、ADR 0002（chunk 稳定标识）、Day 11 / Day 16 / Day 17 devlog
- 编号说明：计划文档原写「0004」，但 `0004` 已被「混合检索」占用、`0007` 已被「嵌入模型选型」占用，故改用 **0008**

---

## 背景

系统的「状态」有两种时间尺度，混在一起会出两类问题：

| 类型 | 例子 | 时间尺度 | 谁来推进 |
|---|---|---|---|
| 单次事件 | 一次答不好的问答 → 记缺口；一次纠正 → 提取候选 → 比对 → 预审 → 落库 | 秒～分钟 | 用户的一次动作 |
| 生命周期 | `candidate → verified / rejected`；`verified → deprecated` | **数天**（等人工审核、等文档更新） | 人、文档变化 |

如果把两者都塞进一张工作流图并「挂起等人审核」，会遇到三个硬约束：

1. 审核可能隔几天才做，**进程早重启了**，内存里的图状态没了
2. 图状态不可查询——「现在有哪些候选待审」没法用 SQL 回答，也没法分页、排序
3. 审计要求「谁在什么时候把状态从 A 改成 B」必须**持久且只追加**，图快照不是审计日志

反过来，如果把单次事件也写成裸 SQL 串，会让「提取失败不能留半条」「并发不能重复建簇」这类规则散落在各处。

---

## 决策

### 边界

| | LangGraph（事件流程） | 数据库（生命周期） |
|---|---|---|
| 载体 | 两张小图：图 1 缺口、图 2 候选 | `experiences.status` + `status_changes` |
| 粒度 | 一次用户动作 | 跨天的状态 |
| 持久化 | **不持久**（无 checkpointer） | SQLite（唯一事实源） |
| 结束条件 | 跑到「写入」就 `END` | 由人 / 文档事件推进 |

### 图 1：缺口流程（Day 11）

```
qa_answered_poorly → dedup_gaps → save_gap → END
```

### 图 2：候选流程（Day 17）

```
new_source → extract_candidate → compare_existing → auto_pre_review → save_candidate → END
```

两张图**都不带 checkpointer、都没有 interrupt**：一次事件跑完即结束，进程崩了重跑一次即可。
注意重跑的幂等性**只在 correction 路径上成立**：图 2 的写库靠部分唯一索引
（`uq_exp_qa_record_active`，仅覆盖 `source='correction'`）兜底；
**manual 路径的 `qa_record_id` 为 NULL、不在索引范围内，重跑会产生重复候选**（见取舍表）。

### 状态只能经 `transition()` 改（Day 16）

- `app/experiences/lifecycle.py` 是**唯一**写 `experiences.status` 的入口
- 合法迁移只有三条：`candidate → verified`、`candidate → rejected`、`verified → deprecated`
- 用「**比较并更新**」防并发：旧状态作为 `UPDATE ... WHERE status = ?` 的条件，被别人抢先修改则影响 0 行 → 报错
- 每次迁移在**同一事务**里追加一行 `status_changes`；任何一步失败整体回滚
- `status_changes` 只允许追加，**不提供修改 / 删除函数**

---

## 为什么不用 LangGraph 的 interrupt 等人工审核

| 方案 | 问题 |
|---|---|
| 图在「等人审核」处 `interrupt` + checkpointer | 要长期保存图快照；进程重启后要能恢复；审核台需要的列表/排序/分页仍得另建查询；审计日志仍要另写一张表 |
| **本方案**：图跑到「写入 candidate」就结束，审核是普通的两个 HTTP 接口 | 状态本来就在库里；查询就是 SQL；审计就是 `status_changes`；图天然无状态，好测（每次 `build_*_graph()` 都是干净的） |

一句话：**「等」不是流程，是数据状态。** 图只描述「一次事件里依次做什么」。

---

## 取舍与代价

| 取舍 | 后果 | 是否接受 |
|---|---|---|
| **创建候选不写 `status_changes`** | 时间线里看不到「候选被创建」，只能看 `packet.created_at`；换来 Day 18 验收「5 通过 + 3 驳回 = 8 条日志」可对账 | ✅ 接受（Day 19 trace 的空时间线用例把这条钉住） |
| `transition(commit=False)` 失败时 `db.rollback()` 会**连带回滚调用方同一事务里的其他写入** | Day 26「approve + 写 injection_tasks」必须整体成败一致，正好需要；但调用方必须知道 | ✅ 接受，`lifecycle.py` 已注明 |
| 图 2 的 session 在 LLM 调用期间被持有（约 3–5 秒） | 并发高时占用连接；SQLite 单机场景无压力 | ✅ 接受，Day 28 改异步时一并处理 |
| **manual 路径无去重** | 部分唯一索引只覆盖 `source='correction'`；管理员重复提交相同内容会各存一条候选。已用 `test_same_content_twice_creates_two_rows` 钉住当前行为 | ✅ 接受（MVP 不处理；若以后加去重，该测试会红，提醒同步改审核台预期） |
| 审核台依赖 409 处理并发 | 两个人同时点，后一个会收到 409 并刷新列表 | ✅ 接受（有 AppTest 用例） |

---

## 实测证据

| 证据 | 位置 |
|---|---|
| 图无 checkpointer：`graph.checkpointer is None` | `app/graphs/candidate_graph.py` 末尾 `return graph.compile()`（不传 checkpointer）、`gap_graph.py` 同。⚠ `scripts/spike_langgraph.py` 只是「最小图能跑通」的可用性验证（ADR 0001），**不构成这条设计结论的证据** |
| 三条合法迁移 + 13 种非法组合全部拒绝 | `tests/test_lifecycle.py`（含手写 4×4 期望表） |
| 并发「读到后被抢改」→ `ConcurrentModification` | `tests/test_lifecycle.py`（engine 事件模拟） |
| 迁移失败（写日志失败）→ 状态回滚、无日志 | `tests/test_lifecycle.py` |
| 状态机 5 条变异全部被捕获 | `docs/devlog/day16.md` §5.2 |
| 图 2 两入口共用、manual 不调 LLM、并发撞索引兜底 | `tests/test_candidate_graph.py`（17 条）、`tests/test_api_experiences.py` |
| 端到端：时间线与 `status_changes` 逐字段一致 | `tests/test_e2e_review.py`（10 条） |
| 端到端：5 通过 + 3 驳回 = 8 条日志，operator 全对 | `scripts/check_review.py` |

> 表中数字引自各日 devlog。**Day 20 抽核**：`test_lifecycle.py` 39 条、`test_candidate_graph.py` 17 条、
> `test_e2e_review.py` 10 条（与文中一致）；并重跑了状态机 5 条变异，仍为 **5/5 全部被捕获**。

---

## 什么情况下重新评估

1. **需要多步并行 / 长事务编排**（例如一次文档更新要同时触发重问缺口、冲突检测、过时判断，且要求部分失败可重试）：届时引入任务队列（`injection_tasks` 已经是一个雏形），而不是把生命周期塞回图里
2. **审核要支持「阶段流转 + 多级审批」**（如初审 → 复审）：可以在数据库里加状态，而不是加 interrupt
3. **改成异步 / 多实例部署**：图仍然无状态（每个请求新建），需要改的只是 session 与连接池
