#!/usr/bin/env python3
"""Day 18 验收：审核链路端到端（不调真实 LLM，可放进 CI）。

做法：
1. 独立临时库
2. 用 `POST /api/experiences` 先建 8 条候选（全部建完再开始审核 ——
   否则后面的创建会拿已 verified 的经验去比对，触发嵌入模型加载）
3. 通过 5 条、驳回 3 条
4. 断言：
   - `status_changes` 恰好 8 行（创建不写日志，Day 16 约定）
   - 5 行 to_status=verified、3 行 rejected
   - 每行 operator 都是我们传的那个
   - 5 条 verified 的 verified_by 对得上、verified_at 非空
   - 3 条 rejected 的 reject_reason 非空
   - Day 15 的 fetch_verified 能取到刚通过的那 5 条（第一次真正有 verified 数据）
5. 再验一次 409：「对已通过的再点通过」必须是 409，不是 400

用法: uv run python scripts/check_review.py
"""

import os
import sys
import tempfile
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="evokb-review-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'review.db').as_posix()}"
os.environ["CHROMA_PATH"] = (_TMP / "chroma").as_posix()
os.environ["UPLOAD_DIR"] = (_TMP / "uploads").as_posix()
os.environ["LLM_CACHE_PATH"] = (_TMP / "llm_cache.db").as_posix()
os.environ["PRELOAD_MODELS"] = "false"

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from fastapi.testclient import TestClient  # noqa: E402

from app.db.models import Base, StatusChange  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.experiences.compare import fetch_verified  # noqa: E402
from app.main import app  # noqa: E402

OPERATOR = "reviewer-alice"
KB_ID = "kb-review"

# 5 条通过 / 3 条驳回
PLAN = [
    ("住宿标准（一线城市员工级）", "600 元/晚", "approve"),
    ("远程办公补贴", "每天 30 元，每月上限 240 元", "approve"),
    ("周末加班倍数", "基本时薪 × 2.0", "approve"),
    ("实习补贴（本科日常）", "150 元/天", "approve"),
    ("期权归属", "4 年，每年 25%", "approve"),
    ("差旅审批权限", "5000–20000 元由部门经理审批", "reject"),
    ("加班调休期限", "6 个月内安排", "reject"),
    ("远程额度（团队负责人）", "每周 3 天", "reject"),
]


def main() -> int:
    print("=" * 72)
    print("Day 18 验收：审核链路（5 通过 / 3 驳回）")
    print("=" * 72)
    print(f"独立临时库：{_TMP}")

    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        from app.db.models import KnowledgeBase

        db.add(KnowledgeBase(id=KB_ID, name="Day18 审核验收"))
        db.commit()
    finally:
        db.close()

    client = TestClient(app)
    problems = []

    # ---- 1. 建 8 条候选（全部建完再审）----
    created = []
    for title, content, action in PLAN:
        resp = client.post("/api/experiences", json={
            "kb_id": KB_ID, "title": title, "content": content,
            "scope": "全员", "submitted_by": "drafter-bob",
        })
        if resp.status_code != 200:
            problems.append(f"创建「{title}」失败：{resp.status_code} {resp.text[:120]}")
            continue
        created.append((resp.json()["experience_id"], action, title))
    print(f"\n[1] 创建候选 {len(created)}/8")

    # ---- 2. 审核 ----
    for exp_id, action, title in created:
        if action == "approve":
            resp = client.post(f"/api/experiences/{exp_id}/approve",
                               json={"operator": OPERATOR})
        else:
            resp = client.post(f"/api/experiences/{exp_id}/reject",
                               json={"operator": OPERATOR, "reason": f"「{title}」证据不足"})
        if resp.status_code != 200:
            problems.append(f"审核「{title}」失败：{resp.status_code} {resp.text[:120]}")
    print("[2] 审核完成：5 通过 / 3 驳回")

    # ---- 3. 断言 status_changes ----
    db = SessionLocal()
    try:
        changes = db.query(StatusChange).all()
        verified = [c for c in changes if c.to_status == "verified"]
        rejected = [c for c in changes if c.to_status == "rejected"]
        operators = {c.operator for c in changes}
        triggers = {c.to_status: c.trigger for c in changes}

        from app.db.models import Experience

        approved_rows = (
            db.query(Experience).filter(Experience.status == "verified").all()
        )
        rejected_rows = (
            db.query(Experience).filter(Experience.status == "rejected").all()
        )
    finally:
        db.close()

    print("\n[3] status_changes")
    print(f"    总行数   : {len(changes)}（期望 8）")
    print(f"    verified : {len(verified)}（期望 5）")
    print(f"    rejected : {len(rejected)}（期望 3）")
    print(f"    operators: {operators}")
    print(f"    triggers : {triggers}")

    if len(changes) != 8:
        problems.append(f"status_changes 应为 8 行，实际 {len(changes)}")
    if len(verified) != 5:
        problems.append(f"verified 迁移应为 5 条，实际 {len(verified)}")
    if len(rejected) != 3:
        problems.append(f"rejected 迁移应为 3 条，实际 {len(rejected)}")
    if operators != {OPERATOR}:
        problems.append(f"operator 应全为 {OPERATOR}，实际 {operators}")
    if triggers.get("verified") != "manual_review":
        problems.append(f"通过应记 manual_review，实际 {triggers.get('verified')}")
    if triggers.get("rejected") != "reject":
        problems.append(f"驳回应记 reject，实际 {triggers.get('rejected')}")

    # ---- 4. 行上的附带字段 ----
    bad_verified = [
        r.id for r in approved_rows
        if r.verified_by != OPERATOR or not r.verified_at
    ]
    bad_rejected = [r.id for r in rejected_rows if not (r.reject_reason or "").strip()]
    if bad_verified:
        problems.append(f"这些 verified 行的 verified_by/verified_at 不对：{bad_verified}")
    if bad_rejected:
        problems.append(f"这些 rejected 行缺少 reject_reason：{bad_rejected}")
    print(f"\n[4] verified_by/verified_at 齐备：{not bad_verified}；"
          f"reject_reason 非空：{not bad_rejected}")

    # ---- 5. Day 15 的比对能否取到新通过的经验 ----
    picked = fetch_verified(SessionLocal, KB_ID)
    print(f"[5] fetch_verified 取到 {len(picked)} 条（期望 5）")
    if len(picked) != 5:
        problems.append(f"fetch_verified 应取到 5 条 verified，实际 {len(picked)}")

    # ---- 6. 重复通过必须 409 ----
    first_id = created[0][0]
    again = client.post(f"/api/experiences/{first_id}/approve",
                        json={"operator": OPERATOR})
    print(f"[6] 重复通过 → {again.status_code}（期望 409）")
    if again.status_code != 409:
        problems.append(f"重复通过应返回 409，实际 {again.status_code} {again.text[:120]}")

    # ---- 7. 空 operator / 空驳回原因 ----
    draft = client.post("/api/experiences", json={
        "kb_id": KB_ID, "title": "临时", "content": "临时内容",
    }).json()["experience_id"]
    empty_op = client.post(f"/api/experiences/{draft}/approve", json={"operator": "  "})
    empty_reason = client.post(f"/api/experiences/{draft}/reject",
                               json={"operator": OPERATOR, "reason": " "})
    print(f"[7] 空 operator → {empty_op.status_code}（期望 400）；"
          f"空驳回原因 → {empty_reason.status_code}（期望 400）")
    if empty_op.status_code != 400:
        problems.append("空 operator 应返回 400")
    if empty_reason.status_code != 400:
        problems.append("空驳回原因应返回 400")

    print("\n" + "=" * 72)
    if problems:
        print("✗ 验收未通过：")
        for item in problems:
            print(f"  · {item}")
        return 1
    print("✓ 验收通过：5 通过 + 3 驳回 = 8 条日志，operator/附带字段/409 全部正确")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
