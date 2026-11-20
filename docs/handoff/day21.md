# Day 21 交接简报（新会话从这里开始）

> 写给接手的新会话：**你看不到之前的对话**，这份文件是唯一上下文。
> 读完这份 + `docs/devlog/day20.md` + `data/questions/README.md`（尤其 §3）就能开工。
> 生成时间：Day 20 收尾。仓库状态：干净，HEAD = `0b40ef0`，已打 3 个 tag。

---

## 1. 项目是什么（30 秒版）

**EvoKB**：企业知识库 + 经验进化闭环。RAG 答不上/答错的 → 进「知识缺口」池 → 用户纠正或管理员补充 →
提取候选 → 自动预审（冲突检测）+ 人工确认 → 回灌为「已验证经验」→ 下次优先命中，且**错误知识污染可量化**。

- 设计文档（权威，v1.3）：桌面 `EvoKB_项目技术文档.md`
- 每日计划：桌面 `EvoKB_每日实施计划.md`（§1.3 已同步到 Day 20）
- **代码与 devlog 在仓库里，权威性高于文档**

---

## 2. 现在到哪了

| 里程碑 | 状态 |
|---|---|
| M0 工程底座 | ✅ Day 1–3（tag `m1-static-rag` 前的准备） |
| M1 静态 RAG | ✅ Day 4–10 · tag **`m1-static-rag`** |
| M2 缺口检测 | ✅ Day 11–13 · tag **`m2-gaps`** |
| M3 候选 + 审核 | ✅ Day 14–20 · tag **`m3-review`** |
| M4 自动预审 | 🔜 **Day 21–25**（Day 21 = 错误纠正数据集） |
| M5 回灌闭环 | ⏳ Day 26–30 |
| M6 实验 + 交付 | ⏳ Day 31–35 |

**A 组基线**（测试集 40 题，`experiments/results/A_baseline.json`）：
```
可答 13/15 | 缺口 15/15 | 过时 0/5 | 无答案 5/5 | 总体 33/40 = 82%
可答类被误判成缺口：2/15
```

---

## 3. 技术状态（已验证）

```
索引    ：9 份入库文档 / 135 chunks / cosine / 一致性 PASS
检索    ：hybrid = 向量 + BM25（RRF），开关 settings.retrieval_hybrid
问答    ：/api/ask → answer / citations / confidence / is_gap / answer_status / record_id
判定    ：answer_status ∈ {full, partial, none}；is_gap = (status != full)；confidence 只告警
缺口     ：图 1（LangGraph）→ knowledge_gaps；去重 = 精确匹配 + 向量粗筛(τ=0.65) + LLM 判重
候选     ：图 2（LangGraph）→ experiences；manual 透传不调 LLM
比对     ：LLM 只答事实（same_item / content_relation），relation 由代码推导；τ=0.5
生命周期 ：transition() 唯一写入口；三条合法迁移；比较并更新防并发
审核     ：列表 / 审核包 / approve / reject / trace
测试     ：504 passed / ruff clean
题库     ：78 知识点 + 80 题（learn 40 / test 40）
温度     ：temperature=0 + SQLite 缓存（.cache/llm_cache.db）
数据库   ：alembic 在 e14f0a1b2c3d
```

**关键配置**（`app/config.py`）：
`low_confidence_threshold=65`、`dedup_tau_low=0.65`、`dedup_candidate_k=3`、
`compare_tau_low=0.5`、`compare_candidate_k=3`、`retrieval_hybrid=True`

**知识库 id**：
- 开发库：`3218b7fe-cb18-44b7-a9e4-48b748f0950d`
- 实验库（A 组）：`3c96ecf5-5d59-427d-9c1c-63b1bb744caf`

---

## 4. Day 21 要做什么（构造带标签的错误纠正数据集）

**目标**：为 Day 22–24 的自动预审提供调参 + 评测数据。

### 4.1 开工先做这件事（计划里写明的注意事项）

**先读 `data/questions/README.md` 的 §3「排除清单」**。那里有 7 个 `usage=excluded` 的知识点
（6 个来自 README §3 + Day 11 新加的 `KP-NA-07`）：

| kp_id | 为什么排除 |
|---|---|
| `KP-HR004-2.2` | 工作日午餐补贴 20 元/天 vs 入库「出差餐饮补贴 100 元/天」——同名词消歧 |
| `KP-HR004-2.3` | 按距离发放的交通补贴 vs 入库「月度市内交通 500 元」——数字撞车 |
| `KP-HO04-4.1` | **实习生**转正 vs 入库**试用期**转正 |
| `KP-HO02-1.2` | P3 年薪 vs 入库月薪×15 —— 换算后是同一组数字 |
| `KP-HR004-2.1` | 商业保险险种保额 vs 入库「3000 元额度」——**不是错误知识，是答案不完整** |
| `KP-HR004-2.5b` | 体检条款已改成引用入库条款，本身就是可答的 |
| `KP-NA-07` | 停车位：入库 §5.3 有「停车费凭票报销」，与缺口题重叠（Day 11 改 excluded） |

**造「缺口类错误纠正」时绝对不要把它们捡回来**——一旦捡回来，「答错类 / 缺口类」的边界就有争议，
Day 24 的拦截率 / 误拦率指标直接不可信。

### 4.2 任务

1. 为每道「可答 / 缺口 / 过时」题**造一条正确纠正**（来自 `data/corpus/heldout/` 或 `v2/`）
2. 为每道题**造 2–3 个不同的错误版本**，要求逼真：改数字、改适用条件、改审批层级，不能一眼看穿
   - ⚠️ **20% 只是 Day 31 实验的注入比例**；预审评测需要更多样本，所以**每题都造**错误版本
3. 每条标三个标签：`is_correct`（对/错）、`type`（**答错类** / **缺口类**）、`kp_id`
   - **答错类**：入库文档里有相关内容，纠正把它改错了（冲突检测能拦）
   - **缺口类**：入库文档里根本没有，纠正随便编一个数（冲突检测天然失效，只能靠人工）
4. **按 kp_id 以 6:4 划分调参集 / 留存集**，同一知识点**不同时**出现在两边
   （避免「在相同事实上调参再评估」）。留存集只在 Day 24 最后用一次

### 4.3 产出

```
data/corrections/labeled.jsonl    # 每条：qid, kp_id, origin(原问题), correct_answer(正确纠正),
                                  #       correction(本条纠正文本), is_correct, type, note
data/corrections/README.md        # 生成方法 + 各类样本数统计 + 已知局限
```

### 4.4 验收

- **留存集**：答错类错误纠正 ≥ 15 条、缺口类 ≥ 15 条、**正确纠正 ≥ 20 条**
- 标签经**人工逐条审核**（删掉太明显、或其实正确的「错误纠正」）
- 脚本检查：调参集与留存集的 `kp_id` **无交集**

### 4.5 降级

样本不够时：先保「两类错误各 ≥ 15」和「正确 ≥ 20」，正确纠正的条数可降到 15（在 devlog 写明）。

---

## 5. 必须遵守的硬规则

- **测试集 `test.jsonl` 不许打开**（`eval_baseline.py` 有三道栅栏：必须 `--confirm-final`、禁 `--limit`、禁覆盖结果）。调参只用 `--split learn`
- `temperature` 必须 0，缓存已开；改 prompt 会让版本号变（`rule_version` / `extract_version` / `compare_version`），旧数据不可比
- SQLite 是唯一事实源，Chroma 是可重建派生索引（`scripts/rebuild_index.py` / `reingest.py`）
- **缺口 ≠ 候选**：缺口不产生知识；候选只来自用户纠正 / 管理员补充
- 升 `Verified` 唯一通道是**人工确认**，不做自动升级
- 状态只能经 `transition()` 改；`status_changes` 只追加
- 改完必须跑：`uv run pytest -q && uv run ruff check .`（**tag/commit 前也必须绿**）
- **别遍历整个仓库**；只读你需要的文件

---

## 6. 已知坑（都踩过）

| 坑 | 规避 |
|---|---|
| 语料头部只能有一个 `#` | 已修 + `splitter._normalize_header_block` 兜底 |
| Chroma 1.5.9 余弦距离要 `configuration={"hnsw":{"space":"cosine"}}` | 已统一 |
| Windows 控制台 GBK，打印 `✓` 会崩 | `from app.utils.console import ensure_utf8_stdout` |
| 脚本直跑要注入项目根到 `sys.path` | `sys.path.insert(0, str(Path(__file__).parents[1]))` |
| `tests/` 里**没有 `db` fixture**，只有 `_guard_real_data_untouched` + 临时目录环境变量 | 照 `tests/test_content_hash.py` 的 `ingest_env` 模式写 |
| **源码里不许有不可见字符**（全角空格 `　` 也算） | `tests/test_no_invisible_chars.py` 会拦，用两个普通空格 |
| **DeepSeek 余额**会耗尽（402） | 跑真实 LLM 前先确认；`check_*.py` 里遇到 402 就停下来报，别改脚本绕 |
| 判分器会误判（`L-N-05` 类） | 已知缺陷；别随手改判分提示词（会让基线不可比） |
| **变异检查**是验收标准的一部分 | 改完实现要能把测试改红（见 devlog day14/16/17/18/19 的 §变异检查） |
| ADR 编号会撞 | `0004`=混合检索、`0007`=嵌入模型、`0008`=LangGraph/数据库；`0005`/`0006` 留给 Day 26/29 |
| manual 路径无去重、`related_chunks` 恒空 | 已知设计限制，见 `docs/devlog/day20.md` §5 |

---

## 7. 常用命令

```powershell
uv run pytest -q
uv run ruff check . --fix
uv run python scripts/check_questions.py        # 题库一致性（78 知识点 / 80 题）
uv run python scripts/check_manifest.py         # 语料 vs MANIFEST
uv run python scripts/check_gaps_api.py         # 缺口链路验收
uv run python scripts/check_review.py           # 审核链路验收
uv run python scripts/smoke_review_llm.py       # 真实 LLM 冒烟（比对三关系）
uv run python scripts/seed_demo.py [--clean]    # 审核台演示数据
uv run uvicorn app.main:app                     # 后端（首次启动加载嵌入 ~40s）
uv run streamlit run ui/app.py                  # 前端
```

> 注：`uvicorn` 的日志走 stderr，PowerShell 会渲染成 `uv : INFO ...` 红字，**不是报错**。

---

## 8. 代码地图（只列 Day 21 可能用到的）

```
app/
├── config.py                 # 所有阈值/开关
├── db/{models,enums,session}.py
├── rag/qa.py                 # RAGEngine.ask、resolve_status、RULE_VERSION
├── rag/records.py            # current_rule_records()（按 rule_version 过滤）
├── gaps/{detect,cluster}.py  # 缺口 reason 映射、两阶段判重
├── graphs/{gap_graph,candidate_graph}.py   # 图 1 / 图 2（无 checkpointer）
├── experiences/
│   ├── extract.py            # CorrectionCandidate + 防编造 prompt + ensure_extractable
│   ├── compare.py            # experience_text / ContentVerdict / compare_against
│   └── lifecycle.py          # transition()（唯一状态写入口）
└── api/{kb,qa,gaps,correct,experiences}.py

data/
├── corpus/{ingest,heldout,v2}/   # 9 / 6 / 3 份
├── questions/{knowledge_points.csv,learn.jsonl,test.jsonl,README.md,dedup_pairs.jsonl,dedup_clusters.jsonl}
└── corrections/                  # 目录已存在，Day 21 往里填
```

---

## 9. Devlog 索引（按需查阅，别全读）

- Day 9–10：问题集、A 组基线、混合检索（`day9.md`、`day10.md`）
- Day 11–13：缺口记录/聚类/接口（`day11.md`~`day13.md`）
- Day 14：纠正接口 + 防编造（`day14.md`，含两轮评审记录）
- Day 15：比对三关系（`day15.md`）
- Day 16：状态机（`day16.md`，含 5 条变异）
- Day 17：图 2（`day17.md`）
- Day 18：审核台（`day18.md`）
- Day 19：trace + 集成测试（`day19.md`）
- **Day 20：M3 验收 + 已知限制汇总（`day20.md`，最有参考价值的那份）**

---

## 10. 下一步之后（供参考，别提前做）

| Day | 内容 |
|---|---|
| 22 | 冲突检测（候选 vs 文档 chunk，结构化输出「矛盾/一致/无关」） |
| 23 | 证据核对 + RAGAS 打分（只排序，不参与 block） |
| 24 | 预审裁决 + 阈值调优（留存集只在此用一次；报拦截率/误拦率/精确率 + 95% 置信区间） |
| 25 | 预审接入图 2 + 审核台显示 block/flag |
| 26 | 回灌（`injection_tasks` + 幂等）、`wrong_answer` 缺口接入（**resolved 判据要单独设计**） |
| 27 | 双集合检索（经验加权 + `needs_review` 降权） |
| 28 | 新文档三件事（重问缺口/与经验冲突/触发过时） |
| 29 | 版本更新与精准过时（`doc_key` + `header_path` + 小节内序号对齐） |
| 30 | M5 验收 + tag `m5-loop` |

---

## 11. 交接时的工作方式约定（用户偏好）

- 用户会贴外部评审意见（来自另一个模型）并说「吸收有用的」。**要有判断**：采纳、调整、或明确反对，并说明理由
- 步骤式推进：**给用户一步（他能做的），难的步骤由 AI 先报备再做**；每步解释「为什么这么做」
- 用户会要求「这些函数我不会写，你帮我做」——此时直接做，但**在 devlog 里注明实现与测试都由 AI 完成**，并用变异检查补偿
- 收尾：跑 `ruff` + `pytest` → 写 devlog → 用户提交 → 里程碑日打 tag
