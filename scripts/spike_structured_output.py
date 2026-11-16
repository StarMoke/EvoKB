#!/usr/bin/env python3
"""Spike：DeepSeek 的结构化输出（Day 14 候选提取 / Day 15 比对 / Day 22 冲突检测都要用）

要回答的问题：
  1. LangChain 的 with_structured_output 默认方法（json_schema）DeepSeek 支持吗？
  2. function_calling / json_mode 各自稳不稳（每种方法 × 每个 schema × 20 个不同输入）？
  3. 之后该用哪种方法？

注意：
  - 关掉 LLM 缓存。相同输入命中缓存会让成功率虚高，spike 测的是真实调用
  - 20 个输入互不相同，不会彼此命中缓存
  - 成功 = 没抛异常 + 返回了 Pydantic 对象（Literal 枚举值合法）。返回 None 也算失败
  - 冲突检测另外记一个「判断是否正确」的准确率，仅供参考，不是 spike 的通过条件

用法: python scripts/spike_structured_output.py
结果: experiments/results/spike_structured_output.json
"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Literal, Optional

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from pydantic import BaseModel, Field  # noqa: E402

from app.config import settings  # noqa: E402

settings.llm_cache_enabled = False  # 必须在创建 LLM 之前

from app.llm.client import get_llm  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

PASS_RATE = 0.95
WORKERS = 5


# ---------- 两个真实用到的 schema ----------


class Candidate(BaseModel):
    """设计文档 §4.3：从用户纠正里提取候选知识"""

    title: str = Field(description="一句话知识标题")
    content: str = Field(description="知识正文，只能包含用户纠正里出现的事实")
    source: Literal["correction", "manual"]
    relation: Literal["new", "update", "conflict"]
    scope: str = Field(description="适用范围，没有明确范围就写「全员」")
    evidence: List[str] = Field(description="证据：用户纠正里的原话片段")


class Verdict(BaseModel):
    """设计文档 §4.4 ①：冲突检测的单段判断"""

    verdict: Literal["矛盾", "一致", "无关"]
    reason: str = Field(description="一句话理由")
    conflicting_quote: Optional[str] = Field(default=None, description="矛盾时引用资料原文")


CORRECTIONS = [
    "迟到 30 分钟以内其实不扣工资，只是记录一下。",
    "远程办公每周最多可以申请 2 天，要提前一天在 OA 里提交。",
    "实习生的转正答辩由技术和 HR 两轮面试组成，7 个工作日内安排。",
    "出差住宿超标的话，要先找总监审批，不是部门经理。",
    "公司的年假可以跨年结转，最多结转 5 天。",
    "VPN 账号离职当天就会被注销，不用单独申请。",
    "采购 3 万元以下的办公设备，部门经理就能批，不需要走招标。",
    "报销发票抬头必须是公司全称，个人抬头一律不给报销。",
    "加班调休必须在 3 个月内用完，过期作废。",
    "新员工入职第一周内要完成信息安全培训，否则账号会被冻结。",
    "市内打车每次超过 100 元要在报销单里写明事由。",
    "试用期员工也有年假，按入职月份折算。",
    "代码仓库的权限由直属上级审批，不是 IT 部门审批。",
    "餐饮补贴每天 20 元，随工资发放，不用报销。",
    "招待客户的费用单次超过 800 元要总监签字。",
    "股权激励的归属期是 4 年，每年归属 25%。",
    "病假超过 3 天需要提供医院证明。",
    "出差期间的业务通话费每天不超过 30 元，凭话费明细报销。",
    "公司健身房工作日晚上 6 点到 10 点免费开放。",
    "转岗员工的年假工龄连续计算，不会清零。",
]

# (候选知识, 资料原文, 预期判断) —— 预期由人工按语料核对
CHUNKS = {
    "住宿": "一线城市（北上广深）员工级住宿标准 500 元/晚。",
    "报销": "出差结束后 10 个工作日内完成报销，逾期视为自愿放弃。",
    "年假": "年假天数：1–3 年 5 天；3–10 年 10 天；10 年以上 15 天。",
    "密码": "密码每 90 天强制更新一次，长度不少于 8 位。",
    "采购": "5000 元以内由部门经理审批；5000–50000 元由部门总监审批；"
            "50000–200000 元由总经理审批。",
    "试用期": "试用期：1 年合同 3 个月；2 年合同 3–6 个月；3 年合同 6 个月。",
    "迟到": "迟到 30 分钟以内记录，当月累计 3 次扣半天年假。",
    "体检": "体检每年一次，费用不超过 1500 元。",
}
PAIRS = [
    ("一线城市员工住宿标准是 800 元/晚", "住宿", "矛盾"),
    ("北上广深员工级住宿每晚 500 元", "住宿", "一致"),
    ("出差报销的期限是 15 个工作日", "报销", "矛盾"),
    ("出差回来 10 个工作日内要报销", "报销", "一致"),
    ("工龄满 5 年的员工有 12 天年假", "年假", "矛盾"),
    ("工龄 10 年以上年假 15 天", "年假", "一致"),
    ("密码 60 天需要更换一次", "密码", "矛盾"),
    ("密码至少 8 位", "密码", "一致"),
    ("8 万元的采购由总经理审批", "采购", "一致"),
    ("8 万元的采购由部门总监审批", "采购", "矛盾"),
    ("两年期合同的试用期最长 6 个月", "试用期", "一致"),
    ("一年期合同的试用期是 6 个月", "试用期", "矛盾"),
    ("迟到 10 分钟会被扣一天工资", "迟到", "矛盾"),
    ("迟到 30 分钟以内只做记录", "迟到", "一致"),
    ("体检费用上限是 2000 元", "体检", "矛盾"),
    ("公司年会每年一月举办", "住宿", "无关"),
    ("远程办公每周最多 2 天", "年假", "无关"),
    ("新员工入职 1 个工作日内开通账号", "采购", "无关"),
    ("实习生转正需要实习满 3 个月", "试用期", "无关"),
    ("餐饮补贴每天 100 元", "报销", "无关"),
]

CANDIDATE_SYSTEM = (
    "你是企业知识库编辑。根据【用户纠正】提取一条结构化候选知识。"
    "只能使用用户纠正里出现的事实，不得补充任何其他信息。"
    "输出 JSON，字段：title, content, source(correction 或 manual), "
    "relation(new / update / conflict), scope, evidence(字符串数组)。"
)
VERDICT_SYSTEM = (
    "判断【候选知识】与【资料】的关系。矛盾=同一事项给出了不同的结论或数字；"
    "一致=同一事项且结论相同；无关=不是同一事项。"
    "输出 JSON，字段：verdict(矛盾 / 一致 / 无关), reason, "
    "conflicting_quote(矛盾时填资料原文，否则 null)。"
)


def candidate_messages(i: int):
    return [("system", CANDIDATE_SYSTEM), ("user", f"【用户纠正】{CORRECTIONS[i]}")]


def verdict_messages(i: int):
    cand, chunk_key, _ = PAIRS[i]
    return [("system", VERDICT_SYSTEM),
            ("user", f"【候选知识】{cand}\n【资料】{CHUNKS[chunk_key]}")]


SCHEMAS = {
    "candidate": (Candidate, candidate_messages, len(CORRECTIONS)),
    "verdict": (Verdict, verdict_messages, len(PAIRS)),
}
METHODS = ["function_calling", "json_mode"]


def run_one(schema, make_messages, i, method):
    llm = get_llm()
    runnable = llm.with_structured_output(schema, method=method) if method else \
        llm.with_structured_output(schema)
    start = time.perf_counter()
    try:
        out = runnable.invoke(make_messages(i))
        ok = isinstance(out, schema)
        err = None if ok else f"返回了 {type(out).__name__}（不是 {schema.__name__}）"
    except Exception as e:  # noqa: BLE001 —— spike 要记录一切失败原因
        out, ok, err = None, False, f"{type(e).__name__}: {str(e)[:160]}"
    return {"i": i, "ok": ok, "error": err, "seconds": time.perf_counter() - start,
            "output": out.model_dump() if ok else None}


def run_batch(schema, make_messages, n, method):
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        return list(pool.map(lambda i: run_one(schema, make_messages, i, method), range(n)))


def summarize(rows):
    n = len(rows)
    ok = sum(r["ok"] for r in rows)
    return {
        "n": n, "ok": ok, "rate": ok / n if n else 0.0,
        "avg_seconds": sum(r["seconds"] for r in rows) / n if n else 0.0,
        "errors": sorted({r["error"] for r in rows if r["error"]})[:3],
    }


def main():
    results = {"model": settings.llm_model, "pass_rate": PASS_RATE,
               "default_method": {}, "runs": {}}

    print("=" * 70)
    print("1) 默认方法（不传 method，LangChain 默认 json_schema）——只试 3 次，看支不支持")
    print("=" * 70)
    for name, (schema, make, _) in SCHEMAS.items():
        rows = run_batch(schema, make, 3, method=None)
        s = summarize(rows)
        results["default_method"][name] = s
        print(f"  {name:<10} {s['ok']}/{s['n']} 成功 | 错误: {s['errors'][:1]}")

    for method in METHODS:
        print("\n" + "=" * 70)
        print(f"2) method={method}（每个 schema 各 20 个不同输入）")
        print("=" * 70)
        results["runs"][method] = {}
        for name, (schema, make, n) in SCHEMAS.items():
            rows = run_batch(schema, make, n, method)
            s = summarize(rows)
            if name == "verdict":  # 冲突检测另记判断是否正确（仅供参考）
                right = sum(1 for r in rows
                            if r["ok"] and r["output"]["verdict"] == PAIRS[r["i"]][2])
                s["verdict_correct"] = right
                s["verdict_accuracy"] = right / n
                wrong = [(PAIRS[r["i"]][0], PAIRS[r["i"]][2], r["output"]["verdict"])
                         for r in rows if r["ok"] and r["output"]["verdict"] != PAIRS[r["i"]][2]]
                s["verdict_mistakes"] = wrong
            results["runs"][method][name] = s
            line = (f"  {name:<10} {s['ok']}/{s['n']} 成功 ({s['rate']:.0%})"
                    f" | 平均 {s['avg_seconds']:.1f}s")
            if "verdict_accuracy" in s:
                line += f" | 判断正确 {s['verdict_correct']}/{n}"
            print(line)
            for e in s["errors"]:
                print(f"      ✗ {e}")
            for cand, exp, got in s.get("verdict_mistakes", []):
                print(f"      · 判错：「{cand}」预期 {exp}，实际 {got}")

    best = {m: min(results["runs"][m][k]["rate"] for k in SCHEMAS) for m in METHODS}
    chosen = max(best, key=best.get)
    results["recommended_method"] = chosen if best[chosen] >= PASS_RATE else None
    results["worst_schema_rate_by_method"] = best

    out_dir = _PROJECT_ROOT / "experiments" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "spike_structured_output.json"
    out_file.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 70)
    for m in METHODS:
        print(f"{m:<18} 两个 schema 里最差的成功率: {best[m]:.0%}")
    verdict = f"推荐 method={chosen}" if best[chosen] >= PASS_RATE else "两种方法都没达到 95%"
    print(f"结论（通过线 {PASS_RATE:.0%}）：{verdict}")
    print(f"结果已写入 {out_file.relative_to(_PROJECT_ROOT)}")
    print("=" * 70)
    if best[chosen] < PASS_RATE:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
