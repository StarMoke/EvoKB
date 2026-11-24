"""Day 22 冲突检测的单元测试（全部 mock，不联网、不连库、不碰 Chroma）。

测试口径来自实施计划 Day 22 与 Claude 的评审批注：
- aggregate 的四种输入 → 四种 status（含空检索、缺段）
- quote 不是原文子串 → 该段降级「不确定」→ potential（且保留 original_relation）
- 模型少给段 → 缺的段视为不确定 → potential
- LLM 连续失败 → failed，且**不是** none
- retrieve_chunks 的合并去重 + 稳定排序 + 失效 id 不崩
- 端到端（假 LLM + 假向量库）
"""

from __future__ import annotations

import logging

import pytest
from langchain_core.runnables import RunnableLambda

from app.prereview.conflict import (
    CONFLICT_VERSION,
    ChunkVerdict,
    ConflictVerdict,
    compute_conflict_version,
    detect_conflict,
    normalize_verdicts,
    render_chunks,
    retrieve_chunks,
)


class FakeLLM:
    """模拟 llm（`with_structured_output` 必须返回 Runnable，因为实现里用了 LCEL 管道）。"""

    def __init__(self, result=None, fail_times=0):
        self.result = result
        self.fail_times = fail_times
        self.calls = 0
        self.schema = None
        self.method = None

    def _run(self, payload):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("LLM 不可用")
        if self.result is None:
            raise RuntimeError("结构化输出为空")
        return self.result

    def with_structured_output(self, schema, method=None):
        self.schema = schema
        self.method = method
        return RunnableLambda(self._run)


def chunk(cid: str, content: str, header: str = "") -> dict:
    return {"chunk_id": cid, "content": content, "header_path": header}


def v(no: int, same_item: bool, relation: str, quote: str = "", reason: str = "") -> ChunkVerdict:
    return ChunkVerdict(
        chunk_no=no, same_item=same_item, content_relation=relation, quote=quote, reason=reason
    )


# ---------------- 渲染 / 版本 ----------------


def test_render_chunks_numbers_start_at_one():
    text = render_chunks([chunk("c1", "甲"), chunk("c2", "乙", "第四章")])
    assert "【第 1 段】" in text and "【第 2 段】第四章" in text
    assert text.index("【第 1 段】") < text.index("【第 2 段】")


def test_conflict_version_changes_with_prompt():
    assert compute_conflict_version("A") != compute_conflict_version("B")
    assert CONFLICT_VERSION.startswith("conflict-v1:")


def test_prompt_contains_review_hardened_rules():
    """审核固化的三处约束：定位规则 / 量纲四条 / 不确定不得回避。

    这几条只能靠人审 prompt 保，测试至少防住「日后改 prompt 时被删掉」。
    """
    from app.prereview.conflict import SYSTEM_PROMPT

    assert "先**定位**" in SYSTEM_PROMPT and "段落比候选宽不算问题" in SYSTEM_PROMPT
    assert "包含关系" not in SYSTEM_PROMPT, "这个词同时指两种情形，已删掉"
    for phrase in ("费率与上限", "边界值算一致", "百分比与倍数", "不是回避手段"):
        assert phrase in SYSTEM_PROMPT
    assert "连续" in SYSTEM_PROMPT and "不要整段粘贴" in SYSTEM_PROMPT
    assert "reason 只能依据**该段自己的原文**" in SYSTEM_PROMPT
    assert "不同制度的相似条款不是同一事项" in SYSTEM_PROMPT


# ---------------- aggregate 四种 status ----------------


def test_empty_retrieval_is_none_and_does_not_call_llm():
    llm = FakeLLM(ConflictVerdict(verdicts=[]))
    result = detect_conflict("候选内容", [], llm=llm)
    assert result.status == "none"
    assert "不适用" in result.reason
    assert llm.calls == 0, "空检索不该白花一次调用"
    assert result.related_chunks == []


def test_any_contradiction_is_conflict():
    chunks = [chunk("c1", "住宿标准 500 元/晚"), chunk("c2", "餐饮 100 元/天")]
    llm = FakeLLM(ConflictVerdict(verdicts=[
        v(1, True, "矛盾", quote="住宿标准 500 元/晚", reason="候选写 800"),
        v(2, False, "不确定"),
    ]))
    result = detect_conflict("住宿标准是 800 元/晚", chunks, llm=llm)
    assert result.status == "conflict"
    assert result.contradicting[0]["chunk_id"] == "c1"
    assert result.contradicting[0]["quote"] == "住宿标准 500 元/晚"
    assert result.related_chunks == ["c1", "c2"]


def test_all_consistent_is_none():
    chunks = [chunk("c1", "住宿标准 500 元/晚")]
    llm = FakeLLM(ConflictVerdict(verdicts=[v(1, True, "一致或补充", reason="一致")]))
    assert detect_conflict("住宿 500 元/晚", chunks, llm=llm).status == "none"


def test_unsure_is_potential():
    chunks = [chunk("c1", "住宿标准 500 元/晚")]
    llm = FakeLLM(ConflictVerdict(verdicts=[v(1, True, "不确定", reason="这段没写清")]))
    result = detect_conflict("住宿 800 元/晚", chunks, llm=llm)
    assert result.status == "potential"
    assert "不确定" in result.reason


def test_unsure_on_irrelevant_chunk_does_not_raise_potential():
    """模型对「不是同一件事」的段落常给「不确定」+ same_item=false。

    这种不该抬成 potential（否则无关文档越多、flag 率越高，误拦率就虚高了）。
    这是 Day 22 小样跑出来真 bug 的回归测试。
    """
    chunks = [chunk("c1", "住宿标准 500 元/晚"), chunk("c2", "年假天数按工龄分档")]
    llm = FakeLLM(ConflictVerdict(verdicts=[
        v(1, True, "一致或补充", reason="一致"),
        v(2, False, "不确定", reason="不是同一件事，没法比"),
    ]))
    result = detect_conflict("住宿 500 元/晚", chunks, llm=llm)
    assert result.status == "none"
    assert result.reason == "未发现与文档矛盾"


# ---------------- quote 硬约束 ----------------


def test_quote_not_in_chunk_degrades_to_potential():
    chunks = [chunk("c1", "住宿标准 500 元/晚")]
    llm = FakeLLM(ConflictVerdict(verdicts=[
        v(1, True, "矛盾", quote="住宿标准是 800 元", reason="候选与原文不同")
    ]))
    result = detect_conflict("住宿标准是 800 元/晚", chunks, llm=llm)
    assert result.status == "potential"
    assert result.contradicting == []
    row = result.verdicts[0]
    assert row["content_relation"] == "不确定"
    assert row["original_relation"] == "矛盾", "降级也要留痕，别静默修改"
    assert result.degraded[0]["why"] == "quote 不是该段原文"


def test_empty_quote_with_contradiction_degrades():
    chunks = [chunk("c1", "住宿标准 500 元/晚")]
    llm = FakeLLM(ConflictVerdict(verdicts=[v(1, True, "矛盾", quote="", reason="矛盾")]))
    result = detect_conflict("住宿 800 元/晚", chunks, llm=llm)
    assert result.status == "potential"
    assert result.degraded[0]["why"] == "报矛盾但未给原文片段"


def test_quote_matching_ignores_whitespace():
    chunks = [chunk("c1", "住宿标准 500 元/晚，含早餐")]
    llm = FakeLLM(ConflictVerdict(verdicts=[
        v(1, True, "矛盾", quote="住宿标准500 元/晚", reason="数值不同")
    ]))
    assert detect_conflict("住宿 800 元/晚", chunks, llm=llm).status == "conflict"


def test_long_quote_is_flagged_but_not_downgraded():
    """整段粘贴不降级（证据成立），但记 warning——Day 25 审核台要显示矛盾原文，整段没用。"""
    long_content = "住宿标准 500 元/晚。" + "其他无关内容。" * 30
    chunks = [chunk("c1", long_content)]
    quote = "住宿标准 500 元/晚。" + "其他无关内容。" * 20
    llm = FakeLLM(ConflictVerdict(verdicts=[v(1, True, "矛盾", quote=quote, reason="数值不同")]))
    result = detect_conflict("住宿 800 元/晚", chunks, llm=llm)
    assert result.status == "conflict"
    assert any("疑似整段粘贴" in w for w in result.warnings)


def test_chunk_without_id_is_flagged():
    chunks = [{"content": "住宿标准 500 元/晚"}]
    llm = FakeLLM(ConflictVerdict(verdicts=[
        v(1, True, "矛盾", quote="住宿标准 500 元/晚", reason="数值不同")
    ]))
    result = detect_conflict("住宿 800 元/晚", chunks, llm=llm)
    assert result.status == "conflict"
    assert any("没有 chunk_id" in w for w in result.warnings)


# ---------------- 缺段 / 越界 ----------------


def test_missing_segment_becomes_unsure_and_potential():
    chunks = [chunk("c1", "甲"), chunk("c2", "乙")]
    llm = FakeLLM(ConflictVerdict(verdicts=[v(1, True, "一致或补充", reason="一致")]))
    result = detect_conflict("候选", chunks, llm=llm)
    assert result.status == "potential", "少判一段不能当成「没问题」"
    assert result.verdicts[1]["degraded"] is True
    assert any(d["why"] == "缺段" for d in result.degraded)


def test_out_of_range_chunk_no_is_ignored_with_warning():
    chunks = [chunk("c1", "甲")]
    llm = FakeLLM(ConflictVerdict(verdicts=[
        v(1, True, "一致或补充", reason="一致"),
        v(9, True, "矛盾", quote="甲", reason="越界"),
    ]))
    result = detect_conflict("候选", chunks, llm=llm)
    assert result.status == "none"
    assert any("越界编号 9" in w for w in result.warnings)


def test_same_item_false_with_contradiction_is_treated_as_irrelevant():
    chunks = [chunk("c1", "年假天数按工龄分档")]
    llm = FakeLLM(ConflictVerdict(verdicts=[
        v(1, False, "矛盾", quote="年假天数按工龄分档", reason="模型自相矛盾")
    ]))
    result = detect_conflict("病假按 70% 发放", chunks, llm=llm)
    assert result.status == "none"
    assert any("按「无关」处理" in w for w in result.warnings)


# ---------------- 失败不猜 none ----------------


def test_llm_always_fails_returns_failed_not_none():
    chunks = [chunk("c1", "甲")]
    llm = FakeLLM(ConflictVerdict(verdicts=[]), fail_times=99)
    result = detect_conflict("候选", chunks, llm=llm)
    assert result.status == "failed"
    assert result.status != "none"
    assert "调用失败" in result.reason
    assert llm.calls == 3, "应当重试到上限（默认 3 次）"


def test_llm_fails_once_then_succeeds():
    chunks = [chunk("c1", "住宿标准 500 元/晚")]
    llm = FakeLLM(
        ConflictVerdict(verdicts=[v(1, True, "矛盾", quote="住宿标准 500 元/晚")]),
        fail_times=1,
    )
    result = detect_conflict("住宿 800 元/晚", chunks, llm=llm)
    assert result.status == "conflict"
    assert llm.calls == 2


def test_normalize_does_not_mutate_input_verdicts():
    verdicts = [v(1, True, "矛盾", quote="不存在于原文")]
    rows, degraded, _ = normalize_verdicts([chunk("c1", "原文是 500")], verdicts)
    assert verdicts[0].content_relation == "矛盾"
    assert rows[0]["content_relation"] == "不确定"
    assert degraded


# ---------------- 检索取数 ----------------


class FakeCollection:
    def __init__(self, rows):
        self.rows = rows
        self.requested = []

    def get(self, ids):
        self.requested.append(list(ids))
        got_ids, docs, metas = [], [], []
        for cid in ids:
            if cid in self.rows:
                got_ids.append(cid)
                docs.append(self.rows[cid]["content"])
                metas.append({"header_path": self.rows[cid].get("header_path", ""),
                              "document_id": "doc-1"})
        return {"ids": got_ids, "documents": docs, "metadatas": metas}


class FakeVectorStore:
    def __init__(self, hits=None, rows=None):
        self.hits = hits or []
        self.rows = rows or {}
        self.search_calls = []
        self.collection = FakeCollection(self.rows)

    def search(self, kb_id, query, top_k=5, **kwargs):
        self.search_calls.append((kb_id, query, top_k))
        return self.hits[:top_k]

    def get_or_create_collection(self, kb_id, collection_type=None):
        return self.collection


def test_retrieve_merges_dedupes_and_sorts_by_chunk_id():
    store = FakeVectorStore(
        hits=[
            {"id": "c9", "content": "新检索到的更相关", "header_path": "§9", "metadata": {}},
            {"id": "c2", "content": "历史片段", "header_path": "§2", "metadata": {}},
        ],
        rows={"c2": {"content": "历史片段", "header_path": "§2"},
              "c5": {"content": "另一个历史片段", "header_path": "§5"}},
    )
    chunks = retrieve_chunks("kb-1", "候选内容", ["c2", "c5"], vector_store=store)
    ids = [c["chunk_id"] for c in chunks]
    assert ids == ["c2", "c5", "c9"], "并按 chunk_id 稳定排序；c2 重复只保留一条"
    assert store.collection.requested == [["c5"]], "c2 已从检索命中拿到，不必重复取正文"


def test_retrieve_caps_and_prefers_new_hits():
    store = FakeVectorStore(
        hits=[{"id": f"c{i}", "content": f"命中{i}", "metadata": {}} for i in range(1, 6)],
        rows={f"c{i}": {"content": f"历史{i}"} for i in range(6, 12)},
    )
    chunks = retrieve_chunks(
        "kb-1", "候选", [f"c{i}" for i in range(6, 12)], max_chunks=8, vector_store=store
    )
    assert len(chunks) == 8
    ids = {c["chunk_id"] for c in chunks}
    assert {"c1", "c2", "c3", "c4", "c5"} <= ids, "新检索的 5 条必须全部保留"
    assert ids & {"c6", "c7", "c8"}, "剩余名额用历史片段补位"


def test_retrieve_skips_missing_related_chunks_without_crashing(caplog):
    store = FakeVectorStore(hits=[], rows={"c1": {"content": "在库"}})
    with caplog.at_level(logging.WARNING):
        chunks = retrieve_chunks("kb-1", "候选", ["c1", "已删除的id"], vector_store=store)
    assert [c["chunk_id"] for c in chunks] == ["c1"]
    assert "取不到正文" in caplog.text


def test_retrieve_with_no_hits_and_no_related_returns_empty():
    store = FakeVectorStore(hits=[], rows={})
    assert retrieve_chunks("kb-1", "候选", None, vector_store=store) == []


# ---------------- 端到端 ----------------


def test_detect_conflict_end_to_end_with_fake_store_and_llm():
    store = FakeVectorStore(
        hits=[{"id": "c9", "content": "出差住宿一线城市 500 元/晚", "metadata": {}}],
        rows={"c3": {"content": "住宿须提供正规发票"}},
    )
    chunks = retrieve_chunks("kb-1", "住宿 600 元/晚", ["c3"], vector_store=store)
    llm = FakeLLM(ConflictVerdict(verdicts=[
        v(1, True, "矛盾", quote="住宿须提供正规发票", reason="占位"),
        v(2, True, "矛盾", quote="出差住宿一线城市 500 元/晚", reason="候选 600 与 500 冲突"),
    ]))
    result = detect_conflict("出差住宿一线城市 600 元/晚", chunks, llm=llm)
    assert result.status == "conflict"
    assert len(result.contradicting) == 2
    assert result.version.startswith("conflict-v1:")
    # 排序后：c3 在前、c9 在后
    assert [c["chunk_id"] for c in chunks] == ["c3", "c9"]


def test_detect_conflict_passes_function_calling_method():
    llm = FakeLLM(ConflictVerdict(verdicts=[v(1, True, "一致或补充")]))
    detect_conflict("候选", [chunk("c1", "原文")], llm=llm)
    assert llm.method == "function_calling", "DeepSeek 默认 json_schema 会 400"
    assert llm.schema is ConflictVerdict


@pytest.mark.parametrize("relation", ["一致或补充", "不确定", "矛盾"])
def test_relations_are_fixed_literal_values(relation):
    verdict = v(1, True, relation, quote="原文")
    assert verdict.content_relation == relation
