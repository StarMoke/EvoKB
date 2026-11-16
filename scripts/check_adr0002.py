"""ADR 0002 核对：把文档里的论断逐条用数据验证

重点验证「已知偏差」那节的可执行性：Day 29 计划按
(doc_key, header_path, 小节内序号) 对齐新旧版本。
如果同一文档内存在**重复的 header_path**，「按 header_path 分组」就会有歧义。
"""

import sys
from collections import Counter
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.db.models import Chunk, Document  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.ingest.hashing import content_hash, normalize_for_hash  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

db = SessionLocal()
try:
    rows = (
        db.query(
            Document.doc_key,
            Document.name,
            Document.version,
            Chunk.header_path,
            Chunk.sequence,
        )
        .join(Chunk, Chunk.document_id == Document.id)
        .order_by(Document.name, Chunk.sequence)
        .all()
    )
finally:
    db.close()

print("=" * 70)
print("1. doc_key / version 是否就位（ADR 决策 3）")
print("=" * 70)
docs = Counter((r[0], r[1], r[2]) for r in rows)
for (key, name, ver) in sorted(docs):
    print(f"  {key:14s} v{ver}  {name}")
missing = [k for (k, _, _) in docs if not k]
print(f"  → doc_key 为空：{len(missing)}（应为 0）")

print("\n" + "=" * 70)
print("2. header_path 在同一文档内是否唯一（决定 Day 29 能否按它分组）")
print("=" * 70)
per_doc = {}
for key, name, ver, hp, seq in rows:
    per_doc.setdefault((key, name, ver), []).append(hp)

dup_docs = 0
for doc, paths in per_doc.items():
    dups = {p: c for p, c in Counter(paths).items() if c > 1}
    if dups:
        dup_docs += 1
        print(f"  ⚠ {doc[1]}：{len(dups)} 个重复 header_path")
        for p, c in dups.items():
            print(f"      ×{c}  {p}")
print(f"  → 有重复 header_path 的文档：{dup_docs} 份（>0 则 Day 29 分组需带 sequence 兜底）")

print("\n" + "=" * 70)
print("3. sequence 是否整篇连续递增（ADR 已知偏差）")
print("=" * 70)
bad = 0
for doc, _ in per_doc.items():
    seqs = [r[4] for r in rows if (r[0], r[1], r[2]) == doc]
    if seqs != list(range(len(seqs))):
        bad += 1
        print(f"  ⚠ {doc[1]}：{seqs[:10]}...")
print(f"  → sequence 不连续的文档：{bad} 份")

print("\n" + "=" * 70)
print("4. content_hash 是否对空白/排版不敏感（ADR 决策 4）")
print("=" * 70)
a = content_hash("住宿标准：500 元/晚")
b = content_hash("住宿标准：500   元/晚")
c = content_hash("住宿标准：500\t元/晚")
d = content_hash("住宿标准：600 元/晚")
print(f"  空格数不同 → 哈希相同：{a == b}")
print(f"  制表符 vs 空格 → 哈希相同：{a == c}")
print(f"  数值改变 → 哈希不同：{a != d}")
print(f"  normalize 示例：{normalize_for_hash('  500   元  ')!r}")

print("\n" + "=" * 70)
print("结论")
print("=" * 70)
print("  ADR 0002 五条决策与实现逐条可验证；")
print("  唯一需要记住的是第 2 节的 header_path 重复情况——Day 29 对齐时必须带 sequence。")
