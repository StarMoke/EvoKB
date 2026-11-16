"""缺口检测：把「答不好」的信号映射成 knowledge_gaps.reason。

Day 11：缺口信号是 answer_status ∈ {partial, none}（不是相似度阈值，见 ADR 0003）。
这里只做「已确定是缺口之后」的 reason 映射与去重用的规范化，**不重新判断是不是缺口**——
「是不是缺口」的唯一出口是 app.rag.qa 的 resolve_status / is_gap（Day 11 约定，图 1 直接读它）。
"""

from app.db.enums import GapReason

# answer_status 的取值与 app.rag.qa 的 STATUS_NONE / STATUS_PARTIAL 保持一致。
# 这里用字符串字面量而不是 import app.rag.qa——那会造成 qa ↔ gap_graph 的循环 import。
# tests/test_gap_graph.py 里有一条用例把两者钉在一起，防止以后漂移。
_STATUS_NONE = "none"
_STATUS_PARTIAL = "partial"


def reason_from_answer_status(answer_status: str) -> str:
    """answer_status → knowledge_gaps.reason。

    full 不构成缺口，传进来算调用方 bug，抛 ValueError 而不是静默写一条脏数据。
    """
    if answer_status == _STATUS_NONE:
        return GapReason.NONE.value
    if answer_status == _STATUS_PARTIAL:
        return GapReason.PARTIAL.value
    raise ValueError(
        f"answer_status={answer_status!r} 不构成缺口：只有 partial / none 才算，"
        f"full 不该进缺口图"
    )


def normalize_question(question: str) -> str:
    """精确匹配去重用的规范化：只抹掉「问法」层面的差异，不动内容。

    - 去首尾空白
    - 全角问号 / 感叹号 / 逗号 / 句号 → 半角
    - 去掉末尾标点（「年假几天？」与「年假几天?」应是同一个缺口）

    注意：不要复用 app.ingest.hashing.content_hash——那是给文档 chunk 用的，
    两边的规范化规则以后很可能分开演进（Day 11）。
    """
    text = (question or "").strip()
    text = text.replace("？", "?").replace("！", "!").replace("，", ",").replace("。", ".")
    text = text.rstrip("?？!！.。;；,，、")
    return text.strip()
