"""前端用的后端客户端：只通过 HTTP 调 FastAPI，不 import 任何后端代码

设计文档 §3.1：前端（Streamlit）──HTTP──▶ FastAPI。这样前端和后端可以分开部署，
也不会因为 import 后端模块而在前端进程里再加载一遍嵌入模型。

所有失败都转成 ApiError，message 已经是写给用户看的话，页面直接显示即可。
"""

import os
from typing import Any, Dict, List, Optional

import httpx

DEFAULT_API_URL = "http://127.0.0.1:8000"
DEFAULT_TIMEOUT = 120.0  # 秒：问答要调大模型，慢的时候十几秒也正常


def default_api_url() -> str:
    return os.environ.get("EVOKB_API_URL", DEFAULT_API_URL)


class ApiError(Exception):
    """调用后端失败。str(e) 就是给用户看的说明。"""


def _error_detail(resp: httpx.Response) -> str:
    """尽量取出后端写的错误原因（FastAPI 的 {"detail": ...}），取不到就截一段原文"""
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):  # 422：参数校验错误，每项有 msg
        msgs = [str(item.get("msg", item)) if isinstance(item, dict) else str(item)
                for item in detail]
        return "；".join(msgs)
    return (resp.text or "").strip()[:200] or "没有错误说明"


class EvoKBClient:
    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        transport: Optional[httpx.BaseTransport] = None,  # 测试时注入 MockTransport
    ):
        self.base_url = (base_url or default_api_url()).strip().rstrip("/")
        self.timeout = timeout
        self._transport = transport

    def _request(self, method: str, path: str, **kwargs) -> Any:
        # 后端开了最小鉴权（EVOKB_API_KEY）时自动带 X-API-Key；没设就不发
        key = (os.environ.get("EVOKB_API_KEY") or "").strip()
        if key:
            kwargs.setdefault("headers", {"X-API-Key": key})
        try:
            with httpx.Client(base_url=self.base_url, timeout=self.timeout,
                              transport=self._transport) as client:
                resp = client.request(method, path, **kwargs)
        except httpx.ConnectError:
            raise ApiError(
                f"连不上后端 {self.base_url}。请先启动后端：uv run uvicorn app.main:app"
            ) from None
        except httpx.TimeoutException:
            raise ApiError(
                f"后端超过 {self.timeout:.0f} 秒没有响应（可能正在加载模型或等待大模型），稍后再试"
            ) from None
        except httpx.InvalidURL:
            raise ApiError(f"后端地址不合法：{self.base_url}") from None
        except httpx.HTTPError as e:
            raise ApiError(f"请求后端失败：{type(e).__name__}") from None

        if resp.status_code >= 400:
            raise ApiError(f"后端返回 {resp.status_code}：{_error_detail(resp)}")
        try:
            return resp.json()
        except ValueError:
            raise ApiError("后端返回了无法解析的内容") from None

    def health(self) -> Dict[str, Any]:
        return self._request("GET", "/api/health")

    def list_kbs(self) -> List[Dict[str, Any]]:
        return self._request("GET", "/api/kb")

    def ask(self, kb_id: str, question: str, top_k: int = 5) -> Dict[str, Any]:
        return self._request(
            "POST", "/api/ask", json={"kb_id": kb_id, "question": question, "top_k": top_k}
        )
    def submit_correction(self, record_id: str, correct_answer: str) -> Dict[str, Any]:
        return self._request(
            "POST", f"/api/ask/{record_id}/correct", json={"correct_answer": correct_answer}
        )
    def get_gaps(
        self, kb_id: str, status: str = "open", limit: int = 50, offset: int = 0
    ) -> Dict[str, Any]:
        return self._request(
            "GET", "/api/gaps",
            params={"kb_id": kb_id, "status": status, "limit": limit, "offset": offset},
        )

    def resolve_gap(self, cluster_id: str) -> Dict[str, Any]:
        return self._request("POST", f"/api/gaps/{cluster_id}/resolve")


    def list_experiences(
        self, kb_id: str, status: str = "candidate", include_blocked: bool = False,
        needs_review: bool | None = None, limit: int = 50, offset: int = 0,
    ) -> Dict[str, Any]:
        params = {
            "kb_id": kb_id, "status": status,
            "include_blocked": include_blocked, "limit": limit, "offset": offset,
        }
        if needs_review is not None:
            params["needs_review"] = needs_review
        return self._request("GET", "/api/experiences", params=params)

    def get_experience(self, experience_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/api/experiences/{experience_id}")

    def get_experience_trace(self, experience_id: str) -> Dict[str, Any]:
        """证据链：审核包 + 状态变更时间线 + 关联缺口（Day 19 接口）。"""
        return self._request("GET", f"/api/experiences/{experience_id}/trace")

    def approve_experience(self, experience_id: str, operator: str) -> Dict[str, Any]:
        return self._request(
            "POST", f"/api/experiences/{experience_id}/approve",
            json={"operator": operator},
        )

    def reject_experience(
        self, experience_id: str, operator: str, reason: str
    ) -> Dict[str, Any]:
        return self._request(
            "POST", f"/api/experiences/{experience_id}/reject",
            json={"operator": operator, "reason": reason},
        )

    def list_injection_tasks(
        self, kb_id: str | None = None, status: str | None = None, limit: int = 50,
    ) -> Dict[str, Any]:
        """回灌任务列表（按创建时间倒序）。仪表盘看 pending/done/failed 用。"""
        params: Dict[str, Any] = {"limit": limit}
        if kb_id:
            params["kb_id"] = kb_id
        if status:
            params["status"] = status
        return self._request("GET", "/api/injection-tasks", params=params)

    def run_injection_tasks(self) -> Dict[str, Any]:
        """在本进程里把 pending 回灌任务跑完（Day 30）。写完立即可检索。"""
        return self._request("POST", "/api/injection-tasks/run")

    def confirm_experience(self, experience_id: str, operator: str) -> Dict[str, Any]:
        """待复核经验「维持 Verified」（Day 29）：只清 needs_review，不改状态。"""
        return self._request(
            "POST", f"/api/experiences/{experience_id}/confirm",
            json={"operator": operator},
        )

    def deprecate_experience(
        self, experience_id: str, operator: str, reason: str = ""
    ) -> Dict[str, Any]:
        """待复核经验「转 Deprecated」（Day 29）：走状态机 + 删经验向量。"""
        return self._request(
            "POST", f"/api/experiences/{experience_id}/deprecate",
            json={"operator": operator, "reason": reason},
        )

