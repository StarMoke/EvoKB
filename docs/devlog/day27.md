# Day 27 · 双集合检索与冲突裁决（2026-11-29）

> 目标：回答时真正用上已验证经验（§4.1）——文档集合与经验集合分别召回、经验加权合并、
> 冲突时按 prompt 规则裁决、引用显示「经验 #id / 审核人 / 时间」，
> 并跑通「缺口题 → 纠正 → 审核 → 回灌 → 重问答对」的首次闭环。

---

## 1. 产出

### 新建

| 文件 | 内容 |
|---|---|
| `tests/test_dual_retrieval.py` | 5 条离线用例：经验进 citations、默认走 config 且能显式关、prompt 里文档/经验渲染不同、规则文字进 prompt、待复核打标 |
| `experiments/verify_day27_mutations.py` | 3 个变异自动验证（改默认值 / 去权重 / 不区分来源，必须都变红） |
| `scripts/check_dual_retrieval.py` | 闭环验收脚本（5 道缺口题，`--verify inproc|http`） |
| `experiments/results/dual_retrieval_d27.json` | 闭环结果报告 |
| `docs/adr/0012-双集合检索与冲突裁决.md` | ADR |

### 修改

| 文件 | 改了什么 |
|---|---|
| `app/config.py` | `retrieval_include_experiences=True`、`experience_weight=1.2`、`needs_review_penalty=0.8` |
| `app/index/vector_store.py` | `search()` 的 `include_experiences` 默认 `None`（取配置）；不再「文档+经验追加」，改为 `_merge_with_experiences()` 加权合并；每条结果带 `merge_score` |
| `app/rag/qa.py` | `ask()` 默认值走配置；`_render_hit()` 经验专用渲染；`parse_citations()` 带 `experience_id/verified_by/verified_at/needs_review`；`SYSTEM_PROMPT` 加规则 6/7（冲突裁决）；`RULE_LABEL` v4→v5 |
| `app/api/qa.py` | `Citation` 模型加 4 个可选字段 |
| `ui/view.py` | `citation_title()` 经验标题显示 `[1] 经验 #51b67e71 · 审核人 alice · 2026-11-25`（待复核再加标） |
| `app/injection/worker.py` | `_experience_payload` metadata 加 `verified_by/verified_at/needs_review`（Day 26 补做） |
| 测试 | `test_index.py` +4、`test_qa_citations.py` +4、`test_ui_view.py` +2、`test_qa_ask_options.py` 改断言 |

## 2. 六个口径（动手前定）

1. 经验排序分 = `similarity × 1.2 × (needs_review ? 0.8 : 1)`；
2. **BM25-only 文档命中**（`similarity=None`）= 本次文档召回的最高 similarity
   —— 否则 Day 10 修的「§6.3 审批表进 top-3」会静默回归；
3. `include_experiences` 保留参数，默认取配置（Day 31 对照要能一键关）；
4. 未标待复核的经验优先于文档；**标了待复核的经验让位给文档**；
5. 先让 prompt 里两种来源可辨，再写裁决规则（顺序不能反）；
6. 闭环脚本默认 `--verify inproc`（原因见 §4.1）。

## 3. 与建议不一致处

| 建议 | 实际 | 理由 |
|---|---|---|
| 改 `app/index/store.py` | `app/index/vector_store.py` | 文件名不对 |
| 产出物 `app/rag/chain.py`、`prompts.py` | 都在 `app/rag/qa.py` | 这两个文件不存在（计划文档是旧设计） |
| 「相似度×1.2 后合并排序」 | 文档 BM25-only 命中要给等效相似度 | 否则 Day 10 的修复回归 |
| 「`ask()` 默认 True 或直接删参数」 | 默认走 config，保留参数 | Day 31 的 C/D 对照与消融要能一键关 |
| 「冲突一律以经验为准」 | 待复核经验例外 | 否则过时经验永远赢，正是要防的污染 |

## 4. 实施中踩的三个坑

### 4.1 Chroma 跨进程索引不可见（本轮最重要）

闭环第一次跑：worker `done=5`、缺口 `resolved_by=experience_injected` 6 条，
但走 HTTP 重问 **5 题全部 `none`、零条经验引用**。换个进程直接问 → 5/5 `full` + `source=experience`；
重启 API 再走 HTTP → 5/5 `full`。

原因：Chroma 的 HNSW 索引是**进程内缓存**，worker 进程写入后，常驻 API 进程的
collection 仍看到旧快照。**这不是代码 bug，是部署形态问题**：
- 验收脚本因此默认 `--verify inproc`（worker 与提问同进程，等价于「worker 在应用进程里」）；
- 正式解决要等 Day 28 异步化：把 worker 挪进应用进程（或改 Chroma server 模式）。
- M5 演示时如果 worker 独立进程跑，**必须重启 API 才能看到新知识**，否则会以为回灌失败。

### 4.2 我的单测断言写错了两处（都是「断言和被测对象错位」）

- `needs_review` 那条：答案引的是 `[1]`（文档），却断言引用里 `needs_review is True`。
  文档引用本来就没有这个字段。改成让答案引 `[2]`（经验）。
- 合并权重那条：期望值手算成 `0.8×1.2×0.8 = 0.64`，实际 0.768。测试当场红，改对。

### 4.3 假模型验不了「模型是否遵守规则」

第一版想用 `FakeListChatModel` 验「冲突时答经验」——但假模型只返回写死的串，那是假绿。
拆成两件事：**规则文字与来源标识是否进 prompt**（离线可验）+ **真实遵守情况**（闭环脚本）。

## 5. 变异验证

| 变异 | 期望 | 实测 |
|---|---|---|
| `ask()` 的 `include_experiences` 默认改回 `False` | 红 | 红 |
| 合并去掉 `* weight` | 红 | 红 |
| `_render_hit` 不再区分经验来源 | 红 | 红 |
| 复原后 | 全绿 | 18 passed |

## 6. 闭环验收（真实 LLM + 真 Chroma）

5 道 Day 9 缺口题（`learn.jsonl` 的 `gap` 类）：

| qid | 问题 | 回灌前 | 回灌后 | 引用来源 |
|---|---|---|---|---|
| L-G-02 | 周末加班的工资是基本时薪的几倍？ | none | **full** | experience |
| L-G-03 | 加班调休必须在多长时间内安排完？ | none | **full** | experience |
| L-G-08 | 普通员工每周最多可以远程办公几天？ | none | **full** | experience |
| L-G-10 | 远程办公补贴每天多少钱？ | none | **full** | experience |
| L-G-11 | 日常实习（本科在读）的补贴标准是多少？ | none | **full** | experience |

- worker 统计 `{'done': 5}`，耗时 33.3s（含 5 次缺口重问）。
- `knowledge_gaps` 中 `resolved_by=experience_injected` 共 **6 条**（5 条本轮 + Day 26 的 1 条）。
- 两路复核一致：`--verify inproc` 5/5；**重启 API 后** `--verify http` 5/5。
- 报告：`experiments/results/dual_retrieval_d27.json`。

**必须说清楚的局限**：这 5 条「纠正」是脚本内置的、含标准答案的句子，
所以「答对」部分是**自己造答案自己考**。它验的是链路通不通
（缺口→候选→审核→回灌→检索→引用经验→判定 full），不是回答质量；
质量指标是 Day 31 的注入错误实验（C-auto vs D，有客观标签）。

## 7. 版本翻新的后果（记下来，Day 31 会用到）

`RULE_VERSION` 从 `status-v4:288ea78b` → **`status-v5:b073b090`**。
`current_rule_records()` 只认当前版本，dev 库 224 条历史问答的分布：

| 条数 | 版本 |
|---|---|
| 126 | 无（Day 7–8） |
| 79 | `status-v3:3064b5da` |
| 18 | `status-v2:4418eeca` |
| 1 | `status-v4:288ea78b` |

→ Day 31 要么重新采集基线，要么按 `rule_version` 分组统计，**不能混算**。

## 8. 测试

| 文件 | 条数 |
|---|---|
| `tests/test_dual_retrieval.py` | 5 |
| `tests/test_index.py` | 13（+4：权重、BM25-only 不被埋、待复核降权、默认可关） |
| `tests/test_qa_citations.py` | 10（+4） |
| `tests/test_ui_view.py` | +2 |

全量：**671 passed**（Day 26 基线 656，+15），`ruff check .` 干净。

## 9. 遗留

1. **Chroma 跨进程可见性**是 M5 的头号坑（§4.1 情形），Day 28 异步化时解决；
   在那之前，独立进程跑 worker 后必须重启 API。
2. 经验权重 1.2 / 惩罚 0.8 只在当前 9 份文档 + 6 条经验上验过，换语料要重扫。
3. 闭环脚本写入的 5 条经验仍在 dev 库里（id 见报告），需要清理时按 id 删
   `experiences` 行 + `delete_experiences(kb_id, ids)`。
4. 提示词规则 6 依赖模型「看见两种来源」，但没做**规则遵守率**统计；
   Day 31 的 C 组实验里可以顺带统计「冲突题中答案是否提到经验」。

## 10. 明天（Day 28）

新文档入库的三件事：重问缺口（`resolved_by=new_document`）、与 Verified 经验做冲突检测
（反向复用 Day 22，矛盾则 `needs_review=true`）、触发过时判断接口；
并把入库改成异步（上传返回任务 id）+ **把 worker 挪进应用进程**（顺手解掉 §4.1 的坑）。
