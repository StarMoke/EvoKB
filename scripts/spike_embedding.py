#!/usr/bin/env python3
"""Spike：本地嵌入模型的维度、归一化与相似度量级（Day 12 缺口聚类阈值要参考）

要回答的问题：
  1. 向量维度多少？是否已归一化（Chroma 余弦距离 / 点积的前提）？
  2. 「同义问法」和「相近但不同的问题」的相似度大概落在哪？
     —— Day 12 计划在 0.75–0.95 之间扫聚类阈值 τ，要先确认这个范围对 bge-small-zh 合不合理
  只记录量级，不下结论：真正的 τ 要用 40 对标注数据在 Day 12 调。

用法: python scripts/spike_embedding.py
"""

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")  # 本机连不上 HuggingFace，走本地缓存

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.llm.client import get_embeddings  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# (问题 A, 问题 B, 类型)
PAIRS = [
    ("员工迟到 10 分钟会扣多少工资？", "迟到十分钟会不会被扣钱？", "同义"),
    ("一线城市住宿标准是多少？", "北上广深出差住一晚能报多少钱？", "同义"),
    ("年假有几天？", "公司每年给多少天带薪年假？", "同义"),
    ("密码多久要换一次？", "账号密码的更换周期是多久？", "同义"),
    ("出差报销期限是多久？", "出差回来后多久内必须报销？", "同义"),
    ("迟到会怎么处理？", "早退会怎么处理？", "相近但不同"),
    ("一线城市住宿标准是多少？", "一线城市餐饮补贴是多少？", "相近但不同"),
    ("员工级年假有几天？", "员工级病假有几天？", "相近但不同"),
    ("试用期是多久？", "实习期是多久？", "相近但不同"),
    ("迟到 10 分钟会扣多少工资？", "公司年会在哪里举办？", "无关"),
    ("密码多久要换一次？", "采购金额多少需要总经理审批？", "无关"),
]


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb)


def main():
    start = time.perf_counter()
    emb = get_embeddings()
    load_s = time.perf_counter() - start
    texts = sorted({t for a, b, _ in PAIRS for t in (a, b)})
    start = time.perf_counter()
    vecs = dict(zip(texts, emb.embed_documents(texts)))
    embed_s = time.perf_counter() - start

    dim = len(next(iter(vecs.values())))
    norms = [sum(x * x for x in v) ** 0.5 for v in vecs.values()]
    print(f"模型 {settings.embedding_model} | 加载 {load_s:.1f}s"
          f" | {len(texts)} 条文本 {embed_s:.2f}s")
    print(f"向量维度 = {dim}")
    print(f"向量范数 min={min(norms):.4f} max={max(norms):.4f}（≈1 表示已归一化）")

    by_type = {}
    print("\n相似度（余弦）：")
    for a, b, kind in PAIRS:
        s = cosine(vecs[a], vecs[b])
        by_type.setdefault(kind, []).append(s)
        print(f"  [{kind:<5}] {s:.3f}  {a}  ↔  {b}")

    print("\n各类型范围：")
    for kind, ss in by_type.items():
        print(f"  {kind:<6} min={min(ss):.3f}  max={max(ss):.3f}  平均={sum(ss) / len(ss):.3f}")

    same_min = min(by_type["同义"])
    diff_max = max(by_type["相近但不同"])
    print("\n" + "=" * 70)
    print(f"同义最低 {same_min:.3f} vs 相近但不同最高 {diff_max:.3f}"
          f" → {'有间隔，可用阈值切分' if same_min > diff_max else '重叠，纯向量阈值切不干净'}")
    print("（仅记录量级；Day 12 的 τ 要用 40 对标注问题对调，不能凭这 11 对定）")


if __name__ == "__main__":
    main()
