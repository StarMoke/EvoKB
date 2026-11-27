"""Day 30：M5 闭环证据链走查（独立 run 目录，绝不碰 dev 库）。

八步（对应 §10.1 第 5、6 条）：

    1 入库 2 份 v1（HR-2024-001 差旅 / HR-2024-003 考勤）
    2 问一个缺口题（加班认定）→ answer_status=none / 缺口入库
    3 用户纠正 → 候选（含预审结论）
    4 人工通过 → verified + 回灌任务（同一事务）
    5 跑 worker → 经验入集合 + 缺口 resolved
    6 重问 → full 且引用 source=experience
    7 上传 HR-2024-003 v2 → 过时判断
    8 该经验 needs_review=1（审核台待复核列表能看到）

每步的请求/关键字段/id 都记进 `experiments/results/m5_loop_d30.json`，
Step 5 直接把它贴进 devlog（没有录屏能力，用证据链代替视频）。

用法：
    $env:HF_HUB_OFFLINE="1"; $env:TRANSFORMERS_OFFLINE="1"
    uv run python scripts/check_m5_loop.py

    # 录屏：固定演示库（不会被下一次跑覆盖）+ 只做准备不进闭环
    uv run python scripts/check_m5_loop.py --run-dir experiments/runs/day30_demo --prepare-only
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 支持 --run-dir / --prepare-only：录屏时需要「固定演示库 + 只做准备不进闭环」
_PREPARE_ONLY = "--prepare-only" in sys.argv
if "--run-dir" in sys.argv:
    RUN = (ROOT / sys.argv[sys.argv.index("--run-dir") + 1]).resolve()
else:
    RUN = ROOT / "experiments/runs/day30_loop"
sys.path.insert(0, str(ROOT))

# ⚠️ 必须在 import app.* 之前设置（单例在导入时定型）
shutil.rmtree(RUN, ignore_errors=True)
RUN.mkdir(parents=True, exist_ok=True)
os.environ["DATABASE_URL"] = f"sqlite:///{(RUN / 'loop.db').as_posix()}"
os.environ["CHROMA_PATH"] = (RUN / "chroma").as_posix()
os.environ["UPLOAD_DIR"] = (RUN / "uploads").as_posix()
os.environ["LLM_CACHE_PATH"] = (RUN / "llm_cache.db").as_posix()
os.environ.setdefault("PRELOAD_MODELS", "false")

from app.utils.console import ensure_utf8_stdout  # noqa: E402

KB_ID = "kb-day30-loop"
QUESTION = "加班到几点之后才算加班，需要延长多久？"
CORRECTION = (
    "加班认定：晚间 18:00 后延长超过 2 小时视为加班；"
    "早上 9:00 前提前超过 1 小时也算加班。"
)
V1_DOCS = [
    "HR-2024-001-差旅管理制度v1.md",
    "HR-2024-003-请假考勤管理制度v1.md",
]
V2_DOC = "HR-2024-003-请假考勤管理制度v2.md"


def guard_not_dev_db() -> None:
    from app.config import settings

    tmp = RUN.as_posix()
    assert tmp in settings.database_url, f"没指向临时库：{settings.database_url}"
    assert (ROOT / "evokb.db").as_posix() not in settings.database_url, "拒绝在 dev 库上跑"


def ensure_schema() -> None:
    subprocess.run(
        ["uv", "run", "alembic", "upgrade", "head"],
        cwd=ROOT, check=True, env=os.environ.copy(),
    )


def step1_ingest() -> dict:
    from app.db.models import KnowledgeBase
    from app.db.session import SessionLocal
    from app.index.vector_store import get_vector_store
    from app.ingest.loader import ingest_document

    db = SessionLocal()
    db.add(KnowledgeBase(id=KB_ID, name="Day30 M5 闭环"))
    db.commit()
    db.close()

    store = get_vector_store()
    total = 0
    for name in V1_DOCS:
        path = ROOT / "data/corpus/ingest" / name
        doc_id = ingest_document(KB_ID, str(path), path.name)
        total += store.add_document_chunks(KB_ID, doc_id)
    print(f"[1] 入库 {len(V1_DOCS)} 份 v1 / {total} 个 chunk")
    return {"documents": len(V1_DOCS), "chunks": total}


def step2_ask_gap() -> dict:
    from app.db.models import KnowledgeGap
    from app.db.session import SessionLocal
    from app.rag.qa import get_engine

    result = get_engine().ask(KB_ID, QUESTION)
    db = SessionLocal()
    try:
        gap = (
            db.query(KnowledgeGap)
            .filter(KnowledgeGap.qa_record_id == result["record_id"])
            .first()
        )
        gap_id = gap.id if gap else None
        gap_status = gap.status if gap else None
    finally:
        db.close()

    print(f"[2] 提问 → {result['answer_status']}；缺口 {str(gap_id)[:8]}（{gap_status}）")
    return {
        "question": QUESTION,
        "answer_status": result["answer_status"],
        "record_id": result["record_id"],
        "gap_id": gap_id,
        "gap_status": gap_status,
        "retrieved_chunks": len(result["citations"]),
    }


def step3_correct(record_id: str, gap_id: str) -> dict:
    from app.db.models import QARecord
    from app.db.session import SessionLocal
    from app.graphs.candidate_graph import run_candidate_graph

    db = SessionLocal()
    try:
        qa = db.query(QARecord).filter(QARecord.id == record_id).one()
        payload = {
            "source": "correction",
            "kb_id": KB_ID,
            "qa_record_id": record_id,
            "gap_id": gap_id,
            "related_chunks": json.loads(qa.retrieved_chunks or "{}").get("retrieved", []),
            "question": qa.question,
            "answer": qa.answer or "",
            "user_input": CORRECTION,
            "submitted_by": "day30-check",
        }
        payload["related_chunks"] = [
            r["chunk_id"] for r in payload["related_chunks"] if r.get("chunk_id")
        ]
        state = run_candidate_graph(payload)
    finally:
        db.close()

    print(
        f"[3] 纠正 → 候选 {state['experience_id'][:8]}"
        f"｜relation={state.get('relation')}"
        f"｜预审={state.get('pre_review_status')}"
    )
    return {
        "experience_id": state["experience_id"],
        "created": state.get("created"),
        "relation": state.get("relation"),
        "pre_review_status": state.get("pre_review_status"),
        "pre_review_reason": state.get("pre_review_reason"),
        "related_chunks": len(payload["related_chunks"]),
    }


def step4_approve(experience_id: str) -> dict:
    from app.db.enums import ExperienceStatus, Trigger
    from app.db.models import InjectionTask
    from app.db.session import SessionLocal
    from app.experiences.lifecycle import transition
    from app.injection.worker import create_injection_task, next_migration_seq

    db = SessionLocal()
    try:
        exp = transition(
            db, experience_id, ExperienceStatus.VERIFIED, Trigger.MANUAL_REVIEW,
            "day30-check", commit=False,
        )
        task = create_injection_task(db, exp.id, next_migration_seq(db, exp.id))
        db.commit()
        result = {"status": exp.status, "task_key": task.injection_key,
                  "task_status": task.status}
        # 再查一次，确认任务真落库（不是只在 session 里）
        db.expire_all()
        row = db.query(InjectionTask).filter(
            InjectionTask.experience_id == exp.id
        ).one()
        result["task_status_from_db"] = row.status
    finally:
        db.close()

    print(
        f"[4] 人工通过 → {result['status']}；任务 {result['task_key']}"
        f"（{result['task_status_from_db']}）"
    )
    return result


def step5_inject(experience_id: str, gap_id: str) -> dict:
    from app.db.models import KnowledgeGap
    from app.db.session import SessionLocal
    from app.index.vector_store import EXPERIENCES, get_vector_store
    from app.injection.worker import process_pending_tasks

    store = get_vector_store()
    stats = process_pending_tasks(session_factory=SessionLocal, vector_store=store)
    db = SessionLocal()
    try:
        gap = db.query(KnowledgeGap).filter(KnowledgeGap.id == gap_id).one()
        gap_info = {"status": gap.status, "resolved_by": gap.resolved_by}
    finally:
        db.close()

    vectors = store.collection_count(KB_ID, EXPERIENCES)
    print(f"[5] worker {stats}｜经验集合 {vectors} 条｜缺口 {gap_info}")
    return {"stats": stats, "experience_vectors": vectors, "gap": gap_info}


def step6_reask() -> dict:
    from app.rag.qa import get_engine

    result = get_engine().ask(KB_ID, QUESTION)
    sources = [c.get("source") for c in result["citations"]]
    print(f"[6] 重问 → {result['answer_status']}｜引用来源 {sources}")
    return {
        "answer_status": result["answer_status"],
        "sources": sources,
        "experience_ids": [c.get("experience_id") for c in result["citations"]
                           if c.get("source") == "experience"],
        "answer": result["answer"][:200],
    }


def step7_upload_v2() -> dict:
    from app.db.models import Document
    from app.db.session import SessionLocal
    from app.docupdate.handlers import run_post_ingest_handlers
    from app.index.vector_store import get_vector_store
    from app.ingest.loader import ingest_document

    path = ROOT / "data/corpus/v2" / V2_DOC
    doc_id = ingest_document(KB_ID, str(path), path.name)
    chunks = get_vector_store().add_document_chunks(KB_ID, doc_id)

    db = SessionLocal()
    try:
        stats = run_post_ingest_handlers(db, KB_ID, doc_id)
        pending = (
            db.query(Document).filter(Document.id == doc_id).one().version
        )
    finally:
        db.close()

    print(f"[7] 上传 v2（version={pending}，{chunks} chunk）→ 后处理 {stats}")
    return {"doc_version": pending, "chunks": chunks, "stats": stats}


def step8_pending(experience_id: str) -> dict:
    from app.db.models import Experience
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        exp = db.query(Experience).filter(Experience.id == experience_id).one()
        info = {
            "needs_review": exp.needs_review,
            "status": exp.status,
            "related_chunks": json.loads(exp.related_chunks or "[]"),
        }
    finally:
        db.close()
    print(f"[8] 经验待复核：needs_review={info['needs_review']}"
          f"｜依据片段 {len(info['related_chunks'])} 个")
    return info


def main() -> int:
    ensure_utf8_stdout()
    guard_not_dev_db()
    ensure_schema()

    evidence: dict = {}
    evidence["1_ingest"] = step1_ingest()
    if _PREPARE_ONLY:
        # 录屏用：只建库 + 入库，不进闭环。这样演示时才有「缺口 → 纠正」可演。
        print(f"\n准备完成（--prepare-only）：{RUN.relative_to(ROOT)}")
        print("接下来用同一组环境变量启动 API / Streamlit 即可录屏。")
        return 0

    evidence["2_ask"] = step2_ask_gap()
    evidence["3_candidate"] = step3_correct(
        evidence["2_ask"]["record_id"], evidence["2_ask"]["gap_id"]
    )
    exp_id = evidence["3_candidate"]["experience_id"]
    evidence["4_approve"] = step4_approve(exp_id)
    evidence["5_inject"] = step5_inject(exp_id, evidence["2_ask"]["gap_id"])
    evidence["6_reask"] = step6_reask()
    evidence["7_v2"] = step7_upload_v2()
    evidence["8_pending"] = step8_pending(exp_id)

    checks = {
        "gap_was_gap": evidence["2_ask"]["answer_status"] != "full",
        "candidate_created": bool(evidence["3_candidate"]["created"]),
        "approved": evidence["4_approve"]["status"] == "verified",
        "task_enqueued": evidence["4_approve"]["task_status_from_db"] == "pending",
        "injected": evidence["5_inject"]["stats"]["done"] == 1,
        "gap_resolved": evidence["5_inject"]["gap"]["status"] == "resolved",
        "reask_full": evidence["6_reask"]["answer_status"] == "full",
        "reask_cites_experience": "experience" in evidence["6_reask"]["sources"],
        "v2_changed_chunks": evidence["7_v2"]["stats"]["stale_check"].get(
            "changed_chunks", 0
        ) > 0,
        "experience_flagged": evidence["8_pending"]["needs_review"] == 1,
    }
    ok = all(checks.values())

    report = {"kb_id": KB_ID, "checks": checks, "evidence": evidence}
    out = ROOT / "experiments/results/m5_loop_d30.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n检查项：")
    for key, value in checks.items():
        print(f"  {'OK  ' if value else 'FAIL'} {key}")
    print(f"\nM5 闭环：{sum(checks.values())}/{len(checks)} "
          f"{'PASS' if ok else 'FAIL'}｜报告 {out.relative_to(ROOT)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())