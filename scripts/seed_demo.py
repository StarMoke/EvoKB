#!/usr/bin/env python3
"""给「审核台」手动走查造演示数据（写开发库，不调 LLM 不花额度）。

直接插库而不是调接口，是因为调接口会触发真实比对（LLM + 嵌入），
而这里只是要让页面上有各种形态的数据可看。

覆盖页面上的 4 个重点：
  1. relation=None（比对失败）→ 页面必须显示「待人工判断」
  2. pre_review_status=flag 与 block → 排序 + block 默认隐藏
  3. relation=conflict + target → 旧经验并排、标红提示
  4. rejected 记录 → 状态与驳回原因展示

用法:
  uv run python scripts/seed_demo.py          # 造数据
  uv run python scripts/seed_demo.py --clean  # 清理（删标题以 [演示] 开头的记录）
"""

import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

from app.db.models import Experience, KnowledgeBase  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402

TAG = "[演示]"


def _now(offset_seconds=0):
    from datetime import timedelta

    return (
        datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)
    ).isoformat()


def pick_kb(db) -> str:
    kb = db.query(KnowledgeBase).order_by(KnowledgeBase.created_at).first()
    if kb is None:
        kb = KnowledgeBase(id=str(uuid.uuid4()), name="演示库")
        db.add(kb)
        db.commit()
    return kb.id


def clean(db) -> int:
    rows = db.query(Experience).filter(Experience.title.like(f"%{TAG}%")).all()
    for row in rows:
        db.delete(row)
    db.commit()
    return len(rows)


def seed(db, kb_id: str) -> list:
    """造 5 条：1 条已验证 + 4 种形态的候选。"""
    old_id = str(uuid.uuid4())
    rows = [
        # 1) 已通过的经验（作为 conflict 的那条「旧经验」）
        Experience(
            id=old_id, kb_id=kb_id, title=f"{TAG} 一线城市住宿标准",
            content="500 元/晚", scope="一线城市员工级",
            source="correction", status="verified", relation="new",
            evidence=json.dumps({"user_input": "一线城市员工级 500 元/晚",
                                 "submitted_by": "早期同事", "quotes": []},
                                ensure_ascii=False),
            related_chunks="[]", pre_review_status="pass",
            pre_review_reason="占位:Day 25 替换",
            verified_by="alice", verified_at=_now(-3600),
            created_at=_now(-3600),
        ),
        # 2) 冲突候选：页面上要标红 + 并排显示旧经验
        Experience(
            id=str(uuid.uuid4()), kb_id=kb_id, title=f"{TAG} 一线城市住宿标准（冲突）",
            content="600 元/晚", scope="一线城市员工级",
            source="correction", status="candidate", relation="conflict",
            target_experience_id=old_id,
            evidence=json.dumps({
                "extract_version": "extract-v1:demo",
                "user_input": "一线城市员工级其实是 600 元",
                "quotes": ["一线城市员工级其实是 600 元"],
                "submitted_by": "bob",
                "compare": {
                    "compare_version": "compare-v1:demo", "similarity": 0.98,
                    "reason": "同一事项但住宿金额不同（600 vs 500）",
                    "compare_failed": False,
                    "matches": [{
                        "experience_id": old_id, "similarity": 0.98,
                        "relation": "conflict", "same_item": True,
                        "content_relation": "矛盾", "reason": "数值冲突",
                    }],
                },
            }, ensure_ascii=False),
            related_chunks="[]", pre_review_status="flag",
            pre_review_reason="占位:Day 25 替换", created_at=_now(-1800),
        ),
        # 3) 比对失败：页面上 relation 必须显示「待人工判断」，不能留空
        Experience(
            id=str(uuid.uuid4()), kb_id=kb_id,
            title=f"{TAG} 远程办公补贴（比对失败）",
            content="每天 30 元", scope="全员",
            source="correction", status="candidate", relation=None,
            evidence=json.dumps({
                "extract_version": "extract-v1:demo",
                "user_input": "远程办公每天补贴 30 元",
                "quotes": ["远程办公每天补贴 30 元"],
                "submitted_by": "carol",
                "compare": {
                    "compare_version": "compare-v1:demo", "similarity": None,
                    "reason": "比对失败：LLM 超时",
                    "compare_failed": True, "matches": [],
                },
            }, ensure_ascii=False),
            related_chunks="[]", pre_review_status="pass",
            pre_review_reason="占位:Day 25 替换", created_at=_now(-900),
        ),
        # 4) 被预审拦截：默认隐藏，勾上「显示 block」才出现
        Experience(
            id=str(uuid.uuid4()), kb_id=kb_id,
            title=f"{TAG} 差旅审批（被拦截）",
            content="5000 元以内由总经理审批", scope="全员",
            source="correction", status="candidate", relation="conflict",
            evidence=json.dumps({
                "extract_version": "extract-v1:demo",
                "user_input": "5000 元以内由总经理审批",
                "quotes": [], "submitted_by": "dave",
                "compare": {"compare_version": "compare-v1:demo",
                            "similarity": 0.9, "reason": "审批层级冲突",
                            "compare_failed": False, "matches": []},
            }, ensure_ascii=False),
            related_chunks="[]", pre_review_status="block",
            pre_review_reason="占位:Day 25 替换", created_at=_now(-600),
        ),
        # 5) 已驳回：终态，页面上 status 与原因都要能看到
        Experience(
            id=str(uuid.uuid4()), kb_id=kb_id,
            title=f"{TAG} 加班调休（已驳回）",
            content="6 个月内安排", scope="全员",
            source="correction", status="rejected", relation="conflict",
            evidence=json.dumps({"user_input": "调休 6 个月内安排",
                                 "submitted_by": "erin"}, ensure_ascii=False),
            related_chunks="[]", pre_review_status="pass",
            pre_review_reason="占位:Day 25 替换",
            reject_reason="与 heldout_01 的 3 个月冲突，证据不足",
            created_at=_now(-300),
        ),
    ]
    for row in rows:
        db.add(row)
    db.commit()
    return rows


def main() -> int:
    db = SessionLocal()
    try:
        if "--clean" in sys.argv:
            n = clean(db)
            print(f"已清理 {n} 条演示数据")
            return 0

        kb_id = pick_kb(db)
        rows = seed(db, kb_id)
        print(f"知识库：{kb_id}")
        print(f"已写入 {len(rows)} 条演示数据（标题均以 {TAG} 开头）：")
        for row in rows:
            print(f"  · {row.status:10} relation={str(row.relation):9} "
                  f"pre_review={row.pre_review_status:6} {row.title}")
    finally:
        db.close()

    print("\n下一步：")
    print("  1. 另开终端：uv run uvicorn app.main:app")
    print("  2. 再开一个：uv run streamlit run ui/app.py")
    print("  3. 左侧进「审核台」，填审核人，重点看：")
    print("     · 冲突那条是否标红、旧经验是否并排显示")
    print("     · relation=None 那条是否显示「待人工判断」")
    print("     · 默认列表里是否没有 block 那条；勾上「显示被预审拦截的」才出现")
    print("     · 通过前是否必须勾选确认；驳回不填原因是否被拦")
    print("\n清理：uv run python scripts/seed_demo.py --clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
