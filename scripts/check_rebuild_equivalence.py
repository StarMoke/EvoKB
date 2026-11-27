"""Day 30：「SQLite 是唯一事实源」验证（独立库，绝不碰 dev 库）。

流程：建独立库 → 入库 9 份 v1 → 5 题基线 → rebuild_index → 同样 5 题 → 对比。

对比口径（devlog §2.3）：
- citations 的 chunk_id 列表 **必须完全一致**
- answer_status **必须完全一致**
- confidence 允许 ±1
- answer 文本允许不同（LLM 生成有随机性）

用法：
    $env:HF_HUB_OFFLINE="1"; $env:TRANSFORMERS_OFFLINE="1"
    uv run python scripts/check_rebuild_equivalence.py
    uv run python scripts/check_rebuild_equivalence.py --with-experience   # 顺带验经验重灌
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "experiments/runs/day30_rebuild"
sys.path.insert(0, str(ROOT))          # 让 `import app.*` 能工作（脚本在 scripts/ 下）

# ⚠️ 必须在 import app.* 之前设置：配置与单例都在导入时定型。
# 晚一步设，get_engine()/get_vector_store() 就会固定到 dev 库。
shutil.rmtree(RUN, ignore_errors=True)
RUN.mkdir(parents=True, exist_ok=True)
os.environ["DATABASE_URL"] = f"sqlite:///{(RUN / 'day30.db').as_posix()}"
os.environ["CHROMA_PATH"] = (RUN / "chroma").as_posix()
os.environ["UPLOAD_DIR"] = (RUN / "uploads").as_posix()
os.environ["LLM_CACHE_PATH"] = (RUN / "llm_cache.db").as_posix()
os.environ.setdefault("PRELOAD_MODELS", "false")

from app.utils.console import ensure_utf8_stdout  # noqa: E402

KB_ID = "kb-day30"

# A=可答 / G=缺口（应拒答）/ O=过时（v1 是旧值，v2 才是新值）
QUESTIONS = [
    ("A", "一线城市员工住宿标准是多少？"),
    ("A", "差旅费要报销 8000 元，审批走哪一级？"),
    ("A", "报销单据要在多久内提交？"),
    ("G", "公司年会在哪里举办？"),
    ("O", "年假有几天？"),
]


def guard_not_dev_db() -> None:
    """双保险：确认环境变量真的指向临时库，否则直接退出。"""
    from app.config import settings

    tmp = RUN.as_posix()
    assert tmp in settings.database_url, f"数据库没指向临时目录：{settings.database_url}"
    assert settings.chroma_path.startswith(tmp), "向量库没指向临时目录"
    real = (ROOT / "evokb.db").as_posix()
    assert real not in settings.database_url, "拒绝在 dev 库上跑"


def ensure_schema() -> None:
    """用 alembic 建表（与真实库一致的迁移路径）。"""
    subprocess.run(
        ["uv", "run", "alembic", "upgrade", "head"],
        cwd=ROOT, check=True, env=os.environ.copy(),
    )


def ingest_corpus() -> int:
    from app.db.models import KnowledgeBase
    from app.db.session import SessionLocal
    from app.index.vector_store import get_vector_store
    from app.ingest.loader import ingest_document

    db = SessionLocal()
    db.add(KnowledgeBase(id=KB_ID, name="Day30 重建验证"))
    db.commit()
    db.close()

    store = get_vector_store()
    total = 0
    files = sorted((ROOT / "data/corpus/ingest").glob("*.md"))
    for path in files:
        doc_id = ingest_document(KB_ID, str(path), path.name)
        total += store.add_document_chunks(KB_ID, doc_id)
    print(f"入库：{len(files)} 份文档 / {total} 个 chunk")
    return total


def add_one_experience() -> None:
    """注入一条 verified 经验（含 related_chunks），用于验证「重建不丢经验」。"""
    from app.db.models import Experience
    from app.db.session import SessionLocal
    from app.index.vector_store import get_vector_store
    from app.injection.worker import _experience_payload

    db = SessionLocal()
    exp = Experience(
        id="exp-day30", kb_id=KB_ID, title="一线城市员工级住宿标准（经验）",
        content="一线城市（北上广深）员工级住宿标准为 600 元/晚。",
        source="correction", status="verified", scope="一线城市员工级",
        verified_by="day30-check", verified_at="2026-12-03T00:00:00+00:00",
        needs_review=0, related_chunks="[]",
    )
    db.add(exp)
    db.commit()
    payload = _experience_payload(exp)
    db.close()
    get_vector_store().upsert_experiences(KB_ID, [payload])
    print("注入 1 条 verified 经验（exp-day30）")


def ask_all() -> list:
    from app.rag.qa import get_engine

    engine = get_engine()
    out = []
    for kind, question in QUESTIONS:
        result = engine.ask(KB_ID, question)
        out.append({
            "kind": kind,
            "question": question,
            "answer_status": result["answer_status"],
            "confidence": result["confidence"],
            "chunk_ids": [c["chunk_id"] for c in result["citations"]],
            "sources": [c.get("source") for c in result["citations"]],
            "answer": result["answer"][:120],
        })
    return out


def compare(before: list, after: list) -> list:
    rows = []
    for b, a in zip(before, after):
        same_chunks = b["chunk_ids"] == a["chunk_ids"]
        same_status = b["answer_status"] == a["answer_status"]
        conf_diff = abs(b["confidence"] - a["confidence"])
        rows.append({
            "kind": b["kind"],
            "question": b["question"],
            "chunks_same": same_chunks,
            "status_before": b["answer_status"],
            "status_after": a["answer_status"],
            "conf_before": b["confidence"],
            "conf_after": a["confidence"],
            "conf_diff": conf_diff,
            "ok": same_chunks and same_status and conf_diff <= 1,
        })
    return rows


def main() -> int:
    ensure_utf8_stdout()
    with_experience = "--with-experience" in sys.argv

    guard_not_dev_db()
    ensure_schema()
    ingest_corpus()
    if with_experience:
        add_one_experience()

    from app.index.vector_store import EXPERIENCES, get_vector_store

    store = get_vector_store()
    kb = KB_ID
    before_check = store.consistency_check(kb, verbose=True)
    exp_before = store.collection_count(kb, EXPERIENCES)
    before = ask_all()

    print("\n--- 重建索引（清空 Chroma → 从 SQLite 重灌 chunk + verified 经验）---")
    rebuilt = store.rebuild_index(kb)
    after_check = store.consistency_check(kb, verbose=True)
    exp_after = store.collection_count(kb, EXPERIENCES)
    after = ask_all()

    rows = compare(before, after)
    print("\n题目对比：")
    print(f"{'类型':<4}{'chunk 一致':<12}{'状态 前→后':<18}{'conf 前→后':<18}{'结论'}")
    for r in rows:
        print(
            f"{r['kind']:<4}{str(r['chunks_same']):<12}"
            f"{r['status_before']}→{r['status_after']:<12}"
            f"{r['conf_before']}→{r['conf_after']:<12}"
            f"{'OK' if r['ok'] else 'FAIL'}"
        )

    checks = {
        "before_consistent": before_check["ok"],
        "after_consistent": after_check["ok"],
        "rebuilt_equals_active": rebuilt == before_check["sqlite"],
        "experiences_before": exp_before,
        "experiences_after": exp_after,
        "experiences_preserved": exp_after == exp_before,
        "rows_ok": all(r["ok"] for r in rows),
    }
    ok = all([
        checks["before_consistent"], checks["after_consistent"],
        checks["rebuilt_equals_active"], checks["experiences_preserved"],
        checks["rows_ok"],
    ])

    report = {
        "run_dir": str(RUN.relative_to(ROOT)),
        "with_experience": with_experience,
        "ingested": {"files": 9, "chunks": before_check["sqlite"]},
        "checks": checks,
        "rows": rows,
        "before": before,
        "after": after,
    }
    out = ROOT / "experiments/results/rebuild_equivalence_d30.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n一致性：重建前 {before_check} / 重建后 {after_check}")
    print(f"经验条数：重建前 {exp_before} → 重建后 {exp_after}")
    print(f"{'PASS' if ok else 'FAIL'}：{sum(r['ok'] for r in rows)}/{len(rows)} 题一致")
    print(f"报告：{out.relative_to(ROOT)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
