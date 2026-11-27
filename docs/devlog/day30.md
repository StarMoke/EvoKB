# Day 30 · M5 验收 + 缓冲（2026-12-03）

> 目标：对照 §10.1 第 5、6 条收口 M5 —— ①完整闭环演示（答不上 → 纠正 → 预审 → 人工通过 →
> 回灌 → 重问答对 → 上传 v2 → 经验待复核）②「SQLite 是唯一事实源」验证（重建 Chroma 后
> 回答不变），然后打 tag `m5-loop`。
> 本篇 §1–§3 是动手前的现状与口径，§4 之后是执行与验收结果。

---

## 1. 现状核对（动手前，2026-12-03）

### 1.1 §10.1 第 5、6 条原文

> 5. 人工确认（唯一通道）→ Verified → 回灌（独立集合 + 优先级 + 任务表幂等）
> 6. 新文档入库三件事：重问缺口 / 与经验冲突检测 / 触发过时判断（结构切分 + 待复核）

两条的实现分别在 Day 16–19+26、Day 28–29，今天验的是「真实链路能演示 + 重建不丢东西」。

### 1.2 dev 库现状（验收遗留物很多，所以决定另起独立库做重建验证）

| 项 | 值 |
|---|---|
| 缺口 | `open 2`｜`resolved/experience_injected 6`｜`resolved/new_document 9` |
| 经验 | `verified` 6 条（其中 **5 条 `needs_review=1`**）+ `candidate` 4 条 |
| 回灌任务 | 全部 `done` 6 条 |
| chunk | `active 158` / `pending_review 26` |
| 文档 | **12** 份（9 v1 + 3 v2） |
| ADR | 0001–0012 齐全，**0005、0006 已写** |
| tag | `m1-static-rag` / `m2-gaps` / `m3-review` / `m4-prereview`（无 `m5-loop`） |

### 1.3 两个必须先在今天修掉的 bug

**① `scripts/rebuild_index.py` 的「永远 OK」**

```python
is_ok = vs.consistency_check(kb.id)   # Day 29 起返回 dict
if is_ok:                             # dict 恒真 → 即使 ok=False 也打印 OK
```

Day 29 把 `consistency_check()` 的返回值从 bool 改成 dict（为了报 `chroma_stale`），
这里没跟着改。**这是我引入的回归**，会让重建后的不一致静默通过。

**② `VectorStore.rebuild_index()` 会连经验集合一起清掉**

```python
self.drop_collections(kb_id)      # 删 documents + experiences 两个集合
self.ensure_collections(kb_id)
# 之后只重灌 chunk，没有重灌经验
```

后果：重建后 6 条 verified 经验在检索里消失 → 「回答不变」必然失败，
而且失败原因看起来像「重建破坏了数据」，实际是重建**漏了一半**。
这违反「SQLite 是唯一事实源」的语义：经验也应当能从 SQLite 重建出来。

## 2. 三个口径（动手前定）

### 2.1 「重建后回答不变」在独立库上验，不碰 dev 库

dev 库有 12 份文档、26 个 pending chunk、5 条待复核经验，做前后对比不可信。
新建 `experiments/runs/day30_rebuild/`（`DATABASE_URL` / `CHROMA_PATH` / `UPLOAD_DIR` 都指向它），
只入库 `data/corpus/ingest/` 的 9 份 v1。

⚠️ 环境变量必须**每个进程单独设**：`get_vector_store()` / `get_engine()` 是进程内单例，
同进程里改 `CHROMA_PATH` 不生效（Day 8.7 的已知行为）。

### 2.2 `rebuild_index` 增加 `include_experiences`（默认 True）

重建文档集合后，从 SQLite 重灌全部 `verified` 经验（`_experience_payload` + `upsert_experiences`）。
默认 True 是因为「唯一事实源」的语义就是「删了能重建」；需要只重建文档集合时显式传 False。

### 2.3 对比口径：比「检索结果 + 判定」，不比答案文字

| 项 | 是否必须完全一致 | 原因 |
|---|---|---|
| `citations[].chunk_id` / `experience_id` 列表 | **完全一致** | 检索确定性由嵌入与索引决定，重建后应逐位相同 |
| `answer_status`（full/partial/none） | **完全一致** | 判定是规则函数，输入一致则输出一致 |
| `confidence` | 允许 **±1** | 浮点累加顺序可能微差 |
| `answer` 文本 | **允许不同** | LLM 生成有随机性（即使 temperature=0，缓存清了也可能微差） |

### 2.4 闭环演示用「脚本化证据链」+ UI 截图

没有录屏能力，也不伪造视频文件。做法：写一个走查脚本，把每一步的
**请求 → 关键响应字段 → 产生的 id** 记成 JSON + Markdown 表，落进 devlog；
UI 截图由人工补（可选）。

## 3. 步骤

| 步 | 内容 |
|---|---|
| 1 | 现状核对 + 三个口径（本文 §1–§3） |
| 2 | 修 `rebuild_index`（`include_experiences`）+ 修脚本 dict 真值 bug + 测试 |
| 3 | 「唯一事实源」验证：独立库入库 9 份 → 5 题基线 → 重建 → 再问 → 对比 |
| 4 | 闭环证据链走查脚本（提问 → 纠正 → 预审 → approve → 回灌 → 重问 → v2 → 待复核） |
| 5 | devlog 收尾 + ADR 核对 + `git tag m5-loop` + commit |

---

## 4. 执行记录

### 4.1 修掉两个 bug（Step 2）

| 文件 | 改动 |
|---|---|
| `app/index/vector_store.py` | `rebuild_index(include_experiences=True)`：`drop_collections()` 会把文档集与经验集一起删，重建后必须从 SQLite 把 `verified` 经验重灌回去（新增 `_rebuild_experiences()`，与正常回灌共用 `_experience_payload`，`needs_review`/`verified_by` 一并回来） |
| `scripts/rebuild_index.py` | 修 Day 29 引入的回归：`consistency_check()` 改返回 dict 后，`if is_ok:` 恒真 → 改成 `check["ok"]` 并打印 `chunk / 经验 / stale` |

这两处都不大，但如果不修，今天的验收就是「用一个永远 OK 的检查器验收，且重建会静默丢掉全部经验」。

### 4.2 新增「在应用进程里跑回灌」的端点（补 Day 28 遗留）

`POST /api/injection-tasks/run` + 审核台侧栏「执行待处理回灌」按钮。

原因：ADR 0012 后果 2 —— Chroma 的 HNSW 索引是**进程内缓存**，独立 worker 进程写入的经验，
常驻 API 进程看不到（Day 27 实测：worker `done=5` 但 HTTP 重问 5 题全 `none`，重启 API 后全 `full`）。
Day 30 要求现场演示「approve → 回灌 → 重问答对」，所以必须让回灌发生在**同一进程**。

- 同步执行、会阻塞（每条任务含嵌入 + 可能的缺口重问）；演示/少量积压用它；
- 批量回灌仍用 `scripts/run_injection_worker.py`，不要长时间占住 web 进程。

### 4.3 两个验收脚本（都自带 run 目录，绝不碰 dev 库）

| 脚本 | 作用 |
|---|---|
| `scripts/check_rebuild_equivalence.py` | 独立库入库 9 份 → 5 题基线 → `rebuild_index` → 再问 → 比 chunk id / answer_status / confidence |
| `scripts/check_m5_loop.py` | 八步闭环证据链（缺口→纠正→预审→审核→回灌→重问→v2→待复核） |

两者都在 `import app.*` **之前**设 `DATABASE_URL`/`CHROMA_PATH`（单例在导入时定型），
并断言「不许指向 dev 库」。

## 5. 测试

全量：**706 passed**（Day 29 基线 703，+3），`ruff check .` 干净。

| 文件 | 条数 | 新增覆盖 |
|---|---|---|
| `tests/test_index.py` | 17（+2） | **重建后经验仍在且 metadata 正确**、`include_experiences=False` 只重建文档集 |
| `tests/test_api_injection.py` | 7（+1） | `POST /api/injection-tasks/run` 调到 worker |

## 6. 验收结果（§10.1 第 5、6 条）

### 6.1 完整闭环（`scripts/check_m5_loop.py`，10/10 PASS）

独立 run 目录 `experiments/runs/day30_loop`（2 份 v1 入库、33 chunk）：

| 步 | 动作 | 结果 |
|---|---|---|
| 1 | 入库 HR-2024-001 v1 + HR-2024-003 v1 | 33 chunk |
| 2 | 问「加班到几点之后才算加班，需要延长多久？」 | `answer_status=none`；缺口 `c8db3f16`（open） |
| 3 | 用户纠正 | 候选 `fc4d2028`，`relation=new`，**预审 `pass`**（未发现矛盾、证据核对通过） |
| 4 | 人工通过 | `verified` + 回灌任务 `fc4d2028:1`（`pending`，同一事务） |
| 5 | 跑 worker | `{'done': 1}`；经验集合 1 条；缺口 → `resolved / experience_injected` |
| 6 | 重问同一问题 | `full`，引用来源 `['experience']`（经验 `#fc4d2028`） |
| 7 | 上传 HR-2024-003 v2 | 过时判断 `changed 7 / unchanged 7 / added 1`；冲突检测 `checked 8 / flagged 0` |
| 8 | 查该经验 | `needs_review=1`（依据片段 5 个） |

### 6.2 SQLite 唯一事实源（`scripts/check_rebuild_equivalence.py`，5/5 PASS）

独立库 `experiments/runs/day30_rebuild`（9 份 v1、135 chunk、注入 1 条 verified 经验）：

| 类型 | chunk 一致 | 状态 前→后 | confidence 前→后 |
|---|---|---|---|
| 可答 | ✅ | full→full | 86→86 |
| 可答 | ✅ | none→none | 71→71 |
| 可答 | ✅ | full→full | 69→69 |
| 缺口 | ✅ | none→none | 42→42 |
| 过时 | ✅ | full→full | 69→69 |

- 一致性：重建前 `sqlite=135 / chroma_active=135 / ok=True`，重建后完全相同；
- **经验条数：重建前 1 → 重建后 1**（Step 2 的修复生效）；
- confidence **逐位相同**（不是「±1 内」），说明重建是确定性的。

## 7. 遗留

1. **「差旅费要报销 8000 元，审批走哪一级？」在全新库里返回 `none`**。Day 9/10 记录它是
   可答题（靠 BM25 把 §6.3 审批表顶进 top-3）。重建前后一致 → **不是重建引发**，
   怀疑与 Day 27 的 `status-v5` prompt（新增经验/冲突规则）有关。验收日不改判据，记入待查。
2. **`status_changes` 没有 reason 列**：人工转 Deprecated 的原因只进日志（Day 29 遗留）。
3. **dev 库仍是验收后的形态**：12 份文档、26 个 pending chunk、5 条待复核经验。
   重建等价性没在 dev 库上重跑（它已被污染），由 `test_index.py` 的单测覆盖经验重灌逻辑。
4. **`POST /api/injection-tasks/run` 是同步阻塞的**：只适合演示/小积压；真正的常驻 worker
   仍待 Day 31 之后按实验需要决定（或改 Chroma server 模式）。
5. 计划里「Day 30 写 ADR 0005、0006」已过期：0005 在 Day 26、0006 在 Day 29 完成，本轮无需新增。

## 8. 明天（Day 31 · 实验框架）

- `experiments/run.py --group {A,B,C,C-auto,D} --seed 42`：每组独立 DB/Chroma，
  用环境变量指向各自目录 + 每组一个进程（单例限制，见 Step 3 脚注）；
- 五组对照 + 分类型拦截率/误拦率/错误回灌率 + 覆盖率增长；
- 先做「骨架 + A 组跑通」再扩到五组（避免一次写五份配置却都跑不通）。

## 9. 录屏 TODO（延后到 Day 35 之后）

> 决定：闭环演示的视频**不在今天录**。理由：Day 31–35 会动配置默认值（检索开关、prompt 版本）
> 和实验脚本，现在录的画面到时候要重录；而 `m5-loop` tag 已经打上，视频属于**文档材料**不是验收门槛。

### 9.1 已做的小加固（防延后丢状态）

- `scripts/check_m5_loop.py` 支持 `--run-dir` 与 `--prepare-only`；
- 已建好固定演示库（**未被清空**）：

  ```
  experiments/runs/day30_demo/
    ├── loop.db      # 2 份 v1 / 33 chunk（已建表）
    └── chroma/
  ```

  它就是为了录屏准备的「开演前状态」：缺口 0 条、经验 0 条（缺口还没建、经验还没回灌），
  镜头 2/3/4 才有东西可演。

### 9.2 录屏前必须跑的三条自检

```powershell
uv run pytest -q                                     # 全绿
uv run python scripts/check_m5_loop.py               # 10/10 PASS
uv run python scripts/check_rebuild_equivalence.py   # 5/5 PASS
```

不全绿就先修，不录。

### 9.3 录制清单（五镜头）

1. 启动 API + Streamlit，指向 `experiments/runs/day30_demo`（环境变量见下）；
2. 问答页问「加班到几点之后才算加班，需要延长多久？」→ 缺口徽章；
3. 点「答错了」提交纠正 → 审核台看到候选 + 预审 `pass` → 通过；
4. 侧栏「执行待处理回灌」→ 重问 → `full` + 引用「经验 #id · 审核人 · 时间」；
5. 上传 `data/corpus/v2/HR-2024-003-请假考勤管理制度v2.md` → 审核台「待复核经验」
   显示该经验 + 「N 个依据片段已变更」。

启动命令：

```powershell
$env:DATABASE_URL="sqlite:///D:/evokb/experiments/runs/day30_demo/loop.db"
$env:CHROMA_PATH="D:/evokb/experiments/runs/day30_demo/chroma"
$env:UPLOAD_DIR="D:/evokb/experiments/runs/day30_demo/uploads"
uv run uvicorn app.main:app --port 8017          # 另开窗口跑 streamlit
```

> 数据库文件名是 `loop.db`（脚本里写死的），不是 `demo.db`。

端口不要用 8000（`ui/client.py` 默认值），在审核台侧栏把「后端地址」改成 `http://127.0.0.1:8017`。

录完把文件放到 `docs/videos/day30-loop.mp4`，在本节补一行路径即可。
