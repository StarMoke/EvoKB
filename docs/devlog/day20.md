# Day 20 · M3 验收 + 缓冲（2026-11-20）

> 缓冲日：不开新功能。做三件事——**逐条验收 M3**、**清小债**、**补文档与 ADR**，最后打 tag `m3-review`。

---

## 1. 产出

| 文件 | 说明 |
|---|---|
| `docs/adr/0008-流程用LangGraph生命周期用数据库.md` | 新建（编号避让，见 §2） |
| `docs/adr/README.md` | 修正：补上漏列的 `0004-混合检索`，新增 `0008`，删掉过期的「0004 计划 Day 20 写」 |
| `scripts/smoke_review_llm.py` | 新建：真实 LLM + 真实嵌入的端到端冒烟（conflict / update / new） |
| `scripts/seed_demo.py` | 新建：给审核台 UI 造演示数据（直接插库，不花额度），支持 `--clean` |
| 设计文档 | 升 **v1.3**：§5 evidence 补 `submitted_by` / `compare`；§12 加 v1.3 行；§10.1 进度更新 |
| 计划文档 | §1.3 进度表从「停在 Day 8」补到 Day 20；Day 20 一节的 ADR 文件名改为 0008 |
| `docs/devlog/day20.md` | 本文件 |

**无代码变更**（除两个新脚本）；`ruff` / `pytest` 基线不变。

---

## 2. ADR 编号冲突（Claude 指出，确认属实）

计划文档写的是 `0004-流程用LangGraph生命周期用数据库.md`，但：

| 编号 | 实际占用 |
|---|---|
| 0001 | 技术选型验证 |
| 0002 | 结构切分与 chunk 标识 |
| 0003 | confidence 与缺口判定 |
| **0004** | **混合检索**（Day 10，计划里这一份根本不存在） |
| 0007 | 嵌入模型选型 |
| 0005 / 0006 | 计划留给 Day 26 / Day 29 |

→ 新 ADR 用 **`0008`**。三处同步改完：`docs/adr/README.md`、计划文档 Day 20 一节、设计文档 §12（v1.3 行）。

**顺带修掉一个既有疏漏**：`docs/adr/README.md` 之前**完全没列** `0004-混合检索.md`，
却把 0004 标成「流程用 LangGraph，计划 Day 20 写」——按 README 索引去找会找不到文件。

---

## 3. 验收结果（设计文档 §10.1）

### 3.1 M3 范围：第 2、3 条 + 第 5 条的人工确认部分

| §10.1 条目 | 验收方式 | 结果 |
|---|---|---|
| **第 2 条**：答不上/答错 → 记录缺口并去重聚类 | `scripts/check_gaps_api.py`（20 问题跑图 1 → 聚合） | ✅ 8 簇与 gold 全对齐，count 正确 |
| **第 3 条**：纠正 → 提取候选（比对 new/update/conflict） | `scripts/smoke_review_llm.py`（**真实 LLM + 真实嵌入**） | ✅ 见 §3.2 |
| **第 5 条**：人工确认（唯一通道）→ Verified | `scripts/check_review.py` + `tests/test_review_api.py` | ✅ 5 通过 + 3 驳回 = 8 条日志；`verified_by` / `reject_reason` 齐备 |
| 第 5 条的**回灌部分** | — | ⏳ Day 26 |
| 第 4 条（自动预审） | — | ⏳ Day 22–25 |
| 第 6 条（新文档三件事） | — | ⏳ Day 28–29 |
| 第 7 条（README / 演示） | — | ⏳ Day 35 |
| 第 8 条（五组实验） | — | ⏳ Day 31–34 |

### 3.2 真实 LLM 冒烟（Day 15 的比对第一次用真实数据跑）

`scripts/smoke_review_llm.py`，独立临时库，全部走真实 HTTP 接口：

```
[PASS] A 首次创建（库里无 verified）: new
     A 已通过 → verified
[PASS] B 600 vs A 500 → relation: conflict（similarity=0.9903）
[PASS] B 的 target 指向 A
[PASS] B 的比对结果里含 conflict: True
[PASS] C 500+发票 → relation: update（similarity=0.9622）
[PASS] C 的 target 指向 A
     D 已通过 → verified
[PASS] E 硕士 200 vs D 本科 150 → relation: new（similarity=0.966）
[PASS] B 列上的 relation: conflict / target_experience_id 指向 A
[PASS] E 列上的 target_experience_id（new 不该指向旧经验）: None
[PASS] B 的 evidence.compare 有 matches: True
✓ 冒烟通过
```

**E 那条是本日最有价值的证据**：相似度 **0.966**，如果只比 `content`（不看 `scope`）必然判成 conflict；
实际判成 `new`，说明 Day 15 的 `experience_text(title, scope, content)` 设计真的在起作用。

### 3.3 UI 手动走查（Claude 无法替我们验证的部分）

`scripts/seed_demo.py` 造 5 条演示数据（1 verified + 4 种形态候选），浏览器实际操作：

| # | 检查项 | 结果 |
|---|---|---|
| 1 | 默认列表不显示 `block`；勾选后才出现 | ✅ |
| 2 | `relation=conflict` 标红 + 旧经验并排且默认展开（500 vs 600，相似度 0.98） | ✅ |
| 3 | `relation=None` 显示「❓ 待人工判断（未完成比对）」而非空白 | ✅ |
| 4 | 按钮守卫：未勾确认时「通过」禁用；驳回不填原因被拦；清空审核人后禁用 | ✅ |
| 5 | 实际点一次通过 | **未执行**（走查结束时 `status_changes` 仍为 0） |

**第 5 项的处理**：页面上的「点通过 → 落库 → 刷新」已由三层覆盖——
`tests/test_ui_review_page.py`（AppTest 断言调用参数）、`tests/test_review_api.py`
（alice 通过 / bob 驳回，**两个不同 operator**）、`scripts/check_review.py`（8 条日志端到端）。
所以这里记录为「由自动化覆盖，手工未重复」，不是遗漏。

### 3.4 缓冲日全量检查

| 命令 | 结果 |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run pytest -q` | **504 passed** |
| `uv run python scripts/check_manifest.py` | ✓ MANIFEST 与语料完全一致（含 P3–P5 年薪 = 月薪×15 校验） |
| `uv run python scripts/check_gaps_api.py` | ✓ 8 簇全对齐 |
| `uv run python scripts/check_review.py` | ✓ 5 通过 + 3 驳回 = 8 条日志 |

---

## 4. 小债清理

| 项 | 状态 |
|---|---|
| `candidate_graph.py` 注释里的字面转义 `\u91cc` | ✅ Day 18 已改 |
| `TITLE_MAX` 是否在多处重复定义 | ✅ 只在 `candidate_graph.py` 一处（`correct.py` 重写后已无残留） |
| `lifecycle.py` 注明「`db.rollback()` 会回滚调用方整个事务」 | ✅ Day 17 已补 |
| ADR README 漏列 0004 / 编号冲突 | ✅ 本日修正 |

---

## 5. 已知限制（本日汇总，供后面几天参考）

| 项 | 说明 | 计划处理 |
|---|---|---|
| **新旧经验可能同时 `verified`** | `relation=update` 的候选通过后，旧经验仍是 `verified`（废弃在回灌时做）。比对时两条都会被检索到，可能给出矛盾上下文 | Day 26 |
| **manual 经验永远进不了「待复核」** | manual 的 `related_chunks` 恒为空；Day 29 的过时判断只靠 `related_chunks` 命中，因此管理员补充的经验不会因文档更新被标 `needs_review` | 设计限制，MVP 不覆盖（需管理员手选关联片段） |
| **manual 无去重** | 管理员连续提交相同内容会各存一条候选（部分唯一索引只覆盖 `source='correction'`）；已用测试钉住当前行为 | 未排期 |
| **`wrong_answer` 缺口未接入** | 用户纠正一条被判 `full` 的回答时不写缺口；`resolved` 判据必须单独设计，否则会误关 | **Day 26**（注意别复用「答上了」） |
| `transition(commit=False)` 失败会回滚调用方事务 | Day 26「approve + 写 injection_tasks」正好需要整体成败一致 | 已注明 |
| 图 2 的 session 在 LLM 调用期间被持有 | SQLite 单机无压力 | Day 28 |
| 列表排序在 Python | 候选量大后改 SQL `ORDER BY CASE` | 未排期 |

---

## 6. 评审后修订（Claude 对 ADR 的 5 条意见）

| # | 意见 | 处理 |
|---|---|---|
| 1 | 证据表里「5 条变异」「17 条」「10 条」是 devlog 转述，需抽核 | ✅ 今日实测：`test_lifecycle.py` **39**、`test_candidate_graph.py` **17**、`test_e2e_review.py` **10**；并**重跑状态机 5 条变异 → 5/5 仍全部被捕获**。已在 ADR 表下标明 |
| 2 | 「重跑不会产生重复候选」只对 correction 成立 | ✅ 已加限定：部分唯一索引仅覆盖 `source='correction'`；**manual 的 `qa_record_id` 为 NULL、不在索引内，重跑会重复**。取舍表也补了一行 |
| 3 | `spike_langgraph.py` 不能证明「无 checkpointer」 | ✅ 改为引用 `candidate_graph.py` 末尾的 `return graph.compile()`，并注明 spike 只验证「最小图能跑」 |
| 4 | `lifecycle.py` 的 commit=False 回滚注释是否真在 | ✅ 已核：`lifecycle.py:162`「注意：这里是 `db.rollback()`，会回滚**调用方的整个事务**」 |
| 5 | ADR 日期 2026-11-20 与「今天 11-19」不一致 | 机器日期实测为 **2026-11-20**，ADR 日期正确，不改 |

---

## 7. 明天第一件事（Day 21）

- **先读 `data/questions/README.md`**（计划 Day 21 一开头就写了这条注意事项）。
  重点看 **§3 排除清单** 里的 6 个「口径重叠」知识点：造错误纠正时把它们捡回来，
  会让「答错类 / 缺口类」的边界变得有争议，Day 24 的指标就不可信了。
- 产出 `data/corrections/labeled.jsonl`：每题一条正确纠正 + **2–3 个逼真错误版本**；
  标 `is_correct` / `type`（答错类 / 缺口类）/ `kp_id`；按 kp_id 6:4 划分调参集与留存集。
- 验收：留存集中答错类、缺口类错误纠正各 ≥ 15 条，正确纠正 ≥ 20 条；
  调参集与留存集知识点无交集（脚本检查）。
