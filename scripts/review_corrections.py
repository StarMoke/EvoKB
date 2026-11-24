#!/usr/bin/env python3
r"""Day 21 人工审核单：把 labeled.jsonl 渲染成按知识点分组的 Markdown。

为什么需要它：计划要求「标签经人工逐条审核」，但 207 条 JSON 没法看。
这里按知识点聚合，把**语料原文 + 标准答案 + 正确/错误版本 + note** 排在一起，
审的人只需要看三件事：
  1. 正确说法是否与原文一致（不一致 → 记下 cid 要求重生成）
  2. 每条错误是否真的错、且错得逼真（太假 → 删；其实正确 → 必须删）
  3. 错误与正确的差别是否只改一处（改太多处 → 难以判断是哪种错）

用法:
  uv run python scripts/review_corrections.py                      # 全部
  uv run python scripts/review_corrections.py --split heldout       # 只看留存集
  uv run python scripts/review_corrections.py --split heldout --out .cache/review_heldout.md
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
if str(_PROJECT_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "scripts"))

import corrections_lib as lib  # noqa: E402

from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

DEFAULT_OUT = _PROJECT_ROOT / ".cache" / "review_corrections.md"
ORDER = {"wrong": 0, "missing": 1}


def render(records: list[dict], kps: dict[str, dict], split: str | None) -> list[str]:
    by_kp: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        if split and r["split"] != split:
            continue
        by_kp[r["kp_id"]].append(r)

    title = "# Day 21 人工审核单" + (f"（split = {split}）" if split else "（全部）")
    out = [title, "",
           "每块 = 一个知识点（整组同属一个 split）。**看三件事**：",
           "1. 正确说法是否与「语料原文」一致（不一致 → 记下 cid 要求重生成）；",
           "2. 每条错误是否**真的错**、且错得逼真（太假 → 删；其实正确 → 必须删）；",
           "3. 错误与正确的差别是否**只改一处**。", ""]
    for kp_id, rs in sorted(
        by_kp.items(), key=lambda kv: (ORDER[kv[1][0]["type"]], kv[1][0]["split"], kv[0])
    ):
        kp = kps[kp_id]
        r0 = rs[0]
        out += ["---", "",
                f"## {kp_id} · {r0['split']} · type={r0['type']} · origin_type={r0['origin_type']}",
                f"问法：{r0['origin']}",
                f"标准答案：{kp['standard_answer']}",
                f"出处：{kp['source_doc']} / {kp['source_section']}"]
        try:
            _, excerpt = lib.section_text(kp)
        except Exception:  # noqa: BLE001
            excerpt = "（无出处：全语料未规定）"
        out += ["", "语料原文：", "", f"> {excerpt or '（无）'}", ""]
        for r in sorted(rs, key=lambda x: (not x["is_correct"], x["cid"])):
            tag = "正确" if r["is_correct"] else f"错误({r['kind']})"
            out.append(f"- `{r['cid']}` **{tag}** {r['correction']}")
            if r["note"]:
                out.append(f"  - note：{r['note']}")
        out.append("")
    out += ["---", "",
            "## 审完怎么回填",
            "",
            "把「删掉的 cid」「要重生成的 kp_id」记在 `docs/devlog/day21.md` §5，",
            "重生成：`uv run python scripts/gen_corrections.py --force --only <kp_id> "
            "--feedback \"<要求>\"`，再跑 build + check。", ""]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(lib.CORRECTIONS / "labeled.jsonl"))
    ap.add_argument("--split", default=None, choices=[lib.TUNE, lib.HELDOUT])
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()

    records = lib.load_records(Path(args.file))
    kps = {k["kp_id"]: k for k in lib.working_kps(lib.load_kps())}
    lines = render(records, kps, args.split)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    n = sum(1 for r in records if not args.split or r["split"] == args.split)
    print(f"写出 {out}（{n} 条，{len(lines)} 行）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
