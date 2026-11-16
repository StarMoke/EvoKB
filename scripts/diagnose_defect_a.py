"""诊断：缺陷 A 到底是「召回不到」还是「排不进 top-5」

对同一问题分别看：
1. 纯向量 top-20 里有没有 §6.3
2. BM25（仅正文）排名里 §6.3 在第几
3. BM25（正文 + header_path + 文档名）排名里 §6.3 在第几
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.db.models import Chunk, Document  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.index.lexical import BM25  # noqa: E402
from app.index.vector_store import VectorStore  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

KB = sys.argv[1] if len(sys.argv) > 1 else "3218b7fe-cb18-44b7-a9e4-48b748f0950d"
Q = "差旅费要报销 8000 元，审批走哪一级？"
TARGET = "6.3"

store = VectorStore()

print("=" * 68)
print(f"问题：{Q}")
print("=" * 68)

# 1) 纯向量 top-20
collection = store.get_or_create_collection(KB, "documents")
emb = store.embeddings.embed_query(Q)
raw = collection.query(query_embeddings=[emb], n_results=20)
ids = raw["ids"][0]
metas = raw["metadatas"][0]

print("\n[1] 纯向量 top-20：")
vec_rank = None
for i, (cid, meta) in enumerate(zip(ids, metas), 1):
    hp = (meta or {}).get("header_path", "")
    mark = " ← 目标" if TARGET in hp else ""
    print(f"  {i:2d}. {hp}{mark}")
    if TARGET in hp and vec_rank is None:
        vec_rank = i
print(f"  → §6.3 向量排名：{vec_rank if vec_rank else '未进 top-20'}")

# 2) BM25 两种索引字段
db = SessionLocal()
try:
    rows = (
        db.query(Chunk, Document.name)
        .join(Document, Chunk.document_id == Document.id)
        .filter(Document.kb_id == KB)
        .all()
    )
finally:
    db.close()

def show_bm25(label, docs):
    bm25 = BM25().fit(docs)
    ranked = bm25.score(Q)
    rank = next((i for i, (cid, _) in enumerate(ranked, 1)
                 if any(r[0].id == cid and TARGET in (r[0].header_path or "") for r in rows)), None)
    print(f"\n[{label}] 命中 {len(ranked)} 个 chunk，§6.3 排名：{rank if rank else '未命中'}")
    for i, (cid, score) in enumerate(ranked[:5], 1):
        hp = next((r[0].header_path for r in rows if r[0].id == cid), "")
        print(f"  {i}. {score:6.2f}  {hp}")
    return rank

rank_body = show_bm25("[2] BM25 仅正文", [(c.id, c.content) for c, _ in rows])
rank_full = show_bm25(
    "[3] BM25 正文+header_path+文档名",
    [(c.id, f"{name} {c.header_path or ''} {c.content}") for c, name in rows],
)

print("\n" + "=" * 68)
print("结论")
print("=" * 68)
if vec_rank and vec_rank <= 5:
    print("  §6.3 在向量 top-5 内 → 与 Day 9 记录不符，需复查")
elif vec_rank:
    print(f"  §6.3 在向量 top-20 的第 {vec_rank} 名 → 是【排序问题】，混合检索/融合权重可救")
else:
    print("  §6.3 未进向量 top-20 → 是【表示问题】，需要从切分或查询改写下手")
print(f"  BM25 仅正文排名：{rank_body}；带 header_path+文档名：{rank_full}")
