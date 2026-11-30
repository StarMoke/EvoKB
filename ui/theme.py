"""统一视觉层：CSS、页头、指标卡、小徽章。

为什么单独一个模块：三个页面各写一遍 `st.markdown(<style>…)` 必然走形；而且**这里不 import
任何后端代码**（前端只走 HTTP 的约定），所以主题可以单独单测。

风格参考（GitHub 上同类 RAG 前端的共同点）：
- kotaemon：干净的「左栏选库/会话 + 中栏对话 + 引用可展开」；
- RAGFlow / anything-llm：状态一律用**色块徽章**，不用长句子；
- Streamlit 官方 chat 示例：空状态给「示例问题」一键开问。

实现上只用 Streamlit 1.67 自带的 `st.badge` / `st.pills` / `st.container(border=True)`，
CSS 只做微调（间距、圆角、卡片阴影、侧栏底色），**不覆盖 Streamlit 的布局**——
覆盖越多，升级越容易坏。
"""

from __future__ import annotations

import html as html_lib
from typing import Iterable, Sequence

import streamlit as st

CSS = """
<style>
/* 收紧垂直间距：默认间距在 1600×900 上太松，一屏放不下一个问答 */
div[data-testid="stVerticalBlock"] { gap: 0.6rem; }

/* 有边框容器当「卡片」用：圆角 + 很轻的阴影，深色模式也看得见 */
div[data-testid="stVerticalBlockBorderWrapper"] {
    border-radius: 12px;
    border: 1px solid rgba(128, 128, 128, 0.22);
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
    padding: 0.85rem 1rem;
    background: rgba(128, 128, 128, 0.03);
}

/* 页头 */
.evokb-hero {
    border-radius: 14px;
    padding: 1.1rem 1.3rem;
    margin-bottom: 0.6rem;
    background: linear-gradient(120deg, rgba(76, 120, 168, 0.16), rgba(84, 162, 75, 0.10));
    border: 1px solid rgba(128, 128, 128, 0.18);
}
.evokb-hero h1 { margin: 0; font-size: 1.55rem; letter-spacing: 0.2px; }
.evokb-hero p { margin: 0.35rem 0 0; opacity: 0.72; font-size: 0.92rem; }

/* 小徽章（HTML 版：需要在一行里放多个时用） */
.evokb-chip {
    display: inline-block;
    padding: 0.12rem 0.55rem;
    margin: 0 0.35rem 0.35rem 0;
    border-radius: 999px;
    font-size: 0.78rem;
    border: 1px solid rgba(128, 128, 128, 0.28);
    background: rgba(128, 128, 128, 0.08);
    white-space: nowrap;
}
.evokb-chip.ok    { border-color: rgba(46, 160, 67, 0.45);  background: rgba(46, 160, 67, 0.12); }
.evokb-chip.warn  { border-color: rgba(210, 140, 20, 0.45); background: rgba(210, 140, 20, 0.12); }
.evokb-chip.bad   { border-color: rgba(207, 34, 46, 0.45);  background: rgba(207, 34, 46, 0.12); }
.evokb-chip.info  { border-color: rgba(76, 120, 168, 0.45); background: rgba(76, 120, 168, 0.12); }

/* 指标卡数字小一号，避免抢标题 */
div[data-testid="stMetricValue"] { font-size: 1.5rem; }
div[data-testid="stMetricLabel"] { opacity: 0.75; }

/* 引用折叠栏：标题加粗，展开区留白 */
details summary { font-weight: 600; }

/* 侧栏：与主区区分开一点 */
section[data-testid="stSidebar"] div[data-testid="stVerticalBlockBorderWrapper"] {
    background: rgba(128, 128, 128, 0.05);
}
</style>
"""


def inject() -> None:
    """注入全局样式（每页调用一次即可，重复调用无副作用）。"""
    st.markdown(CSS, unsafe_allow_html=True)


def page_header(title: str, subtitle: str = "") -> None:
    """统一的页头：标题 + 一句说明，放在渐变卡片里。"""
    sub = f"<p>{html_lib.escape(subtitle)}</p>" if subtitle else ""
    st.markdown(
        f'<div class="evokb-hero"><h1>{html_lib.escape(title)}</h1>{sub}</div>',
        unsafe_allow_html=True,
    )


def chip(text: str, kind: str = "info") -> str:
    """生成一个徽章的 HTML 片段（kind: ok / warn / bad / info）。

    文本走 `html.escape`：徽章里可能出现文档名/经验标题（来自上传或用户输入），
    拼 HTML 不转义就是一个注入面。
    """
    safe_kind = kind if kind in ("ok", "warn", "bad", "info") else "info"
    return f'<span class="evokb-chip {safe_kind}">{html_lib.escape(str(text))}</span>'


def chips(items: Iterable[tuple]) -> None:
    """一行放多个徽章：items = [(文字, kind), ...]"""
    html = "".join(chip(text, kind) for text, kind in items)
    if html:
        st.markdown(html, unsafe_allow_html=True)


def metrics(items: Sequence[tuple]) -> None:
    """一行指标卡：items = [(标签, 值, 说明?), ...]，最多取前 4 个（再宽就挤了）。"""
    items = list(items)[:4]
    if not items:
        return
    cols = st.columns(len(items))
    for col, item in zip(cols, items):
        label, value = item[0], item[1]
        help_text = item[2] if len(item) > 2 else None
        col.metric(label, value, help=help_text)


def status_badge(text: str, ok: bool) -> None:
    """一行后端连接状态（绿/红），替代原来的 st.success 长句。"""
    st.markdown(chip(text, "ok" if ok else "bad"), unsafe_allow_html=True)
