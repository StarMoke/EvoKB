"""进化仪表盘：一页看清「缺口 → 候选 → 回灌」的现状。

为什么单独一页：问答/缺口/审核台都是「做事」的页面，没有地方回答「这个库现在什么状态」。
演示时这一页最先打开，30 秒能讲完闭环在跑。

数据全部来自现有 HTTP 接口（不新增后端）：
- `GET /api/gaps`（open / resolved 两次）→ 缺口簇数、原因分布
- `GET /api/experiences`（四个状态 + needs_review）→ 经验各状态数量、预审 block 比例
- `GET /api/injection-tasks` → 回灌任务状态分布、最近任务

**不画趋势图**：缺口/经验接口没有时间序列（只有状态与计数），画「趋势」就是编。
这一页只放「当前截面」；按时间的变化要等接口补 timestamp，记在 devlog 遗留里。
"""

import sys
from collections import Counter
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st  # noqa: E402

from ui import theme  # noqa: E402
from ui.client import ApiError, EvoKBClient, default_api_url  # noqa: E402
from ui.view import kb_label, reason_distribution_label  # noqa: E402

st.set_page_config(page_title="仪表盘 · EvoKB", page_icon="📊")

theme.inject()
theme.page_header("📊 进化仪表盘", "缺口 → 候选 → 预审 → 回灌的当前状态；按知识库看。")

with st.sidebar:
    api_url = st.text_input("后端地址", value=default_api_url(), key="api_url")
    limit = st.slider("缺口簇取样上限", min_value=10, max_value=500, value=200, key="limit")
    if st.button("刷新", key="refresh", width="stretch"):
        st.rerun()

client = EvoKBClient(api_url)

try:
    kbs = client.list_kbs()
except ApiError as e:
    st.error(str(e))
    st.stop()

if not kbs:
    st.info("后端里还没有知识库。先运行 `uv run python scripts/upload_corpus.py data/corpus`。")
    st.stop()

labels = {kb["kb_id"]: kb_label(kb) for kb in kbs}
kb_id = st.sidebar.selectbox("知识库", list(labels), format_func=labels.get, key="kb")

try:
    open_gaps = client.get_gaps(kb_id, status="open", limit=limit)
    resolved_gaps = client.get_gaps(kb_id, status="resolved", limit=limit)
    exp_total = {status: client.list_experiences(kb_id, status=status, include_blocked=True,
                                                 limit=1)["total"]
                 for status in ("candidate", "verified", "rejected", "deprecated")}
    candidates = client.list_experiences(kb_id, status="candidate", include_blocked=True,
                                         limit=limit)["items"]
    pending_review = client.list_experiences(kb_id, status="verified", include_blocked=True,
                                             needs_review=True, limit=1)["total"]
    tasks = client.list_injection_tasks(kb_id=kb_id, limit=200)
except ApiError as e:
    st.error(str(e))
    st.stop()

task_items = tasks.get("items") or []
task_counts = Counter(t.get("status") or "unknown" for t in task_items)

# ---------- 关键数字 ----------
theme.metrics([
    ("待解决缺口簇", open_gaps["total"], "按簇聚合后的数量，不是提问次数"),
    ("已解决缺口簇", resolved_gaps["total"], "新文档重问答上 / 人工关闭 / 回灌后答上"),
    ("已验证经验", exp_total["verified"], "回灌进经验集合的条数"),
    ("待审候选", exp_total["candidate"], "含被预审 block 的（审核台默认隐藏）"),
])

blocked = sum(1 for c in candidates if c.get("pre_review_status") == "block")
flagged = sum(1 for c in candidates if c.get("pre_review_status") == "flag")
passes = sum(1 for c in candidates if c.get("pre_review_status") == "pass")
block_rate = round(blocked / len(candidates), 4) if candidates else None

theme.metrics([
    ("待复核经验", pending_review, "依据的文档片段已变更，等人工确认"),
    ("回灌待处理", task_counts.get("pending", 0) + task_counts.get("running", 0),
     "审核台侧栏可执行；或跑 scripts/run_injection_worker.py"),
    ("预审 block 比例", f"{block_rate:.0%}" if block_rate is not None else "—",
     "block ÷ 候选总数（分母为 0 时显示 —）"),
    ("回灌失败", task_counts.get("failed", 0), "失败会重试，超过上限停在这里等排查"),
])

st.caption(f"知识库：{labels[kb_id]}｜预审 block 比例 = block ÷ 候选总数，见设计文档 §9.4")
st.caption(f"候选预审分布：block {blocked} / flag {flagged} / pass {passes}"
           f"（共 {len(candidates)} 条候选）")

# ---------- 分布 ----------
left, middle, right = st.columns(3, gap="medium")

with left:
    with st.container(border=True):
        st.markdown("**缺口原因分布（待解决）**")
        reasons: Counter = Counter()
        for gap in open_gaps["items"]:
            for reason, count in (gap.get("reason_distribution") or {}).items():
                reasons[reason] += int(count or 0)
        if reasons:
            st.bar_chart({"出现次数": dict(reasons)})
            st.caption("none = 资料里没有；partial = 只答了一部分；wrong_answer = 用户点「答错了」")
        else:
            st.caption("没有待解决缺口。")

with middle:
    with st.container(border=True):
        st.markdown("**经验各状态**")
        st.bar_chart({"条数": {
            "候选": exp_total["candidate"], "已验证": exp_total["verified"],
            "已否决": exp_total["rejected"], "已过时": exp_total["deprecated"],
        }})
        st.caption("只有「已验证」会在检索时被加权使用。")

with right:
    with st.container(border=True):
        st.markdown("**回灌任务**")
        if task_items:
            st.bar_chart({"任务数": {
                "待处理": task_counts.get("pending", 0),
                "执行中": task_counts.get("running", 0),
                "已完成": task_counts.get("done", 0),
                "失败": task_counts.get("failed", 0),
            }})
            st.caption(f"最近 200 条任务，共 {tasks.get('total', len(task_items))} 条。")
        else:
            st.caption("还没有回灌任务（候选通过审核后才会产生）。")

# ---------- 最近任务 ----------
st.markdown("#### 最近回灌任务")
if not task_items:
    st.caption("暂无。候选在审核台 approve 后会排一条任务。")
else:
    recent = sorted(task_items, key=lambda t: t.get("updated_at") or "", reverse=True)[:10]
    st.dataframe(
        [{"状态": t.get("status"), "重试": t.get("retry_count"),
          "知识": (t.get("title") or t.get("experience_id") or "")[:40],
          "更新时间": str(t.get("updated_at") or "")[:19].replace("T", " ")}
         for t in recent],
        hide_index=True, width="stretch",
    )

# ---------- 最近缺口 ----------
st.markdown("#### 出现次数最多的缺口")
if not open_gaps["items"]:
    st.caption("没有待解决缺口——要么答得好，要么还没人提问。")
else:
    top = sorted(open_gaps["items"], key=lambda g: -int(g.get("count") or 0))[:5]
    for gap in top:
        st.markdown(f"- **{gap['count']} 次** · {gap['representative_question']}")
        st.caption(reason_distribution_label(gap.get("reason_distribution") or {}))

st.caption(
    "说明：本页只反映**当前截面**。缺口/经验接口没有时间序列，所以没有「趋势」曲线——"
    "画一条由状态数拼出来的曲线等于编数据。"
)
