#!/usr/bin/env python3
"""Day 11 验收：跑学习集 15 道缺口题 → knowledge_gaps 新增 15 条，reason 全 none。

- 用独立临时库（不碰开发库 / 实验库），验收完不留下数据
- 再单独验证精确匹配去重：同一道题问两次 = 1 簇 2 行

用法: uv run python scripts/check_gaps.py
"""

import json
import os
import sys
import tempfile
import uuid
from collections import Counter
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# 必须在 import app.* 之前设置独立环境（app.config 在导入时读配置）
_TMP = Path(tempfile.mkdtemp(prefix="evokb-gapcheck-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'gap.db').as_posix()}"
os.environ["CHROMA_PATH"] = (_TMP / "chroma").as_posix()
os.environ["UPLOAD_DIR"] = (_TMP / "uploads").as_posix()
os.environ["LLM_CACHE_PATH"] = (_TMP / "llm_cache.db").as_posix()

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.db.models import Base, KnowledgeBase, KnowledgeGap  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.index.vector_store import get_vector_store  # noqa: E402
from app.ingest.loader import ingest_document  # noqa: E402
from app.rag.qa import get_engine  # noqa: E402

CORPUS = _PROJECT_ROOT / "data" / "corpus" / "ingest"
QUESTIONS = _PROJECT_ROOT / "data" / "questions" / "learn.jsonl"


def load_gap_questions() -> list[dict]:
    out = []
    for line in QUESTIONS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        q = json.loads(line)
        if q["type"] == "gap":
            out.append(q)
    return out


def main() -> int:
    print("=" * 66)
    print("Day 11 验收：缺口记录（图 1）")
    print("=" * 66)
    print(f"独立临时库：{_TMP}")

    # 1. 建表（干净库，create_all 与 models 一致；无历史数据，无需跑迁移）
    Base.metadata.create_all(engine)
    print("[1] 建表完成")

    # 2. 入库语料（用共享单例 store，嵌入模型只加载一次）
    db = SessionLocal()
    try:
        kb = KnowledgeBase(id=str(uuid.uuid4()), name="Day11 gap 验收", description="验收用")
        db.add(kb)
        db.commit()
        kb_id = kb.id
    finally:
        db.close()

    store = get_vector_store()
    store.ensure_collections(kb_id)
    files = sorted(CORPUS.glob("*.md"))
    total = 0
    for md_file in files:
        doc_id = ingest_document(kb_id, str(md_file), md_file.name)
        total += store.add_document_chunks(kb_id, doc_id)
    print(f"[2] 入库完成：{len(files)} 份文档 / {total} chunks")

    # 3. 跑 15 道缺口题（自动触发图 1 写 knowledge_gaps）
    gaps = load_gap_questions()
    assert len(gaps) == 15, f"learn 集 gap 题应为 15，实际 {len(gaps)}"
    engine_obj = get_engine()
    for i, q in enumerate(gaps, 1):
        res = engine_obj.ask(kb_id, q["question"], top_k=5)
        print(f"[{i:>2}/{len(gaps)}] status={res['answer_status']:<7} "
              f"conf={res['confidence']:>3}  {q['qid']} {q['question'][:26]}")

    # 4. 主验收：15 行、reason 全 none、15 个簇
    db = SessionLocal()
    try:
        rows = db.query(KnowledgeGap).all()
    finally:
        db.close()
    reasons = [r.reason for r in rows]
    clusters = {r.cluster_id for r in rows}
    print(f"\n[主验收] knowledge_gaps 行数={len(rows)}  簇数={len(clusters)}")
    print(f"  reason 分布：none={reasons.count('none')} partial={reasons.count('partial')}")

    ok = True
    if len(rows) != 15:
        print("✗ 行数应为 15")
        ok = False
    if any(r != "none" for r in reasons):
        print("✗ reason 应全部为 none")
        ok = False
    if len(clusters) != 15:
        print("✗ 15 道不同题应为 15 个簇")
        ok = False

    # 5. 去重验证：第一题再问一次 → 1 簇 2 行
    engine_obj.ask(kb_id, gaps[0]["question"], top_k=5)
    db = SessionLocal()
    try:
        rows2 = db.query(KnowledgeGap).all()
    finally:
        db.close()
    dup_clusters = [c for c, n in Counter(r.cluster_id for r in rows2).items() if n == 2]
    n_clusters2 = len({r.cluster_id for r in rows2})
    print(f"\n[去重验证] 同题再问一次 → 总行数={len(rows2)} 簇数={n_clusters2}")
    print(f"  出现 2 行的簇数={len(dup_clusters)}（应为 1）")
    if len(rows2) != 16 or len({r.cluster_id for r in rows2}) != 15 or len(dup_clusters) != 1:
        print("✗ 去重验证失败")
        ok = False

    print("\n" + ("✓ 验收通过" if ok else "✗ 验收未通过"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
