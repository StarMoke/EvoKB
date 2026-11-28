"""Day 31 变异验证（一次性脚本，跑完自动还原）。

实验框架最危险的失效方式是「静默失效」：脚本照样跑完、结果照样落盘，只是五组实验的
差别没了（比如 C-auto 在 flag 时也放行、D 组偷偷看了预审结论、seed 没参与打乱）。
这些都不会报错，只会让报告里的数字变成空话。所以每条关键规则都要能被测试锁住。

七个变异，每个都必须让指定测试变红：
  M1  分层失效（所有题都当「答错类」）
  M2  提问顺序不受 seed 控制
  M3  C-auto 在 flag 时也放行
  M4  D 组偷看预审结论（block 不通过）
  M5  答对了也提交正确纠正
  M6  子进程环境漏掉 CHROMA_PATH 隔离
  M7  路径守卫失效（允许跑到 dev 库）
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

PLAN = ROOT / "experiments/plan.py"
GROUPS = ROOT / "experiments/groups.py"
RUNNER = ROOT / "experiments/run.py"
JUDGING = ROOT / "experiments/judging.py"

MUTATIONS = {
    "M1 分层失效": (
        PLAN,
        '    return STRATUM.get(item.get("type", ""), "missing")',
        '    return "wrong"  # 变异：所有题都当答错类',
        "tests/test_experiment_plan.py::test_targets_are_stratified_and_two_sided",
    ),
    "M2 顺序不受 seed 控制": (
        PLAN,
        "    random.Random(seed).shuffle(order)",
        "    pass  # 变异：不打乱，按题库原顺序",
        "tests/test_experiment_plan.py::test_order_depends_on_seed",
    ),
    "M3 C-auto flag 放行": (
        GROUPS,
        '        return "approve" if pre_review_status == "pass" else "hold"',
        '        return "approve" if pre_review_status in ("pass", "flag") else "hold"',
        "tests/test_experiment_groups.py::test_c_auto_only_injects_pass",
    ),
    "M4 D 组偷看预审": (
        GROUPS,
        '    if mode == "approve_all":\n        return "approve"',
        '    if mode == "approve_all":\n'
        '        return "hold" if pre_review_status == "block" else "approve"',
        "tests/test_experiment_groups.py::test_group_d_approves_even_blocked",
    ),
    "M5 答对也纠正": (
        PLAN,
        '    if answer_status != "full":',
        "    if True:  # 变异：答对了也提交正确纠正",
        "tests/test_experiment_plan.py::test_choose_correction_follows_status",
    ),
    "M6 漏掉向量库隔离": (
        RUNNER,
        '    env["CHROMA_PATH"] = (run_dir / "chroma").as_posix()',
        '    env["CHROMA_PATH"] = (ROOT / "chroma_data").as_posix()',
        "tests/test_experiment_runner.py::test_child_env_points_every_store_into_run_dir",
    ),
    "M7 路径守卫失效": (
        RUNNER,
        "    if not db_path.startswith(run):",
        "    if False:  # 变异：不检查数据库路径",
        "tests/test_experiment_runner.py::test_guard_checks_database_path_separately",
    ),
    "M8 缺口反查不规范化": (
        PLAN,
        "    return index.get(_normalize_question(question))",
        "    return index.get(question)  # 变异：不规范化（缺口表存的是抹掉问号的版本）",
        "tests/test_experiment_plan.py::test_question_index_matches_normalized_gap_text",
    ),
    "M9 v2 退化成 v1（gap 又要求必须拒答）": (
        JUDGING,
        'TYPE_RULES_V2 = {**TYPE_RULES, "gap": GAP_RULE_V2}',
        'TYPE_RULES_V2 = {**TYPE_RULES}  # 变异：gap 规则退回 v1',
        "tests/test_experiment_judging.py::test_v2_only_changes_the_gap_rule",
    ),
}


def run_pytest(target: str) -> int:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *target.split(), "-q", "--no-header", "-x"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    tail = [line for line in (proc.stdout or "").splitlines() if line.strip()][-2:]
    print("    " + " | ".join(tail))
    return proc.returncode


def main() -> int:
    bad = 0
    for name, (path, old, new, target) in MUTATIONS.items():
        original = path.read_text(encoding="utf-8")
        if original.count(old) != 1:
            print(f"[{name}] 跳过：待替换片段出现 {original.count(old)} 次（代码已变？）")
            bad += 1
            continue
        path.write_text(original.replace(old, new, 1), encoding="utf-8")
        try:
            print(f"[{name}] 变异后跑 {target.split('::')[-1]}")
            code = run_pytest(target)
        finally:
            path.write_text(original, encoding="utf-8")
        if code == 0:
            print(f"[{name}] X 仍然是绿的 —— 变异没被锁住")
            bad += 1
        else:
            print(f"[{name}] OK 变红，锁有效")
    print()
    print("复原后全绿校验：")
    code = run_pytest(
        "tests/test_experiment_plan.py tests/test_experiment_groups.py "
        "tests/test_experiment_runner.py"
    )
    if code != 0:
        print("X 复原后有测试失败")
        bad += 1
    print(f"\n变异验证：{'PASS' if not bad else f'FAIL（{bad} 项）'}")
    return 1 if bad else 0


if __name__ == "__main__":
    ensure_utf8_stdout()
    raise SystemExit(main())
