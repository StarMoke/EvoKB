# Day 38 · 把知识库包成 MCP 工具（2026-12-03）

> 动机：对标同类项目（Salvo 用 MCP 注册工具），但**不是堆热词**——企业知识库本来就该被 Agent 调用。
> 约束：只暴露读操作 + `ask`；单机 MVP 没有鉴权，写状态的能力不能交给任意 Agent。

---

## 1. 交付物

| 文件 | 内容 |
|---|---|
| `app/mcp_server.py` | MCP 服务（stdio 默认，`--http` 走 streamable HTTP），4 个工具 |
| `docs/mcp.md` | Claude Desktop / Cursor / Cline 三份可复制的配置 + 限制说明 |
| `tests/test_mcp_server.py` | 9 条（参数传递、字段裁剪、缺省 kb、无库提示、连不上后端、HTTP 错误、参数夹取、工具名契约） |
| `README.md` | 新增「当 MCP 工具用」一节 |

**依赖**：`uv add mcp`（2.3.0）。注意 2.x 把 `FastMCP` 改名成 `MCPServer`，
网上大量教程还是 `from mcp.server.fastmcp import FastMCP`——那个在 2.x 里会直接报迁移提示。

## 2. 四个工具与两个刻意的取舍

| 工具 | 作用 |
|---|---|
| `list_knowledge_bases` | 列库（id / 名称 / 文档数） |
| `ask_knowledge_base` | 提问 → 答案 + 回答状态 + 置信度 + 引用（**会写 qa_records**） |
| `list_knowledge_gaps` | 缺口（按簇，open/resolved） |
| `get_experience_trace` | 一条经验的证据链（审核包 + 时间线 + 关联缺口） |

取舍 1：**字段裁剪**。`/api/ask` 的完整响应里有 `retrieved_chunks`（top-k 元数据），
直接丢给 Agent 很占 token；工具只回答案/状态/引用。
取舍 2：**不传 `kb_id` 时取第一个库**。单机 MVP 一般只有一个库；多库场景请显式传，
「猜一个库」只适合演示，所以文档里写明了。

## 3. 端到端冒烟（真 MCP 客户端 → stdio → 后端）

`ClientSession` + `stdio_client` 连本机服务，结果：

| 检查 | 结果 |
|---|---|
| 工具列表 | 4 个名字与契约一致 |
| `list_knowledge_bases` | `Day5 实验 / 12 份文档` |
| `ask_knowledge_base`（一线城市住宿标准） | `status=full`，1 条引用，答案 600 元/晚 |
| `list_knowledge_gaps` | `total=1`，首条「加班到几点才算加班，需要延长多久」 |
| 不传 `kb_id` | 自动取第一个库，`full` |

> 顺带一个真实观察：dev 库返回的是 **600 元/晚**（文档写 500），因为开发库里有一条
> 被回灌过的经验改了这条标准——这正是「经验覆盖文档」在真实数据上的样子。

## 4. 测试

新增 9 条，全量 **804** 通过（`ruff` 干净）。测试用假 HTTP 客户端，不打网络、不依赖后端。

重点两条：
- `test_ask_uses_explicit_kb_and_trims_payload`：断言 `retrieved_chunks` 与多余字段被裁掉、`top_k` 夹到 10；
- `test_registered_tools`：工具名是给 Agent 看的契约，改名等于破坏调用方。

## 5. 怎么用（给用户的两句）

```powershell
uv run uvicorn app.main:app --port 8000     # 后端开着
```

客户端配置里加一段 `uv run python -m app.mcp_server`（`cwd` 指向仓库根），
Claude Desktop 重启后即可让模型直接查库。**不需要部署网站**：MCP 是协议不是应用商店，
本地 stdio 是主流分发方式；要远程才用 `--http`（无鉴权，别对公网开）。

## 6. 遗留

1. **没有做写入类工具**（approve / reject / 上传）——需要先有鉴权体系，属非目标；
2. **没有登记到 MCP 目录**（Smithery / mcp.so）：那是宣传动作，不是功能；面试演示本机即可；
3. `ask_knowledge_base` 会写问答记录（与网页一致）——如果以后给外部 Agent 用，
   需要加只读开关（`persist=False`），否则外部调用会污染统计。
4. **未在第三方客户端实测**：Claude Desktop / Cursor 的配置我们写了，但本机没装它们；
   能对外说的只有「用真 MCP ClientSession 冒烟通过」，不要说成「已接入 Claude Desktop」。

---

## 7. ��天追加：证据链可视化 + 检索指标（同一天完成）

### 7.1 审核台证据链（②）

- `ui/client.py` 加 `get_experience_trace()`（原先没有，审核台里一行 trace 都没渲染）；
- 审核台两个分支（候选 / 待复核）都加「🧬 证据链（生命周期时间线·N 次变更）」折叠区：
  状态迁移 + trigger 中文化（人工确认/驳回/文档更新/回灌自动处理）+ 操作人 + 时间 + 关联缺口；
  时间线为空时说明「创建不是迁移」，不让人以为坏了；trace 拉不到时降级成一行 caption，不搞崩页面。
- 新增 3 条 UI 测试（时间线渲染/空时间线说明/拉取失败降级），审核台 23 条全绿。

### 7.2 检索指标（③）——先做探针，再决定

DP 的前提（「有 chunk 级标注才跑」）是对的：`test.jsonl` **没有** chunk 级标注。
但有一条中间路：`source_section` 带小节编号，可自动匹配 `chunks.header_path`。

| 匹配方式 | 结果（clean v1 库，40 题） |
|---|---|
| v1：整段 source_section 当子串找 | 0–2%（题集写「第二章 2.1 申请流程」，chunk 写「… > 第二章 出差申请 > 2.1 申请流程」） |
| **v2：只取最后一个编号 token（如 2.1）** | **19/20（answerable 14/15 + outdated 5/5），gap/no_answer 0——后者不是失败，是正确答案就是「库里没有」** |

所以：只评 `answerable + outdated`（20 题），`T-A-05` 小节无编号用 header 子串兜底，覆盖 20/20。

**结果（seed=42，5 组）**：A/B Recall@5 = **1.000**、MRR 0.967、NDCG 0.975；
C/C-auto 0.950 / 0.892；D 0.950 / **0.812**。

三个结论：① 检索不是瓶颈（A/B 满额），短板在知识覆盖与生成端；
② 经验入厍挤占 top-k，MRR 跟着降；③ D 的错误经验排在正确文档前面（MRR 0.812 最低），
与它可答类准确率 77.8% 最低互相印证。

已接进报告数据链：`experiments/eval_retrieval.py` → `results/retrieval_*.json` →
`report_data.py`（`retrieval` 段）→ `report.md §3.6`，`test_report_data.py` 新增 1 条断言。

### 7.3 测试

全量 **808 passed**（`ruff` 干净）。新增 4 条：审核台证据链 3 条 + 报告数据 1 条。
期间被仓库自己的守卫拦了一次：时间线里用了全角空格 `U+3000`，`test_no_invisible_chars` 直接判红。
