"""Day 8 修复：语料头部多个连续 H1 导致 header_path 根节点被覆盖

做法：
- 前导连续的 `# ` 行视为文档元信息块
- 第一条 H1 作为文档标题（去掉版本号，保证 v1/v2 根节点一致）
- 其余 H1 行降级为普通文本行（保留内容，不再参与标题层级）
"""

import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

CORPUS = Path("data/corpus")
TARGET_DIRS = ["ingest", "v2"]
VERSION_RE = re.compile(r"[（(]?v\d+(\.\d+)?[)）]?|v\d+\.\d+", re.IGNORECASE)


def strip_version(text: str) -> str:
    cleaned = VERSION_RE.sub("", text)
    cleaned = re.sub(r"[\s\-－—_]+$", "", cleaned)
    return cleaned.strip()


def analyze(path: Path):
    lines = path.read_text(encoding="utf-8").splitlines()
    idx = 0
    heads = []
    while idx < len(lines) and lines[idx].startswith("# "):
        heads.append(lines[idx][2:].strip())
        idx += 1
    return lines, idx, heads


def rewrite(path: Path, dry_run: bool = True) -> str | None:
    lines, end, heads = analyze(path)
    if len(heads) <= 1:
        return None

    title = strip_version(heads[1]) if len(heads) > 1 else strip_version(heads[0])
    # 除用作标题的那一条，其余 H1 全部降级为普通文本行（不丢内容）
    title_idx = 1 if len(heads) > 1 else 0
    rest = [h for i, h in enumerate(heads) if i != title_idx]

    new_head = [f"# {title}", ""]
    new_head += rest  # 元信息降级为普通行
    new_head += [""]
    new_lines = new_head + lines[end:]

    if not dry_run:
        path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    return f"{path.name}: heads={len(heads)} -> title={title!r}, 降级 {len(rest)} 行"


def main():
    dry_run = "--apply" not in sys.argv
    changed = 0
    for d in TARGET_DIRS:
        for path in sorted((CORPUS / d).glob("*.md")):
            msg = rewrite(path, dry_run=dry_run)
            if msg:
                changed += 1
                print(("[dry] " if dry_run else "[fix] ") + msg)
    print(f"\n{'将修改' if dry_run else '已修改'} {changed} 个文件"
          f"{'（加 --apply 真正写入）' if dry_run else ''}")


if __name__ == "__main__":
    main()
