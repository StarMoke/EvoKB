#!/usr/bin/env python3
"""从 v1 / v2 实际差异生成 MANIFEST 的「改动清单」，不手写。

规则：
- 按文件编号前缀配对（HR-2024-001-xxx-v1 ↔ -v2）
- 忽略元信息行（文件编号 / 生效日期 / 公司名 / 纯空行）
- 逐行对比，输出「删除行 → 新增行」的成对改动摘要
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

CORPUS = Path("data/corpus")
CODE_RE = re.compile(r"^((?:HR|FIN|IT)-\d{4}-\d{3})")
IGNORE_PREFIX = ("文件编号", "生效日期", "星河科技", "# ")


def load(path: Path):
    lines = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(IGNORE_PREFIX):
            continue
        lines.append(line)
    return lines


def pair_files():
    v2_files = sorted((CORPUS / "v2").glob("*.md"))
    v1_files = {
        CODE_RE.match(p.name).group(1): p
        for p in (CORPUS / "ingest").glob("*.md")
        if CODE_RE.match(p.name)
    }
    pairs = []
    for v2 in v2_files:
        m = CODE_RE.match(v2.name)
        if not m:
            continue
        code = m.group(1)
        if code in v1_files:
            pairs.append((code, v1_files[code], v2))
    return pairs


def diff_summary(v1_lines, v2_lines):
    """简单双向比对：以 v2 为基准，找出被替换/新增的行。"""
    v1_set, v2_set = set(v1_lines), set(v2_lines)
    removed = [line for line in v1_lines if line not in v2_set]
    added = [line for line in v2_lines if line not in v1_set]

    changes = []
    used = set()
    for r in removed:
        # 找最相似的 added 行（简单：共享前 6 个字符）
        key = r[:6]
        match = next(
            (a for a in added if a not in used and a[:6] == key), None
        )
        if match:
            used.add(match)
            changes.append((r, match))
        else:
            changes.append((r, None))
    for a in added:
        if a not in used:
            changes.append((None, a))
    return changes


def main():
    rows = []
    for code, v1_path, v2_path in pair_files():
        changes = diff_summary(load(v1_path), load(v2_path))
        print(f"\n=========== {v1_path.name} -> {v2_path.name} ===========")
        print(f"改动处数: {len(changes)}")
        for i, (old, new) in enumerate(changes, 1):
            if old and new:
                print(f"  {i}. {old[:70]}")
                print(f"     -> {new[:70]}")
            elif new:
                print(f"  {i}. [新增] {new[:70]}")
            else:
                print(f"  {i}. [删除] {old[:70]}")
        rows.append((code, v1_path.name, v2_path.name, len(changes)))

    print("\n=========== MANIFEST 表格行（可直接粘贴）===========")
    for code, v1n, v2n, n in rows:
        print(f"| {code} | {v2n} | 见上方逐条差异 | {n} 处 |")


if __name__ == "__main__":
    main()
