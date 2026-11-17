"""知识缺口页：按簇聚合展示（count 降序），可人工关闭。

只通过 HTTP 调后端（ui/client.py），不 import 后端代码、不加载嵌入模型。
"""

import sys
from pathlib import Path

# Streamlit 运行时 sys.path 里是脚本所在目录，不是项目根；补上才能 import ui.*
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st  # noqa: E402

from ui.client import ApiError, EvoKBClient, default_api_url  # noqa: E402
from ui.view import gap_status_label, kb_label, reason_distribution_label, to_markdown  # noqa: E402

st.set_page_config(page_title="知识缺口 · EvoKB", page_icon="🕳")
st.title("🕳 知识缺口")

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
st.caption(f"共 {body['total']} 个缺口簇，显示 {len(items)} 个（按出现次数降序）")

if not items:
    st.info("没有缺口。" if status_filter == "open" else "没有已解决的缺口。")
    st.stop()

for gap in items:
    with st.container():
        st.markdown(f"**{gap['count']} 次** · {to_markdown(gap['representative_question'])}")
        st.caption(reason_distribution_label(gap["reason_distribution"]))
        st.caption(gap_status_label(gap["status"]))
        if status_filter == "open":
            if st.button("标记已解决", key=f"resolve_{gap['cluster_id']}",
                         help="人工关闭这个缺口簇（resolved_by=manual）"):
                try:
                    client.resolve_gap(gap["cluster_id"])
                    st.rerun()
                except ApiError as e:
                    st.error(str(e))
        st.divider()
