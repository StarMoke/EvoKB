# Day 22 · 冲突检测（2026-11-24）

> 目标：判断「候选说法与知识库文档矛盾吗」，输出 `conflict / potential / none / failed`，
> 为 Day 25 接进图 2 的 `auto_pre_review` 做准备。

---

## 1. 产出

| 文件 | 说明 |
|---|---|
| `app/prereview/conflict.py` | **新建**，428 行：`ChunkVerdict` / `ConflictVerdict` / `ConflictResult`、`judge_chunks`、`normalize_verdicts`、`aggregate`、`detect_conflict`、`retrieve_chunks` |
| `tests/test_conflict.py` | **新建**，28 个测试（全 mock，不联网不连库） |
| `experiments/eval_conflict.py` | **新建**，调参集验收脚本（写死只允许 `--split tune`） |
| `docs/adr/0009-冲突检测只用事实判断.md` | **新建**，七条决定 + 实测分布 + 已知会错的三类 |
| `app/config.py` | 新增 `conflict_top_k=5`、`conflict_max_chunks=8` |
| `experiments/results/conflict_tune.jsonl` | 121 条逐条结果（含引用原文与理由） |

**没碰**：不写库、不接图 2、不做 evidence / RAGAS（Day 23）、`heldout` 与 `test.jsonl` 一律未打开
（`eval_conflict.py` 里传 `--split heldout` 直接抛错）。

## 2. 验收结果（调参集 121 条，`conflict-v1:b44d9fb4`）

| 子集 | 条数 | conflict | potential | none | failed | same_item 比例 |
|---|---|---|---|---|---|---|
| 答错类 + 错误纠正 | 57 | **53（93%）** | 0 | 4 | 0 | 0.26 |
| 答错类 + 正确纠正 | 19 | **4（21%）** | 0 | 15 | 0 | 0.24 |
| 缺口类 + 错误纠正 | 32 | 0 | 0 | 32 | 0 | 0.02 |
| 缺口类 + 正确纠正 | 13 | 0 | 1 | 12 | 0 | 0.03 |

按 `origin_type` 拆开看误拦，结论比总数更干净：

- `answerable` 正确纠正 **13/13 = 0% 被判矛盾**（误拦底噪为零）；
- `outdated` 正确纠正 **4/6 被判矛盾** —— 计划 Day 22 预告的已知取舍（v2 正确值 vs 入库 v1）。

### 2.1 人工抽查（我代做，10 条）

| 组 | 条数 | 结论 |
|---|---|---|
| 误拦：正确纠正被判矛盾 | 4 | **4/4 成立**，引用全是 v1 旧值；用户已确认按设计取舍处理、Day 24 单列 |
| 漏拦：错误纠正判 none | 4 | 真漏 2 条（条件/义务差异）；另 2 条判 none 是**对的**（正好等于 v1 旧值） |
| 命中：错误纠正判矛盾 | 4 | 结论 4/4 对；其中 2 条引用了不相干条款（已修，见 §3.5） |

**用户已拍板**：① 过时类误拦按设计取舍、Day 24 单列；② **不**把「触发条件不同也算矛盾」写进 prompt
（代价：条件差异类错误仍会漏拦，拦截率 93% 是现有口径下的上界）。

## 3. 遇到的问题与解决

### 3.1 `same_item` 判据场景错配（外部评审核出，影响最大）

第一版照抄 Day 15 的「总表 vs 其中一格算不是同一件事」。但 Day 15 比的是「经验 vs 经验」，
冲突检测里候选**经常就是表格里的一格**（「员工级一线城市 600 元/晚」vs 表格 500）。
按老判据 → 表格算「总表」→ `same_item=false` → 放行，等于把答错类的主要拦截目标系统放走。

改成「先定位再比」：按候选的主体 + 适用条件在段落里找到对应那一行/那一档再比；
能定位到 → `same_item=true`，**段落比候选宽不算问题**；只有段落没覆盖候选所问的主体/属性/条件时才是 false。

### 3.2 单位换算的例子本身是错的

第一版 prompt 写「240 元/月 与 30 元/天 可以换算，不算矛盾」。这俩不是换算关系
（30×8≈240，靠的是「费率 + 封顶」），模型照这个学会把「费率 vs 上限」当唯一范式。
改成四条量纲规则（费率+上限 / 片段内可换算 / 边界值 / 无法换算判不确定），
并加反向约束「不确定不是回避手段」。

### 3.3 `potential` 虚高：小样跑出来的真 bug

`--limit 6` 一跑就发现：**正确的纠正被判 potential**。原因是 `aggregate` 把
`same_item=false` 且 `relation=不确定` 的段落也算进 potential —— 无关段落越多、flag 越多，
误拦率会虚高。改成只统计「同一事项但不确定」+ 降级/缺段，并补回归测试
（`test_unsure_on_irrelevant_chunk_does_not_raise_potential`）。
修完 `--limit 6` 变成：错误纠正 4/4 conflict、正确纠正 0/2 conflict。

> 这条是「先小样后全量」的价值：121 条跑完才发现的话，要重跑一遍才知道是自己判据的锅。

### 3.4 测试假对象要满足 LCEL

实现用 `prompt | llm.with_structured_output(...)`，假 LLM 必须返回 `Runnable`。
第一版返回普通对象，13 个测试全红（`TypeError: Expected a Runnable`）。
改成 `RunnableLambda(self._run)` 后通过 —— 这也是「假对象要贴近真接口」的一例。

### 3.5 抽查逼出的缺陷：拿「长得像」的别家条款硬套

抽查的 4 条命中里，2 条引用错了原文：`L-A-15-e3`（采购付款）引用 `FIN-001 §3.4` 的报销付款时限；
`S-O-01-e2`（办公用品审批）引用 `FIN-002 §2.1` 的采购审批表。
根因：检索并集会带进别的制度的相似条款，模型拿「最像的那条」硬套。

修法（不动用户否掉的那条）：prompt 加两条约束——**reason 只能依据该段自己的原文**、
**前提不同的相似条款不是同一事项**（例：正常晋升 vs 破格晋升、年终奖 vs 年薪构成、报销付款 vs 采购付款）。
回归结果：跨文档引用消失；顺带清掉了缺口类两条「定位错行」误判（`S-G-01-c`、`L-G-07-c`），
缺口类正确纠正误拦 2→0。残留一条 `S-O-01-e2` 多引采购审批表，但结论正确，只影响审核台展示。

**prompt 版本迭代留痕**（`CONFLICT_VERSION` 自动区分）：
`0da6f4e5`（初次定稿）→ `a894209b`（加 reason/跨制度约束）→ `b44d9fb4`（加前提区分，**最终版**）。
所有调参都在 `split=tune` 上做，留存集 83 条至今未跑。

## 4. 决策（见 ADR 0009）

- 模型只答 `same_item` + `content_relation`，三分类由代码推导；**不复用** `compare.ContentVerdict`（两套 schema）。
- 一次调用判全部段落，上限 8 段（`conflict_max_chunks`）。
- `quote` 硬约束 + 子串校验降级；不设长度下限（8 字短语就是最好证据），超过 120 字记 warning。
- 检索并集 + **按 chunk_id 稳定排序**（段序变了 prompt 就变，SQLite 缓存全穿透，调参白烧钱）。
- `failed` 绝不退化成 `none`；空检索的 `none` 用 `reason` 与「有段落但都无关」区分。

## 5. 已知会「错」的地方（Day 24 要单列）

1. 过时类的**正确**纠正被判矛盾（实测 4 条，全部落在 `outdated`）—— 设计如此，用户已确认按取舍处理；
2. 过时类的**错误**纠正被判一致而漏拦（错误版本常正好是 v1 旧值）—— 同上；
3. 缺口类基本拦不住（32 条错误纠正全部 none），符合设计预期；
4. **条件差异类错误仍会漏拦**（实测 2 条）—— 用户决定不为此收紧 prompt，
   否则「含早中晚三餐 vs 只含午晚」这类包含关系会被判矛盾，误拦会涨；
5. 残留展示噪声：`S-O-01-e2` 多引一条采购审批表（结论仍对，只影响审核台）；
6. 口径重叠的 spare 知识点（年薪 ×15）早期出过误判，已由「前提不同」约束压住，同类风险仍在。

## 6. 变异检查 6/6 全部捕获

| 变异 | 被哪条测试捕获 |
|---|---|
| 任一段矛盾 → 全段矛盾才算 | `test_any_contradiction_is_conflict` |
| `failed` → `none` | `test_llm_always_fails_returns_failed_not_none` |
| 去掉 quote 子串校验 | `test_quote_not_in_chunk_degrades_to_potential`、`test_normalize_does_not_mutate_input_verdicts` |
| 去掉稳定排序 | `test_retrieve_merges_dedupes_and_sorts_by_chunk_id`、端到端 |
| `same_item` 判断失效 | `test_same_item_false_with_contradiction_is_treated_as_irrelevant` |
| 去掉重试（只调 1 次） | `test_llm_always_fails_returns_failed_not_none`、`test_llm_fails_once_then_succeeds` |

`uv run pytest -q` → **553 passed**；`uv run ruff check .` → All checks passed。

## 7. 明天第一件事（Day 23 · 证据核对 + RAGAS 打分）

- `app/prereview/evidence.py`：规则核对（纠正内容与原问题是否针对同一事项、`related_chunks` 是否真实存在），
  不调 LLM；目标：识别出 5 条刻意构造的「答非所问」纠正。
- `app/prereview/scoring.py`：RAGAS 的 faithfulness / answer_relevancy 作为**排序分**写入 `evaluations`，
  **不参与 block 判断**（§4.4）。按 ADR 0001 的配置接 DeepSeek：`llm_factory(mode=instructor.Mode.TOOLS)`、
  `AnswerRelevancy(strictness=3)`、嵌入用 `ragas.embeddings.HuggingFaceEmbeddings`（会再加载一份 bge）。
- 提醒：`judge_chunks` 的 `ConflictResult.verdicts` 里已有 `degraded` / `warnings`，Day 25 审核台可直接用。
