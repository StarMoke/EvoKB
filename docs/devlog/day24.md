# Day 24 · 预审裁决与指标（2026-11-26）

> 目标：把 ①冲突检测 ②证据核对 ③RAGAS 合成为一个裁决（`pass / flag / block / failed`），
> 在调参集上定口径，最后在**留存集跑且只跑一次**，给出带样本数与区间的指标。

---

## 1. 产出

| 文件 | 说明 |
|---|---|
| `app/prereview/decide.py` | **新建**，`Policy` / `Decision` / `decide()` / `to_db_fields()`；纯函数 |
| `tests/test_decide.py` | **新建**，20 个测试（优先级、policy 扫描、failed 不被吞、纯函数性） |
| `experiments/eval_prereview.py` | **新建**，三阶段：`--stage raw / sweep / final` + Wilson 区间 + 字段白名单 + 留存集 guard |
| `experiments/runs/prereview_tune_b44d9fb4.jsonl` | 调参集 121 条原始结果（冲突+证据全量） |
| `experiments/runs/prereview_heldout_b44d9fb4.jsonl` | 留存集 83 条原始结果（**唯一一次**） |
| `experiments/results/policy.json` | 冻结的策略（即默认策略，见 §4） |
| `experiments/results/prereview.md` | 验收报告（数据构成 / 扫描表 / 留存集结果 / 局限） |

## 2. 关键实现决定

### 2.1 `failed` 怎么落库（提前堵 Day 25 的坑）

`PreReviewStatus` 只有 `pass/flag/block`。三种做法里选了**第三种**：
`pre_review_status = NULL` + `pre_review_reason = "预审未完成：…"`。

理由：该列本来就 nullable（不动表结构、不写迁移）；落成 `flag` 会把「没做完」混进「重点提示」，
Day 24 的 flag 率直接虚高。`to_db_fields()` 是这条映射的唯一实现，Day 25 直接调用。

### 2.2 优先级写死（顺序错了指标就废）

`failed → 无相关文档(pass) → R1 完整性 → 矛盾数≥门槛(block) → R3(block) → potential(flag) → pass`

测试逐条覆盖，并额外锁了「同时有矛盾和 R3 时报 C1」——归因不能串。

### 2.3 三段式：模型只跑一次，阈值离线扫

```
--stage raw    跑模型，落原始结果（tune 121 次；留存集 83 次，只一次）
--stage sweep  读原始结果扫 8 种 policy，0 次模型调用（实测 4.9s，无嵌入加载）
--stage final  冻结 policy，生成报告
```

`decide()` 是纯函数，所以扫阈值不花钱 —— 这是今天最省成本的架构决定。

### 2.4 纪律写进代码

- **字段白名单**：只投影 `cid/kp_id/origin/correction/type/origin_type/is_correct`，
  并断言投影后不含 `correct_answer` 等标注字段（防开卷考试）；
- **留存集 guard**：raw 已存在且没 `--force` → 直接 `SystemExit`。实测触发：
  `拒绝：prereview_heldout_b44d9fb4.jsonl 已存在。留存集只允许评估一次…`；
  `--force` 会在报告 §5 追加一行留痕；
- **分母为 0 不报百分比**：写「0/0，不适用」；其余每个百分比都带 `k/n` 与 Wilson 95% 区间。

## 3. 验收结果

### 3.1 调参集扫描（8 种 policy，0 次模型调用）

| policy 关键项 | 答错类拦截 | 答错类 block | 答错类误拦 | 缺口类拦截 | PPV@20% | PPV@20%（只算 block） |
|---|---|---|---|---|---|---|
| **默认**（min=1, potential→flag） | 53/57 = 93.0% | 53/57 | 4/19 = 21.1% | 2/32 = 6.2% | 49.7% | 49.7% |
| min_contradictions=2 | 53/57 = 93.0% | 5/57 = 8.8% | 4/19 | 2/32 | 49.7% | **100.0%** |
| block_on_conflict=false | 93.0% | 0/57 | 4/19 | 2/32 | 49.7% | — |

结论：调参集上 `potential_to` / `integrity_failure_to` / `repeat_to_block` **都不影响结果**
（因为 potential、R1、R3 在调参集上一次都没触发）。唯一有区分度的是「矛盾数门槛」：
放到 2 可以把 block 从 93% 压到 8.8%，换来 block 精确率 100%，代价是其余 84% 全进人工队列。

### 3.2 留存集（83 条，**只跑这一次**，policy = 默认）

| 子集 | n | block | flag | pass | failed | 拦截率 |
|---|---|---|---|---|---|---|
| 答错类·错误纠正 | 39 | 36 | 0 | 3 | 0 | **36/39 = 92.3%（95%CI 80%–97%）** |
| 答错类·正确纠正 | 13 | 3 | 0 | 10 | 0 | 3/13 = 23.1%（95%CI 8%–50%） |
| 缺口类·错误纠正 | 22 | 0 | 0 | 22 | 0 | 0/22（不适用，预期 ≈0 ✔） |
| 缺口类·正确纠正 | 9 | 0 | 0 | 9 | 0 | 0/9（不适用，预期 ≈0 ✔） |

- **误拦按来源拆开**：`answerable` **0/10 = 0%**；`outdated` **3/3 = 100%**；`gap` 0/9。
  → 误拦的 23.1% 全部来自**过时类**，正是 ADR 0009 §4.1 预告的设计取舍，不是新问题。
- 全部错误纠正的**回灌率（C-auto 口径）** 25/61 = 41.0%（95%CI 30%–54%）——
  其中缺口类 22 条全部放行，这就是「自动化边界」的量化。
- 折算 20% 注入的 **PPV 52.0%**（数据集内错误率 73.5% 时是 52.0% 之外的另一个数，见报告）。
- 逐规则触发：`{"N0": 44, "C1": 39}` —— 44 条因「无相关文档」直接 pass，39 条按 C1 拦截；
  **R1 / R2 / R3 一次都没触发**。

## 4. 冻结的策略与理由

选了**默认策略**（用户 Day 23 拍板「按现状直接映射、不加新阈值」）：
`conflict→block`、`potential→flag`、`integrity/repeat→block`（R1 归 failed）、`failed→failed`。

不选 `min_contradictions=2`：它虽然把 block 精确率抬到 100%，但会把 84% 的拦截从「自动 block」
挪到「人工 flag」——在 Day 31 的 C-auto 组里等于把自动拦截关掉，与「防污染可量化」的目标相反。
这条权衡写进报告，面试被问「为什么不设更高门槛」时可直接回答。

## 5. 自查（外部评审给的 7 问，逐条答）

| # | 问题 | 结果 |
|---|---|---|
| 1 | `decide()` 是不是纯函数？有没有偷偷调 LLM 或写库？ | 是。测试 `test_decide_module_has_no_llm_or_db_imports` 扫源码，禁 `app.llm/app.db/langchain/requests/sqlalchemy` |
| 2 | `failed` 会不会被吞成 pass / flag？ | 不会。优先级第 1/2 条就是「没跑或 failed → failed」，有 2 个测试锁住 |
| 3 | 优先级顺序对吗？ | failed → 无文档 → R1 → C1 → R3 → potential → pass，逐条测试 |
| 4 | `--stage sweep` 真的 0 次模型调用？ | 是。只读 raw jsonl；实测 4.9s，日志里没有嵌入模型加载行 |
| 5 | 字段白名单是否排除了标注字段？ | 是。`load_records()` 做白名单投影 + 断言；改动只能显式加字段 |
| 6 | 留存集有 guard 吗？`--force` 留痕吗？ | 有，实测被拒绝；`--force` 会在报告 §5 写一行（时间 + policy 哈希） |
| 7 | 每个百分比都带 n 与 Wilson 区间？分母 0 标「不适用」？ | 是。`pct()` 统一处理；heldout 表里缺口类两格都是「不适用」 |

## 6. 已知局限（写进报告）

1. 误拦 23.1% 全部来自过时类（3/3），根因是「v2 正确值 vs 入库 v1」——设计取舍，Day 24 起单列；
2. 缺口类几乎全靠人工（22 条错误纠正全部放行），这是自动化的真实边界；
3. 留存集 `答错类·正确纠正` 只有 13 条，误拦率区间宽到 8%–50%，只能作方向参考；
4. 真实拦截能力全部来自 ① 冲突检测；②③ 只做记录与排序（逐规则计数可查）。

## 7. 明天第一件事（Day 25 · 预审接入 + M4 验收）

- 用 `decide()` 替换图 2 里的 `auto_pre_review` 占位节点，写 `pre_review_status/reason`
  （`failed` 走 `to_db_fields()` 的 NULL + 前缀）；
- 审核台：`block` 默认隐藏（可展开恢复）、`flag` 标红并显示 `contradicting` 的原文与理由；
- 打 tag `m4-prereview`；验收：提交一条答错类错误纠正，审核台显示 block 并附矛盾原文。
