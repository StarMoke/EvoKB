"""EvoKB 前端入口：streamlit run ui/app.py

首页只做三件事：报后端状态、给一条「怎么进化」的说明、把人引到三个页面。
页面本身在 ui/pages/ 下，Streamlit 会自动列在左侧栏。

注意：首页**只调 `/api/health`**，不再顺手拉知识库/缺口统计——
一来首页不该依赖业务数据，二来 UI 测试里只 mock 了 health，多一个调用就会把测试打成「后端不可用」。
"""

import sys
from pathlib import Path

# Streamlit 运行时 sys.path 里是脚本所在目录，不是项目根；补上才能 import ui.*
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st  # noqa: E402

from ui import theme  # noqa: E402
from ui.client import ApiError, EvoKBClient, default_api_url  # noqa: E402

st.set_page_config(page_title="EvoKB", page_icon="📚", layout="wide")

theme.inject()
theme.page_header(
    "📚 EvoKB · 会自我进化的企业知识库",
    "RAG 问答 + 知识缺口 + 自动预审 + 经验回灌｜答不上、答错的问题，在有可信来源时沉淀成知识",
)

try:
    health = EvoKBClient().health()
    st.success(f"后端已连接：{default_api_url()}（版本 {health.get('version', '?')}）")
except ApiError as e:
    st.error(str(e))

st.markdown("#### 三个页面")

left, middle, right = st.columns(3, gap="medium")
with left:
    with st.container(border=True):
        st.markdown("**💬 问答**")
        st.caption("选知识库提问，看回答状态、置信度与引用；答错了当场纠正。")
        st.page_link("pages/1_问答.py", label="进入问答", icon="💬")
with middle:
    with st.container(border=True):
        st.markdown("**🕳 知识缺口**")
        st.caption("答不好/答不上的问题按簇聚合，按出现次数排序，可人工关闭。")
        st.page_link("pages/2_知识缺口.py", label="查看缺口", icon="🕳")
with right:
    with st.container(border=True):
        st.markdown("**🛠 审核台**")
        st.caption("候选逐条审：预审 pass/flag/block、原问答、关联片段；通过即回灌。")
        st.page_link("pages/3_审核台.py", label="进入审核", icon="🛠")

st.divider()

with st.expander("这个系统怎么「进化」的（一句话版）"):
    st.markdown(
        "答不好 → 记**知识缺口**（只记问题，不产生知识）"
        "→ 等到**可信来源**（用户纠正 / 管理员补充）\n\n"
        "→ 提取**候选**并与已有经验比对（新增 / 更新 / 冲突）"
        "→ **自动预审**（冲突检测 + 证据核对 + RAGAS 排序）\n\n"
        "→ **人工确认**（唯一升级通道）→ 回灌独立经验集合"
        "→ 重问时经验加权，并注明「经验 #id / 审核人 / 时间」\n\n"
        "文档改版只影响依赖它的经验：按 `doc_key + header_path` 对齐比哈希，"
        "标**待复核**而不直接删。"
    )
    st.caption("演示流程见 `docs/demo_script.md`；实验数据见 `experiments/report.md`。")
