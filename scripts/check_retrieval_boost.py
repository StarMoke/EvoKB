#!/usr/bin/env python3
"""Day 10：检索增强（缺陷 A / B）的真实数据回归

跑在**开发库**上（不是测试库），用真实 chunk 验证：
- 缺陷 A：「差旅费要报销 8000 元，审批走哪一级」必须召回审批分档表（HR-2024-001 §6.3）
- 缺陷 B：「经济补偿金怎么算？有没有上限」的上下文里必须出现「12 个月」上限条款

同时对比 hybrid / neighbors 四个开关组合，便于 Day 31 做消融。

用法：
    uv run python scripts/check_retrieval_boost.py [kb_id]
不给 kb_id 时自动取第一个知识库。
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.db.models import KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.vector_store import VectorStore  # noqa: E402
from app.rag.qa import RAGEngine  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

CASES = [
    {
        "name": "缺陷 A：数字 + 表格类问题",
        "question": "差旅费要报销 8000 元，审批走哪一级？",
        "expect_any": ["审批权限", "审批层级", "6.3"],
        "expect_text": None,
    },
    {
        "name": "缺陷 B：主条款与上限分居两节",
        "question": "经济补偿金怎么算？有没有上限？",
        "expect_any": None,
        "expect_text": "12 个月",
    },
]


def pick_kb() -> str:
    db = SessionLocal()
    try:
        kb = db.query(KnowledgeBase).order_by(KnowledgeBase.created_at).first()
        if not kb:
            raise SystemExit("没有知识库，先跑 scripts/upload_corpus.py")
        return kb.id
    finally:
        db.close()


def render(hit: dict, limit: int = 220) -> str:
    body = hit["content"].replace("\n", " ")[:limit]
    return f"{hit.get('header_path', '')} | {body}"


def run_case(store: VectorStore, kb_id: str, case: dict, hybrid: bool, neighbors: bool) -> bool:
    hits = store.search(
        kb_id, case["question"], top_k=5, hybrid=hybrid, expand_neighbors=neighbors
    )
    label = f"hybrid={int(hybrid)} neighbors={int(neighbors)}"
    print(f"\n--- {label}")

    ok = False
    for i, h in enumerate(hits, 1):
        print(f"  {i}. {render(h)}")

    if case["expect_any"]:
        ok = any(
            any(k in (h.get("header_path") or "") for k in case["expect_any"]) for h in hits
        )
    if case["expect_text"]:
        blob = "".join(h["content"] for h in hits)
        blob += "".join(
            n["content"] for h in hits for n in (h.get("neighbors") or [])
        )
        ok = case["expect_text"] in blob

    print(f"  → {'PASS' if ok else 'FAIL'}")
    return ok


def main(kb_id: str) -> int:
    store = VectorStore()
    print(f"知识库：{kb_id}")

    print("\n" + "=" * 70)
    print("检索层验证（四个开关组合）")
    print("=" * 70)

    baseline_fail = 0
    for case in CASES:
        print(f"\n### {case['name']}：{case['question']}")
        results = {}
        for hybrid, neighbors in ((False, False), (True, False), (False, True), (True, True)):
            results[(hybrid, neighbors)] = run_case(store, kb_id, case, hybrid, neighbors)
        if not results[(False, False)]:
            baseline_fail += 1
        print(f"\n  基线(hybrid=0,neighbors=0)={'PASS' if results[(False, False)] else 'FAIL'}"
              f" → 全开={'PASS' if results[(True, True)] else 'FAIL'}")

    print("\n" + "=" * 70)
    print("端到端验证（真实调用 LLM，走完整 ask()）")
    print("=" * 70)
    engine = RAGEngine()
    e2e_ok = 0
    for case in CASES:
        res = engine.ask(kb_id, case["question"])
        blob = res["answer"] + "".join(
            (c.get("snippet") or "") for c in res["citations"]
        )
        hit = case["expect_text"] in blob if case["expect_text"] else any(
            k in "".join(c.get("header_path", "") for c in res["citations"])
            for k in (case["expect_any"] or [])
        )
        e2e_ok += 1 if hit else 0
        print(f"\n[{'PASS' if hit else 'FAIL'}] {case['question']}")
        print(f"  status={res['answer_status']} conf={res['confidence']}")
        print(f"  answer: {res['answer'][:120]}")
        for c in res["citations"]:
            print(f"    [{c['ref']}] {c['doc_name']} | {c['header_path']}")

    print("\n" + "=" * 70)
    print(f"基线失败用例数：{baseline_fail}（应 > 0，否则说明缺陷复现不了，用例失效）")
    print(f"端到端通过：{e2e_ok}/{len(CASES)}")
    print("=" * 70)

    # 端到端必须全过；基线允许失败（那是缺陷本身）
    return 0 if e2e_ok == len(CASES) else 1


if __name__ == "__main__":
    kb = sys.argv[1] if len(sys.argv) > 1 else pick_kb()
    raise SystemExit(main(kb))
