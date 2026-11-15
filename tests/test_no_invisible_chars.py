"""源码里不许出现字面的不可见字符（BOM、零宽空格、全角空格、不换行空格）

它们在编辑器里看不见，却会让正则、字符串比较悄悄出错，也没法 code review。
需要用到时写转义（\\ufeff、\\u200b、\\u3000、\\xa0）或 chr()。
本文件自己也用 chr() 构造，不含任何字面字符。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = ("app", "scripts", "alembic", "tests", "ui")
FORBIDDEN = {
    chr(0xFEFF): "BOM U+FEFF",
    chr(0x200B): "零宽空格 U+200B",
    chr(0x3000): "全角空格 U+3000",
    chr(0x00A0): "不换行空格 U+00A0",
}


def test_no_invisible_characters_in_python_sources():
    offenders = []
    for name in SCAN_DIRS:
        for path in (ROOT / name).rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                for ch, label in FORBIDDEN.items():
                    if ch in line:
                        offenders.append(f"{path.relative_to(ROOT)}:{lineno}: {label}")
    assert not offenders, "源码里有字面的不可见字符，请改成转义写法：\n" + "\n".join(offenders)
