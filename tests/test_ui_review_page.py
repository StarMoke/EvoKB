"""Day 18：审核台页面的 AppTest 用例（无头跑真实页面脚本，后端用假客户端）。

覆盖：
- 列表渲染、未填审核人时的提示与「通过」按钮禁用
- 通过要勾选确认；驳回必须填原因
- 409（已被别人处理）→ 提示并刷新，不是只弹错误
- relation=None 显示成「待人工判断」；compare 判出冲突要标红
- 悬空 chunk 显示「已不存在」；空列表有提示
"""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from ui.client import ApiError, EvoKBClient

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "ui" / "pages" / "3_审核台.py"

KBS = [{"kb_id": "kb-1", "name": "测试库", "description": "", "document_count": 9}]

ITEM = {
    "experience_id": "e1",
    "title": "一线城市住宿标准",
    "content": "600 元/晚",
    "scope": "一线城市员工级",
    "source": "correction",
    "status": "candidate",
    "relation": "conflict",
    "pre_review_status": "pass",
    "pre_review_reason": "占位:Day 25 替换",
    "gap_id": None,
    "qa_record_id": "r1",
    "question": "一线城市住宿标准是多少？",
    "user_input": "一线城市住宿是 600 元",
    "submitted_by": "alice",
    "needs_review": False,
    "confidence": None,
    "created_at": "2026-11-18T10:00:00",
}

PACKET = {
    **ITEM,
    "answer": "我不知道",
    "extract_version": "extract-v1:abcd1234",
    "quotes": ["一线城市住宿是 600 元"],
    "related_chunks": [
        {"chunk_id": "c1", "doc_name": "HR-2024-001.md",
         "header_path": "第四章 住宿标准", "content": "一线城市员工级 500 元/晚",
         "missing": False},
    ],
    "target_experience": {
        "experience_id": "old", "title": "一线城市住宿", "scope": "一线城市员工级",
        "content": "500 元/晚", "status": "verified", "missing": False,
    },
    "compare": {
        "compare_version": "compare-v1:deadbeef", "similarity": 0.98,
        "reason": "数值冲突", "compare_failed": False, "matches": [],
        "has_conflict": True,
    },
    "verified_by": None, "verified_at": None, "reject_reason": None,
    "deprecated_at": None,
}


def body(items=None):
    items = [ITEM] if items is None else items
    return {"items": items, "total": len(items), "limit": 50, "offset": 0}


TRACE = {
    "packet": PACKET,
    "timeline": [{
        "id": "s1", "from_status": "candidate", "to_status": "verified",
        "trigger": "manual_review", "operator": "alice",
        "created_at": "2026-11-25T10:00:00+00:00",
    }],
    "gap": {"id": "g1", "question": "一线城市住宿标准是多少？", "reason": "partial",
            "status": "open", "cluster_id": "c1"},
}


@pytest.fixture()
def backend(monkeypatch):
    state = {
        "kbs": KBS,
        "body": body(),
        "packet": PACKET,
        "approve_calls": [],
        "reject_calls": [],
        "confirm_calls": [],
        "deprecate_calls": [],
        "pending_body": body([]),
        "list_error": None,
        "packet_error": None,
        "approve_error": None,
        "reject_error": None,
    }

    def list_kbs(self):
        if state["list_error"]:
            raise state["list_error"]
        return state["kbs"]

    def list_experiences(self, kb_id, status="candidate", include_blocked=False,
                         needs_review=None, limit=50, offset=0):
        state["list_params"] = (kb_id, status, include_blocked, limit, offset)
        state["list_needs_review"] = needs_review
        if needs_review is None:
            return state["body"]
        return state["pending_body"]

    def get_experience(self, experience_id):
        if state["packet_error"]:
            raise state["packet_error"]
        return state["packet"]

    def approve_experience(self, experience_id, operator):
        state["approve_calls"].append((experience_id, operator))
        if state["approve_error"]:
            raise state["approve_error"]
        return {"experience_id": experience_id, "status": "verified",
                "operator": operator, "trigger": "manual_review"}

    def reject_experience(self, experience_id, operator, reason):
        state["reject_calls"].append((experience_id, operator, reason))
        if state["reject_error"]:
            raise state["reject_error"]
        return {"experience_id": experience_id, "status": "rejected",
                "operator": operator, "trigger": "reject", "reject_reason": reason}

    def confirm_experience(self, experience_id, operator):
        state["confirm_calls"].append((experience_id, operator))
        return {"experience_id": experience_id, "status": "verified",
                "needs_review": False, "operator": operator}

    def deprecate_experience(self, experience_id, operator, reason=""):
        state["deprecate_calls"].append((experience_id, operator, reason))
        return {"experience_id": experience_id, "status": "deprecated",
                "operator": operator, "trigger": "manual_deprecate"}

    monkeypatch.setattr(EvoKBClient, "list_kbs", list_kbs)
    monkeypatch.setattr(EvoKBClient, "list_experiences", list_experiences)
    monkeypatch.setattr(EvoKBClient, "get_experience", get_experience)
    monkeypatch.setattr(EvoKBClient, "approve_experience", approve_experience)
    monkeypatch.setattr(EvoKBClient, "reject_experience", reject_experience)
    monkeypatch.setattr(EvoKBClient, "confirm_experience", confirm_experience)
    monkeypatch.setattr(EvoKBClient, "deprecate_experience", deprecate_experience)
    monkeypatch.setattr(EvoKBClient, "get_experience_trace",
                        lambda self, eid: state.get("trace") or TRACE)
    monkeypatch.delenv("EVOKB_API_URL", raising=False)
    return state


def run_page():
    return AppTest.from_file(str(PAGE), default_timeout=30).run()


def texts(elements):
    return [e.value for e in elements]


def set_operator(at, name="alice"):
    at.sidebar.text_input(key="operator").set_value(name).run()
    return at


def submit_reject(at, reason):
    at.text_input(key="reject_reason").set_value(reason)
    submit = [b for b in at.button if b.label == "驳回"]
    assert submit, "应有驳回按钮"
    submit[0].click().run()
    return at


# ---------- 加载 ----------


def test_page_loads_and_shows_candidate(backend):
    at = run_page()
    assert not at.exception
    assert at.selectbox(key="selected").options == ["一线城市住宿标准 — conflict"]
    markdown = texts(at.markdown)
    assert any("600 元/晚" in t for t in markdown)
    assert any("一线城市住宿是 600 元" in t for t in markdown)      # 用户原文
    assert any("一线城市住宿标准是多少" in t for t in markdown)     # 原问题


def test_empty_list_shows_hint(backend):
    backend["body"] = body([])
    at = run_page()
    assert not at.exception
    assert any("没有待审候选" in i.value for i in at.info)


def test_relation_none_shows_pending_judgement(backend):
    backend["packet"] = {**PACKET, "relation": None}
    backend["body"] = body([{**ITEM, "relation": None}])
    at = run_page()
    assert any("待人工判断" in t for t in texts(at.markdown))


def test_conflict_is_highlighted(backend):
    at = run_page()
    assert any("冲突" in e.value for e in at.error)


def test_missing_chunk_shows_caption(backend):
    backend["packet"] = {
        **PACKET,
        "related_chunks": [{"chunk_id": "gone", "missing": True, "doc_name": "",
                            "header_path": "", "content": ""}],
    }
    at = run_page()
    assert any("已不存在" in c for c in texts(at.caption))


def test_compare_failed_is_warned(backend):
    backend["packet"] = {
        **PACKET,
        "compare": {**PACKET["compare"], "compare_failed": True, "reason": "比对失败：超时"},
    }
    at = run_page()
    assert any("比对未完成" in w.value for w in at.warning)


# ---------- 预审三态（Day 25）----------

PRE_REVIEW_DETAIL = {
    "status": "block",
    "reason": "1 处与文档明确矛盾（conflict-v1:b44d9fb4）",
    "rule_hits": ["C1"],
    "conflict_status": "conflict",
    "contradicting": [{
        "chunk_id": "c1",
        "doc_name": "HR-2024-001.md",
        "header_path": "第四章 住宿标准",
        "quote": "一线城市员工级 500 元/晚",
        "reason": "候选写 600",
    }],
    "degraded_count": 0,
    "versions": {"conflict": "conflict-v1:b44d9fb4",
                 "evidence": "evidence-v1:98cf0cd2", "policy": "policy-v1:87fc0269"},
    "policy": {},
    "scores": None,
}


def test_block_shows_contradiction_quote_and_source(backend):
    """M4 验收：block 候选展开后能看到「哪句话、哪份文档、哪个片段」。"""
    backend["packet"] = {
        **PACKET,
        "pre_review_status": "block",
        "pre_review_reason": "1 处与文档明确矛盾",
        "pre_review_detail": PRE_REVIEW_DETAIL,
    }
    at = run_page()
    assert not at.exception
    errors = " ".join(e.value for e in at.error)
    assert "一线城市员工级 500 元/晚" in errors      # 矛盾原文
    assert "候选写 600" in errors                     # 理由
    assert "c1" in errors                             # 片段 id，可对照下方原文
    assert "HR-2024-001.md" in errors
    assert any("已拦截" in t for t in texts(at.markdown))


def test_flag_is_distinguished_from_block(backend):
    backend["packet"] = {
        **PACKET,
        "pre_review_status": "flag",
        "pre_review_reason": "潜在矛盾：无法换算",
        "pre_review_detail": {**PRE_REVIEW_DETAIL, "status": "flag", "rule_hits": ["C2"]},
    }
    at = run_page()
    assert any("可疑" in t for t in texts(at.markdown))
    assert any("潜在冲突" in c for c in texts(at.caption))
    assert "一线城市员工级 500 元/晚" in " ".join(e.value for e in at.error)


def test_unfinished_pre_review_is_grey_and_says_no_judgement(backend):
    """NULL（failed）必须说「未做判断」，不能被当成 flag（模型判了潜在冲突）。"""
    backend["packet"] = {
        **PACKET,
        "pre_review_status": None,
        "pre_review_reason": "预审未完成（异常）：RuntimeError",
        "pre_review_detail": {**PRE_REVIEW_DETAIL, "status": "failed",
                              "contradicting": [], "rule_hits": []},
        "compare": {**PACKET["compare"], "has_conflict": False},
    }
    at = run_page()
    assert not at.exception
    caption = " ".join(texts(at.caption))
    assert "预审未完成" in caption
    assert "未做判断" in caption
    assert not any("引用原文" in e.value for e in at.error)   # 没有矛盾点就不该报红


def test_legacy_candidate_without_pre_review_record(backend):
    """Day 17–19 的老行：detail 为 None、reason 是占位串，退回「未记录预审」。"""
    backend["packet"] = {
        **PACKET,
        "pre_review_status": None,
        "pre_review_reason": "占位:Day 25 替换",
        "pre_review_detail": None,
    }
    at = run_page()
    assert not at.exception
    assert any("预审未完成" in t for t in texts(at.markdown))


def test_degraded_chunks_are_warned(backend):
    backend["packet"] = {
        **PACKET,
        "pre_review_status": "flag",
        "pre_review_detail": {**PRE_REVIEW_DETAIL, "degraded_count": 2},
    }
    at = run_page()
    assert any("2 段" in w.value for w in at.warning)


# ---------- 待复核经验（Day 29）----------


def pending_packet(**over):
    return {
        **PACKET,
        "status": "verified",
        "needs_review": True,
        "verified_by": "alice",
        "related_chunks": [
            {"chunk_id": "c1", "doc_name": "HR-2024-001", "header_path": "第三章 住宿标准",
             "content": "一线城市 500 元/晚", "status": "pending_review", "missing": False},
            {"chunk_id": "c2", "doc_name": "HR-2024-001", "header_path": "第四章 补贴",
             "content": "餐补 100 元", "status": "active", "missing": False},
        ],
        **over,
    }


def open_pending_mode(backend):
    backend["pending_body"] = body([
        {**ITEM, "status": "verified", "needs_review": True, "title": "一线城市住宿（待复核）"}
    ])
    backend["packet"] = pending_packet()
    at = run_page()
    at.sidebar.radio(key="review_mode").set_value("待复核经验").run()
    return at


def test_pending_mode_lists_and_marks_changed_chunks(backend):
    """待复核标签页：只列 needs_review 的 verified 经验，并标出「已变更」的片段。"""
    at = open_pending_mode(backend)

    assert not at.exception
    assert backend["list_needs_review"] is True
    assert at.selectbox(key="pending_selected").options == ["一线城市住宿（待复核）"]
    warning = " ".join(w.value for w in at.warning)
    assert "1 个依据片段已变更" in warning
    assert "第三章 住宿标准" in warning
    # 保留「维持 / 废弃」两个入口
    assert any(b.label == "维持 Verified" for b in at.button)


def test_pending_mode_confirm_calls_backend(backend):
    at = open_pending_mode(backend)
    at.sidebar.text_input(key="operator").set_value("alice").run()

    keep = [b for b in at.button if b.label == "维持 Verified"][0]
    keep.click().run()

    assert backend["confirm_calls"] == [("e1", "alice")]


# ---------- 审核人必填 ----------


def test_missing_operator_warns_and_blocks_approve(backend):
    at = run_page()
    assert any("审核人" in w.value for w in at.warning)

    at.checkbox(key="confirm_approve").check().run()
    # 没填审核人时按钮必须是 disabled —— AppTest 拒绝点击 disabled 控件，
    # 正好证明了「界面层面就点不下去」（比点一下看它报错更接近真实浏览器行为）
    assert at.button(key="approve").disabled is True
    assert backend["approve_calls"] == []


# ---------- 通过 ----------


def test_approve_requires_confirmation_checkbox(backend):
    at = set_operator(run_page())
    assert at.button(key="approve").disabled is True   # 没勾确认 → 点不下去
    assert backend["approve_calls"] == []


def test_approve_calls_backend_with_operator(backend):
    at = set_operator(run_page())
    at.checkbox(key="confirm_approve").check().run()
    at.button(key="approve").click().run()

    assert backend["approve_calls"] == [("e1", "alice")]
    assert any("已通过" in s.value for s in at.success)


# ---------- 驳回 ----------


def test_reject_without_reason_does_not_call_backend(backend):
    at = set_operator(run_page())
    submit_reject(at, "   ")
    assert backend["reject_calls"] == []


def test_reject_calls_backend_with_reason(backend):
    at = set_operator(run_page())
    submit_reject(at, "证据不足")

    assert backend["reject_calls"] == [("e1", "alice", "证据不足")]
    assert any("已驳回" in s.value for s in at.success)


# ---------- 409 ----------


def test_409_shows_refresh_hint(backend):
    backend["approve_error"] = ApiError("后端返回 409：不允许的状态迁移：verified → verified")
    at = set_operator(run_page())
    at.checkbox(key="confirm_approve").check().run()
    at.button(key="approve").click().run()

    assert any("已被处理" in w.value for w in at.warning)


# ---------- 出错 ----------


def test_backend_error_on_list_is_shown(backend):
    backend["list_error"] = ApiError("连不上后端")
    at = run_page()
    assert not at.exception
    assert any("连不上后端" in e.value for e in at.error)


# ---------- 证据链（Day 38） ----------


def test_trace_timeline_renders_status_changes(backend):
    """生命周期时间线：谁、何时、把状态从什么改成了什么，以及关联缺口。"""
    at = run_page()
    assert not at.exception

    markdown = " ".join(m.value for m in at.markdown)
    captions = " ".join(c.value for c in at.caption)
    labels = " ".join(e.label for e in at.expander)
    assert "证据链" in labels               # 折叠栏标题
    assert "人工确认通过" in markdown          # trigger 中文化
    assert "candidate → verified" in markdown   # 状态迁移
    assert "alice" in captions                  # 操作人
    assert "一线城市住宿标准是多少" in markdown  # 关联缺口的问题


def test_trace_without_timeline_explains_why(backend):
    """新建候选时间线为空：要说明「创建不是迁移」，别让人以为坏了。"""
    backend["trace"] = {
        "packet": PACKET, "timeline": [], "gap": None,
    }
    at = run_page()
    assert not at.exception
    captions = " ".join(c.value for c in at.caption)
    assert "还没有状态变更" in captions
    assert "没有关联缺口" in captions


def test_trace_failure_does_not_break_the_page(backend, monkeypatch):
    """证据链是辅助信息：拉不到就降级成一行 caption，不能把审核台搞崩。"""
    def boom(self, eid):
        raise ApiError("后端返回 500：trace 挂了")

    monkeypatch.setattr(EvoKBClient, "get_experience_trace", boom)
    at = run_page()
    assert not at.exception
    assert any("证据链加载失败" in c.value for c in at.caption)
