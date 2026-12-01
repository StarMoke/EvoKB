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
