# 把 EvoKB 当 MCP 工具用（Claude Desktop / Cursor / Cline）

> 一句话：启动一个本地 MCP 服务，让任意支持 MCP 的 Agent 直接查你的企业知识库。
> **不需要部署**——客户端配置里写「怎么启动这个进程」就行。

## 它暴露了哪些工具

| 工具 | 作用 | 备注 |
|---|---|---|
| `list_knowledge_bases` | 列出知识库（id / 名称 / 文档数） | 不传 `kb_id` 时其余工具默认用第一个库 |
| `ask_knowledge_base` | 提问，返回答案 + 回答状态（full/partial/none）+ 置信度 + 引用 | **会写一条问答记录**（与网页提问一致） |
| `list_knowledge_gaps` | 按簇列出知识缺口（`status=open/resolved`） | 含出现次数与原因分布 |
| `get_experience_trace` | 查一条经验的证据链（审核包 + 时间线 + 关联缺口） | 回答「这条知识谁、何时、基于什么加的」 |

**故意没放的**：approve / reject / delete / 上传。单机 MVP 没有鉴权，把「改状态」的能力交给任意 Agent 是不负责任的。

## 前置条件（两个进程）

MCP 服务是**独立进程**，它通过 HTTP 调后端，所以：

```powershell
# 1) 后端必须先开着（默认 8000）
uv run uvicorn app.main:app --port 8000

# 2) MCP 服务由客户端按需拉起，不用你手动跑
```

如果后端没开，工具会直接返回一句可操作的提示：
`❌ 连不上后端 http://127.0.0.1:8000。请先启动：uv run uvicorn app.main:app --port 8000`

## Claude Desktop

编辑 `%APPDATA%\Claude\claude_desktop_config.json`（Windows）或
`~/Library/Application Support/Claude/claude_desktop_config.json`（macOS）：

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

重启 Claude Desktop，输入框右侧会出现工具图标；问「一线城市住宿标准是多少」时，
它会先调 `ask_knowledge_base`，再按返回的引用回答。

> `cwd` 必须指向仓库根（`app` 包在那里）。用了 `uv` 时它会自己找 `.venv`。

## Cursor

项目根建 `.cursor/mcp.json`（或全局 `~/.cursor/mcp.json`）：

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

Cursor → Settings → MCP，看到 `evokb` 变绿即可；在 Chat 里用 `@evokb` 显式引用工具。

## Cline / 其他客户端

Cline 在 MCP Servers 面板里「Add Server」→ 选 stdio → Command 填 `uv`，Args 填
`run python -m app.mcp_server`，Working directory 填仓库根，环境变量加 `EVOKB_API_URL`。

## 远程模式（可选，需要公网或内网穿透）

```powershell
uv run python -m app.mcp_server --http --host 0.0.0.0 --port 8765
# 客户端里填：http://<你的地址>:8765/mcp（transport = streamable HTTP）
```

远程模式**没有任何鉴权**——只适合本机/内网临时演示，别直接对公网开。

## 自己验证一遍（不装客户端）

```powershell
# 后端开着的前提下
uv run python - <<'PY'
import asyncio
from mcp import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters

async def main():
    params = StdioServerParameters(command="uv",
                                   args=["run", "python", "-m", "app.mcp_server"],
                                   cwd="D:/evokb")
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print([t.name for t in (await s.list_tools()).tools])
            print((await s.call_tool("ask_knowledge_base",
                                     {"question": "一线城市员工住宿标准是多少？"})).content[0].text[:400])

asyncio.run(main())
PY
```

## 已知限制

1. **stdio 模式下后端必须在跑**（MCP 服务不内嵌 LLM/向量库，只做协议转发）；
2. **`ask_knowledge_base` 会写问答记录**——它不是只读工具，演示时别拿生产库玩；
3. **没有鉴权**：所有能启动这个进程的人都能查全库；
4. 工具输出裁掉了 `retrieved_chunks`（完整响应很占 token），需要原文时用引用里的
   `snippet`/`header_path`，或直接查 `/api/experiences/{id}/trace`。
