"""Day 25 变异验证（一次性脚本，跑完自动还原）。

三个变异，每个都必须让指定测试变红：
  M1  decide.to_db_fields 的 failed 分支 → 落成 pass
  M2  pipeline.run_pre_review 的 try/except → 直接 re-raise
  M3  experiences.list_experiences 的 block 过滤 → 删掉
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DECIDE = ROOT / "app/prereview/decide.py"
PIPELINE = ROOT / "app/prereview/pipeline.py"
API = ROOT / "app/api/experiences.py"

MUTATIONS = {
    "M1 decide.failed->pass": (
        DECIDE,
        'return {"pre_review_status": None, "pre_review_reason": decision.reason}',
        'return {"pre_review_status": "pass", "pre_review_reason": decision.reason}',
        "tests/test_prereview_pipeline.py::test_failed_conflict_is_not_pass",
    ),
    "M2 去掉 try/except": (
        PIPELINE,
        """    except Exception as exc:  # noqa: BLE001 —— 预审是辅助环节，绝不外抛（见 docstring）
        logger.exception("预审未完成：编排阶段抛出异常")""",
        """    except Exception as exc:  # noqa: BLE001
        raise""",
        "tests/test_prereview_pipeline.py::test_exception_is_isolated",
    ),
    "M3 删掉 block 过滤": (
        API,
        "    if not include_blocked:\n"
        "        rows = [r for r in rows if r.pre_review_status != \"block\"]",
        "    if False:\n"
        "        rows = [r for r in rows if r.pre_review_status != \"block\"]",
        "tests/test_review_list.py::test_block_is_hidden_by_default_but_total_matches_filtered_count",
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
    tail = [line for line in (proc.stdout or "").splitlines() if line.strip()][-3:]
    print("    " + " | ".join(tail))
    return proc.returncode


def main() -> int:
    bad = 0
    for name, (path, old, new, target) in MUTATIONS.items():
        original = path.read_text(encoding="utf-8")
        if old not in original:
            print(f"[{name}] 跳过：找不到待替换片段（代码已变？）")
            bad += 1
            continue
        path.write_text(original.replace(old, new, 1), encoding="utf-8")
        try:
            print(f"[{name}] 变异后跑 {target.split('::')[-1]}")
            code = run_pytest(target)
        finally:
            path.write_text(original, encoding="utf-8")
        if code == 0:
            print(f"[{name}] ❌ 仍然是绿的 —— 变异没被锁住")
            bad += 1
        else:
            print(f"[{name}] ✅ 变红，锁有效")
    print()
    print("复原后全绿校验：")
    code = run_pytest("tests/test_prereview_pipeline.py tests/test_review_list.py")
    if code != 0:
        print("❌ 复原后有测试失败")
        bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    ensure_utf8_stdout()
    raise SystemExit(main())
