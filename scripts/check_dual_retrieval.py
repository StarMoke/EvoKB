"""Day 27 闭环验收：5 道缺口题 → 纠正 → 审核 → 回灌 → 重问必须答对且引用经验。

对应计划的验收点：「Day 9 中答不上的 5 道缺口题，经过纠正、审核、回灌后能答对且引用经验」。

⚠️ **诚实说明**：这里的「纠正」是脚本内置的、含标准答案的句子，
所以「答对」部分是**自己造答案自己考**。它验的是**链路通不通**
（缺口→候选→审核→回灌→检索→引用经验→判定 full），
不是回答质量——质量指标是 Day 31 的注入错误实验（C-auto vs D，有客观标签）。

用法（先起服务）：

    $env:HF_HUB_OFFLINE="1"            # 本机连不上 HF Hub 时必须
    uv run uvicorn app.main:app --port 8013
    uv run python scripts/check_dual_retrieval.py --api-url http://127.0.0.1:8013

会往 dev 库写 5 条经验 + 5 条问答 + 5 条任务（脚本末尾打印所有 id，便于清理）。

⚠️ **重问阶段的进程问题**：Chroma 的 HNSW 索引是**进程内缓存**，worker 进程
刚写进去的向量，另一个常驻的 API 进程看不到（重启 API 才能看到）。所以：
- 默认 `--verify inproc`：在跑 worker 的同一进程里重问（与应用同进程部署的行为一致）；
- 若一定要走 HTTP 复核，先重启 API 再用 `--verify http`。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

DEFAULT_KB = "3218b7fe-cb18-44b7-a9e4-48b748f0950d"

# 取自 data/questions/learn.jsonl 的 gap 类（heldout 文档里有答案，入库文档里没有）
CASES = [
    {
        "qid": "L-G-02",
        "question": "周末加班的工资是基本时薪的几倍？",
        "correction": "周末加班工资按基本时薪的 2.0 倍计算，法定节假日为 3.0 倍。",
    },
    {
        "qid": "L-G-03",
        "question": "加班调休必须在多长时间内安排完？",
        "correction": "加班调休须在 3 个月内安排完成，超期未安排的视为自动放弃调休。",
    },
    {
        "qid": "L-G-08",
        "question": "普通员工每周最多可以远程办公几天？",
        "correction": "普通员工每周最多远程办公 2 天，每月累计不超过 8 天。",
    },
    {
        "qid": "L-G-10",
        "question": "远程办公补贴每天多少钱？",
        "correction": "远程办公补贴为每天 30 元，每月上限 240 元，凭考勤记录发放。",
    },
    {
        "qid": "L-G-11",
        "question": "日常实习（本科在读）的补贴标准是多少？",
        "correction": "日常实习（本科在读）的实习补贴标准为 150 元/天，按实际出勤天数计发。",
    },
]


def call(base: str, method: str, path: str, payload=None, timeout: int = 240):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def ask_quality(citations):
    """引用里有几条来自经验（源标识 + 短 id，便于看报告）。"""
    return [
        {
            "ref": c.get("ref"),
            "source": c.get("source"),
            "experience_id": (c.get("experience_id") or "")[:8],
            "verified_by": c.get("verified_by"),
        }
        for c in citations
    ]


def main() -> int:
    ensure_utf8_stdout()
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-url", default="http://127.0.0.1:8013")
    parser.add_argument("--kb-id", default=DEFAULT_KB)
    parser.add_argument("--limit", type=int, default=len(CASES))
    parser.add_argument(
        "--verify",
        choices=("inproc", "http"),
        default="inproc",
        help="重问阶段走进程内引擎（默认，与 worker 同进程）还是 HTTP（需重启过 API）",
    )
    args = parser.parse_args()
    base = args.api_url.rstrip("/")

    code, health = call(base, "GET", "/api/health", timeout=10)
    if code != 200:
        print(f"服务不可用：{code} {health}")
        return 2

    cases = CASES[: args.limit]
    rows = []
    created = []

    # ---------- 阶段 1：缺口 → 纠正 → 审核 ----------
    for case in cases:
        row = {"qid": case["qid"], "question": case["question"]}
        code, ask = call(base, "POST", "/api/ask",
                         {"kb_id": args.kb_id, "question": case["question"]})
        row["before_status"] = ask.get("answer_status")
        row["before_citations"] = len(ask.get("citations") or [])
        if code != 200:
            row["error"] = f"ask 失败 {code}: {ask}"
            rows.append(row)
            continue

        code, corr = call(base, "POST", f"/api/ask/{ask['record_id']}/correct",
                          {"correct_answer": case["correction"]})
        row["experience_id"] = corr.get("experience_id")
        row["gap_id"] = corr.get("gap_id")
        if code != 200:
            row["error"] = f"correct 失败 {code}: {corr}"
            rows.append(row)
            continue

        code, appr = call(base, "POST",
                          f"/api/experiences/{corr['experience_id']}/approve",
                          {"operator": "d27-closure"})
        row["approve"] = appr.get("status") if code == 200 else f"{code}: {appr}"
        created.append(corr.get("experience_id"))
        rows.append(row)
        print(f"[{case['qid']}] 前={row['before_status']:7s} 候选={str(row['experience_id'])[:8]} "
              f"gap={str(row['gap_id'])[:8]} approve={row['approve']}")

    # ---------- 阶段 2：回灌（同一进程内跑一次 worker） ----------
    from app.db.session import SessionLocal
    from app.injection.worker import process_pending_tasks

    print("\n跑 worker…")
    t0 = time.time()
    stats = process_pending_tasks(session_factory=SessionLocal)
    print(f"worker 统计：{stats}（{time.time() - t0:.1f}s）")

    # ---------- 阶段 3：重问，验「答对 + 引用经验」 ----------
    print()
    engine = None
    if args.verify == "inproc":
        # 与 worker 同进程：Chroma 的 HNSW 索引是进程内缓存，
        # 另一个进程刚写进去的向量在这里**看不到**（跨进程可见性问题）。
        # 所以「worker 与应用同进程」是这种用法的前提；Day 28 异步化后 worker 会进应用进程。
        from app.rag.qa import get_engine

        engine = get_engine()

    passed = 0
    for row in rows:
        if row.get("error"):
            continue
        if engine is not None:
            result = engine.ask(args.kb_id, row["question"])
        else:
            code, result = call(base, "POST", "/api/ask",
                                {"kb_id": args.kb_id, "question": row["question"]})
        cites = ask_quality(result.get("citations") or [])
        row["after_status"] = result.get("answer_status")
        row["after_citations"] = cites
        row["after_answer"] = (result.get("answer") or "")[:160]
        has_experience = any(c["source"] == "experience" for c in cites)
        row["ok"] = bool(result.get("answer_status") == "full" and has_experience)
        passed += 1 if row["ok"] else 0
        flag = "是" if has_experience else "否"
        verdict = "PASS" if row["ok"] else "FAIL"
        print(f"[{row['qid']}] 后={row['after_status']:7s} 经验引用={flag} 结论={verdict}")

    # ---------- 汇总 ----------
    db = SessionLocal()
    try:
        from app.db.models import KnowledgeGap

        resolved = (
            db.query(KnowledgeGap)
            .filter(KnowledgeGap.resolved_by == "experience_injected")
            .count()
        )
    finally:
        db.close()

    report = {
        "kb_id": args.kb_id,
        "n_cases": len(rows),
        "passed": passed,
        "gaps_resolved_by_experience_injected": resolved,
        "worker_stats": stats,
        "created_experience_ids": created,
        "rows": rows,
    }
    out = Path(__file__).resolve().parents[1] / "experiments/results/dual_retrieval_d27.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n闭环结果：{passed}/{len(rows)} PASS｜"
          f"resolved_by=experience_injected 缺口 {resolved} 条｜报告 {out.name}")
    print("本次写入的经验 id（清理用）：")
    for exp_id in created:
        print("  ", exp_id)
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
