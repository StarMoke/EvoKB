"""提取模块的单元测试（Day 14）。

重点锁两件事：
1. **`method="function_calling"` 必须传给 with_structured_output**
   —— DeepSeek 不支持 LangChain 默认的 json_schema，会直接 400（ADR 0001）。
   以前只靠注释提醒，改错了没有任何测试会红。
2. `ensure_extractable()` 的放行/拦截边界（空结果、extractable=false、占位词）。

用假 LLM，不联网。
"""

import re

import pytest
from langchain_core.runnables import RunnableLambda

from app.experiences.extract import (
    EXTRACT_VERSION,
    SYSTEM_PROMPT,
    CorrectionCandidate,
    ExtractionError,
    NothingExtractable,
    compute_extract_version,
    ensure_extractable,
    extract_candidate,
)


class FakeLLM:
    """记录 with_structured_output 的入参，并按预设结果返回。"""

    def __init__(self, result):
        self.result = result
        self.schema = None
        self.kwargs = None
        self.prompt_seen = None

    def with_structured_output(self, schema, **kwargs):
        self.schema = schema
        self.kwargs = kwargs

        def _run(prompt_value):
            self.prompt_seen = str(prompt_value)
            return self.result

        return RunnableLambda(_run)


def _candidate(**over):
    base = {
        "extractable": True,
        "title": "住宿标准",
        "content": "一线城市 600 元",
        "scope": "全员",
        "evidence": ["一线城市 600 元"],
    }
    base.update(over)
    return CorrectionCandidate(**base)


# ---------- 调用约定 ----------


def test_uses_function_calling_method():
    """DeepSeek 用默认 json_schema 会 400，这里必须锁定 function_calling。"""
    llm = FakeLLM(_candidate())
    extract_candidate("问题", "回答", "纠正", llm)
    assert llm.kwargs == {"method": "function_calling"}


def test_passes_correction_candidate_schema():
    llm = FakeLLM(_candidate())
    extract_candidate("问题", "回答", "纠正", llm)
    assert llm.schema is CorrectionCandidate


def test_prompt_contains_question_answer_and_correction():
    llm = FakeLLM(_candidate())
    extract_candidate("住宿标准是多少", "我不确定", "一线城市 600 元", llm)
    assert "住宿标准是多少" in llm.prompt_seen
    assert "我不确定" in llm.prompt_seen
    assert "一线城市 600 元" in llm.prompt_seen


def test_returns_the_model_result_unchanged():
    candidate = _candidate()
    llm = FakeLLM(candidate)
    assert extract_candidate("q", "a", "c", llm) is candidate


# ---------- 版本 ----------


def test_extract_version_shape_and_determinism():
    assert re.fullmatch(r"extract-v1:[0-9a-f]{8}", EXTRACT_VERSION)
    assert EXTRACT_VERSION == compute_extract_version(SYSTEM_PROMPT)


def test_extract_version_changes_with_prompt():
    assert compute_extract_version("a") != compute_extract_version("b")


# ---------- ensure_extractable ----------


def test_ensure_extractable_passes_for_normal_content():
    ensure_extractable(_candidate())  # 不抛就算通过


def test_ensure_extractable_rejects_none():
    with pytest.raises(ExtractionError) as exc:
        ensure_extractable(None)
    assert not isinstance(exc.value, NothingExtractable)  # None 是「提取失败」，不是「没有事实」


def test_ensure_extractable_rejects_extractable_false():
    with pytest.raises(NothingExtractable):
        ensure_extractable(_candidate(extractable=False, title="", content=""))


@pytest.mark.parametrize("content", ["", "   ", "未提及", "（无可提取内容）", "，。"])
def test_ensure_extractable_rejects_placeholder_only_content(content):
    with pytest.raises(NothingExtractable):
        ensure_extractable(_candidate(content=content))


def test_ensure_extractable_allows_placeholder_alongside_real_facts():
    """「600 元，经理级未提及」这种不算空：有真事实，占位词只是补充说明。"""
    ensure_extractable(_candidate(content="一线城市 600 元，经理级未提及"))


# ---------- 模型默认值 ----------


def test_candidate_allows_empty_optional_fields():
    """extractable=false 时模型可以只回一个布尔，其余字段走默认值。"""
    c = CorrectionCandidate(extractable=False, scope="全员")
    assert c.title == "" and c.content == "" and c.evidence == []
