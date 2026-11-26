"""Day 27 变异验证（一次性脚本，跑完自动还原）。

三个变异，每个都必须让指定测试变红：
  M1  ask() 的 include_experiences 默认值改回 False
  M2  search() 的加权合并去掉 `* weight`（经验不再提权）
  M3  _render_hit 不再区分经验来源（经验渲染成「未知文档」）
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

QA = ROOT / "app/rag/qa.py"
STORE = ROOT / "app/index/vector_store.py"

MUTATIONS = {
    "M1 默认不开经验检索": (
        QA,
        "            include_experiences: Optional[bool] = None,",
        "            include_experiences: Optional[bool] = False,",
        "tests/test_dual_retrieval.py::test_ask_enables_experiences_by_default",
    ),
    "M2 去掉经验权重": (
        STORE,
        "            scored.append((sim * weight, hit))",
        "            scored.append((sim, hit))",
        "tests/test_index.py::test_merge_boosts_similar_experience_but_not_unrelated_one",
    ),
    "M3 不区分经验来源": (
        QA,
        '        if hit.get("source") == "experience":',
        '        if False:',
        "tests/test_dual_retrieval.py::test_prompt_marks_experience_and_document_separately",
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
    code = run_pytest("tests/test_dual_retrieval.py tests/test_index.py")
    if code != 0:
        print("X 复原后有测试失败")
        bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    ensure_utf8_stdout()
    raise SystemExit(main())
