"""审核台：候选知识的人工确认（Day 18）。

只通过 HTTP 调后端（ui/client.py），不 import 后端代码。
通过是**不可撤销**的（verified 只能再转 deprecated），所以加了一步勾选确认。
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st  # noqa: E402

from ui import theme  # noqa: E402
from ui.client import ApiError, EvoKBClient, default_api_url  # noqa: E402
from ui.view import (  # noqa: E402
    chunk_missing_label,
    pre_review_hint,
    pre_review_markdown,
    relation_markdown,
    to_markdown,
)

st.set_page_config(page_title="审核台 · EvoKB", page_icon="⚖️")

theme.inject()
theme.page_header(
    "⚖️ 候选知识审核台",
    "自动预审只做拦截与排序；升 Verified 的唯一通道是人工确认（通过后不可撤销）。",
)

# 一次性提示（flash）：审核动作后要 st.rerun() 刷新列表，而 rerun 会把
# st.success / st.warning 刚画的东西冲掉。所以先存进 session_state，下一次渲染再显示。
_flash = st.session_state.pop("review_flash", None)
if _flash:
    _kind, _message = _flash
    {"success": st.success, "warning": st.warning, "error": st.error}[_kind](_message)

TRIGGER_VIEW = {
    "manual_review": "✅ 人工确认通过",
    "reject": "⛔ 人工驳回",
    "document_update": "📄 文档更新触发",
    "manual_deprecate": "🗑 人工设为过时",
    "system": "♻️ 回灌流程自动处理",
}


def render_trace(client, experience_id: str) -> None:
    """证据链（Day 19 的 `/trace`）：跨天、跨人的状态变更时间线。

    与「工具调用轨迹」的区别：这里每一行都是一次**人的决定**或**文档变化**，
    时间跳度以天计；它对应设计文档 §3.2「流程 vs 生命周期」里的生命周期那一半。
    新建候选的时间线是空的（创建不是迁移，Day 16 约定）。
    """
    try:
        trace = client.get_experience_trace(experience_id)
    except ApiError as e:
        st.caption(f"证据链加载失败：{e}")
        return

    packet = trace.get("packet") or {}
    timeline = trace.get("timeline") or []
    gap = trace.get("gap")
    created_at = str(packet.get("created_at") or "")[:19].replace("T", " ")

    with st.expander(f"🧬 证据链（生命周期时间线·{len(timeline)} 次变更）", expanded=False):
        if not timeline:
            st.caption(
                f"创建于 {created_at or '未知时间'}｜还没有状态变更——审核通过/驳回后会在这里出现。"
            )
        for event in timeline:
            icon = TRIGGER_VIEW.get(event.get("trigger") or "", "• 状态变更")
            when = str(event.get("created_at") or "")[:19].replace("T", " ")
            st.markdown(
                f"{icon}  `{event.get('from_status')} → {event.get('to_status')}`"
            )
            st.caption(
                f"{when}｜操作人：{event.get('operator') or '未知'}"
                f"｜触发：{event.get('trigger') or '未知'}"
            )

        st.markdown("**关联缺口**")
        if not gap:
            st.caption("这条候选没有关联缺口（从管理员补充进入，或纠正的是一条被判完整的回答）。")
        elif gap.get("missing"):
            st.caption("关联的缺口记录已不存在。")
        else:
            st.markdown(f"- 问题：{to_markdown(gap.get('question') or '')}")
            st.caption(
                f"原因 {gap.get('reason') or '未知'}｜状态 {gap.get('status') or '未知'}"
                f"｜簇 {str(gap.get('cluster_id') or '')[:8]}"
            )

        st.caption(
            "提示：时间线是跨天的生命周期（谁在何时把状态改成了什么）；"
            "单次问答的执行路径看「关联文档片段」和「预审理由」。"
        )


def render_pending_review(client, kb_id: str, operator: str, limit: int) -> None:
    """待复核经验（Day 29）：文档改版后「依据的片段变了」的 Verified 经验。

    只做两件事：
    - 维持 Verified（清 needs_review，不改状态）；
    - 转 Deprecated（走状态机 + 从经验集合删除，不可撤销）。

    为什么要在这里而不是直接改数据库：withdraw 需要写 status_changes 审计，
    且必须同时改 Chroma metadata —— 手改漏一处，检索侧就会继续拿这条经验答题。
    """
    try:
        listing = client.list_experiences(
            kb_id, status="verified", needs_review=True,
            include_blocked=True, limit=limit,
        )
    except ApiError as e:
        st.error(str(e))
        st.stop()

    items = listing["items"]
    st.caption(f"共 {listing['total']} 条经验待复核（依据的文档片段已变更）")
    if not items:
        st.info("没有待复核的经验。")
        return

    options = {i["experience_id"]: (i["title"] or "（无标题）") for i in items}
    selected = st.selectbox(
        "选择经验", list(options), format_func=options.get, key="pending_selected"
    )

    try:
        packet = client.get_experience(selected)
    except ApiError as e:
        st.error(str(e))
        st.stop()

    st.subheader(packet["title"] or "（无标题）")
    st.markdown(to_markdown(packet["content"]))
    st.caption(
        f"适用范围：{packet['scope'] or '未填'}｜"
        f"审核人：{packet.get('verified_by') or '未知'}"
    )

    chunks = packet.get("related_chunks") or []
    changed = [c for c in chunks if c.get("status") == "pending_review"]
    if changed:
        preview = "、".join((c.get("header_path") or c["chunk_id"][:8]) for c in changed)
        st.warning(f"{len(changed)} 个依据片段已变更（待复核）：{preview}")
    if chunks:
        st.markdown("**关联文档片段**")
        for chunk in chunks:
            if chunk.get("missing"):
                st.caption(chunk_missing_label(chunk["chunk_id"]))
                continue
            mark = "⚠️ 已变更" if chunk.get("status") == "pending_review" else "未变"
            title = (
                f"{mark} · {chunk.get('doc_name') or '未知文档'}"
                f" · {chunk.get('header_path')}"
            )
            with st.expander(title):
                st.markdown("> " + to_markdown(chunk.get("content", "")))

    render_trace(client, selected)

    left, right = st.columns(2)
    with left:
        st.markdown("**维持 Verified（清掉待复核）**")
        clicked = st.button(
            "维持 Verified", key="confirm_keep", disabled=not bool(operator.strip())
        )
        if clicked:
            try:
                client.confirm_experience(selected, operator.strip())
                st.session_state["review_flash"] = (
                    "success", "已维持 Verified，待复核标记已清除。"
                )
                st.rerun()
            except ApiError as e:
                st.error(str(e))
    with right:
        st.markdown("**转为 Deprecated（不可撤销）**")
        with st.form(key="deprecate_form"):
            reason = st.text_input(
                "过时原因（建议填写，会写日志）", key="deprecate_reason"
            )
            submitted = st.form_submit_button("转为 Deprecated")
        if submitted:
            if not operator.strip():
                st.error("请先填写审核人。")
            else:
                try:
                    client.deprecate_experience(
                        selected, operator.strip(), reason.strip()
                    )
                    st.session_state["review_flash"] = (
                        "warning", "已转为 Deprecated（已从经验集合删除）。"
                    )
                    st.rerun()
                except ApiError as e:
                    st.error(str(e))


with st.sidebar:
    api_url = st.text_input("后端地址", value=default_api_url(), key="api_url")
    mode = st.radio("模式", ["候选审核", "待复核经验"], key="review_mode")
    operator = st.text_input(
        "审核人", key="operator", placeholder="必填，会写进状态变更记录"
    )
    include_blocked = st.checkbox(
        "显示被预审拦截的（block）", value=False, key="include_blocked"
    )
    limit = st.slider("每页候选数", min_value=1, max_value=200, value=50, key="limit")
    st.divider()
    st.caption("回灌任务")
    if st.button("执行待处理回灌", key="run_injection"):
        try:
            stats = EvoKBClient(api_url).run_injection_tasks()
            st.session_state["review_flash"] = ("success", f"回灌完成：{stats['stats']}")
            st.rerun()
        except ApiError as e:
            st.error(str(e))

client = EvoKBClient(api_url)
operator_ready = bool(operator.strip())
if not operator_ready:
    st.warning("请先在左侧填写「审核人」，填写后才能通过或驳回。")

try:
    kbs = client.list_kbs()
except ApiError as e:
    st.error(str(e))
    st.stop()

if not kbs:
    st.info("后端里还没有知识库。")
    st.stop()

kb_labels = {kb["kb_id"]: f"{kb['name']}（{kb['document_count']} 份文档）" for kb in kbs}
kb_id = st.sidebar.selectbox("知识库", list(kb_labels), format_func=kb_labels.get, key="kb")

if mode == "待复核经验":
    render_pending_review(client, kb_id, operator, limit)
    st.stop()

try:
    listing = client.list_experiences(
        kb_id, include_blocked=include_blocked, limit=limit
    )
except ApiError as e:
    st.error(str(e))
    st.stop()

items = listing["items"]
st.caption(f"共 {listing['total']} 条待审候选（block 默认隐藏）")
theme.metrics([
    ("待审候选", listing["total"], "含被预审 block 的（在侧栏勾选才显示）"),
    ("本页显示", len(items), "每页条数在侧栏调"),
])

if not items:
    st.info("没有待审候选。")
    st.stop()

options = {
    item["experience_id"]: f"{item['title'] or '（无标题）'} — {item['relation'] or '待判断'}"
    for item in items
}
selected = st.selectbox("选择候选", list(options), format_func=options.get, key="selected")

try:
    packet = client.get_experience(selected)
except ApiError as e:
    st.error(str(e))
    st.stop()

def render_pre_review(packet: dict) -> None:
    """预审区（Day 25）：三态分开展示。

    - flag / block：把 `contradicting` 的 quote 与 chunk_id 直接摆出来，
      审核人可以对照下方「关联文档片段」逐句核（这是 M4 的验收点）；
    - NULL：灰字提醒「没做判断」，不能让人误以为模型已经判过大体没问题。
    """
    status = packet.get("pre_review_status")
    reason = packet.get("pre_review_reason")
    detail = packet.get("pre_review_detail") or None

    st.caption(pre_review_hint(status, reason, has_detail=bool(detail)))
    if reason:
        st.caption(f"预审理由：{reason}")

    if not detail:
        return

    hits = detail.get("rule_hits") or []
    versions = detail.get("versions") or {}
    if hits or versions:
        st.caption(
            f"命中规则：{'、'.join(hits) or '无'}｜冲突版本 {versions.get('conflict') or '-'}"
            f"｜策略 {versions.get('policy') or '-'}"
        )
    if detail.get("degraded_count"):
        st.warning(
            f"有 {detail['degraded_count']} 段模型没按格式返回判断，已按未覆盖处理——"
            "拦截能力在这些段上是缺的，请自行核对。"
        )

    contradictions = detail.get("contradicting") or []
    if not contradictions:
        return
    st.markdown("**预审判为矛盾的地方**")
    for i, item in enumerate(contradictions, 1):
        source = item.get("doc_name") or "未知文档"
        header = item.get("header_path") or ""
        st.error(
            f"{i}. 引用原文：「{item.get('quote') or '（未给出原文）'}」\n\n"
            f"\u3000理由：{item.get('reason') or '（未给出）'}\n\n"
            f"\u3000出处：{source}{(' · ' + header) if header else ''}"
            f"（`{item.get('chunk_id') or '?'}`）"
        )


def render_packet(packet: dict) -> None:
    st.subheader(packet["title"] or "（无标题）")
    badge = pre_review_markdown(
        packet["pre_review_status"],
        packet.get("pre_review_reason"),
        bool(packet.get("pre_review_detail")),
    )
    st.markdown(f"{relation_markdown(packet['relation'])}  {badge}")
    st.markdown(to_markdown(packet["content"]))
    st.caption(
        f"适用范围：{packet['scope'] or '未填'}｜来源：{packet['source']}"
        f"｜提交人：{packet['submitted_by'] or '未知'}"
    )

    render_pre_review(packet)

    if packet.get("question"):
        st.markdown("**原问题**")
        st.markdown(to_markdown(packet["question"]))
    st.markdown("**用户纠正 / 管理员补充原文**")
    st.markdown("> " + to_markdown(packet["user_input"] or "（未记录原文）"))

    compare = packet.get("compare")
    if compare:
        if compare.get("compare_failed"):
            st.warning(f"比对未完成：{compare.get('reason') or '未知原因'}")
        if compare.get("has_conflict"):
            st.error("比对过程中已判出**冲突**，请重点核对下面的旧经验原文。")
        st.caption(
            f"比对：相似度 {compare.get('similarity')}｜"
            f"结论 {compare.get('reason') or '无'}"
        )

    target = packet.get("target_experience")
    if target:
        title = "被比对的旧经验（通过后旧经验暂不会被废弃，Day 26 处理）"
        with st.expander(title, expanded=bool(compare and compare.get("has_conflict"))):
            if target.get("missing"):
                st.warning("这条旧经验已不存在")
            else:
                st.markdown(to_markdown(target.get("content", "")))
                st.caption(f"状态：{target.get('status')}｜适用范围：{target.get('scope')}")

    chunks = packet.get("related_chunks") or []
    if chunks:
        st.markdown("**关联文档片段**")
        for chunk in chunks:
            if chunk.get("missing"):
                st.caption(chunk_missing_label(chunk["chunk_id"]))
            else:
                doc = chunk.get("doc_name") or "未知文档"
                with st.expander(f"{doc} · {chunk.get('header_path')}"):
                    st.markdown("> " + to_markdown(chunk.get("content", "")))

render_packet(packet)

render_trace(client, selected)

st.divider()

def handle_api_error(err: ApiError) -> None:
    """409 = 这条已被处理（可能别人先点了）。提示并刷新，而不是让页面停在旧数据上。"""
    text = str(err)
    if "409" in text:
        st.session_state["review_flash"] = (
            "warning",
            "这条候选已被处理（可能已有人通过或驳回），列表已刷新。",
        )
        st.rerun()
    else:
        st.error(text)

left, right = st.columns(2)

with left:
    st.markdown("**通过 → 已验证**")
    confirmed = st.checkbox("我已核对证据，确认通过（不可撤销）", key="confirm_approve")
    if st.button("通过", key="approve", disabled=not (confirmed and operator_ready)):
        # 防御：即使按钮的 disabled 被绕过，也不发请求
        if not operator_ready:
            st.error("请先填写审核人。")
        elif not confirmed:
            st.error("请先勾选确认后再通过。")
        else:
            try:
                client.approve_experience(selected, operator.strip())
                st.session_state["review_flash"] = ("success", "已通过，列表已刷新。")
                st.rerun()
            except ApiError as e:
                handle_api_error(e)

with right:
    st.markdown("**驳回 → 已否决（终态）**")
    with st.form(key="reject_form"):
        reason = st.text_input("驳回原因（必填）", key="reject_reason")
        submitted = st.form_submit_button("驳回")
    if submitted:
        if not operator_ready:
            st.error("请先填写审核人。")
        elif not reason.strip():
            st.warning("驳回必须填写原因。")
        else:
            try:
                client.reject_experience(selected, operator.strip(), reason.strip())
                st.session_state["review_flash"] = ("success", "已驳回，列表已刷新。")
                st.rerun()
            except ApiError as e:
                handle_api_error(e)
