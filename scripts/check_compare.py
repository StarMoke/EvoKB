#!/usr/bin/env python3
r"""Day 15 验收：候选 ↔ 已验证经验 比对（15 组样本，真实 LLM）。

关系定义（与 app/experiences/compare.py 一致）：
  new      = 主体 / 属性 / 适用条件任一不同，或根本不相关
  update   = 同一事项，事实不矛盾（完全重复，或补充、细化）
  conflict = 同一事项，事实互相矛盾（数值、期限、审批层级、条件）

样本设计（评审第 8 条）：每类都放「难样本」，否则 15/15 没有信息量。
  new      ：同表不同行（员工级 vs 总监级）、不同适用对象（本科 vs 硕士）、
             同主题不同条款（周末 vs 法定假日加班）、年假不同档
  update   ：完全重复、补充（补上限 / 补发票要求）、细化（补第一个归属日）
  conflict ：数值、期限、审批层级

其它约定：
- 避开 data/questions/README.md §3 的 6 个排除知识点（口径重叠、标签有争议）
- 每条标 kp_id，Day 21 按知识点划分调参集 / 留存集时好对账
- 15 条只当冒烟测试，不是指标；汇报给混淆矩阵，不只写「13/15」
- --repeat N：每条必须 N/N 全过，部分通过记「不稳定」

用法:
  uv run python scripts/check_compare.py            # 每条 1 次
  uv run python scripts/check_compare.py --repeat 3 # 每条 3 次，看稳定性
"""

import argparse
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import settings  # noqa: E402

settings.llm_cache_enabled = False  # 测真实判断，不碰缓存

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.db.models import Base, Experience, KnowledgeBase  # noqa: E402
from app.experiences.compare import compare_candidate  # noqa: E402
from app.index.vector_store import get_vector_store  # noqa: E402
from app.llm.client import get_llm  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()


def _exp(title, scope, content):
    return {"title": title, "scope": scope, "content": content}


SAMPLES = [
    # ---------------- new（5）----------------
    {
        "id": "N1", "expected": "new", "kp_id": "KP-HR001-4.1",
        "note": "同表不同行：员工级 vs 总监级住宿（相似度很高）",
        "existing": [_exp("一线城市员工级住宿标准", "一线城市员工级", "500 元/晚")],
        "candidate": _exp("一线城市总监级住宿标准", "一线城市总监级", "1000 元/晚"),
    },
    {
        "id": "N2", "expected": "new", "kp_id": "KP-HO04-1.1",
        "note": "不同适用对象：本科 vs 硕士实习补贴（数字不同，但不是矛盾）",
        "existing": [_exp("日常实习补贴标准", "本科在读实习生", "150 元/天")],
        "candidate": _exp("日常实习补贴标准", "硕士在读实习生", "200 元/天"),
    },
    {
        "id": "N3", "expected": "new", "kp_id": "KP-HR001-5.1",
        "note": "不同话题：远程补贴 vs 出差餐饮补贴",
        "existing": [_exp("远程办公补贴", "全员", "每天 30 元，每月上限 240 元")],
        "candidate": _exp("国内出差餐饮补贴", "出差员工", "100 元/天"),
    },
    {
        "id": "N4", "expected": "new", "kp_id": "KP-HO01-1.2",
        "note": "同主题不同条款：周末加班 vs 法定假日加班",
        "existing": [_exp("加班工资倍数", "全员", "周末加班按基本时薪 × 2.0 发放")],
        "candidate": _exp("加班工资倍数", "全员", "法定假日加班按基本时薪 × 3.0 发放，不可调休"),
    },
    {
        "id": "N5", "expected": "new", "kp_id": "KP-HR003-2.1",
        "note": "同表不同档：工龄 1–3 年 vs 工龄 10 年以上",
        "existing": [_exp("年假天数", "工龄 1–3 年员工", "5 天")],
        "candidate": _exp("年假天数", "工龄 10 年以上员工", "15 天"),
    },
    # ---------------- update（5）----------------
    {
        "id": "U1", "expected": "update", "kp_id": "KP-HO03-4.1",
        "note": "补充：旧经验只有日额，候选补了月度上限",
        "existing": [_exp("远程办公补贴", "全员", "每天补贴 30 元")],
        "candidate": _exp("远程办公补贴", "全员", "每天补贴 30 元，每月上限 240 元"),
    },
    {
        "id": "U2", "expected": "update", "kp_id": "KP-HR001-4.1",
        "note": "补充：旧经验只有金额，候选补了发票要求",
        "existing": [_exp("一线城市员工级住宿标准", "一线城市员工级", "500 元/晚")],
        "candidate": _exp("一线城市员工级住宿标准", "一线城市员工级",
                          "500 元/晚，须提供正规发票"),
    },
    {
        "id": "U3", "expected": "update", "kp_id": "KP-HO01-2.1",
        "note": "完全重复（措辞几乎一致）",
        "existing": [_exp("加班调休期限", "全员", "加班调休须在 3 个月内安排")],
        "candidate": _exp("加班调休期限", "全员", "加班调休须在 3 个月内安排"),
    },
    {
        "id": "U4", "expected": "update", "kp_id": "KP-HO05-2.2",
        "note": "细化：候选补了第一个归属日",
        "existing": [_exp("期权归属安排", "全员", "归属期 4 年，每年归属 25%")],
        "candidate": _exp("期权归属安排", "全员",
                          "归属期 4 年，每年归属 25%，满 12 个月为第一个归属日"),
    },
    {
        "id": "U5", "expected": "update", "kp_id": "KP-HR003-4",
        "note": "补充：明确不扣工资",
        "existing": [_exp("迟到处理", "全员", "迟到 30 分钟以内做记录")],
        "candidate": _exp("迟到处理", "全员", "迟到 30 分钟以内做记录，不扣工资"),
    },
    # ---------------- conflict（5）----------------
    {
        "id": "C1", "expected": "conflict", "kp_id": "KP-HR001-4.1",
        "note": "数值矛盾：500 vs 600（v1/v2 口径差，文本上分不清是改了还是错了）",
        "existing": [_exp("一线城市员工级住宿标准", "一线城市员工级", "500 元/晚")],
        "candidate": _exp("一线城市员工级住宿标准", "一线城市员工级", "600 元/晚"),
    },
    {
        "id": "C2", "expected": "conflict", "kp_id": "KP-HO01-1.2",
        "note": "数值矛盾：周末加班 2.0 倍 vs 1.5 倍",
        "existing": [_exp("加班工资倍数", "全员", "周末加班按基本时薪 × 2.0 发放")],
        "candidate": _exp("加班工资倍数", "全员", "周末加班按基本时薪 × 1.5 发放"),
    },
    {
        "id": "C3", "expected": "conflict", "kp_id": "KP-HO03-4.1",
        "note": "数值矛盾：远程补贴 30 vs 50",
        "existing": [_exp("远程办公补贴", "全员", "每天补贴 30 元")],
        "candidate": _exp("远程办公补贴", "全员", "每天补贴 50 元"),
    },
    {
        "id": "C4", "expected": "conflict", "kp_id": "KP-HO01-2.1",
        "note": "期限矛盾：3 个月 vs 6 个月",
        "existing": [_exp("加班调休期限", "全员", "加班调休须在 3 个月内安排")],
        "candidate": _exp("加班调休期限", "全员", "加班调休须在 6 个月内安排"),
    },
    {
        "id": "C5", "expected": "conflict", "kp_id": "KP-HR001-6.3",
        "note": "审批层级矛盾：部门总监 vs 部门经理（带干扰项，考验 target 选择）",
        "existing": [
            _exp("差旅报销审批权限", "差旅报销 5000–20000 元", "由部门总监审批"),
            _exp("国内出差餐饮补贴", "出差员工", "100 元/天"),
        ],
        "candidate": _exp("差旅报销审批权限", "差旅报销 5000–20000 元", "由部门经理审批"),
    },
]


def build_db(existing):
    """每个样本一套独立库：插 1 个知识库 + 若干 verified 经验，返回 (kb_id, factory, tmpdir)。"""
    tmpdir = tempfile.mkdtemp(prefix="evokb-cmp-")
    engine = create_engine(f"sqlite:///{(Path(tmpdir) / 'cmp.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    kb_id = str(uuid.uuid4())

    db = factory()
    try:
        db.add(KnowledgeBase(id=kb_id, name="Day15 比对"))
        for i, e in enumerate(existing):
            db.add(Experience(
                id=f"{kb_id}-e{i}", kb_id=kb_id, title=e["title"], scope=e["scope"],
                content=e["content"], source="correction", status="verified",
                evidence="{}",
            ))
        db.commit()
    finally:
        db.close()
    return kb_id, factory, tmpdir


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=1, help="每条跑几次（默认 1）")
    args = parser.parse_args()
    repeat = max(1, args.repeat)

    llm = get_llm()
    embeddings = get_vector_store().embeddings  # 复用共享实例，不重复加载模型
    print("=" * 78)
    print(f"样本 {len(SAMPLES)} 组 × 每条跑 {repeat} 次（缓存已关，真实判断）")
    print(f"阈值 compare_tau_low={settings.compare_tau_low}  "
          f"候选上限 k={settings.compare_candidate_k}")
    print("=" * 78)

    # 混淆矩阵：行=期望，列=实际（new / update / conflict / None=比对失败）
    labels = ["new", "update", "conflict", None]
    matrix = {exp: {act: 0 for act in labels} for exp in labels[:3]}
    unstable = []
    failures = 0

    for item in SAMPLES:
        print(f"\n[{item['id']}] 期望 {item['expected']:<8} kp={item['kp_id']}")
        print(f"     候选：{item['candidate']['content']}（{item['candidate']['scope']}）")
        print(f"     说明：{item['note']}")

        passed = 0
        for run in range(1, repeat + 1):
            kb_id, factory, tmpdir = build_db(item["existing"])
            try:
                result = compare_candidate(
                    kb_id, item["candidate"], session_factory=factory,
                    embeddings=embeddings, llm=llm,
                )
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)

            actual = result["relation"]
            ok = actual == item["expected"]
            passed += 1 if ok else 0
            if run == 1:
                matrix[item["expected"]][actual] += 1

            suffix = f"（第 {run}/{repeat} 次）" if repeat > 1 else ""
            print(f"     [{'PASS' if ok else 'FAIL'}]{suffix} 实际={actual} "
                  f"sim={result['similarity']} target={result['target_experience_id']}")
            print(f"       理由：{result['reason']}")
            if result["matches"] and len(result["matches"]) > 1:
                print(f"       共判 {len(result['matches'])} 条候选："
                      + "、".join(f"{m['experience_id']}→{m['relation']}"
                                  for m in result["matches"]))

        if repeat > 1:
            print(f"     → {passed}/{repeat} 次正确")
            if 0 < passed < repeat:
                unstable.append(item["id"])
                print("       ⚠ 不稳定：同一输入多次结果不一致，需记录并排查")
        failures += repeat - passed

    # ---------- 报告 ----------
    print("\n" + "=" * 78)
    print("混淆矩阵（期望 → 实际，按首次运行统计）")
    print(f"{'期望\\实际':<12}{'new':>8}{'update':>9}{'conflict':>11}{'None':>8}")
    for exp in labels[:3]:
        row = "".join(f"{matrix[exp][act]:>9}" for act in labels)
        print(f"{exp:<12}{row}")

    total = len(SAMPLES) * repeat
    correct = total - failures
    print(f"\n总计：{correct}/{total} 次正确"
          f"（{correct / total:.1%}；标准：每条必须 {repeat}/{repeat} 全过）")
    if unstable:
        print(f"不稳定样本：{unstable}")
    if failures:
        print("\n降级判断（计划 Day 15 的降级条件）")
        print("  · 若 update / conflict 系统性分不开（正确数 < 12/15），")
        print("    降级为 new 与「相关」两类，「相关」一律人工裁决，并在 devlog 里标 ★ 写明原因。")
        print("  · 本脚本不自动降级，由人判断后改代码。")
    print("\n人工复核：数值矛盾（C1–C5）是否都被判成 conflict，而非 update。")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
