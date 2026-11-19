"""页面展示用的纯函数：不依赖 Streamlit，方便单测

状态说明（和后端 answer_status 对应）：partial 和 none 都算「缺口」，页面要让人一眼看出来。
"""

import re
from typing import Any, Dict

# 状态 → (显示文字, Streamlit 的彩色文字颜色)
STATUS_VIEW = {
    "full": ("✅ 完整回答", "green"),
    "partial": ("⚠️ 只答了一部分（算缺口）", "orange"),
    "none": ("❌ 资料里没有（算缺口）", "red"),
}

_SINGLE_NEWLINE = re.compile(r"(?<!\n)\n(?!\n)")


def status_markdown(status: str) -> str:
    """Streamlit 的彩色文字写法 :green[文字]。未知状态不报错，原样标出来方便发现问题"""
    label, color = STATUS_VIEW.get(status, (f"❔ 未知状态：{status}", "gray"))
    return f":{color}[{label}]"


def to_markdown(text: str) -> str:
    """把后端返回的纯文本变成能正确显示的 Markdown。

    - 单个换行会被 Markdown 折叠成空格（「年度 A 级…↵年度 B 级…」会连成一行），换成硬换行
    - `$` 会被当成 LaTeX 公式的起止符，转义掉
    """
    return _SINGLE_NEWLINE.sub("  \n", (text or "").replace("$", "\\$"))


def citation_title(c: Dict[str, Any]) -> str:
    """引用折叠栏的标题：[编号] 文档 · 章节（相似度）"""
    parts = [f"[{c.get('ref', '?')}]", c.get("doc_name") or "未知文档"]
    title = " ".join(parts)
    if c.get("header_path"):
        title += f" · {c['header_path']}"
    return f"{title}（相似度 {float(c.get('similarity', 0.0)):.2f}）"


def confidence_caption(confidence: int, low: bool) -> str:
    note = "，偏低" if low else ""
    return f"检索置信度 {confidence}{note}"


def kb_label(kb: Dict[str, Any]) -> str:
    return f"{kb.get('name', '未命名')}（{kb.get('document_count', 0)} 份文档）"


def reason_distribution_label(distribution: Dict[str, int]) -> str:
    """把 {'none': 3, 'partial': 1} 变成可读的「none×3 · partial×1」，按数量降序。"""
    if not distribution:
        return "原因未知"
    parts = [f"{reason}×{n}" for reason, n in sorted(distribution.items(), key=lambda kv: -kv[1])]
    return " · ".join(parts)


def gap_status_label(status: str) -> str:
    return "✅ 已解决" if status == "resolved" else "🕳 待解决"

# 候选关系 → (显示文字, 颜色)。relation 为 None 表示比对失败或未比对，必须显示成「待人工判断」
RELATION_VIEW = {
    "new": ("🆕 新增知识", "green"),
    "update": ("♻️ 更新（补充或重复）", "blue"),
    "conflict": ("⚠️ 与旧经验冲突（需裁决）", "red"),
}

PRE_REVIEW_VIEW = {
    "pass": ("预审：通过", "green"),
    "flag": ("预审：可疑（请重点核对）", "orange"),
    "block": ("预审：已拦截（默认隐藏）", "red"),
}

def relation_markdown(relation: str) -> str:
    """relation 为 None 时不能显示成空白——审核人需要知道「系统没比过」。"""
    label, color = RELATION_VIEW.get(relation, ("❓ 待人工判断（未完成比对）", "gray"))
    return f":{color}[{label}]"

def pre_review_markdown(status: str) -> str:
    label, color = PRE_REVIEW_VIEW.get(status, (f"预审：{status or '未预审'}", "gray"))
    return f":{color}[{label}]"

def chunk_missing_label(chunk_id: str) -> str:
    return f"该片段已不存在（{chunk_id}），可能因文档重新入库而失效"
