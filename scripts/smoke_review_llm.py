#!/usr/bin/env python3
r"""Day 20 冒烟：用**真实 LLM + 真实嵌入**验证「审核通过后，下一次比对能认出冲突/更新/新增」。

为什么单独写这个：Day 15 的比对之前一直拿不到 verified 经验（回灌是 Day 26），
Run 之前线上永远是 new。Day 18 之后第一次有真实 verified 数据，这条链路必须真跑一遍。

链路（全部走真实 HTTP 接口）：
    A 500 元/晚  → approve（成为 verified）
    B 600 元/晚  → 期望 conflict，target = A
    C 500 元/晚 + 发票要求 → 期望 update，target = A
    D 本科实习 150 元/天 → approve（成为 verified）
    E 硕士实习 200 元/天 → 期望 **new**（适用对象不同，不是冲突）

用例 E 是关键：只比 content 会判成 conflict，靠 scope 才能判成 new。

需要 DeepSeek 有余额、且能加载本地嵌入模型（约 40 秒）。余额不足 (402) 会直接报错退出，
不要改脚本去绕。

用法: uv run python scripts/smoke_review_llm.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="evokb-smoke-llm-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'smoke.db').as_posix()}"
os.environ["CHROMA_PATH"] = (_TMP / "chroma").as_posix()
os.environ["UPLOAD_DIR"] = (_TMP / "uploads").as_posix()
os.environ["LLM_CACHE_PATH"] = (_TMP / "llm_cache.db").as_posix()
os.environ["PRELOAD_MODELS"] = "false"

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from fastapi.testclient import TestClient  # noqa: E402

from app.db.models import Base, Experience, KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

KB_ID = "kb-smoke"
OPERATOR = "smoke-reviewer"


def create(client, title, content, scope):
    resp = client.post("/api/experiences", json={
        "kb_id": KB_ID, "title": title, "content": content,
        "scope": scope, "submitted_by": "smoke-drafter",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["experience_id"]


def approve(client, experience_id):
    resp = client.post(f"/api/experiences/{experience_id}/approve",
                       json={"operator": OPERATOR})
    assert resp.status_code == 200, resp.text
    return resp.json()


def detail(client, experience_id):
    resp = client.get(f"/api/experiences/{experience_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def main() -> int:
    print("=" * 74)
    print("Day 20 冒烟：审核通过 → 下一次比对能认出 conflict / update / new")
    print("=" * 74)
    print(f"独立临时库：{_TMP}")

    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        db.add(KnowledgeBase(id=KB_ID, name="Day20 冒烟"))
        db.commit()
    finally:
        db.close()

    client = TestClient(app)
    problems = []

    def check(label, actual, expected, extra=""):
        ok = actual == expected
        print(f"[{'PASS' if ok else 'FAIL'}] {label}: {actual}"
              f"{'' if ok else f'（期望 {expected}）'}{extra}")
        if not ok:
            problems.append(label)
        return ok

    # ---- 基线经验 ----
    a_id = create(client, "一线城市员工级住宿标准", "500 元/晚", "一线城市员工级")
    a_rel = detail(client, a_id)["relation"]
    check("A 首次创建（库里无 verified）", a_rel, "new")
    approve(client, a_id)
    print("     A 已通过 → verified")

    # ---- 冲突：同一事项，数值不同 ----
    b_id = create(client, "一线城市员工级住宿标准", "600 元/晚", "一线城市员工级")
    b = detail(client, b_id)
    check("B 600 vs A 500 → relation", b["relation"], "conflict",
          f"（similarity={b['compare']['similarity']}）")
    check("B 的 target 指向 A", b["target_experience"]["experience_id"], a_id)
    check("B 的比对结果里含 conflict", b["compare"]["has_conflict"], True)

    # ---- 更新：同一事项，补充信息 ----
    c_id = create(client, "一线城市员工级住宿标准",
                  "500 元/晚，须提供正规发票", "一线城市员工级")
    c = detail(client, c_id)
    check("C 500+发票 → relation", c["relation"], "update",
          f"（similarity={c['compare']['similarity']}）")
    check("C 的 target 指向 A", c["target_experience"]["experience_id"], a_id)

    # ---- 新增：适用对象不同（只比 content 会误判成冲突）----
    d_id = create(client, "日常实习补贴", "150 元/天", "本科在读实习生")
    approve(client, d_id)
    print("     D 已通过 → verified")

    e_id = create(client, "日常实习补贴", "200 元/天", "硕士在读实习生")
    e = detail(client, e_id)
    check("E 硕士 200 vs D 本科 150 → relation", e["relation"], "new",
          f"（similarity={e['compare']['similarity']}）")

    # ---- 落库检查：relation 与 target 进了列，不只进了 evidence ----
    db = SessionLocal()
    try:
        rows = {
            r.id: r
            for r in db.query(Experience).filter(Experience.kb_id == KB_ID).all()
        }
    finally:
        db.close()

    check("B 列上的 relation", rows[b_id].relation, "conflict")
    check("B 列上的 target_experience_id", rows[b_id].target_experience_id, a_id)
    check("E 列上的 target_experience_id（new 不该指向旧经验）",
          rows[e_id].target_experience_id, None)

    evidence = json.loads(rows[b_id].evidence)
    check("B 的 evidence.compare 有 matches", bool(evidence["compare"]["matches"]), True)

    print("\n" + "=" * 74)
    if problems:
        print("✗ 冒烟未通过：")
        for item in problems:
            print(f"  · {item}")
        if any("402" in str(item) for item in problems):
            print("  提示：可能是 DeepSeek 余额不足，先充值再重跑。")
        return 1
    print("✓ 冒烟通过：conflict / update / new 三种关系都能用真实模型认出来")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
