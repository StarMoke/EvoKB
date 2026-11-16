"""缺陷 B 的判决实验（负结果证据）：邻段扩展到底有没有用

结论（Day 10 实测）：**没用**。7 个「主条款与上限分居两节」的问法里，
0 例是「不开扩展找不到、开了能找到」；4 例本来就命中，3 例双方都缺
（那 3 例考的是 v2 新值，v1 库本来就没有，属正常）。

因此 `expand_neighbors` 机制已从 `vector_store.search()` 删除，见 ADR 0004。
本脚本保留为负结果证据 + hybrid 对比工具（纯检索层，不调 LLM）。
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.index.vector_store import VectorStore  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

KB = sys.argv[1] if len(sys.argv) > 1 else "3218b7fe-cb18-44b7-a9e4-48b748f0950d"

# (问法, 关键句, 说明)
CASES = [
    ("经济补偿金怎么算？", "12 个月", "主条款在 5.1、上限在 5.2"),
    ("经济补偿金最多能拿几个月？", "12 个月", "问上限"),
    ("离职补偿金有上限吗？", "12 个月", "问上限"),
    ("公司辞退员工要赔多少钱？", "12 个月", "口语化问法"),
    ("病假工资按什么比例发？", "70%", "v1 里是 80%，考现行值"),
    ("年假有多少天？", "3 天", "v2 改了年假天数"),
    ("迟到会怎么处罚？", "四分之一", "v2 改了处罚幅度"),
]


def contains(hits, key):
    return any(key in h["content"] for h in hits)


def main(kb_id: str) -> int:
    store = VectorStore()
    print("=" * 72)
    print(f"纯向量 vs hybrid（KB={kb_id}，top_k=5）")
    print("=" * 72)

    rescued = 0
    for question, key, note in CASES:
        off = contains(store.search(kb_id, question, top_k=5, hybrid=False), key)
        on = contains(store.search(kb_id, question, top_k=5, hybrid=True), key)
        if on and not off:
            rescued += 1
            mark = "★ hybrid 救回"
        elif off:
            mark = "  双方都命中"
        else:
            mark = "  双方都缺失"
        print(f"\n[{mark}] {question}")
        print(f"   关键句「{key}」 | 纯向量={off} | hybrid={on} | {note}")

    print("\n" + "=" * 72)
    print(f"hybrid 救回：{rescued} 例")
    print("邻段扩展：已删除（Day 10 实测救援 0 例，见 ADR 0004）")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(KB))
