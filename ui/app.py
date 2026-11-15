"""EvoKB 前端入口：streamlit run ui/app.py

页面放在 ui/pages/ 下，Streamlit 会自动列在左侧栏。
"""

import sys
from pathlib import Path

# Streamlit 运行时 sys.path 里是脚本所在目录，不是项目根；补上才能 import ui.*
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st  # noqa: E402

from ui.client import ApiError, EvoKBClient, default_api_url  # noqa: E402

st.set_page_config(page_title="EvoKB", page_icon="📚")

st.title("📚 EvoKB · 会自我进化的企业知识库")
st.caption("RAG 问答 + 知识缺口检测 + 经验验证回灌")

try:
    health = EvoKBClient().health()
    st.success(f"后端已连接：{default_api_url()}（版本 {health.get('version', '?')}）")
except ApiError as e:
    st.error(str(e))

st.markdown(
    """
**现在可用**

- 左侧栏 **问答**：选择知识库、提问，查看答案、引用来源和回答状态

**开发中**：知识缺口列表、候选知识审核台
"""
)
