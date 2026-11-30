"""问答页：选知识库、提问，显示答案、回答状态、引用来源

只通过 HTTP 调后端（ui/client.py），不 import 后端代码。

视觉层的取舍：**语义元素一个都不动**（`:green[...]` 状态标记、置信度 caption、`wrong_{i}` 按钮、
`correct_input_{i}` 输入框、`clear` 按钮都是 UI 测试盯着的），只在外层加卡片、徽章和空状态引导。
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
from ui.view import (  # noqa: E402
    citation_title,
    confidence_caption,
    kb_label,
    status_markdown,
    to_markdown,
)

st.set_page_config(page_title="问答 · EvoKB", page_icon="💬")

theme.inject()
theme.page_header("💬 知识库问答", "回答带引用与状态；答不好会自动进缺口池，你也能当场纠正。")

if "history" not in st.session_state:
    st.session_state.history = []

EXAMPLES = [
    "一线城市员工住宿标准是多少？",
    "年假有几天？",
    "密码多少天需要更换一次？",
]

with st.sidebar:
    api_url = st.text_input("后端地址", value=default_api_url(), key="api_url")
    top_k = st.slider("检索片段数 top_k", min_value=1, max_value=10, value=5, key="top_k")
    st.divider()
    if st.button("清空对话", key="clear", use_container_width=True):
        st.session_state.history = []
        # 纠正面板的展开状态按对话序号做 key，不跟着清掉会错位到下一轮
        st.session_state.pop("correcting_for", None)
        st.session_state.pop("last_example", None)

client = EvoKBClient(api_url)

try:
    kbs = client.list_kbs()
except ApiError as e:
    st.error(str(e))
    st.stop()

if not kbs:
    st.info("后端里还没有知识库。先运行 `python scripts/upload_corpus.py` 导入语料，"
            "或调用 `POST /api/kb` 创建。")
    st.stop()

labels = {kb["kb_id"]: kb_label(kb) for kb in kbs}
kb_id = st.sidebar.selectbox("知识库", list(labels), format_func=labels.get, key="kb")


def render_turn(idx: int, turn: dict) -> None:
    with st.chat_message("user"):
        st.markdown(to_markdown(turn["question"]))
    with st.chat_message("assistant"):
        if turn.get("error"):
            st.error(turn["error"])
            return
        r = turn["result"]

        with st.container(border=True):
            st.markdown(status_markdown(r["answer_status"]))
            theme.chips([
                (f"置信度 {r['confidence']}", "warn" if r.get("low_confidence") else "ok"),
                (f"引用 {len(r['citations'])} 条", "info"),
                ("已进缺口池", "warn") if r["is_gap"] else ("未记缺口", "ok"),
            ])
            st.markdown(to_markdown(r["answer"]))
            st.caption(confidence_caption(r["confidence"], r.get("low_confidence", False)))

        if r.get("low_confidence"):
            st.warning("检索置信度偏低：找到的资料和问题可能不太相关，答案请谨慎对待。")
        if r["is_gap"]:
            st.caption("📌 已标记为知识缺口（缺口池还在开发中，目前只记录在问答记录里）")

        if r["citations"]:
            st.caption("引用来源（点开看原文片段）：")
        for c in r["citations"]:
            with st.expander(citation_title(c)):
                kind = "经验" if c.get("source") == "experience" else "文档"
                theme.chips([(kind, "info")])
                st.markdown("> " + to_markdown(c.get("snippet", "")))

        if st.button("答错了", key=f"wrong_{idx}"):
            st.session_state.setdefault("correcting_for", {}).setdefault(
                idx, {"show": False}
            )
            st.session_state["correcting_for"][idx]["show"] = True

        # 弹输入框收正确说法
        if st.session_state.get("correcting_for", {}).get(idx, {}).get("show"):
            with st.form(key=f"correct_form_{idx}"):
                st.caption("写下正确的说法（会作为候选知识送审，不会立刻改库）")
                correct_answer = st.text_input(
                    "正确的说法是？", key=f"correct_input_{idx}"
                )
                submitted = st.form_submit_button("提交纠正")
            if submitted:
                if not correct_answer.strip():
                    st.warning("纠正内容不能为空")  # 前端也拦空串
                else:
                    try:
                        resp = client.submit_correction(
                            turn["result"]["record_id"], correct_answer
                        )
                        if resp.get("created", True):
                            st.success("已提交，待审核")
                        else:
                            # 幂等命中：这条回答已经有一条进行中的纠正，不重复提交
                            label = {"candidate": "待审核", "verified": "已通过"}.get(
                                resp.get("status"), resp.get("status", "")
                            )
                            st.info(
                                f"这条回答已经有一条纠正（状态：{label}），没有重复提交"
                            )
                        st.session_state["correcting_for"][idx]["show"] = False
                    except ApiError as e:
                        st.error(str(e))


for i, past in enumerate(st.session_state.history):
    render_turn(i, past)

if not st.session_state.history:
    st.markdown("#### 不知道问什么？点一个试试")
    picked_example = st.pills(
        "示例问题（都来自语料，答案可在引用里核对）", EXAMPLES, key="example_q"
    )
else:
    picked_example = None

question = st.chat_input("输入问题，例如：一线城市员工住宿标准是多少？") or picked_example
# 示例问题是「选中即提问」：记住上一次已问过的，避免 rerun 时重复问同一个
if picked_example and st.session_state.get("last_example") != picked_example:
    question = picked_example
elif picked_example:
    question = None

if question:
    st.session_state["last_example"] = question if picked_example else None
    turn = {"question": question}
    with st.spinner("检索并生成答案…"):
        try:
            turn["result"] = client.ask(kb_id, question, top_k)
        except ApiError as e:
            turn["error"] = str(e)
    st.session_state.history.append(turn)
    render_turn(len(st.session_state.history) - 1, turn)
