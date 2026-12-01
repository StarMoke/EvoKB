"""Day 40：进化仪表盘页（缺口 / 经验 / 回灌 的当前截面）。

守三件事：
1. 四个关键数字与接口返回值一致（不是页面自己算的）；
2. **预审 block 比例 = block ÷ 候选总数**（§9.4 的口径），且分母为 0 时显示「—」而不是 0%；
3. 接口报错时不崩，显示错误并停下。

用假客户端，不打网络。
"""

import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ui.client import ApiError, EvoKBClient  # noqa: E402

PAGE = ROOT / "ui" / "pages" / "0_仪表盘.py"
KBS = [{"kb_id": "kb-1", "name": "Day5 实验", "description": "", "document_count": 9}]


def candidate(cid, pre):
    return {"experience_id": cid, "title": f"候选{cid}", "content": "", "scope": "全员",
            "source": "correction", "status": "candidate", "relation": "new",
            "pre_review_status": pre, "pre_review_reason": "", "gap_id": None,
            "qa_record_id": None, "question": ""}


@pytest.fixture()
def backend(monkeypatch):
    state = {
        "kbs": KBS,
        "open_gaps": {"items": [
            {"cluster_id": "c1", "representative_question": "加班到几点算加班",
             "count": 3, "reason_distribution": {"none": 3}, "status": "open"},
            {"cluster_id": "c2", "representative_question": "周末加班工资几倍",
             "count": 1, "reason_distribution": {"partial": 1}, "status": "open"},
        ], "total": 2, "limit": 200, "offset": 0},
        "resolved_gaps": {"items": [], "total": 5, "limit": 200, "offset": 0},
        "exp_totals": {"candidate": 4, "verified": 6, "rejected": 3, "deprecated": 1},
        "candidates": [candidate("e1", "block"), candidate("e2", "pass"),
                       candidate("e3", "pass"), candidate("e4", "flag")],
        "pending_review_total": 2,
        "tasks": {"items": [
            {"task_id": "t1", "experience_id": "e9", "injection_key": "k1", "status": "done",
             "retry_count": 0, "title": "远程办公补贴", "updated_at": "2026-11-30T10:00:00"},
            {"task_id": "t2", "experience_id": "e8", "injection_key": "k2", "status": "pending",
             "retry_count": 0, "title": "加班认定", "updated_at": "2026-11-30T11:00:00"},
        ], "total": 2},
        "list_error": None,
    }

    def list_kbs(self):
        return state["kbs"]

    def get_gaps(self, kb_id, status="open", limit=50, offset=0):
        return state["open_gaps"] if status == "open" else state["resolved_gaps"]

    def list_experiences(self, kb_id, status="candidate", include_blocked=False,
                         needs_review=None, limit=50, offset=0):
        if needs_review:
            return {"items": [], "total": state["pending_review_total"], "limit": 1, "offset": 0}
        if status == "candidate" and limit > 1:
            return {"items": state["candidates"], "total": len(state["candidates"]),
                    "limit": limit, "offset": 0}
        return {"items": [], "total": state["exp_totals"][status], "limit": limit, "offset": 0}

    def list_injection_tasks(self, kb_id=None, status=None, limit=50):
        if state["list_error"]:
            raise state["list_error"]
        return state["tasks"]

    monkeypatch.setattr(EvoKBClient, "list_kbs", list_kbs)
    monkeypatch.setattr(EvoKBClient, "get_gaps", get_gaps)
    monkeypatch.setattr(EvoKBClient, "list_experiences", list_experiences)
    monkeypatch.setattr(EvoKBClient, "list_injection_tasks", list_injection_tasks)
    return state


def run_page():
    return AppTest.from_file(str(PAGE), default_timeout=30).run()


def metric_map(at):
    return {m.label: m.value for m in at.metric}


def test_dashboard_shows_core_numbers(backend):
    at = run_page()
    assert not at.exception
    m = metric_map(at)
    assert m["待解决缺口簇"] == "2"
    assert m["已解决缺口簇"] == "5"
    assert m["已验证经验"] == "6"
    assert m["待审候选"] == "4"
    assert m["待复核经验"] == "2"


def test_block_rate_uses_candidates_as_denominator(backend):
    """1 条 block / 4 条候选 = 25%（§9.4 口径）——分母换成「全部经验」会算错。"""
    at = run_page()
    m = metric_map(at)
    assert m["预审 block 比例"] == "25%"
    captions = " ".join(c.value for c in at.caption)
    assert "block 1 / flag 1 / pass 2" in captions


def test_task_counts_and_recent_table(backend):
    at = run_page()
    m = metric_map(at)
    assert m["回灌待处理"] == "1"      # pending 1 + running 0
    assert m["回灌失败"] == "0"
    assert any("远程办公补贴" in str(row) for row in at.dataframe[0].value.to_dict("records"))


def test_block_rate_na_when_no_candidates(backend):
    backend["exp_totals"]["candidate"] = 0
    backend["candidates"] = []
    at = run_page()
    assert metric_map(at)["预审 block 比例"] == "—"     # 分母为 0 不显示 0%


def test_backend_error_is_shown_not_crashed(backend):
    backend["list_error"] = ApiError("连不上后端 http://127.0.0.1:8000")
    at = run_page()
    assert not at.exception
    assert any("连不上后端" in e.value for e in at.error)


def test_no_knowledge_base_shows_hint(backend):
    backend["kbs"] = []
    at = run_page()
    assert not at.exception
    assert any("还没有知识库" in i.value for i in at.info)
