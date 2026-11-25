# Day 26 · 回灌任务与一致性（2026-11-28）

> 目标：Approved（Verified）经验可靠地写进经验集合（Chroma），并且**可重试、幂等**；
> 回灌完成后自动重问关联缺口，答上了就标 `resolved_by = experience_injected`。
>
> 本篇既记结果，也记**每一步做了什么**（Day 26 是第一次出现「后台任务」，
> 顺序错了会留下很难查的半成品状态）。

---

## 1. 产出（新建 / 修改）

### 新建

| 文件 | 内容 |
|---|---|
| `app/injection/__init__.py` | 模块说明：SQLite 是事实源，Chroma 是可重建的派生索引 |
| `app/injection/worker.py` | 任务排队（`create_injection_task`）、认领（`claim_next_task` CAS）、收尾（`mark_done` / `mark_failure`）、执行（`_do_inject`）、缺口回收（`_resolve_related_gaps`）、轮询入口（`process_pending_tasks`） |
| `app/api/injection.py` | `GET /api/injection-tasks`（排障用：任务到底 pending 还是 failed） |
| `scripts/run_injection_worker.py` | `--once` 跑一遍积压 / 常驻轮询（默认 5 秒） |
| `tests/test_injection.py` | 20 条：幂等、认领独占、重试上限、new/update/conflict 三种写入、跳过非 verified、缺口回收（含上限 / 同簇 / 异常隔离 / 默认开关） |
| `tests/test_qa_ask_options.py` | 5 条：`ask()` 的 `persist` / `include_experiences` 两个开关 |
| `tests/test_api_injection.py` | 6 条：任务查询接口（过滤、上下限、未知状态 400） |
| `docs/adr/0005-回灌幂等设计.md` | ADR：幂等键、拒绝 savepoint 的实测理由、写入顺序、状态机、worker 形态 |

### 修改

| 文件 | 改了什么 | 为什么 |
|---|---|---|
| `app/rag/qa.py` | `ask()` 加 `persist=True` / `include_experiences=False` 两个参数；`_record_gap` 收进 `if persist` | 缺口重问要「只问不记」+「读经验集合」。原实现无条件写 `qa_records`，不改就只能把 ask 逻辑复制一份到 worker |
| `app/db/enums.py` | `Trigger` 加 `SYSTEM = "system"` | 回灌时废弃旧经验不是人工/文档触发，Day 16 的注释里已预告要补 |
| `app/index/vector_store.py` | 加 `upsert_experiences()` / `delete_experiences()` | Chroma 访问集中在 VectorStore；**必须显式传 embeddings**，否则走 Chroma 自带的 MiniLM（维度不同、检索乱序且不报错） |
| `app/api/experiences.py` | approve 在同一事务里排任务（`transition(commit=False)` + `create_injection_task` + 一次 commit）；`InjectionRaceError` → 409 | 否则会出现「状态回滚了但任务已提交」，worker 去回灌一条没通过的经验 |
| `app/main.py` | 注册 injection 路由 | — |
| `tests/test_qa_retrieved.py`、`test_qa_rule_version.py`、`test_gap_graph.py` | 4 个假向量库的 `search()` 加 `**kwargs` | `ask()` 现在会传 `include_experiences`，三参假对象直接 TypeError |
| `tests/test_review_api.py` | +4 条 approve/任务用例，补回一条被打散的驳回断言 | 钉住「同事务」「重复通过 409 且不多任务」「迁移失败不留孤儿任务」 |

## 2. 动手前定的六个口径

1. `migration_seq` = 该经验已排任务数 + 1（不用 `status_changes` 行数，理由见 ADR）；
2. 幂等 = 先查 → add+flush → 撞唯一索引 rollback 抛 `InjectionRaceError`；
3. `relation=None`（比对失败但人工通过）按 `new` 注入 —— 人工已经判断过了，不注入等于作废；
4. `relation=conflict` **按 update 处理**（不是跳过，见下）；
5. 缺口重问范围 = 自己的 `gap_id` + 同 `cluster_id` 的 open 缺口，上限 3 条；
6. worker 先做独立脚本，不进 FastAPI lifespan。

## 3. 与建议不一致的两处（都是故意的）

### 3.1 `relation=conflict` 不跳过，按 update 走

原建议是「遇到 conflict 直接 skip 并记日志」。但 §4.5 写的是「冲突裁决：人工裁决后，
保留其一，另一个 Deprecated」——而审核台的 approve / reject **就是**那次二选一裁决。
跳过会导致「审核通过了、检索里却没有」，用户看到通过却答不上。
所以 approve(conflict) = 保留新的、废弃旧的，与 update 同路。

### 3.2 worker 里确实要调一次 `transition`

「不要在 worker 里再调 transition」只对 `approve` 那次迁移成立。废弃**旧经验**必须
发生在**新经验注入成功之后**（顺序理由见 ADR 决定三），提前到 approve 会在注入失败时
留下知识空窗。所以 worker 里对 `target_experience_id` 调 `transition(..., commit=False)`，
与任务标 `done` 同一事务提交。

## 4. 实施中踩的四个坑

### 4.1 `db.begin_nested()` 在 pysqlite 上会偷偷提交（最贵的一个）

第一版用 `with db.begin_nested()` 让唯一索引冲突只回滚 SAVEPOINT。测试
`test_create_task_does_not_commit_by_itself` 立刻红了：另一个 session 已经能看到那条任务。
8 行最小复现：

```
savepoint 过后：本 session 未 commit
另一个 session 看到行数： 1        ← 已被提交
session.in_transaction(): True     ← 但 session 自己以为还在事务里
```

pysqlite 的 legacy 事务控制下 `RELEASE SAVEPOINT` 提交整个事务。
结论写进 ADR：「approve 的 transition + 建任务」的原子性不能靠 savepoint 实现。
任何想用 `begin_nested` 做局部回滚的地方都会踩。

### 4.2 失败的任在同一个循环里被立刻重新认领

`process_pending_tasks` 的 `while` 每轮取最早 pending；失败后任务被放回 pending，
下一轮立刻又取到它 —— 毫秒内烧完 3 次重试，瞬时抖动直接变 `failed`。
修法：`claim_next_task(db, exclude=attempted)`，本轮试过的不再取。
（这个 bug 是测试 `test_upsert_failure_keeps_task_pending` 期望 `retry=1` 实际 `retry=2` 抓到的。）

### 4.3 往测试文件里插用例时打散了一个旧断言

在 `test_review_api.py` 的 `test_reject_moves_to_rejected_with_reason` 后面插新块，
把那条用例尾部的断言挤进了新用例里 → `assert row.status == "rejected"` 挂在下一条上，
报「verified != rejected」。已拆成独立的 `test_reject_writes_row_and_log`。
教训：**插入位置要选在函数边界之后**，插完立刻看 diff。

### 4.4 环境：HuggingFace Hub 不通时模型加载会卡 5 轮重试

本机今天连不上 huggingface.co，`sentence_transformers` 会为 `2_Normalize/config.json`
发 HEAD 请求并重试 5 次，每次 4–8 秒，`VectorStore()` 构造因此卡住（`check1` 脚本就是这么卡死的）。
本机缓存是完整的，加环境变量即可：

```powershell
$env:HF_HUB_OFFLINE="1"; $env:TRANSFORMERS_OFFLINE="1"
```

之后加载 ~13–18 秒、维度 512 正常。**这是环境问题不是代码问题**，但验收/跑 worker 前建议先设上。

## 5. 测试

| 文件 | 条数 | 覆盖 |
|---|---|---|
| `tests/test_injection.py` | 20 | 幂等（重放/不自行提交）、seq 递增、认领独占、重试 3 次转 failed、new/update/conflict 写入顺序、非 verified 跳过、缺口 resolved / 保持 open / 上限 / 同簇 / 异常隔离 / manual 无 gap、`_default_ask` 的开关 |
| `tests/test_qa_ask_options.py` | 5 | `persist=False` 不写 qa/gap（含空检索分支）、默认仍写、`include_experiences` 透传 |
| `tests/test_api_injection.py` | 6 | 列表 / 过滤 / 404 语义 / 400 |
| `tests/test_review_api.py` | 18（+4） | approve 同事务排任务、reject 不排、重复通过 409 不多任务、迁移失败无孤儿任务 |

全量：**656 passed**（Day 25 基线 620，+36），`ruff check .` 干净。

## 6. 真实验收（真 DeepSeek + 真 Chroma，端口 8012）

一个完整的闭环，四步都用 HTTP 真实打：

| # | 操作 | 结果 |
|---|---|---|
| 1 | `POST /api/ask`「公司年会在哪里举办？」 | `answer_status=none`（缺口类）→ 图 1 写入 `knowledge_gaps`，本轮新缺口 `8b29f568` |
| 2 | `POST /api/ask/{id}/correct`「年会每年 1 月在上海总部举办…」 | 200，3.1s，候选 `51b67e71`，**`gap_id=8b29f568`** 已关联 |
| 3 | `POST /api/experiences/{id}/approve` | 200，`status=verified`，同一事务内产生任务 `51b67e71…:1`（`pending`） |
| 4 | `GET /api/injection-tasks` | 1 条，`pending`，带标题与 `experience_status=verified` |
| 5 | worker `--once` | `{'done': 1}`：经验集合 **0 → 1**，任务 `pending → done`，缺口 **`open → resolved`（`resolved_by=experience_injected`）** |
| 6 | worker 再跑一次 | `{'done': 0}`，经验集合仍是 **1** 条（幂等：向量 id = 经验 id） |

第 5 步的缺口能 resolved，证明「重问时确实读到了刚回灌的经验」——
即 `_default_ask` 的 `include_experiences=True` 真的生效（这是最容易漏的一行）。

**未做/做不到的真实验收**（如实记）：
- `relation=update` 的废弃链只能在单测里跑：真实候选的 `relation` 由 Day 15 的 LLM 比对给出，
  要稳定造出 `update` 需要在库里先有一条 verified 且与纠正高度相似的旧经验；
  Day 27 双集合检索上线后，可以用「先回灌一条、再纠正它」自然造出来。
- 用户侧问答在 Day 27 之前仍不读经验集合，所以「回灌后原来的问题能答对」这件事
  要等 Day 27 翻默认值后才能用 `/api/ask` 演示（今天只能在 worker 内部验证能答上）。

## 7. 遗留

1. **`failed` 任务只落日志 + 查询接口**，没有告警；Day 31 之前若要观察，用
   `GET /api/injection-tasks?status=failed`。
2. `injection_tasks` 没有 `updated_by`/`error_message` 列：失败原因只在日志里。
   加列要迁移，暂时接受（`retry_count` + 日志时间足够定位）。
3. worker 单线程、无并发上限；批量回灌（灾难恢复）会很慢，Day 28 异步化时处理。
4. `_resolve_related_gaps` 只在**注入成功后**触发；如果一条经验后来被 deprecated，
   已 resolved 的缺口不会回退（Day 29 的过时判断负责「文档变了 → 重新打开缺口」）。

## 8. 明天（Day 27）

双集合检索与冲突裁决：`ask()` 打开 `include_experiences=True` 的默认值、
经验命中要在引用里带「经验 #id / 审核人 / 时间」、经验与文档冲突时的裁决规则。
