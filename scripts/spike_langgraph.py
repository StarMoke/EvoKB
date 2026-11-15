#!/usr/bin/env python3
"""Spike：LangGraph 最小可用（Day 11 缺口流程图 / Day 17 候选流程图要用）

按设计文档 §4.8 的约束验证：
  - 图只描述「单次事件」，跑到写入就结束，不带 checkpointer，不含跨天等待
  - 两个节点 + 一条条件边，状态用 TypedDict，列表字段用 reducer 累加
  - 节点抛异常会原样传出来（上层才能决定重试 / 记日志）

这里用「缺口流程」的骨架：dedup_gaps →（新簇 / 已有簇）→ 写入 → END。不调用 LLM，不碰数据库。

用法: python scripts/spike_langgraph.py
"""

import operator
import sys
from importlib.metadata import version
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


class GapState(TypedDict, total=False):
    question: str
    existing_clusters: list  # 已有簇的代表问题
    cluster_id: str
    is_new_cluster: bool
    # reducer：每个节点追加自己的轨迹，而不是互相覆盖
    trace: Annotated[list, operator.add]


def dedup_gaps(state: GapState) -> GapState:
    existing = state.get("existing_clusters", [])
    hit = next((c for c in existing if c == state["question"]), None)
    return {
        "is_new_cluster": hit is None,
        "cluster_id": hit or f"new:{state['question']}",
        "trace": ["dedup_gaps"],
    }


def route(state: GapState) -> str:
    return "save_gap" if state["is_new_cluster"] else "bump_count"


def save_gap(state: GapState) -> GapState:
    return {"trace": ["save_gap"]}


def bump_count(state: GapState) -> GapState:
    return {"trace": ["bump_count"]}


def build_graph():
    g = StateGraph(GapState)
    g.add_node("dedup_gaps", dedup_gaps)
    g.add_node("save_gap", save_gap)
    g.add_node("bump_count", bump_count)
    g.add_edge(START, "dedup_gaps")
    g.add_conditional_edges("dedup_gaps", route,
                            {"save_gap": "save_gap", "bump_count": "bump_count"})
    g.add_edge("save_gap", END)
    g.add_edge("bump_count", END)
    return g.compile()  # 不传 checkpointer：一次事件跑完就结束


failures = []


def check(label, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {label}{(' — ' + str(detail)) if detail else ''}")
    if not ok:
        failures.append(label)


def main():
    print(f"langgraph {version('langgraph')} | langchain-core {version('langchain-core')}")
    graph = build_graph()

    new = graph.invoke({"question": "每月交通补贴是多少？", "existing_clusters": []})
    check("新问题走 save_gap 分支", new["trace"] == ["dedup_gaps", "save_gap"], new["trace"])
    check("新问题 is_new_cluster=True", new["is_new_cluster"] is True)

    q = "每月交通补贴是多少？"
    old = graph.invoke({"question": q, "existing_clusters": [q]})
    check("已有簇走 bump_count 分支", old["trace"] == ["dedup_gaps", "bump_count"], old["trace"])
    check("已有簇 is_new_cluster=False", old["is_new_cluster"] is False)

    check("reducer 累加轨迹（没有被后一个节点覆盖）", len(new["trace"]) == 2)
    check("输入字段保留在最终状态里", new["question"] == "每月交通补贴是多少？")
    check("没有 checkpointer（图只描述单次事件）", graph.checkpointer is None)
    check("同步 invoke 是确定性的",
          graph.invoke({"question": "x", "existing_clusters": []}) ==
          graph.invoke({"question": "x", "existing_clusters": []}))

    # 节点异常要原样传出来
    def boom(state):
        raise RuntimeError("写入失败")

    g = StateGraph(GapState)
    g.add_node("dedup_gaps", boom)
    g.add_edge(START, "dedup_gaps")
    g.add_edge("dedup_gaps", END)
    try:
        g.compile().invoke({"question": "x"})
        check("节点异常原样传出", False, "没有抛出异常")
    except RuntimeError as e:
        check("节点异常原样传出", str(e) == "写入失败", f"{type(e).__name__}: {e}")

    mermaid = graph.get_graph().draw_mermaid()
    check("能导出 Mermaid 流程图（写进文档用）",
          "dedup_gaps" in mermaid and "bump_count" in mermaid)
    print("\n" + mermaid)

    print("=" * 70)
    print("结论：" + ("LangGraph 最小图可用" if not failures else f"{len(failures)} 项失败"))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
