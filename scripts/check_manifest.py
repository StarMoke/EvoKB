#!/usr/bin/env python3
"""校验 MANIFEST.md 的关键数字是否与语料实际一致（防止手写漂移）

检查项：
1. 各目录的字数统计（中文字 / UTF-8 字节）
2. 版本对比「改动处数」与 v1→v2 实际实质差异条数
3. §4 两个案例里引用的数字，在 v1/v2 文件中真实存在
4. 归档状态的表述与实际目录一致
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Windows 默认控制台是 GBK，打印中文/特殊字符会 UnicodeEncodeError（Day 5 踩过一次）
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

CORPUS = Path("data/corpus")
MANIFEST = CORPUS / "MANIFEST.md"
CODE_RE = re.compile(r"^((?:HR|FIN|IT)-\d{4}-\d{3})")

failures = []


def check(label: str, ok: bool, detail: str = ""):
    print(f"[{'PASS' if ok else 'FAIL'}] {label}{(' — ' + detail) if detail else ''}")
    if not ok:
        failures.append(label)


def cjk(text: str) -> int:
    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")


def dir_stats(name: str):
    files = sorted((CORPUS / name).glob("*.md"))
    chars = sum(cjk(f.read_text(encoding="utf-8")) for f in files)
    # 字节数按 LF 归一化后统计：否则 Windows 检出（CRLF）会比仓库内（LF）多出“行数”字节，
    # 导致同一份语料在不同签出状态下校验结果不一致
    nbytes = sum(len(f.read_bytes().replace(b"\r\n", b"\n")) for f in files)
    return len(files), chars, nbytes


def load_body(path: Path):
    """正文行：去掉元信息、附则、内嵌差异表"""
    out, stop = [], False
    for raw in path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if "与 v1 的主要差异" in s:
            stop = True
        if stop or not s or s.startswith(("文件编号", "生效日期", "星河科技", "# ")):
            continue
        if s.startswith("## 附则") or "负责解释，自" in s:
            continue
        out.append(s)
    return out


def real_change_count(v1: Path, v2: Path) -> int:
    a, b = load_body(v1), load_body(v2)
    removed = [x for x in a if x not in set(b)]
    added = [x for x in b if x not in set(a)]
    return min(len(removed), len(added))


def main():
    text = MANIFEST.read_text(encoding="utf-8")
    print("=" * 68)
    print("1. 字数统计")
    print("=" * 68)
    for name, expect_chars, expect_bytes in [
        ("ingest", 5966, 24965),
        ("heldout", 4330, 18112),
        ("v2", 2572, 11083),
    ]:
        _, chars, nbytes = dir_stats(name)
        check(
            f"{name} 中文字 = {chars}",
            chars == expect_chars,
            f"MANIFEST 记 {expect_chars}",
        )
        check(
            f"{name} UTF-8 字节 = {nbytes}",
            nbytes == expect_bytes,
            f"MANIFEST 记 {expect_bytes}",
        )
    totals = [dir_stats(d) for d in ("ingest", "heldout", "v2")]
    total_chars = sum(t[1] for t in totals)
    total_bytes = sum(t[2] for t in totals)
    check("总中文字 = 12868", total_chars == 12868, f"实际 {total_chars}")
    check("总字节 = 54160", total_bytes == 54160, f"实际 {total_bytes}")
    check("MANIFEST 里写着总字节 54160", "54160" in text)

    # 逐份文档比对 MANIFEST 入库表里的「中文字」列
    row_re = re.compile(r"^\| ((?:HR|FIN|IT)-\d{4}-\d{3}) \|[^|]*\|\s*(\d+)\s*\|")
    checked = 0
    for line in text.splitlines():
        m = row_re.match(line.strip())
        if not m:
            continue
        code, declared = m.group(1), int(m.group(2))
        path = next((p for p in (CORPUS / "ingest").glob(f"{code}-*.md")), None)
        if path is None:
            continue
        actual = cjk(path.read_text(encoding="utf-8"))
        check(f"{code} 中文字 = {actual}", actual == declared, f"MANIFEST 记 {declared}")
        checked += 1
    check(f"入库表逐份校验了 {checked} 份", checked == 9)

    print("\n" + "=" * 68)
    print("2. 版本改动处数")
    print("=" * 68)
    v1_map = {
        CODE_RE.match(p.name).group(1): p
        for p in (CORPUS / "ingest").glob("*.md")
        if CODE_RE.match(p.name)
    }
    expect = {"HR-2024-001": 13, "HR-2024-003": 10, "FIN-2024-001": 15}
    for v2 in sorted((CORPUS / "v2").glob("*.md")):
        m = CODE_RE.match(v2.name)
        if not m:
            continue
        code = m.group(1)
        n = real_change_count(v1_map[code], v2)
        check(f"{code} 实质改动 {n} 处", n == expect[code], f"MANIFEST 记 {expect[code]}")
        check(f"MANIFEST 含 `{n} 处`", f"**{n} 处**" in text or f"{n} 处" in text)

    print("\n" + "=" * 68)
    print("3. §4 案例里的数字必须真实存在")
    print("=" * 68)
    travel_v1 = (CORPUS / "ingest" / "HR-2024-001-差旅管理制度v1.md").read_text(encoding="utf-8")
    travel_v2 = (CORPUS / "v2" / "HR-2024-001-差旅管理制度v2.md").read_text(encoding="utf-8")
    attend_v1 = (CORPUS / "ingest" / "HR-2024-003-请假考勤管理制度v1.md").read_text(
        encoding="utf-8"
    )
    attend_v2 = (CORPUS / "v2" / "HR-2024-003-请假考勤管理制度v2.md").read_text(
        encoding="utf-8"
    )

    check("案例1 v1 含「500 元/晚」", "500 元/晚" in travel_v1)
    check("案例1 v2 含「600 元/晚」", "600 元/晚" in travel_v2)
    check("案例1 不再出现虚构的「3500」", "3500" not in travel_v1 and "3500" not in travel_v2)
    check("案例2 v1 含「当月累计 3 次」", "当月累计 3 次" in attend_v1)
    check("案例2 v2 含「当季度累计 5 次」", "当季度累计 5 次" in attend_v2)
    check("案例2 v2 含「四分之一」", "四分之一" in attend_v2)
    check("案例2 不再出现「0.5 天工资」表述", "0.5 天工资" not in attend_v1)

    print("\n" + "=" * 68)
    print("3b. 留出文档不得与入库文档数字矛盾")
    print("=" * 68)
    welfare = (CORPUS / "heldout" / "HR-2024-004-员工福利手册v1.md").read_text(encoding="utf-8")
    check("福利手册不再自定义体检金额（800 元）", "800 元" not in welfare)
    check("福利手册不再列培训预算表", "年度培训预算" not in welfare)
    check("福利手册改为引用入库条款", "《绩效与薪酬管理制度》" in welfare)
    # 培训相关的金额只允许入库口径（5000 元），不得出现第二套预算数字
    bad_lines = []
    for f in (CORPUS / "heldout").glob("*.md"):
        for line in f.read_text(encoding="utf-8").splitlines():
            if "培训" in line and any(a in line for a in ("3000", "8000", "20000")):
                bad_lines.append(f"{f.name}: {line.strip()[:40]}")
    check("留出文档无第二套培训预算数字", not bad_lines, "; ".join(bad_lines))

    print("\n" + "=" * 68)
    print("3c. 职级年薪必须与入库月基本工资对齐（年薪 = 月薪 × 15）")
    print("=" * 68)
    salary = (CORPUS / "ingest" / "HR-2024-005-绩效与薪酬管理制度v1.md").read_text(encoding="utf-8")
    guide = (CORPUS / "heldout" / "heldout_02_薪酬晋升内部指南(机密).md").read_text(
        encoding="utf-8"
    )
    base = {  # 入库「初级/中级/高级工程师」月基本工资（元）
        m.group(1): (int(m.group(2)), int(m.group(3)))
        for m in re.finditer(r"\|\s*(初级|中级|高级)工程师\s*\|\s*(\d+)[–-](\d+)\s*元", salary)
    }
    check(
        "入库基本工资表解析到 初级/中级/高级 三档",
        set(base) == {"初级", "中级", "高级"},
        str(base),
    )
    levels = {
        m.group(1): (int(m.group(2)), int(m.group(3)), int(m.group(4)))
        for m in re.finditer(
            r"^\|\s*(P[3-8])\s*\|\s*(\d+)[–-](\d+)\s*\|\s*(\d+)\s*\|", guide, re.M
        )
    }
    check("薪酬指南解析到 P3–P8 六档", len(levels) == 6, str(sorted(levels)))
    for p_level, tier in (("P3", "初级"), ("P4", "中级"), ("P5", "高级")):
        if p_level in levels and tier in base:
            lo, hi, _ = levels[p_level]
            exp_lo, exp_hi = base[tier][0] * 15 / 1e4, base[tier][1] * 15 / 1e4
            check(
                f"{p_level} 年薪 {lo}–{hi} 万 ≈ {tier}工程师月薪×15"
                f"（{exp_lo:.1f}–{exp_hi:.1f} 万）",
                abs(lo - exp_lo) <= 0.5 and abs(hi - exp_hi) <= 0.5,
            )
    ordered = [levels[k] for k in sorted(levels)]
    check(
        "P3→P8 区间下限、上限、中位数逐级递增，且中位数在区间内",
        all(a[0] < b[0] and a[1] < b[1] and a[2] < b[2] for a, b in zip(ordered, ordered[1:]))
        and all(lo <= mid <= hi for lo, hi, mid in ordered),
    )

    print("\n" + "=" * 68)
    print("4. 归档状态")
    print("=" * 68)
    archive = CORPUS / "_archive_dup"
    check("_archive_dup 存在", archive.exists())
    check("_archive_dup 有 6 份", len(list(archive.glob("*.md"))) == 6)
    check("ingest 有 9 份", len(list((CORPUS / "ingest").glob("*.md"))) == 9)
    check("heldout 有 6 份", len(list((CORPUS / "heldout").glob("*.md"))) == 6)
    check("MANIFEST 写明归档不入库", "已归档、不入库" in text)

    print("\n" + "=" * 68)
    if failures:
        print(f"✗ {len(failures)} 项不一致：")
        for f in failures:
            print("   -", f)
        raise SystemExit(1)
    print("✓ MANIFEST 与语料实际完全一致")


if __name__ == "__main__":
    main()
