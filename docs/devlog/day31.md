# Day 31 · 实验框架（2026-12-04）

> 目标（计划 Day 31）：一份配置就能跑任意一组实验，结果可复现。
> 验收：先用 10 道题跑通 A 和 D 两组，结果写出到 `experiments/results/`。
> 本篇 §1–§2 是动手前的口径，§3 之后是执行与结果。

---

## 1. 现状核对（动手前）

| 项 | 实际情况 |
|---|---|
| 判分口径 | 只在 `experiments/eval_baseline.py`（Day 9）里，函数是模块级私有的 |
| 问题集 | `learn.jsonl` 40 题（15 可答 / 15 缺口 / 5 过时 / 5 无答案）、`test.jsonl` 40 题（32 同知识点换问法 + 8 新知识点） |
| 纠正数据集 | `data/corrections/labeled.jsonl` 204 条 / 59 知识点，覆盖 39 道学习集题（`S-*` 是为 spare 知识点自补的问法） |
| 回灌 | `process_pending_tasks()` 需在**同一个进程**里跑（Chroma HNSW 是进程内缓存，ADR 0012） |
| 现有脚本 | `check_m5_loop.py` 已经把「纠正 → 预审 → approve → 回灌」的进程内调用写通了，可直接照抄调用方式 |
| 依赖 | `pyyaml` 6.0.3 已随 langchain 装上，但 pyproject 里没有直接声明 → 本次补上（`uv add pyyaml`，锁文件只多两行） |

---

## 2. 四个口径（动手前定）

### 2.1 一组一进程，父进程只传环境变量

`get_engine()` / `get_vector_store()` 是进程内单例，存储位置在 import 时就定型（Day 8.7 的已知行为）。
同一个进程里换组只会继续读写上一个库，而且**不会报错**。所以：

- 父进程（`run.py` 无 `--child`）只负责：拼子进程命令、注入 `DATABASE_URL` / `CHROMA_PATH` /
  `UPLOAD_DIR` / `EVOKB_EXP_*`、串行跑、收集退出码。
- 子进程做真正的活：`alembic upgrade head` → 入库 9 份 v1 → 学 → 灌 → 评。
- `guard_run_dir()` 启动即断言「库和向量库都在本次 run 目录里」，不在就退出（不是打印警告）。

### 2.2 注入清单改成「按类型分层」，不是纯 20% 比例

计划原文是「错误纠正比例 20%」。按 Day 9 实测，学习集 40 题里只有 22 题答不好
（15 缺口 + 5 无答案 + 1 可答误判 + 1 partial），20% 约 4 条，其中**答错类几乎为 0**——
而答错类正是「冲突检测能拦住」的那一类，没有它，C-auto vs D 的错误回灌率就没有可比性。

所以改成：**答错类 3 条 + 缺口类 2 条（≈5/27 ≈ 19%）**，由 seed 抽定；被抽中的题
**不论系统答得好不好都提交**（模拟「用户自信但记错了」，`gap_id` 可为空，§6.2 允许）。
其余题仍按「答不好才提交正确纠正」。

这条改动需要同步设计文档 §4.2 那句「Day 31 的模拟用户只在答不好时提交纠正」——已改。

### 2.3 判分口径搬到 `experiments/judging.py`，版本哈希必须不变

五组要用同一把尺子。判分提示词 / 题型规则 / 版本哈希 / 统计函数整体搬过去，
`eval_baseline.py` 改成 import。**守卫**：`tests/test_experiment_plan.py` 断言
`JUDGE_VERSION == "judge-v1:7b2ef583"`（Day 9 结果文件里记录的值）——以后谁改了提示词，测试立刻红。

### 2.4 回灌在学习阶段结束、同一进程内跑

不引入独立的 worker 进程：`--phase all` 的顺序是 `setup → learn → inject → eval`，
`inject` 就是 `process_pending_tasks()`。C 组要人工审，所以 `--phase all` 对 C 只跑
`setup + learn`，然后把待审候选写进 `review_queue.json`；人审完再用
`--phase inject,eval --no-clean` 续跑（新进程能读到磁盘上的经验集合）。

---

## 3. 交付物

| 文件 | 内容 |
|---|---|
| `experiments/run.py` | 五组实验入口：子进程隔离、四个 phase、用量统计、结果落盘 |
| `experiments/plan.py` | 注入清单 + 提问顺序（纯函数：seed 决定顺序/目标/错误版本） |
| `experiments/groups.py` | 五组配置加载与「这条候选怎么办」（approve / reject / hold / skip） |
| `experiments/configs/groups.yaml` | 五组行为 + 注入参数 + B 组补文档参数 |
| `experiments/judging.py` | 判分口径（从 Day 9 提取，版本哈希不变） |
| `app/llm/client.py` | 新增用量钩子：`register_usage_handler()`，`get_llm()` 统一挂 callback |
| `experiments/verify_day31_mutations.py` | 7 条变异验证 |
| `tests/test_experiment_{plan,groups,runner}.py` | 37 个用例 |

结果文件命名：`exp_<组>_s<seed>[_limitN]_run.json`（学习+回灌+用量）与
`exp_<组>_s<seed>[_limitN]_eval_<split>.json`（评估）。测试集结果文件存在时拒绝覆盖。

> Day 31 当天这批冒烟结果仍叫 `day31_*`（历史记录不改）；Day 32 起统一用 `exp_` 前缀——
> 用「天」命名会让同一组同一 seed 的不同批次互相覆盖。

---

## 4. 执行记录

### 4.1 命令

```powershell
$env:HF_HUB_OFFLINE="1"; $env:TRANSFORMERS_OFFLINE="1"
uv run python experiments/run.py --groups A,D,C-auto --seeds 42 --limit 10 --split learn
uv run python experiments/run.py --groups C --seeds 42 --limit 3 --split learn --phase setup,learn
uv run python experiments/run.py --groups C --seeds 42 --limit 3 --split learn --phase inject,eval --no-clean
```

### 4.2 冒烟结果（seed=42，学习集前 10 题，同一份注入清单）

注入清单（seed 决定）：答错类目标 `L-A-10-e3` / `L-A-04-e2` / `L-A-11-e1`，
缺口类目标 `L-N-02-e2` / `L-G-11-e2`；另有 1 道答不好的题 `L-G-10` 提交**正确**纠正。

| 组 | 纠正 | 预审结果 | 进库（verified / 灌入） | 测试题（同 10 题）答对 | 可答类 |
|---|---|---|---|---|---|
| A | 不处理 | — | 0 | **8/10 = 80%** | 5/5 |
| D | 全部通过 | block 3 / pass 3（不看） | 正确 1 · **错误 5** / 6 | **3/10 = 30%** | 2/5 |
| C-auto | 只放行 pass | block 3 → hold；pass 3 → 通过 | 正确 1 · **错误 2** / 3 | **5/10 = 50%** | 4/5 |

三条具体的账（都能在结果文件里逐条对上）：

1. **答错类（`wrong` 型）3 条全部 `block`**：`L-A-10-e3`、`L-A-04-e2`、`L-A-11-e1`。
   C-auto 因此一条都没放进去；D 组照单全收 → 可答类从 5/5 掉到 2/5。
2. **缺口类（`missing` 型）2 条全部 `pass`**：`L-N-02-e2`、`L-G-11-e2`（文档里没有这条规定，
   冲突检测无从对照）。这就是 §7.4 写的「自动化边界」，C-auto 也拦不住。
3. 题 `L-G-11`（缺口题）在 C-auto / D 的评估里都被判**答错**：它本来应该答「资料中没有」，
   注入的编造经验让它答出了具体数字——错误知识污染的直观证据。

C 组（3 题冒烟，`--phase setup,learn`）：3 条候选全部 `block` → 全部 hold 待人工审，
`review_queue.json` 记了待审条目；续跑 `inject,eval` 时没有已批准的候选 → 不回灌，
3/3 全对。**这是框架自检，不是 C 组结论**（Day 33 才真人工审）。

### 4.3 用量（首次跑，含缓存命中导致的少计）

| 组 | 学习 | 回灌 | 评估 | 合计 |
|---|---|---|---|---|
| A | 10 次调用 | 0 | 20 次（10 问 + 10 判） | 30 次 |
| D | 30 次 / 11,348 + 2,204 token | 3 次 / 2,765 + 136 | 20 次 / 7,239 + 546 | 53 次 / 21,352 + 2,886 |
| C-auto | 25 次 / 11,349 + 2,201 | 3 次 / 2,775 + 128 | 20 次 / 4,595 + 205 | 48 次 / 18,719 + 2,534 |

⚠ 缓存命中时 `on_llm_end` 拿不到 `token_usage`（缓存只存文本），所以 token 会少计；
调用次数仍然准。Day 32 报成本时以「首次跑」的数字为准，并写明这一点。

按 10 题 45–50 次调用外推：Day 32 的 12 次全量（40 题）+ C 组 1 次 ≈ 2000–2500 次调用，
与计划 §7 的 3100 次估算同量级；单次全量约 3–5 分钟（含 20 秒入库）。

---

## 5. 测试

- 全量：**742 passed**（Day 30 基线 706 + 36 新增）；`ruff check .` 干净。
- 变异验证：`experiments/verify_day31_mutations.py` → **7/7 捕获**：

| 变异 | 被哪条测试抓住 |
|---|---|
| 分层失效（所有题都当答错类） | `test_targets_are_stratified_and_two_sided` |
| 提问顺序不受 seed 控制 | `test_order_depends_on_seed` |
| C-auto 在 flag 时也放行 | `test_c_auto_only_injects_pass[flag]` |
| D 组偷看预审（block 不通过） | `test_group_d_approves_even_blocked` |
| 答对了也提交纠正 | `test_choose_correction_follows_status` |
| 子进程漏掉向量库隔离 | `test_child_env_points_every_store_into_run_dir` |
| 路径守卫失效 | `test_guard_checks_database_path_separately` |

（`experiments/run.py` 里两次「静默失效」的 bug 见 §6，它们是变异测试覆盖不到的地方：
一个是落盘顺序，一个是文件命名——都靠真跑一遍才暴露。）

---

## 6. 踩到的坑（都是「跑得完、结果错」型）

1. **`payload` 被覆盖，meta 消失**：`phase_learn` 从文件重读 payload，而 meta / plan 只写在内存里
   → 收尾 `payload["meta"]["updated_at"]` 直接 KeyError。修法：dispatch 前先 `save_json`。
2. **用量被下一段吃掉**：同理，`learn` 的用量写在内存里，`phase_inject` 重读文件后丢了。
   修法：每段结束立刻落盘；`total` 改成按段累加（C 组分两条命令跑，取进程快照会把前一段抹掉）。
3. **`--limit` 的评估跑错题**：评估原先是 `learn.jsonl[:N]`（前 10 行 = 10 道可答题），
   而学习阶段跑的是 seed 打乱后的 10 题 → 80% 这个数字当时毫无意义。修法：learn split + limit 时，
   评估按 `plan["order"]` 取题。
4. **重跑变成空跑**：重建库但留着上一轮的 `results`，`cursor` 还是 10 → 第二轮「0 题、0 条纠正」，
   数字漂亮但什么都没做。修法：`setup`（非 `--no-clean`）时删掉旧结果文件；
   结果文件名带上 `_limitN`，冒烟结果不再覆盖全量结果。

---

## 7. 遗留

1. **`config_version` 只哈希 yaml**，不包含检索实现的版本（`RULE_VERSION`）。评估结果文件里
   两者都记了，够用；但若有人改了 yaml 之外的默认值（如 `experience_weight`），只能靠人看。
2. **B 组没有接口级验证**：本次只跑了 A / D / C-auto / C，B 组（每 10 轮补 3 份留出文档）
   框架已实现但没跑。Day 32 会跑，届时再验「补文档确实让缺口类可答」。
3. **C 组人工审核**只能靠审核台手动点（Day 33）。`review_queue.json` 只是给操作者的清单，
   不是断点续跑机制——真正的状态在库里（候选 candidate / 收到 approve 后 verified）。
4. **`oracle` 审核策略**（知道标签的「人工」）只用于框架自检，`review_action` 的 docstring 里
   已标注「不能当实验结论」；Day 33 若时间不够可以拿它跑一版对照，但必须在报告里注明。
5. **test 集一次都没跑**（守住了 Day 9 定的硬栅栏）：Day 31 的冒烟全用 learn split。

---

## 8. 明天（Day 32）

- `--groups A,B,D,C-auto --seeds 42,43,44` 全量跑 40 题；预期 13 分钟/组 × 12 ≈ 1.5–2 小时（含缓存）。
- 汇总脚本（新增）：把 `day31_*_run.json` + `day31_*_eval_test.json` 读成一张表，
  报「答对率 / 拒答分布 / 错误知识回灌数 / 覆盖增长」，并按 `variant`（同知识点换问法 / 新知识点）分列。
- 验收要点：**D 组错误回灌数 > 0**（框架里已有 `injection.verified_wrong` / `wrong_injected` 字段），
  且测试集上 C-auto 的错误回灌数应低于 D（缺口类拦不住是预期，别拿它当失败）。
