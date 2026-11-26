"""Day 28 变异验证（一次性脚本，跑完自动还原）。

三个变异，每个都必须让指定测试变红：
  M1  _sync_needs_review 不再重写经验向量（只改数据库）
  M2  冲突检测去掉相似度阈值（无关经验也送 LLM）
  M3  总装去掉处理器 1 的 try/except（一个失败拖垮整批）
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

HANDLERS = ROOT / "app/docupdate/handlers.py"

MUTATIONS = {
    "M1 不同步向量 metadata": (
        HANDLERS,
        "    vector_store.upsert_experiences(kb_id, [_experience_payload(exp)])",
        "    pass  # 变异：只改数据库",
        "tests/test_new_doc.py::test_needs_review_is_synced_to_vector_metadata",
    ),
    "M2 去掉相似度阈值": (
        HANDLERS,
        "        if not exp_hits or top_sim < EXPERIENCE_CONFLICT_TAU:",
        "        if not exp_hits:",
        "tests/test_new_doc.py::test_low_similarity_skips_llm_entirely",
    ),
    "M3 去掉处理器 1 的异常隔离": (
        HANDLERS,
        """    try:
        stats["gaps"] = recheck_gaps_for_new_doc(db, kb_id, ask=ask)
    except Exception:  # noqa: BLE001
        logger.exception("处理器 1（重问缺口）失败：kb=%s", kb_id)
        stats["gaps"] = {"error": "failed"}""",
        """    stats["gaps"] = recheck_gaps_for_new_doc(db, kb_id, ask=ask)""",
        "tests/test_new_doc.py::test_aggregate_isolates_handler_failures",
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
            print(f"[{name}] X 仍然是绿的 —— 变异没被锁住")
            bad += 1
        else:
            print(f"[{name}] OK 变红，锁有效")
    print()
    print("复原后全绿校验：")
    code = run_pytest("tests/test_new_doc.py")
    if code != 0:
        print("X 复原后有测试失败")
        bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    ensure_utf8_stdout()
    raise SystemExit(main())
