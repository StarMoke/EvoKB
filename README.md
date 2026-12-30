# EvoKB · 会自我进化的企业知识库

[![CI](https://github.com/StarMoke/EvoKB/actions/workflows/ci.yml/badge.svg)](https://github.com/StarMoke/EvoKB/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.13-blue)
![Tests](https://img.shields.io/badge/tests-838-brightgreen)
![License](https://img.shields.io/badge/license-MIT-blue)

给企业知识库加一个「经验进化闭环」：RAG 答不上、答错的，在有**可信来源**时沉淀成候选知识，
经**自动预审 + 人工确认**后回灌，让知识库越用越准、越用越全，并且**可量化地防止错误知识污染**。

> 差异化收窄成一句话：**有证据链的知识生命周期治理 + 可量化的防污染效果**。
> RAG 检索、评测、缺口发现都是成熟能力，不构成差异。
>
> 这不是又一层 RAG 门面：核心是「缺口 ≠ 候选 ⇒ 只从可信来源沉淀 ⇒ 自动预审拦截 ⇒ 人工唯一升级通道」
> 这条纪律，以及证明它有效的一组对照实验（见 [`experiments/report.md`](experiments/report.md)）。

---

## 解决什么问题

| 传统 RAG 的软肋 | EvoKB 的做法 |
|---|---|
| 知识不全：经验在员工脑子里，检索不到 → 瞎编或拒答 | 答不好就记**知识缺口**（只记问题，不产生知识），等可信来源出现 |
| 知识过时：旧文档还在误导人 | 结构切分 + `doc_key` 对齐 + 哈希比较，只让相关经验进**待复核** |
| 越用越脏：用户随口一改就进库，错误知识自我强化 | **自动预审**（冲突检测 / 证据核对 / RAGAS 排序）+ **人工确认**（唯一升级通道） |

---

## 架构

```
            Streamlit（问答页 / 知识缺口 / 审核台）             
                                │ HTTP（前端不 import 后端代码）
┌───────────────────────────────▼──────────────────────────────┐
│                         FastAPI 后端                         │
│                 RAG（LangChain 双集合检索）                  │
│                自动预审（冲突 / 证据 / 打分）                │
│               LangGraph 两张图（缺口 / 候选）                │
│                  生命周期状态机（Database）                  │
└─────────┬─────────────────────┬─────────────────────┬────────┘
          │                     │                     │         
┌─────────▼────────┐  ┌─────────▼────────┐  ┌─────────▼────────┐
│      SQLite      │  │      Chroma      │  │     DeepSeek     │
│    唯一事实源    │  │    文档/经验     │  │     （LLM）      │
│   + 状态+审计    │  │      双集合      │  │     对话模型     │
└──────────────────┘  └──────────────────┘  └──────────────────┘
```

**两条边界**（设计文档 §3.2）：

- **流程用 LangGraph**：单次事件（缺口聚类、候选提取+预审），跑到写入就结束，不带 checkpointer；
- **生命周期用数据库**：`Candidate → Verified → Deprecated / Rejected` 跨天流转，
  approve/reject 直接改库并写 `status_changes` 审计。

---

## 快速开始

**前置**：Windows 10/11（其他平台也能跑，脚本里是 PowerShell）、Python 3.13（`uv` 会自动装）、
一个 DeepSeek API Key（[申请地址](https://platform.deepseek.com/)）。
嵌入模型是本地的 `BAAI/bge-small-zh-v1.5`，**不需要额外 Key**，首次运行会从 HuggingFace 下载约 100MB。

```powershell
git clone <本仓库地址> evokb
cd evokb

# 1) 装依赖（首次会下载 Python 3.13 与全部包）
uv sync

# 2) 配置 Key：复制后填自己的
Copy-Item .env.example .env
#   编辑 .env，把 LLM_API_KEY 改成你的 DeepSeek Key（.env 已在 .gitignore 里）

# 3) 建表
uv run alembic upgrade head

# 4) 起后端（窗口 1，端口 8000）
uv run uvicorn app.main:app --port 8000

# 5) 起页面（窗口 2）
uv run streamlit run ui/app.py
#   浏览器打开 http://localhost:8501，侧栏「后端地址」默认 http://127.0.0.1:8000
```

然后在页面里：**创建知识库 → 上传 `data/corpus/ingest/` 下的 Markdown → 问答页提问**。

想直接看完整闭环（缺口 → 纠正 → 预审 → 审核 → 回灌 → 重问 → v2 待复核），
照着 [`docs/demo_script.md`](docs/demo_script.md) 走，它包含「建演示库」的一条命令。

<!-- TIMING -->

### 实测耗时（本机 Windows 11 / SSD / 依赖与模型已缓存）

| 步骤 | 耗时 |
|---|---|
| `uv sync`（缓存热） | **16 秒** |
| `alembic upgrade head` | **15 秒** |
| 入库 9 份文档（`scripts/upload_corpus.py data/corpus`，135 个 chunk） | **5 分 25 秒**（含嵌入模型冷加载） |
| 起后端到 `/api/health` 返回 200 | **1 分 35 秒**（`PRELOAD_MODELS=true`） |
| 单次提问 | 1–2 秒 |

**首次总共约 8 分钟**（不含下载依赖与模型）。**全新机器还要加 10–20 分钟**下载依赖、
Python 3.13 与 bge 模型（约 100MB）。所以快速开始不是「5 分钟」，如实写 8–30 分钟。

> 如果 `uv sync` 卡在 `Downloading cpython-3.13...`（国内网络常见），用本机已有的 3.13 跳过下载：
> `uv sync --python C:\Path\To\python3.13.exe`，或设 `$env:UV_PYTHON_DOWNLOADS="never"`。

**没配 Key 会怎样**：**服务起不来**。启动时的预加载会构造 LLM 客户端，
`ChatOpenAI` 会直接抛 `Missing credentials`，uvicorn 以 `Application startup failed` 退出。
所以 Key 不是可选项；请先确认 `.env` 里的 `LLM_API_KEY` 已填。

**跑测试**：

```powershell
uv run pytest -q            # 838 条
uv run ruff check .
```

> 绝大多数用例是离线的；**只有候选提取 / 预审链路的少数用例会真的调 DeepSeek**，
> 没配 Key 时这几条会失败，不是代码坏了。

---

## 核心设计（每项两三句）

**1. 缺口 ≠ 候选，两件东西分开**
`knowledge_gaps` 只记录「这个问题答不好」，不产生任何知识；`experiences` 才是可回灌的知识条目。
候选只有两个可信来源：用户纠正、管理员补充。LLM 在答不上时没有任何新信息，让它「提取知识」等于让它编造。

**2. 生命周期状态机（唯一升级通道是人工）**
`Candidate` 由可信来源产生；`Verified` 只能由人工确认进入；`Deprecated` / `Rejected` 是终态。
每次迁移写一行 `status_changes`（谁、何时、什么触发），并用「比较并更新」防止两个管理员并发审核时都成功。

**3. 两张 LangGraph 图**
图 1：`qa_answered_poorly → dedup_gaps → save_gap`（缺口去重是「向量粗筛 + LLM 判重」两阶段，
因为实测同义问法与相近问题的相似度区间重叠，单阈值切不开）。
图 2：`new_source → extract_candidate → compare_existing → auto_pre_review → save_candidate`。

**4. 自动预审：冲突检测 + 证据核对 + 打分（只拦截/排序，不裁决）**
拿候选内容去检索文档集合，让模型逐段判断「是否矛盾」；证据核对检查引文能否对上；
RAGAS 分只用于排序（缺口类没有可对照上下文，faithfulness 天然低，当 block 条件会误伤）。
输出 `pass / flag / block`，`block` 的候选仍可人工恢复。

**5. 回灌：独立集合 + 优先级 + 幂等**
`Verified` 经验写进独立的经验集合，检索时加权（1.2×）并与文档集合合并；
冲突裁决规则写进 prompt（经验与文档矛盾时以经验为准，并标注差异）。
回灌走 `injection_tasks` 表（`injection_key` 唯一），失败重试、重复执行不产生重复知识。

**6. 文档更新只影响相关经验**
切分按标题结构（`doc_key + header_path + 小节内序号` 作为稳定标识），只对超长小节二次切分；
内容哈希先规范化空白再算，改排版不触发变更。文档改版后按稳定标识对齐比哈希，
变化的片段标 `pending_review`，依赖它的经验标 `needs_review`（降权 + 回答提示），**不直接删**。

---

## 实验结论（摘要）

五组对照（A 纯 RAG / B 人工补文档 / C 预审+人工 / C-auto 预审 pass 自动回灌 / D 无验证），
测试集 40 题，A/B/D/C-auto 各 3 个 seed：

| 组 | 可答类准确率 | 知识覆盖率 | 错误回灌率 |
|---|---|---|---|
| A（静态基线） | 100% | 0% | — |
| B（人工补文档） | 93.3% | **60.0%** | — |
| C（预审 + 人工） | 86.7% | 40.0% | **0%** |
| C-auto（预审 pass 自动） | 86.7% | 46.7% | **13.2%** |
| D（无验证） | 77.8% | 44.4% | **28.3%** |

自动预审（Day 24 留存集 83 条）：**答错类拦截率 92.3%**（95%CI 80%–97%），误拦率 23.1%，
**缺口类拦截率 0%**——文档里没有可对照的内容，只能靠人。

三条要一起看的结论：

1. **防污染能量化**：错误回灌率 D 28.3% → C-auto 13.2% → C 0%，同时可答类 77.8% → 86.7%；
2. **自动化边界清楚**：答错类能拦（92.3%），缺口类拦不住（0%），所以人工这一层不能省；
3. **回灌替代不了补文档**：覆盖 B（补文档）60% 最高，回灌三组 40–47%。两者解决不同问题。

> ⚠ 语料虚构、规模小（9 份入库 + 6 份留出 + 3 份 v2、80 题），**结论只说明方向**；
> C 组只跑 1 个 seed 且审核人是实验者本人，引用其数据时标「仅供参考」。
> 完整数据、图表与局限见 [`experiments/report.md`](experiments/report.md)。

---

## 接口一览

| 接口 | 作用 |
|---|---|
| `POST /api/kb`、`GET /api/kb` | 创建知识库 / 列表（问答页选库用） |
| `POST /api/kb/{kb_id}/documents` | 上传文档（后台触发「重问缺口 / 经验冲突 / 过时判断」） |
| `GET /api/kb/{kb_id}/documents` | 文档列表（版本 + chunk 状态统计） |
| `DELETE /api/documents/{doc_id}` | 删文档（先删向量再删行；相关经验转待复核） |
| `POST /api/ask` | 问答（带引用、回答状态、置信度） |
| `POST /api/ask/{record_id}/correct` | 用户纠正 → 候选（提取 + 比对 + 预审） |
| `GET /api/gaps`、`POST /api/gaps/{cluster}/resolve` | 缺口列表（按簇聚合）/ 人工关闭 |
| `GET /api/experiences`、`GET /api/experiences/{id}`、`/trace` | 候选列表 / 审核包 / 生命周期时间线 |
| `POST /api/experiences`、`/{id}/approve`、`/{id}/reject` | 管理员补充 / 人工通过 / 驳回 |
| `POST /api/experiences/{id}/confirm`、`/deprecate` | 待复核：维持已验证 / 转过时 |
| `GET /api/injection-tasks`、`POST /api/injection-tasks/run` | 回灌任务状态 / 同进程执行待处理回灌 |
| `POST /api/eval/run`、`GET /api/eval/report` | 离线 RAGAS 抽检（≤ 5 题）/ 分数聚合 |
| `GET /api/health` | 健康检查 |

---

## 当 MCP 工具用（Claude Desktop / Cursor / Cline）

知识库不仅是个网页，也能被 Agent 直接调用：

```powershell
uv run uvicorn app.main:app --port 8000    # 后端先开着
```

客户端配置里写一行启动命令即可（**不需要部署**）：

```json
{
  "mcpServers": {
    "evokb": {
      "command": "uv",
      "args": ["run", "python", "-m", "app.mcp_server"],
      "cwd": "D:/evokb",
      "env": { "EVOKB_API_URL": "http://127.0.0.1:8000" }
    }
  }
}
```

暴露 4 个工具：`list_knowledge_bases` / `ask_knowledge_base` / `list_knowledge_gaps` /
`get_experience_trace`。**故意不放 approve/reject/delete**——单机 MVP 没有鉴权，
把改状态的能力交给任意 Agent 是不负责任的。
完整配置（Claude Desktop / Cursor / Cline）与限制见 [`docs/mcp.md`](docs/mcp.md)。

---

## 项目结构

```text
app/            FastAPI 后端（rag / gaps / experiences / prereview / injection / docupdate / graphs）
ui/             Streamlit 四页（仪表盘 / 问答 / 知识缺口 / 审核台）+ 统一主题（ui/theme.py），只走 HTTP
alembic/        数据库迁移（9 张表）
data/           虚构企业语料（ingest / heldout / v2）、问题集、带标签的纠正数据集
experiments/    五组对照实验框架、判分口径、数据汇总、报告与图表
scripts/        技术验证 spike、验收脚本、演示库准备
docs/           ADR、每日 devlog、面试稿、演示录制脚本、MCP 接入说明
tests/          838 条测试（存储隔离到临时目录）
```

---

## 局限与已知问题

| 项 | 说明 |
|---|---|
| 语料与规模 | 虚构企业、9+6+3 份文档、80 题；结论只说明方向，不能外推 |
| 判分依赖 LLM | 判分口径 `judge-v2`（缺口题允许「拒答」或「与标准答案一致」）；「拒答算对」会让总准确率不可跨组比（ADR 0013） |
| 缺口类污染测不出 | 15 道缺口题的规模上，缺口类错误经验的危害在 CI 内看不出 |
| C 组样本 | 1 个 seed + 审核人是实验者本人（知道标签）→ 其 0% 错误回灌率**仅供参考** |
| RAGAS | 只跑了 seed=42 的 200 条；faithfulness 不等于正确性（过时题答错仍可能得 1.0） |
| 依赖维护状态 | **`langchain-community` 已停止维护**，项目还在用它的 `SQLiteCache` 与 PDF/DOCX loader；迁移路径见 ADR 0001 的备注 |
| Chroma 进程内缓存 | HNSW 索引是进程内缓存（ADR 0012）：**独立 worker 进程写入的经验，常驻 API 进程看不见**，所以回灌要在同一进程里执行（审核台侧栏的「执行待处理回灌」） |
| 单机 | 没有多用户 / 权限 / 分布式（非目标），SQLite + 本地 Chroma |
| 上传限制 | 默认单文件 20MB、只收 `.md/.txt/.docx/.pdf`（超限 413 / 不支持 415），大文件请先转 Markdown |
| 鉴权 | 只有可选的单 `X-API-Key`（默认关，`API_KEY` 一设就生效）；**不是多用户权限体系** |
| 演示视频 | 待录（脚本：[`docs/demo_script.md`](docs/demo_script.md)） |

---

## 文档

| 文件 | 内容 |
|---|---|
| `EvoKB_项目技术文档.md` | 设计文档（架构、模块、数据库、API、实验设计、验收标准） |
| [`experiments/report.md`](experiments/report.md) | 对照实验报告（本文数字的来源） |
| [`docs/adr/`](docs/adr/) | 13 份架构决策记录（技术验证、切分、判分口径、回灌幂等、过时判断…） |
| [`docs/devlog/`](docs/devlog/) | 35 天每日开发日志（问题、取舍、踩过的坑） |
| [`docs/interview.md`](docs/interview.md) | 七个面试预埋点（每个 3–5 句，带实测数据） |
| [`docs/demo_script.md`](docs/demo_script.md) | 演示视频录制脚本 |
| [`CHANGELOG.md`](CHANGELOG.md) | 按 tag 的变更记录 |
| [`LICENSE`](LICENSE) | MIT |
