"""页面展示用的纯函数"""

import pytest

from ui.view import (
    STATUS_VIEW,
    citation_title,
    confidence_caption,
    kb_label,
    status_markdown,
    to_markdown,
)


@pytest.mark.parametrize(
    ("status", "color", "word"),
    [("full", "green", "完整"), ("partial", "orange", "一部分"), ("none", "red", "没有")],
)
def test_status_markdown_uses_a_distinct_color_per_status(status, color, word):
    md = status_markdown(status)
    assert md.startswith(f":{color}[") and md.endswith("]")
    assert word in md


def test_partial_and_none_say_they_count_as_gaps_but_full_does_not():
    assert "缺口" in STATUS_VIEW["partial"][0]
    assert "缺口" in STATUS_VIEW["none"][0]
    assert "缺口" not in STATUS_VIEW["full"][0]


def test_unknown_status_is_shown_not_hidden():
    md = status_markdown("weird")
    assert "未知状态" in md and "weird" in md


def test_to_markdown_keeps_single_newlines_visible():
    """单个换行在 Markdown 里会被折叠成空格，年终奖那种分行的答案会连成一行"""
    assert to_markdown("A 级 6 个月\nB 级 3 个月") == "A 级 6 个月  \nB 级 3 个月"


def test_to_markdown_keeps_paragraph_breaks_untouched():
    assert to_markdown("第一段\n\n第二段") == "第一段\n\n第二段"


def test_to_markdown_escapes_dollar_signs():
    """$ 会被当成 LaTeX 公式起止符，两个 $ 之间的内容会被渲染成公式"""
    assert to_markdown("一晚 $50，两晚 $100") == "一晚 \\$50，两晚 \\$100"


def test_to_markdown_handles_empty_and_none():
    assert to_markdown("") == ""
    assert to_markdown(None) == ""


def test_citation_title_full():
    title = citation_title({"ref": 2, "doc_name": "HR-2024-001.md",
                            "header_path": "差旅管理制度 > 住宿标准", "similarity": 0.7155})
    assert title == "[2] HR-2024-001.md · 差旅管理制度 > 住宿标准（相似度 0.72）"


def test_citation_title_tolerates_missing_fields():
    assert citation_title({}) == "[?] 未知文档（相似度 0.00）"
    assert citation_title({"ref": 1, "doc_name": "a.md"}) == "[1] a.md（相似度 0.00）"


def test_citation_title_for_experience_shows_reviewer():
    """Day 27：经验引用要显示「经验 #id / 审核人 / 时间」，不显示相似度。"""
    title = citation_title({
        "ref": 1, "source": "experience", "doc_name": "已验证经验",
        "experience_id": "51b67e71-e37b-42f4", "verified_by": "alice",
        "verified_at": "2026-11-25T15:56:04+00:00", "similarity": 0.8,
    })
    assert title == "[1] 经验 #51b67e71 · 审核人 alice · 2026-11-25"
    assert "相似度" not in title


def test_citation_title_marks_needs_review_experience():
    title = citation_title({
        "ref": 2, "source": "experience", "experience_id": "abcdef123456",
        "needs_review": True,
    })
    assert title == "[2] 经验 #abcdef12 · 待复核"


def test_confidence_caption():
    assert confidence_caption(71, False) == "检索置信度 71"
    assert confidence_caption(58, True) == "检索置信度 58，偏低"


def test_kb_label():
    assert kb_label({"name": "Day5 实验", "document_count": 9}) == "Day5 实验（9 份文档）"
    assert kb_label({}) == "未命名（0 份文档）"
