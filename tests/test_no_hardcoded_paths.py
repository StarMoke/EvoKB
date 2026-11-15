"""代码里不许写绝对路径：存储位置一律来自 app.config（可被环境变量覆盖）

写死一个 D:/xxx，换台机器就坏，更要命的是 Day 31 的「每组实验独立库」会悄悄失效——
所有组都写进同一个库，实验结论就不可信了。
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = ("app", "scripts", "alembic", "ui")
# 盘符路径：D:/ 或 D:\
DRIVE_PATH = re.compile(r"""(?<![A-Za-z0-9])[A-Za-z]:[/\\]""")


def _py_files():
    for name in SCAN_DIRS:
        yield from (ROOT / name).rglob("*.py")


def test_no_drive_letter_paths_in_source():
    offenders = []
    for path in _py_files():
        if "__pycache__" in path.parts:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]  # 注释里举例不算
            if DRIVE_PATH.search(code):
                offenders.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()}")
    assert not offenders, "发现写死的绝对路径，请改用 app.config 的设置：\n" + "\n".join(offenders)
