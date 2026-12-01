"""把 EvoKB 暴露成 MCP 工具，供 Claude Desktop / Cursor / Cline 等客户端直接调用。

## 这是什么，不是什么

- **是**：一个本地 MCP 服务（stdio 默认），把「问答 / 缺口 / 证据链」包成工具，
  让任意支持 MCP 的 Agent 能直接查你的企业知识库；
- **不是**：公网服务。不需要部署网站——客户端配置里写 `uv run python -m app.mcp_server`
  即可；要远程用再加 `--http`（streamable HTTP）。

## 两条约定

1. **只走 HTTP 调后端**（和 `ui/` 一样不 import 后端代码）：MCP 服务是独立进程，
   所以**后端必须开着**，否则工具会明确告诉你「连不上后端」。
2. **只放读操作 + `ask`**：没有 approve / reject / delete。单机 MVP 没有鉴权，
   把写状态的能力暴露给任意 Agent 是不负责任的。`ask` 会写一条 `qa_records`（和页面提问一样），
   这一点在工具描述里也写了。

## 用法

```powershell
uv run python -m app.mcp_server              # stdio（客户端配置用这个）
uv run python -m app.mcp_server --http       # streamable HTTP：http://127.0.0.1:8765/mcp
```

客户端配置示例见 `docs/mcp.md`（Claude Desktop / Cursor 两段可直接复制）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional

import httpx
from mcp.server.mcpserver import MCPServer

DEFAULT_API_URL = "http://127.0.0.1:8000"
DEFAULT_TIMEOUT = 180.0  # 一次问答含检索 + LLM，180 秒是「慢但真实」的上限


def api_url() -> str:
    return (os.environ.get("EVOKB_API_URL") or DEFAULT_API_URL).rstrip("/")


def _client() -> httpx.Client:
    return httpx.Client(base_url=api_url(), timeout=DEFAULT_TIMEOUT)


def _error(exc: Exception) -> str:
    if isinstance(exc, httpx.ConnectError):
        return (f"❌ 连不上后端 {api_url()}。请先启动："
                f"`uv run uvicorn app.main:app --port 8000`")
    if isinstance(exc, httpx.HTTPStatusError):
        return f"❌ 后端返回 {exc.response.status_code}：{exc.response.text[:300]}"
    return f"❌ 调用失败：{type(exc).__name__}: {exc}"


def _dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=1)


def resolve_kb_id(client: httpx.Client, kb_id: Optional[str]) -> str:
    """不传 kb_id 时用第一个知识库（单机 MVP 通常只有一个库）。

    多库场景请显式传——「猜一个库」只适合演示，不适合当成默认行为藏在后面。
    """
    if kb_id:
        return kb_id
    resp = client.get("/api/kb")
    resp.raise_for_status()
    kbs: List[Dict[str, Any]] = resp.json()
    if not kbs:
        raise ValueError("后端里还没有知识库，先导入语料：scripts/upload_corpus.py data/corpus")
    return kbs[0]["kb_id"]


server = MCPServer(
    name="evokb",
    version="1.0.0",
    instructions=(
        "EvoKB 是一个企业知识库（RAG + 知识缺口 + 经验回灌）。"
        "回答企业制度类问题前先调 ask_knowledge_base；它返回带引用的答案与回答状态"
        "（full/partial/none），partial 与 none 表示知识库没有完整答案。"
        "list_knowledge_gaps 可以看「哪些问题答不好」，"
        "get_experience_trace 可以看一条已验证经验的证据链。"
    ),
)


@server.tool(
    description="列出知识库（id / 名称 / 文档数）。不传 kb_id 时其他工具默认用第一个库。"
)
def list_knowledge_bases() -> str:
    try:
        with _client() as client:
            resp = client.get("/api/kb")
            resp.raise_for_status()
            return _dump(resp.json())
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


@server.tool(
    description=(
        "向企业知识库提问，返回答案、回答状态（full/partial/none）、置信度与引用来源。"
        "注意：这次提问会写入问答记录（与网页提问一致）。"
    )
)
def ask_knowledge_base(question: str, kb_id: Optional[str] = None, top_k: int = 5) -> str:
    try:
        with _client() as client:
            payload = {
                "kb_id": resolve_kb_id(client, kb_id),
                "question": question,
                "top_k": max(1, min(int(top_k), 10)),
            }
            resp = client.post("/api/ask", json=payload)
            resp.raise_for_status()
            data = resp.json()
            # 只挑对 Agent 有用的字段：完整响应里 retrieved_chunks 很占 token
            return _dump({
                "answer": data.get("answer"),
                "answer_status": data.get("answer_status"),
                "is_gap": data.get("is_gap"),
                "confidence": data.get("confidence"),
                "low_confidence": data.get("low_confidence"),
                "citations": [
                    {k: c.get(k) for k in ("ref", "doc_name", "header_path", "source",
                                           "experience_id", "similarity", "snippet")}
                    for c in (data.get("citations") or [])
                ],
                "record_id": data.get("record_id"),
            })
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


@server.tool(
    description=(
        "按簇列出知识缺口（答不好/答不上的问题），含出现次数与原因分布。"
        "status: open（待解决）或 resolved（已解决）。"
    )
)
def list_knowledge_gaps(
    kb_id: Optional[str] = None, status: str = "open", limit: int = 20
) -> str:
    try:
        if status not in ("open", "resolved"):
            return "❌ status 只能是 open 或 resolved"
        with _client() as client:
            params = {
                "kb_id": resolve_kb_id(client, kb_id),
                "status": status,
                "limit": max(1, min(int(limit), 200)),
            }
            resp = client.get("/api/gaps", params=params)
            resp.raise_for_status()
            data = resp.json()
            return _dump({"total": data.get("total"), "items": data.get("items")})
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


@server.tool(
    description=(
        "查一条经验条目的证据链：审核包 + 状态变更时间线 + 关联缺口。"
        "用于回答「这条知识是谁在什么时候、基于什么证据加进来的」。"
    )
)
def get_experience_trace(experience_id: str) -> str:
    try:
        with _client() as client:
            resp = client.get(f"/api/experiences/{experience_id}/trace")
            resp.raise_for_status()
            return _dump(resp.json())
    except Exception as exc:  # noqa: BLE001
        return _error(exc)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="EvoKB MCP 服务（默认 stdio）")
    parser.add_argument("--http", action="store_true",
                        help="用 streamable HTTP 而不是 stdio（远程/调试用）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)

    if args.http:
        # 远程模式：客户端用 http://<host>:<port>/mcp 连接
        server.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        # stdio：客户端把命令写进配置即可，不要在本机终端手动跑（会一直等 stdin）
        server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
