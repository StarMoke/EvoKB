"""知识缺口页：按簇聚合展示（count 降序），可人工关闭。

只通过 HTTP 调后端（ui/client.py），不 import 后端代码、不加载嵌入模型。

一行说明为什么缺口页重要：缺口**只记录问题、不产生知识**——所以这里没有「生成答案」按钮，
只有「哪些问题答不好」和「人工关闭」。要产生知识，走问答页的「答错了」或审核台的管理员补充。
"""

import sys
from pathlib import Path

# Streamlit 运行时 sys.path 里是脚本所在目录，不是项目根；补上才能 import ui.*
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st  # noqa: E402

from ui import theme  # noqa: E402
from ui.client import ApiError, EvoKBClient, default_api_url  # noqa: E402
from ui.view import gap_status_label, kb_label, reason_distribution_label, to_markdown  # noqa: E402

st.set_page_config(page_title="知识缺口 · EvoKB", page_icon="🕳")

theme.inject()
theme.page_header("🕳 知识缺口", "答不好/答不上的问题按簇聚合；缺口只记录问题，不产生知识。")

with st.sidebar:
    api_url = st.text_input("后端地址", value=default_api_url(), key="api_url")
    status_filter = st.selectbox(
        "状态", ["open", "resolved"],
        format_func=lambda s: "待解决" if s == "open" else "已解决",
        key="status_filter",
    )
    limit = st.slider("每页簇数", min_value=1, max_value=200, value=50, key="limit")

client = EvoKBClient(api_url)

try:
    kbs = client.list_kbs()
except ApiError as e:
    st.error(str(e))
    st.stop()

if not kbs:
    st.info("后端里还没有知识库。先运行 `uv run python scripts/upload_corpus.py` 导入语料。")
    st.stop()

labels = {kb["kb_id"]: kb_label(kb) for kb in kbs}
kb_id = st.sidebar.selectbox("知识库", list(labels), format_func=labels.get, key="kb")

try:
    body = client.get_gaps(kb_id, status=status_filter, limit=limit)
except ApiError as e:
    st.error(str(e))
    st.stop()

items = body["items"]
total = body["total"]

theme.metrics([
    ("缺口簇", total, "按「是不是同一个问题」聚类后的簇数，不是提问次数"),
    ("累计出现", sum(int(g.get("count", 0)) or 0 for g in items), "当前页里各簇出现次数之和"),
    ("本页显示", len(items), f"最多 {limit} 簇，按出现次数降序"),
])
st.caption(f"共 {total} 个缺口簇，显示 {len(items)} 个（按出现次数降序）")

if not items:
    st.info("没有缺口。" if status_filter == "open" else "没有已解决的缺口。")
    st.stop()

for gap in items:
    with st.container(border=True):
        head, tail = st.columns([4, 1])
        with head:
            st.markdown(f"**{gap['count']} 次** · {to_markdown(gap['representative_question'])}")
            st.caption(reason_distribution_label(gap["reason_distribution"]))
            st.caption(gap_status_label(gap["status"]))
        with tail:
            if status_filter == "open":
                if st.button("标记已解决", key=f"resolve_{gap['cluster_id']}",
                             help="人工关闭这个缺口簇（resolved_by=manual）"):
                    try:
                        client.resolve_gap(gap["cluster_id"])
                        st.rerun()
                    except ApiError as e:
                        st.error(str(e))
