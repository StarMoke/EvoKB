"""Day 13 缺口页：Streamlit AppTest 无头跑真实页面，后端用假客户端。

覆盖：加载列知识库、按 count 展示簇（代表问题 / reason 分布 / 状态）、人工关闭、空缺口、出错不崩。
"""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from ui.client import ApiError, EvoKBClient

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "ui" / "pages" / "2_知识缺口.py"

KBS = [
    {"kb_id": "kb-1", "name": "Day5 实验", "description": "", "document_count": 9},
    {"kb_id": "kb-2", "name": "第二个库", "description": "", "document_count": 0},
]


def make_gaps_body(items, total=None):
    return {"items": items, "total": total if total is not None else len(items),
            "limit": 50, "offset": 0}


GAP_ITEMS = [
    {"cluster_id": "c1", "representative_question": "晚上加班到几点才算加班？",
     "count": 3, "reason_distribution": {"none": 3}, "status": "open"},
    {"cluster_id": "c2", "representative_question": "周末加班工资几倍？",
     "count": 1, "reason_distribution": {"partial": 1}, "status": "open"},
]


@pytest.fixture()
def backend(monkeypatch):
    state = {"kbs": KBS, "body": make_gaps_body(GAP_ITEMS),
             "resolve_calls": [], "list_error": None, "gaps_error": None}

    def list_kbs(self):
        if state["list_error"]:
            raise state["list_error"]
        return state["kbs"]

    def get_gaps(self, kb_id, status="open", limit=50, offset=0):
        state["gaps_calls"] = (kb_id, status, limit, offset)
        if state["gaps_error"]:
            raise state["gaps_error"]
        return state["body"]

    def resolve_gap(self, cluster_id):
        state["resolve_calls"].append(cluster_id)
        return {"cluster_id": cluster_id, "resolved": 1}

    monkeypatch.setattr(EvoKBClient, "list_kbs", list_kbs)
    monkeypatch.setattr(EvoKBClient, "get_gaps", get_gaps)
    monkeypatch.setattr(EvoKBClient, "resolve_gap", resolve_gap)
    monkeypatch.delenv("EVOKB_API_URL", raising=False)
    return state


def run_page():
    return AppTest.from_file(str(PAGE), default_timeout=30).run()


def texts(elements):
    return [e.value for e in elements]


def test_page_loads_and_lists_knowledge_bases(backend):
    at = run_page()
    assert not at.exception
    kb_box = at.sidebar.selectbox(key="kb")
    assert kb_box.options == ["Day5 实验（9 份文档）", "第二个库（0 份文档）"]
    assert kb_box.value == "kb-1"


def test_page_shows_clusters_with_count_reason_and_status(backend):
    at = run_page()
    assert not at.exception
    markdown = texts(at.markdown)
    assert any("3 次" in t and "晚上加班到几点才算加班" in t for t in markdown)
    assert any("1 次" in t and "周末加班工资几倍" in t for t in markdown)
    captions = texts(at.caption)
    assert any("none×3" in c for c in captions)
    assert any("partial×1" in c for c in captions)
    assert any("待解决" in c for c in captions)
    assert any("共 2 个缺口簇" in c for c in captions)


def test_resolve_button_calls_backend(backend):
    at = run_page()
    at.button(key="resolve_c1").click().run()
    assert backend["resolve_calls"] == ["c1"]


def test_empty_gaps_shows_hint(backend):
    backend["body"] = make_gaps_body([])
    at = run_page()
    assert not at.exception
    assert any("没有缺口" in i.value for i in at.info)


def test_resolved_view_has_no_resolve_button(backend):
    backend["body"] = make_gaps_body(
        [{"cluster_id": "c1", "representative_question": "已解决的问题",
          "count": 1, "reason_distribution": {"none": 1}, "status": "resolved"}]
    )
    at = run_page()
    # 切到「已解决」视图后，不该有「标记已解决」按钮
    at.sidebar.selectbox(key="status_filter").select("resolved").run()
    assert not at.exception
    assert not any(b.key and b.key.startswith("resolve_") for b in at.button)
    assert any("已解决" in c for c in texts(at.caption))


def test_backend_error_is_shown_without_crashing(backend):
    backend["gaps_error"] = ApiError("连不上后端")
    at = run_page()
    assert not at.exception
    assert any("连不上后端" in e.value for e in at.error)
