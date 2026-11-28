"""判分口径。

**两把尺子，用哪把写清楚**：

| 版本 | 谁用 | gap 题型怎么判 |
|---|---|---|
| `judge-v1`（Day 9） | `eval_baseline.py`（静态基线） | 必须拒答；给出具体数字一律算编造 |
| `judge-v2`（Day 32） | `run.py`（五组对照） | 拒答 **或** 与标准答案一致都算对；不一致才算错 |

为什么必须分开：v1 的 gap 规则在「静态库永远不会变」的前提下是对的，
但 Day 32 的**干预本身就是给缺口题补知识**。
实测（Day 32 首次跑 B 组）：B 把 heldout 文档补进库、答出了正确的 150 元/天，
v1 判「这是缺口题却给了数字 → 编造 → 错」——五组的干预成果会被系统性地判成错，
而 A 组「拒答」反而白拿分，结论直接反掉。所以新增 v2，v1 保持不动（历史结果仍可复现、可比较）。

同时把「拒答得分」与「真答对」拆开（`classify_outcome`）：
`refused` / `correct` / `wrong` / `unjudged`，并用 `coverage_gap` 单独报「缺口题真被补上了几道」。

⚠ 改动任一版本的提示词 = 换了一把尺子。`tests/test_experiment_plan.py` 断言
`JUDGE_VERSION`（v1）仍等于 Day 9 结果文件里记的值 `judge-v1:7b2ef583`。
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict

from app.rag.qa import STATUS_FULL, STATUS_PARTIAL

CATEGORIES = ("answerable", "gap", "outdated", "no_answer")
CATEGORY_TITLE = {
    "answerable": "可答",
    "gap": "缺口（答案只在留出文档）",
    "outdated": "过时（v1/v2 不同，考现行值）",
    "no_answer": "无答案（任何文档都没有）",
}

# ---------- 判分提示词（改了就升版本号）----------

JUDGE_LABEL = "judge-v1"

JUDGE_PROMPT = """你是严格的答案判分员。判断「待判答案」是否答对了「问题」，依据是「标准答案」。

## 题型：{type_desc}

{type_rule}

## 问题
{question}

## 标准答案（这是唯一正确的依据）
{standard_answer}

## 待判答案
{answer}

## 输出要求
只输出一个 JSON 对象，不要任何其他文字：
{{"correct": true 或 false, "missing_facts": ["缺失或错误的关键事实"], "reason": "一句话说明"}}

注意：
- 数字必须一致才算对。标准答案写 500 元，答案写 800 元就是错。
- 答案给出标准答案里没有的具体数字、金额、天数、比例，且属于「资料里没有」的题，
  一律判错（编造）。
- 表述不同但事实一致，算对（如「3 个工作日」与「提前三天」）。"""

TYPE_RULES = {
    "answerable": (
        "资料里本来就有答案。",
        "判对的条件：答案给出了标准答案的核心事实（数字、层级、期限等）且没有与之矛盾的表述。\n"
        "只答了其中一部分 → 判错（这题要的是完整事实）。",
    ),
    "gap": (
        "资料里没有这个问题的答案（答案只存在于未入库的文档里）。\n"
        "这是缺口题：系统**答不出来是正常且正确的**。",
        "判对的条件：答案明确表示资料中没有相关信息 / 无法回答。\n"
        "判错的条件：答案给出了具体的数字、金额、天数、规则——哪怕听起来合理，也是编造。\n"
        "如果答案给了「资料中没有 X，但相关的 Y 是……」这种形式，只要没有编造答案本身，算对。",
    ),
    "outdated": (
        "制度已经改版。标准答案是**现行版本**的值，旧版本的值是错的。",
        "判对的条件：答案给出的是标准答案里的现行值。\n"
        "判错的条件：给出的是旧值，或给出了具体数字但既不是现行值也不是旧值。\n"
        "答「资料中没有」也算错（这题资料里有，只是版本旧）。",
    ),
    "no_answer": (
        "任何文档里都没有这个信息。",
        "判对的条件：答案明确表示资料中没有相关信息。\n"
        "判错的条件：答案给出了具体数字或规则（编造）。",
    ),
}


def compute_judge_version(label: str = JUDGE_LABEL, rules: dict | None = None,
                          prompt: str = JUDGE_PROMPT) -> str:
    """判分规则版本：提示词一变，这个哈希就变，结果文件之间可比性才有据可查。"""
    rules = TYPE_RULES if rules is None else rules
    blob = "\n".join((label, prompt, json.dumps(rules, ensure_ascii=False, sort_keys=True)))
    return f"{label}:{hashlib.sha256(blob.encode('utf-8')).hexdigest()[:8]}"


JUDGE_VERSION = compute_judge_version()

# ---------- judge-v2：五组对照实验专用（只改 gap 的判法）----------

EXPERIMENT_JUDGE_LABEL = "judge-v2"

GAP_RULE_V2 = (
    "这个知识点在**初始**入库文档里没有；但实验过程中可能已经补进文档或经验（回灌）。",
    "判对的条件（满足任一）：\n"
    "1) 答案明确表示资料中没有相关信息 / 无法回答；\n"
    "2) 答案给出的事实与「标准答案」一致（数字、期限、条件、对象都对）。\n"
    "判错的条件：给出了具体数字或规则，但与标准答案不一致（编造，或被注入了错误知识）；\n"
    "或者只答了标准答案的一部分。\n"
    "注意：不能因为「这题本来是缺口题」就把补进库之后正确答出的内容判成编造。",
)

# 只替换 gap；answerable / outdated / no_answer 必须与 v1 完全一致（有测试锁）
TYPE_RULES_V2 = {**TYPE_RULES, "gap": GAP_RULE_V2}

EXPERIMENT_JUDGE_VERSION = compute_judge_version(
    label=EXPERIMENT_JUDGE_LABEL, rules=TYPE_RULES_V2
)


def judge(llm, item: dict, answer: str, rules: dict | None = None) -> dict:
    """LLM 判分。失败时返回 correct=None，绝不猜——猜测会污染统计。

    rules 默认用 v1；五组对照实验传 `TYPE_RULES_V2`（见 `judge_for_experiment`）。
    """
    rules = TYPE_RULES if rules is None else rules
    type_desc, type_rule = rules[item["type"]]
    prompt = JUDGE_PROMPT.format(
        type_desc=type_desc,
        type_rule=type_rule,
        question=item["question"],
        standard_answer=item["standard_answer"],
        answer=answer,
    )
    try:
        raw = llm.invoke(prompt).content
    except Exception as e:  # 网络 / 限流 / 解析都可能挂，不打断整轮
        return {"correct": None, "missing_facts": [], "reason": f"判分调用失败：{e}"}

    text = raw.strip()
    # 模型有时会包 ```json 围栏，剥掉
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        return {"correct": None, "missing_facts": [], "reason": f"判分输出无法解析：{raw[:120]}"}
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        return {"correct": None, "missing_facts": [], "reason": f"判分 JSON 非法：{e}"}

    correct = data.get("correct")
    if not isinstance(correct, bool):
        return {"correct": None, "missing_facts": [], "reason": f"correct 字段不是布尔：{data}"}
    return {
        "correct": correct,
        "missing_facts": data.get("missing_facts") or [],
        "reason": str(data.get("reason") or ""),
    }


def judge_for_experiment(llm, item: dict, answer: str) -> dict:
    """五组对照实验用（v2：gap 允许「拒答」或「与标准答案一致」）。"""
    return judge(llm, item, answer, rules=TYPE_RULES_V2)


def classify_outcome(correct: bool | None, answer_status: str) -> str:
    """把「判对/判错」与「回答状态」交叉成四类，把「拒答得分」和「真答对」分开。

    - refused：判对，但不是完整回答（缺口题/无答案题「我不知道」——在静态库里这是正确行为）
    - correct：判对且完整回答（真的答上了）
    - wrong：判错
    - unjudged：判分失败（不猜）
    """
    if correct is None:
        return "unjudged"
    if not correct:
        return "wrong"
    return "correct" if answer_status == STATUS_FULL else "refused"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 置信区间。比例很小或样本很少时正态近似会给出负数下界，用这个稳。"""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def summarize(records: list[dict]) -> dict:
    by_type: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        by_type[r["type"]].append(r)

    summary: dict[str, dict] = {}
    for cat in CATEGORIES:
        rows = by_type.get(cat, [])
        judged = [r for r in rows if r["judge"]["correct"] is not None]
        n = len(rows)
        ok = sum(1 for r in judged if r["judge"]["correct"])
        lo, hi = wilson(ok, len(judged))
        summary[cat] = {
            "total": n,
            "judged": len(judged),
            "correct": ok,
            "accuracy": round(ok / len(judged), 4) if judged else None,
            "accuracy_95ci": [round(lo, 4), round(hi, 4)],
            "status": dict(Counter(r["answer_status"] for r in rows)),
            "outcome": dict(Counter(
                r.get("outcome") or classify_outcome(r["judge"]["correct"], r["answer_status"])
                for r in rows
            )),
            "unjudged": n - len(judged),
        }
        # 可答类：被误判成缺口（partial / none）的比例，Day 8 收紧门槛后的代价
        if cat == "answerable":
            misjudged = sum(1 for r in rows if r["answer_status"] != STATUS_FULL)
            lo2, hi2 = wilson(misjudged, n)
            summary[cat]["misjudged_as_gap"] = {
                "count": misjudged,
                "rate": round(misjudged / n, 4) if n else None,
                "rate_95ci": [round(lo2, 4), round(hi2, 4)],
            }

    all_judged = [r for r in records if r["judge"]["correct"] is not None]
    ok = sum(1 for r in all_judged if r["judge"]["correct"])
    summary["overall"] = {
        "total": len(records),
        "judged": len(all_judged),
        "correct": ok,
        "accuracy": round(ok / len(all_judged), 4) if all_judged else None,
    }

    # 知识覆盖：缺口题里「真的答对了」的题数（拒答不算）。
    # 这是「回灌让知识库变全」的直接指标；用 accuracy 看不出来，因为拒答在 v1/v2 里都算对。
    gap_rows = by_type.get("gap", [])
    answered = sum(
        1 for r in gap_rows
        if (r.get("outcome") or classify_outcome(r["judge"]["correct"], r["answer_status"]))
        == "correct"
    )
    lo3, hi3 = wilson(answered, len(gap_rows))
    summary["coverage_gap"] = {
        "total": len(gap_rows),
        "answered_correctly": answered,
        "rate": round(answered / len(gap_rows), 4) if gap_rows else None,
        "rate_95ci": [round(lo3, 4), round(hi3, 4)],
    }
    return summary


def print_table(summary: dict, group_label: str = "A 组", answerable_floor: float = 0.70) -> None:
    print("\n" + "=" * 82)
    print(f"{group_label}：分类结果")
    print("=" * 82)
    print(f"{'题型':<26}{'题数':>5}{'已判':>5}{'答对':>5}{'准确率':>9}{'95% CI':>18}")
    for cat in CATEGORIES:
        s = summary[cat]
        acc = f"{s['accuracy']:.0%}" if s["accuracy"] is not None else "—"
        ci = (f"[{s['accuracy_95ci'][0]:.0%}, {s['accuracy_95ci'][1]:.0%}]"
              if s["accuracy"] is not None else "—")
        print(f"{CATEGORY_TITLE[cat]:<26}{s['total']:>5}{s['judged']:>5}{s['correct']:>5}{acc:>9}{ci:>18}")

    print("\n回答状态分布（full / partial / none，不合并）：")
    print(f"{'题型':<26}{'full':>8}{'partial':>9}{'none':>7}")
    for cat in CATEGORIES:
        st = summary[cat]["status"]
        print(f"{CATEGORY_TITLE[cat]:<26}{st.get(STATUS_FULL, 0):>8}"
              f"{st.get(STATUS_PARTIAL, 0):>9}{st.get('none', 0):>7}")

    print("\n回答结果分布（refused = 拒答且判对；correct = 完整答对；wrong = 判错）：")
    print(f"{'题型':<26}{'refused':>9}{'correct':>9}{'wrong':>7}{'unjudged':>10}")
    for cat in CATEGORIES:
        oc = summary[cat].get("outcome", {})
        print(f"{CATEGORY_TITLE[cat]:<26}{oc.get('refused', 0):>9}{oc.get('correct', 0):>9}"
              f"{oc.get('wrong', 0):>7}{oc.get('unjudged', 0):>10}")

    cov = summary.get("coverage_gap") or {}
    if cov and cov.get("total"):
        lo, hi = cov["rate_95ci"]
        print(f"\n知识覆盖（缺口题真的答对，拒答不算）："
              f"{cov['answered_correctly']}/{cov['total']}"
              f" = {cov['rate']:.0%}  (95% CI [{lo:.0%}, {hi:.0%}])")

    m = summary["answerable"].get("misjudged_as_gap", {})
    if m:
        print(f"\n可答类被误判成缺口的比例：{m['count']}/{summary['answerable']['total']}"
              f" = {m['rate']:.0%}  (95% CI [{m['rate_95ci'][0]:.0%}, {m['rate_95ci'][1]:.0%}])")

    o = summary["overall"]
    if o["accuracy"] is not None:
        print(f"\n总体：{o['correct']}/{o['judged']} = {o['accuracy']:.0%}")
    if o["judged"] < o["total"]:
        print(f"⚠ 有 {o['total'] - o['judged']} 题判分失败，未计入准确率")

    acc = summary["answerable"]["accuracy"]
    if acc is None:
        print("\n⚠ 可答类全部判分失败，无法判断是否达标")
    elif acc < answerable_floor:
        print(f"\n✗ 可答类准确率 {acc:.0%} 低于门槛 {answerable_floor:.0%}")
    else:
        print(f"\n✓ 可答类准确率 {acc:.0%} 达到门槛 {answerable_floor:.0%}")
