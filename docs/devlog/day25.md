# Day 25 · 预审接入与 M4 验收（2026-11-27）

> 目标：用真实的 ①冲突检测 ②证据核对 ③裁决 替换图 2 的 `auto_pre_review` 占位节点，
> 让候选落库时就带上 `pre_review_status / pre_review_reason / evidence.pre_review`；
> 审核台能看见「拦了什么、为什么拦」，M4 收口。
>
> 本文的 §2 是**动手前定下的口径**（S2 先写），§4 之后是实施与验收结果（S9 补）。

---

## 1. 产出

| 文件 | 说明 |
|---|---|
| `app/prereview/pipeline.py` | **新建**，`run_pre_review()`：三步串联 + 明细结构 + 异常隔离；`build_detail()` / `policy_version()` |
| `tests/test_prereview_pipeline.py` | **新建**，9 个测试（6 必须 + 3 明细结构） |
| `experiments/verify_day25_mutations.py` | **新建**，3 个变异自动验证（跑完自动还原源码） |
| `app/graphs/candidate_graph.py` | `auto_pre_review` 占位换成真调用；`save_candidate` 写 `evidence.pre_review` |
| `tests/test_candidate_graph.py` | +4 条预审节点用例（前测试用 autouse 桩挡住真 LLM / 向量库） |
| `tests/test_review_packet.py` / `tests/test_ui_review_page.py` | +5 / +5 条：明细透传、三态展示、容错 |
| `ui/view.py` / `ui/pages/3_审核台.py` | 三态展示：block 红、flag 红+矛盾原文、NULL 灰「预审未完成」 |
| `docs/adr/0011-预审落位与异常隔离.md` | ADR（含三条决定 + 实测后果） |

## 2. 动手前定下的口径

### 2.1 `failed` 落成 NULL，不是 flag、更不是 pass

Day 24 已在 `decide.to_db_fields()` 里定死：`pre_review_status = NULL` +
`pre_review_reason = "预审未完成：…"`。Day 25 **直接调用它，不另写一份映射**。

四个候选的取舍（补上 Day 24 当时没写全的那格）：

| 落法 | 后果 |
|---|---|
| `pass` | **最坏**。C-auto 组直接自动回灌，基础设施故障变成污染通道 |
| `block` | 默认列表把它过滤掉（`list_experiences` 的 `include_blocked=False`），候选静默消失 |
| `flag` | 能看见，但「没做完」混进「重点提示」，`flag` 率虚高、审核人被噪声训练成忽略 flag |
| **`NULL`**（采纳） | 不动表结构；审核台单独归入「预审未完成，请人工核对」；不进 `flag` 统计；`pre_review_reason` 前缀可直接 SQL 捞出来计数 |

**但 NULL 有一处必须补**：`PRE_REVIEW_RANK` 原本只排 `flag/pass/block`，NULL 落到
`_UNKNOWN_RANK=9` 排最后 —— 与「审核人要先看到它」相反。Day 25 把顺序改成
`未完成(NULL) → flag → pass → block`（见 §3.2）。

### 2.2 节点绝不外抛异常

冲突检测要调 LLM（3 次重试）、证据核对要读向量库，任何一次网络抖动都不该让用户这条纠正**丢失**。
预审是辅助环节，不是提交的门槛 —— 这与 Day 22「失败不猜 none」、Day 24「failed 不退化成 pass」
是同一条原则的第三段：**失败要能被看见，但不能升级成拒绝服务**。

实现：`run_pre_review()` 内部 `try/except Exception`，捕获后返回
`Decision(DECISION_FAILED, f"预审未完成（异常）：{type(exc).__name__}")`，
再经 `to_db_fields()` 落成 NULL。测试用「LLM 抛异常 → 候选照样创建成功」锁住。

### 2.3 RAGAS 不进图

`score_candidate_sync` 约 5.4 秒/次且额外一次 LLM 调用。进节点 = 每次提交纠正卡 5 秒以上，
而 §4.4 早已写明 RAGAS 只做**排序分**、不参与 block 判断（ADR 0010）。
所以节点里 `decide(..., scores=None)`，`parts["scoring"]` 留空；RAGAS 留在离线批跑
（`experiments/eval_scoring.py` → `scoring_tune.jsonl`）那条路上。

### 2.4 明细进 `evidence.pre_review`，不新开列

`evidence` 本来就是 JSON 文本，加一个键不动表结构、不写迁移。结构：

```json
"pre_review": {
  "status": "block",
  "rule_hits": ["C1"],
  "conflict_status": "conflict",
  "contradicting": [{"chunk_id": "…", "quote": "…", "reason": "…"}],
  "degraded_count": 0,
  "versions": {"conflict": "conflict-v1:b44d9fb4", "evidence": "…", "policy": "…"}
}
```

**只存矛盾项，不存全部 verdicts**：5 段 × (quote + reason) 会让 `evidence` 每个候选涨 2–3KB，
而审核台只看得到矛盾的那几条。`quote / reason` 各截断到 120 字。

## 3. 实施中发现的三处「计划外但必须处理」

### 3.1 manual 路径会 100% 变成 failed（R1 假阳性）

`check_evidence` 的第一条规则是 R1「关联片段取不到正文」，而**管理员补充没有 `related_chunks`**
（`qa_record_id=None`，不来自问答）→ `ids` 为空 → R1 failure → `decide` 第 3 步
`integrity_failure_to="failed"` → 所有 manual 候选全成「预审未完成」。

解法：证据核对的 id 列表用 `related_chunks or [本次对照片段的 chunk_id]`。
语义仍然成立 —— R1 问的是「这次预审到底有没有可核对的正文」，而 manual 候选的正文来源
就是它在文档集合里检索到的那些片段。用户纠正路径保持「用 qa_records 的 top-k」不变。

### 3.2 评测口径与线上口径不同（记录，不改评测）

- `experiments/eval_prereview.py:141`：`retrieve_chunks(KB_ID, rec["origin"] / 原问题/, …)`
- Day 25 线上节点：`retrieve_chunks(kb_id, /候选文本/, …)`

Day 22 的设计就是「用**候选内容**检索文档再逐段判断」，线上按设计走；评测当初按原问题检索。
两者在答错类样本上高度重叠（候选≈原问题+改了一个事实），但**不是同一个输入**。
留存集只跑过一次，**不回填、不重跑、不改数字**，只在此记录 —— 否则 Day 31 复现时会以为代码坏了。

### 3.3 空检索 → pass 是设计，不是 bug（但「缺口类 = N0」这个假设是错的）

原本的推导：缺口类错误纠正说的事在入库文档里没有 → `retrieve_chunks` 空 → `detect_conflict` 返回
`none` + 「不适用」→ `decide` 第 2 步（在 R1 之前）直接 `pass`，`rule_hits=["N0"]`。

**真实验收推翻了后半句**：只要向量库非空，检索总能捞出 top-k 高度不相关的片段，于是
`conflict_status = none` 但 `verdicts` 非空 → 第 2 步条件不成立 → 落到第 7 步「未发现矛盾」→
`pass`，**`rule_hits = []`**。两条路都放行，但 `N0` 只在检索真的为空时出现。

所以：缺口类几乎全 `pass` 是设计（没有可对照的文档时，「矛盾」这个判据本身不适用），
**但不要拿 `rule_hits == ["N0"]` 当缺口类标记做统计**，要用 `conflict_status` + 是否来自缺口。
实测：`公司年会在哪里举办？` 的纠正「年会每年 1 月在上海总部举办」→ `pass` / `conflict_status=none` /
`rule_hits=[]`。代码注释与 ADR 0011 已按实测口径写。

## 4. 测试清单（6 必须 + 3 变异）

| # | 场景 | 断言 |
|---|---|---|
| 1 | `conflict=conflict` | 落库 `block`，默认列表里查不到，`include_blocked=True` 查得到 |
| 2 | `conflict=potential` | `flag`，列表能查到且在 `pass` 之前 |
| 3 | `conflict=failed` | 落库 `NULL`，`pre_review_reason` 以「预审未完成」开头，**且不是 pass** |
| 4 | LLM 抛异常 | 候选照样创建成功，`NULL`（异常隔离） |
| 5 | 空 chunks | `pass`，reason 含「不适用」，`rule_hits=["N0"]` |
| 6 | manual 路径（`question=""`、无 `related_chunks`） | 不崩；不产生 R1 failure、不落成 NULL |
| M1 | 把 `failed→NULL` 改成 `failed→pass` | 测试 3 变红 |
| M2 | 去掉 `run_pre_review` 的 try/except | 测试 4 变红 |
| M3 | 删掉 `include_blocked` 过滤 | 测试 1 变红 |

## 5. 遗留 / 已知取舍

1. **重复提交白烧一次预审**：`save_candidate` 撞唯一索引才发现重复，但预审在此之前已经跑完
   （≈1 次 LLM 调用）。可选优化：`new_source` 里先 `find_active_correction` 短路不进图。
   本日不做，记在此处 —— 量级是「同一问答重复点纠正」，UI 有防抖，可接受。
2. **`PRE_REVIEW_PLACEHOLDER` 常量保留**：新代码不再写它，但历史行（本机 0 条）与
   `test_candidate_graph.py` 的旧断言需要它。加断言「新写入的 reason 不等于占位值」防回流。
3. **旧占位数据条数**：dev 库 `experiences` 表 0 行，`reason like '占位%'` = 0 条，无需清理。

## 6. 验收（S9 已跑完）

### 6.1 全量回归

| 项 | 结果 |
|---|---|
| `uv run pytest -q` | **620 passed**（Day 24 基线 598，+22） |
| `uv run ruff check .` | All checks passed |
| `uv run python scripts/smoke_api.py` | 冒烟通过（API + 页面；嵌入模型仅预加载 1 次） |
| 旧占位数据 | `experiences` 表当时 0 行，`reason like '占位%'` = 0，无需清理 |

### 6.2 真实链路验收（真 LLM + 真向量库，端口 8011）

| # | 操作 | 结果 |
|---|---|---|
| 1 | 对 `一线城市员工住宿标准是多少？`（回答 500 元/晚）提交纠正「应为 800 元/晚」 | `POST /api/ask/{id}/correct` → 200，3.8s，`status=candidate` |
| 2 | `GET /api/experiences?kb_id=…`（默认） | `total=0` —— block 默认隐藏（验收点） |
| 3 | 同上 `include_blocked=true` | `total=1`，`pre_review_status=block`，reason「1 处与文档明确矛盾（conflict-v1:b44d9fb4）」 |
| 4 | `GET /api/experiences/{id}` 审核包 | `pre_review_detail.contradicting[0]` = quote「\| 一线城市（北上广深） \| 500 元/晚 \| 700 元/晚 \| 1000 元/晚 \|」+ 出处「HR-2024-001-差旅管理制度v1.md · 差旅管理制度 > 第三章 住宿标准 > 3.1 住宿标准」+ `chunk_id` |
| 5 | 缺口类纠正「公司年会每年 1 月在上海总部举办」 | `pass` / `conflict_status=none` / `rule_hits=[]`（见 §3.3 修正） |
| 6 | 管理员补充（内容与文档一致的 500 元/晚） | `pass`，**不是 NULL** —— manual 路径的 R1 假阳性已修（§3.1） |
| 7 | 重启后复跑 manual | `pre_review_detail.policy` 已带全量策略（`min_contradictions=1` 等） |

### 6.3 变异验证（`experiments/verify_day25_mutations.py`）

| 变异 | 期望 | 实测 |
|---|---|---|
| `to_db_fields` 的 failed → pass | 测试红 | ✅ 红 |
| 去掉节点 try/except | 测试红 | ✅ 红 |
| 删掉 block 过滤 | 测试红 | ✅ 红 |
| 复原后 | 全绿 | ✅ 25 passed |

### 6.4 验收中发现并修掉的三个真问题

1. **字面全角空格**被 `test_no_invisible_chars.py` 拦住（审核台排版用了 U+3000）→ 改 `\u3000` 转义。
2. **`rule_hits` 是字符串时被拆成字符**（`"C1"` → `['C','1']`）→ 非 list 一律当空。
3. **`policy` 字段在 API 层一直是 `{}`** → `build_detail()` 补 `policy.as_dict()`，Day 31 对比策略不用翻 git。
   注：改变前的 3 条候选（验收过程中写入）仍是 `{}`，不回头洗数据；重重启后的那条已带全量。

## 7. 明天（Day 26）

回灌任务与一致性：approve 写 `injection_tasks`、worker 轮询 upsert、`update` 时旧经验置 deprecated。
