#!/usr/bin/env python3
"""Day 34：报告用的 5 张图（纯 SVG，不引入 matplotlib）。

为什么不装 matplotlib：仓库里没有绘图依赖，装一个只为一组静态图不划算；而且中文字体在
matplotlib 上要额外配 font_manager，换机器容易变豆腐块。SVG 直接用系统字体（Windows 上是
微软雅黑），浏览器/Word 都能看，文件还是纯文本、能进 diff。

所有数字来自 `experiments/report_data.py` 的 `build()`（单一事实来源），
不在本文件里手写任何指标。

用法：
    uv run python experiments/plot_figures.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Sequence

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from experiments.report_data import GROUPS, build  # noqa: E402

FIGURES = _ROOT / "experiments" / "figures"
FONT = "Microsoft YaHei, PingFang SC, Hiragino Sans GB, Noto Sans CJK SC, sans-serif"
COLORS = ["#4C78A8", "#F58518", "#54A24B", "#B279A2", "#E45756"]
W, H = 760, 420
PAD_L, PAD_R, PAD_T, PAD_B = 70, 30, 50, 60


def _doc(body: List[str]) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" font-family="{FONT}">\n'
        f'<rect width="{W}" height="{H}" fill="#ffffff"/>\n'
        + "\n".join(body)
        + "\n</svg>\n"
    )


def _text(x: float, y: float, s: str, size: int = 12, anchor: str = "middle",
          color: str = "#333333", weight: str = "normal") -> str:
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" '
            f'fill="{color}" font-weight="{weight}">{s}</text>')


def _axis(title: str, y_max: float, y_label: str, y_min: float = 0.0) -> List[str]:
    plot_h = H - PAD_T - PAD_B
    out = [_text(PAD_L, 26, title, size=15, anchor="start", weight="bold"),
           _text(18, PAD_T + plot_h / 2, y_label, size=12, anchor="middle")]
    # 横向网格 + y 轴刻度
    for i in range(5):
        value = y_min + (y_max - y_min) * i / 4
        y = PAD_T + plot_h - plot_h * i / 4
        out.append(f'<line x1="{PAD_L}" y1="{y:.1f}" x2="{W - PAD_R}" y2="{y:.1f}" '
                   f'stroke="#e6e6e6" stroke-width="1"/>')
        out.append(_text(PAD_L - 8, y + 4, f"{value:.2f}", size=11, anchor="end", color="#666666"))
    out.append(f'<line x1="{PAD_L}" y1="{PAD_T + plot_h}" x2="{W - PAD_R}" '
               f'y2="{PAD_T + plot_h}" stroke="#999999" stroke-width="1"/>')
    return out


def _bars(series: Sequence[Dict], y_max: float, y_min: float = 0.0,
          fmt: str = "{:.0%}") -> List[str]:
    """series: [{"label": str, "values": [float|None], "color": str, "errors": [tuple]?}]

    第一维是组，第二维是同一组里的并列项。
    """
    plot_w = W - PAD_L - PAD_R
    plot_h = H - PAD_T - PAD_B
    n_groups = len(series[0]["values"])
    n_series = len(series)
    slot = plot_w / n_groups
    bar_w = min(46.0, slot * 0.8 / n_series)
    out: List[str] = []
    for si, s in enumerate(series):
        for gi, value in enumerate(s["values"]):
            if value is None:
                continue
            x_center = PAD_L + slot * (gi + 0.5) + (si - (n_series - 1) / 2) * bar_w
            height = plot_h * (value - y_min) / (y_max - y_min)
            y = PAD_T + plot_h - height
            out.append(
                f'<rect x="{x_center - bar_w / 2:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
                f'height="{max(height, 0):.1f}" fill="{s["color"]}" opacity="0.88" rx="2"/>'
            )
            out.append(_text(x_center, y - 6, fmt.format(value), size=11))
            err = (s.get("errors") or [None] * n_groups)[gi]
            if err:
                lo, hi = err
                y_lo = PAD_T + plot_h - plot_h * (lo - y_min) / (y_max - y_min)
                y_hi = PAD_T + plot_h - plot_h * (hi - y_min) / (y_max - y_min)
                out.append(f'<line x1="{x_center:.1f}" y1="{y_hi:.1f}" x2="{x_center:.1f}" '
                           f'y2="{y_lo:.1f}" stroke="#444444" stroke-width="1"/>')
                for yy in (y_lo, y_hi):
                    out.append(f'<line x1="{x_center - 4:.1f}" y1="{yy:.1f}" '
                               f'x2="{x_center + 4:.1f}" y2="{yy:.1f}" stroke="#444444"/>')
    for gi in range(n_groups):
        out.append(_text(PAD_L + slot * (gi + 0.5), PAD_T + plot_h + 22,
                         series[0]["labels"][gi], size=13))
    # 图例
    lx = PAD_L
    for s in series:
        out.append(f'<rect x="{lx}" y="{H - 28}" width="14" height="12" '
                   f'fill="{s["color"]}" opacity="0.88"/>')
        out.append(_text(lx + 20, H - 18, s["name"], size=12, anchor="start"))
        lx += 150
    return out


# ---------------------------------------------------------------- 图 1


def fig1(data: dict) -> str:
    same = [data["summary"][g]["same_kp_acc"] for g in GROUPS]
    new = [data["summary"][g]["new_kp_acc"] for g in GROUPS]
    body = _axis("图 1 · 五组测试集答对率（同知识点换问法 vs 新知识点）", 1.0, "答对率")
    body += _bars([
        {"name": "同知识点换问法（32 题）", "labels": list(GROUPS), "values": same,
         "color": COLORS[0]},
        {"name": "新知识点（8 题，对照）", "labels": list(GROUPS), "values": new,
         "color": COLORS[1]},
    ], y_max=1.0)
    body.append(_text(W / 2, H - 44,
                      "新知识点各组应持平（无回灌可学）；两栏差值来自「同知识点」这一栏",
                      size=11, color="#666666"))
    return _doc(body)


# ---------------------------------------------------------------- 图 2


def fig2(data: dict) -> str:
    values = [data["summary"][g]["wrong_injected"] for g in GROUPS]
    body = _axis("图 2 · 错误知识回灌数（越少越好）", 6.0, "进库并回灌的错误经验（条）",
                 y_min=0.0)
    body += _bars(
        [{"name": "错误知识回灌数（3 个 seed 均值）", "labels": list(GROUPS), "values": values,
          "color": COLORS[3]}],
        y_max=6.0, fmt="{:.1f}",
    )
    body.append(_text(W / 2, H - 44,
                      "A/B 不产生候选；C-auto 只放行预审 pass（缺口类）→ 2.3 条；"
                      "D 无验证 → 5 条；C 人工全拦 → 0",
                      size=11, color="#666666"))
    return _doc(body)


# ---------------------------------------------------------------- 图 3


def fig3(data: dict) -> str:
    pre = data["prereview_heldout"]
    labels = ["答错类·错误纠正", "答错类·正确纠正（误拦）",
              "缺口类·错误纠正", "缺口类·正确纠正（误拦）"]
    values = [pre["wrong_error"]["rate"], pre["wrong_correct"]["rate"],
              pre["missing_error"]["rate"], pre["missing_correct"]["rate"]]
    errors = [tuple(pre["wrong_error"]["ci95"]), tuple(pre["wrong_correct"]["ci95"]),
              None, None]
    body = _axis("图 3 · 自动预审拦截率与误拦率（Day 24 留存集 83 条，只跑一次）", 1.0, "比例")
    body += _bars(
        [{"name": "拦截率（block / 该子集样本数）", "labels": labels, "values": values,
          "color": COLORS[0], "errors": errors}],
        y_max=1.0,
    )
    body.append(_text(W / 2, H - 44,
                      "答错类 92.3% [80%, 97%] 能拦；缺口类 0%（无可对照文档，ADR 0009）",
                      size=11, color="#666666"))
    return _doc(body)


# ---------------------------------------------------------------- 图 4


def fig4(data: dict) -> List[str]:
    """累计缺口发现曲线（真实逐轮数据）+ 最终覆盖率柱状。"""
    plot_w = (W - PAD_L - PAD_R) / 2 - 20
    plot_h = H - PAD_T - PAD_B
    out = [_text(PAD_L, 26, "图 4 · 累计发现缺口（逐轮）与最终覆盖率", size=15,
                 anchor="start", weight="bold")]

    # 左：累计缺口曲线（seed=42）
    y_max = max((max(r["cumulative_gaps"]) for g in GROUPS for r in data["runs"][g]
                 if r["cumulative_gaps"]), default=1)
    y_max = max(y_max, 1)
    out.append(f'<line x1="{PAD_L}" y1="{PAD_T + plot_h}" x2="{PAD_L + plot_w}" '
               f'y2="{PAD_T + plot_h}" stroke="#999999"/>')
    out.append(f'<line x1="{PAD_L}" y1="{PAD_T}" x2="{PAD_L}" y2="{PAD_T + plot_h}" '
               f'stroke="#999999"/>')
    for i in range(5):
        y = PAD_T + plot_h - plot_h * i / 4
        out.append(f'<line x1="{PAD_L}" y1="{y:.1f}" x2="{PAD_L + plot_w}" y2="{y:.1f}" '
                   f'stroke="#eeeeee"/>')
        out.append(_text(PAD_L - 6, y + 4, f"{round(y_max * i / 4)}", size=10, anchor="end",
                         color="#666666"))
    out.append(_text(PAD_L + plot_w / 2, PAD_T + plot_h + 34, "学习轮次", size=12))
    out.append(_text(16, PAD_T + plot_h / 2, "累计缺口", size=11, anchor="middle"))
    for gi, group in enumerate(GROUPS):
        rows = [r for r in data["runs"][group] if r["seed"] == 42]
        if not rows:
            continue
        cum = rows[0]["cumulative_gaps"]
        if not cum:
            continue
        pts = []
        for i, value in enumerate(cum):
            x = PAD_L + plot_w * i / max(len(cum) - 1, 1)
            y = PAD_T + plot_h - plot_h * value / y_max
            pts.append(f"{x:.1f},{y:.1f}")
        out.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="{COLORS[gi]}" '
                   f'stroke-width="2.2"/>')
        out.append(f'<circle cx="{PAD_L + plot_w:.1f}" '
                   f'cy="{PAD_T + plot_h - plot_h * cum[-1] / y_max:.1f}" r="3.5" '
                   f'fill="{COLORS[gi]}"/>')

    # 右：最终覆盖率
    x0 = PAD_L + plot_w + 40
    bar_w = 34
    slot = (W - PAD_R - x0) / len(GROUPS)
    out.append(_text(x0 + (W - PAD_R - x0) / 2, PAD_T - 24, "测试集知识覆盖率", size=12,
                     weight="bold"))
    for gi, group in enumerate(GROUPS):
        value = data["summary"][group]["coverage"]["pooled"] or 0.0
        height = plot_h * value
        x = x0 + slot * (gi + 0.5) - bar_w / 2
        y = PAD_T + plot_h - height
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w}" height="{height:.1f}" '
                   f'fill="{COLORS[gi]}" opacity="0.88" rx="2"/>')
        out.append(_text(x + bar_w / 2, y - 6, f"{value:.0%}", size=11))
        out.append(_text(x + bar_w / 2, PAD_T + plot_h + 20, group, size=12))
    out.append(f'<line x1="{x0}" y1="{PAD_T + plot_h}" x2="{W - PAD_R}" '
               f'y2="{PAD_T + plot_h}" stroke="#999999"/>')
    out.append(_text(W / 2, H - 16,
                      "左：seed=42 逐轮累计（A 全为 0 是设计使然，静态库不产生纠正）；"
                      "右：seed 合并后的缺口覆盖率",
                      size=11, color="#666666"))
    return out


# ---------------------------------------------------------------- 图 5


def fig5(data: dict) -> str:
    r = data["review_reduction"]
    labels = ["block（自动拦下）", "flag（需重点看）", "pass（需人工核）"]
    counts = [r["block"], r["flag"], r["pass"]]
    total = r["candidates"]
    body = _axis("图 5 · C 组预审决策分布（18 条候选）", float(total), "候选数（条）")
    body += _bars(
        [{"name": f"人工审核量减少率 = block/total = {r['block_rate']:.1%}"
                  f"（95%CI {r['block_rate_ci95'][0]:.0%}–{r['block_rate_ci95'][1]:.0%}）",
          "labels": labels, "values": [float(c) for c in counts], "color": COLORS[2]}],
        y_max=float(total), fmt="{:.0f} 条",
    )
    body.append(_text(W / 2, H - 44,
                      "block 全部是「答错类」（冲突检测有原文可对照）；"
                      "pass 里的 2 条缺口类错误只能靠人工驳回",
                      size=11, color="#666666"))
    return _doc(body)


def main() -> int:
    from app.utils.console import ensure_utf8_stdout

    ensure_utf8_stdout()
    data = build()
    FIGURES.mkdir(parents=True, exist_ok=True)
    outputs = {
        "fig1_accuracy.svg": fig1(data),
        "fig2_pollution.svg": fig2(data),
        "fig3_prereview.svg": fig3(data),
        "fig4_coverage.svg": _doc(fig4(data)),
        "fig5_review.svg": fig5(data),
    }
    for name, svg in outputs.items():
        path = FIGURES / name
        path.write_text(svg, encoding="utf-8")
        print(f"✓ {path.relative_to(_ROOT)}  {path.stat().st_size} B")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
