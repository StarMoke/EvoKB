#!/usr/bin/env python3
"""Day 13 验收：20 个问题按固定顺序跑图 1 → GET /api/gaps → 与 gold 8 簇逐一对齐。

复用 Day 12 的 dedup_clusters.jsonl（20 问题 / gold 8 簇），同口径验收：
- 簇数 = gold 簇数
- 每个簇的 count = gold 里该簇的问题数
- 代表问题 = gold 里最早出现的那条

判重用「黄金判重」（按 gold 簇返回 same / 不同），**不调真实 LLM**：
LLM 判重效果 Day 12 已经用真实调用验证过（40 对 F1=0.974、20 簇 F1=1.0），
本脚本要验的是「图 1 写入 → GET /api/gaps 聚合」这条链路，用黄金判重能避开
LLM 余额 / 网络波动，专注测 API 层。

用独立临时库 + TestClient（走真实 HTTP 层），不碰开发库 / 实验库。

用法: uv run python scripts/check_gaps_api.py
"""

import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="evokb-gapsapi-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'gaps.db').as_posix()}"
os.environ["CHROMA_PATH"] = (_TMP / "chroma").as_posix()
os.environ["UPLOAD_DIR"] = (_TMP / "uploads").as_posix()
os.environ["LLM_CACHE_PATH"] = (_TMP / "llm_cache.db").as_posix()
os.environ["PRELOAD_MODELS"] = "false"  # TestClient 触发 lifespan，别加载嵌入模型

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from fastapi.testclient import TestClient  # noqa: E402

from app.db.models import Base  # noqa: E402
from app.db.session import engine  # noqa: E402
from app.gaps import cluster as cluster_module  # noqa: E402
from app.gaps.cluster import SameQuestion  # noqa: E402
from app.gaps.detect import normalize_question  # noqa: E402
from app.graphs.gap_graph import run_gap_graph  # noqa: E402
from app.llm.client import get_embeddings  # noqa: E402
from app.main import app  # noqa: E402

CLUSTERS = _PROJECT_ROOT / "data" / "questions" / "dedup_clusters.jsonl"


def load_items() -> list[dict]:
    lines = CLUSTERS.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def main() -> int:
    items = load_items()
    gold = {}
    for item in items:
        gold.setdefault(item["cluster"], []).append(item["question"])
    print(f"载入 {len(items)} 个问题，gold {len(gold)} 个簇")
    print(f"独立临时库：{_TMP}")

    # 黄金判重：按 gold 簇判断两个问题是否同簇（不调真实 LLM）
    norm_to_cluster = {normalize_question(i["question"]): i["cluster"] for i in items}

    def golden_judge(a, b, llm):
        ca = norm_to_cluster.get(normalize_question(a))
        cb = norm_to_cluster.get(normalize_question(b))
        return SameQuestion(same=(ca is not None and ca == cb), reason="gold")

    cluster_module.judge_same_question = golden_judge

    Base.metadata.create_all(engine)
    kb_id = str(uuid.uuid4())
    embeddings = get_embeddings()

    # 固定到达顺序跑图 1（判重用黄金判重，不调 LLM）
    for item in items:
        run_gap_graph(
            qa_record_id=str(uuid.uuid4()),
            kb_id=kb_id,
            question=item["question"],
            answer_status="none",
            embeddings=embeddings,
            llm=object(),  # 假 LLM：golden_judge 不用它，避免真实调用
        )

    # 走 HTTP 层取缺口列表
    resp = TestClient(app).get("/api/gaps", params={"kb_id": kb_id})
    assert resp.status_code == 200, resp.text
    body = resp.json()

    actual = {
        normalize_question(cluster["representative_question"]): cluster["count"]
        for cluster in body["items"]
    }

    print(f"\nGET /api/gaps 返回 {body['total']} 个簇：")
    ok = True
    if body["total"] != len(gold):
        print(f"✗ 簇数不符：实际 {body['total']}，gold {len(gold)}")
        ok = False

    # 对齐：每个 gold 簇的代表问题（最早那条，规范化后）应出现在返回里，且 count 一致
    for cid, questions in gold.items():
        rep = normalize_question(questions[0])
        count = actual.get(rep)
        expect = len(questions)
        mark = "✓" if count == expect else "✗"
        if count != expect:
            ok = False
        print(f"  [{mark}] {cid} 代表「{rep[:20]}」 count={count}（gold {expect}）")

    # 反向：返回里不该有 gold 之外的簇
    extra = set(actual) - {normalize_question(qs[0]) for qs in gold.values()}
    if extra:
        print(f"✗ 返回里有 gold 之外的簇：{extra}")
        ok = False

    print("\n" + ("✓ 验收通过" if ok else "✗ 验收未通过"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
