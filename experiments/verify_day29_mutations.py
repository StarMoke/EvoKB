"""Day 29 变异验证（一次性脚本，跑完自动还原）。

三个变异，每个都必须让指定测试变红：
  M1  对齐改成直接用 chunks.sequence（丢掉小节内序号）
  M2  flag_related_experiences 不同步经验向量 metadata
  M3  search() 不再按 status=active 过滤文档集合
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

VERSIONING = ROOT / "app/docupdate/versioning.py"
STORE = ROOT / "app/index/vector_store.py"

MUTATIONS = {
    "M1 用 sequence 对齐": (
        VERSIONING,
        "        groups[chunk.header_path or \"\"].append(chunk)",
        "        groups[\"\"].append(chunk)  # 变异：不再按 header_path 分组",
        "tests/test_versioning.py::test_sequence_shift_does_not_count_as_change",
    ),
    "M2 不同步经验向量": (
        VERSIONING,
        "        vector_store.upsert_experiences(kb_id, [_experience_payload(exp)])",
        "        pass  # 变异：只改数据库",
        "tests/test_versioning.py::test_flags_experience_whose_chunk_changed",
    ),
    "M3 检索不过滤 chunk 状态": (
        STORE,
        "            where={\"status\": ChunkStatus.ACTIVE.value},",
        "            where=None,  # 变异：不过滤",
        "tests/test_index.py::test_pending_review_chunk_is_not_retrieved",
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
    code = run_pytest("tests/test_versioning.py tests/test_index.py")
    if code != 0:
        print("X 复原后有测试失败")
        bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    ensure_utf8_stdout()
    raise SystemExit(main())
