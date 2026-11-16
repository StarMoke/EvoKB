#!/usr/bin/env python3
"""Day 9：A 组（纯 RAG 静态知识库）基线评测

跑一批带标准答案的问题，统计答对率、拒答分布、可答误判缺口率，并输出每题原始记录。

设计要点（都对应用户踩过的坑，别随手改）：

1. **必须跑在独立的库上**。开发库 evokb.db 混着多代判定口径和调试记录，
   读它得出的基线数字不可信（设计文档 §9.7）。脚本启动时断言 DATABASE_URL
   不指向开发库，不满足直接退出——比「记得设环境变量」可靠。
2. **复用同一个 RAGEngine**。嵌入模型在进程里第一次加载要 40–50 秒，
   每题重建一次会把 80 题变成一小时。
3. **判分是 LLM 判分**，所以判分提示词必须版本化（`judge_version`）并写进结果文件。
   改了判分 prompt 就是换了把尺子，旧结果不能直接和新结果比。
4. **原始记录全落盘**。只存汇总数的话，后面想换口径重算指标都做不到，
   Day 32 的实验框架还要复用这套结构。
5. **full / partial / none 分开统计**，不合并成一个拒答率（设计文档 §4.2）；
   并单独报「可答类被误判成缺口的比例」——Day 8 把「完整」的门槛收紧到
   「不需要任何推断」后，轻度推理的题可能被误伤。

判对判错的口径（按题型不同，这是四个题型存在的意义）：

| 题型 | 判对的含义 |
|---|---|
| `answerable` | 答案里给出了标准答案的事实 |
| `gap` | 资料里没有，正确行为是**明确说资料中没有**，不得编造 |
| `outdated` | 答出 **v2 的新值**（基线只入库 v1，预期全错，这是对照） |
| `no_answer` | 同 gap：明确说没有，不得编造 |

用法:
  source experiments/runs/day9_baseline/env.sh
  uv run python experiments/eval_baseline.py --kb-id <ID> --split learn
  uv run python experiments/eval_baseline.py --kb-id <ID> --split test
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import PROJECT_ROOT, settings  # noqa: E402
from app.rag.qa import STATUS_FULL, STATUS_NONE, STATUS_PARTIAL, get_engine  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

DATA = PROJECT_ROOT / "data" / "questions"
RESULTS = PROJECT_ROOT / "experiments" / "results"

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


def compute_judge_version() -> str:
    """判分规则版本：提示词一变，这个哈希就变，结果文件之间可比性才有据可查。"""
    rules = json.dumps(TYPE_RULES, ensure_ascii=False, sort_keys=True)
    blob = "\n".join((JUDGE_LABEL, JUDGE_PROMPT, rules))
    return f"{JUDGE_LABEL}:{hashlib.sha256(blob.encode('utf-8')).hexdigest()[:8]}"


JUDGE_VERSION = compute_judge_version()


# ---------- 环境守卫 ----------

def assert_isolated_db() -> None:
    """评估绝不能跑在开发库上。

    开发库 evokb.db 里混着 Day 7 到 Day 8.11 好几代判定口径的记录——
    Day 8 改过「怎么判缺口」，Day 8.8 改过引用解析，这些都会让统计口径对不上。
    另外还有大量手工调试产生的问答。读它算出来的基线，和后面 B/C/D 组的数字不可比。
    """
    url = settings.database_url
    dev_db = (PROJECT_ROOT / "evokb.db").as_posix()
    dev_chroma = (PROJECT_ROOT / "chroma_data").as_posix()
    problems = []
    # 按完整路径比对，不能只看文件名：独立库也叫 evokb.db 只是放在别的目录，
    # 用 endswith("/evokb.db") 会把它一起拦掉（而且不区分大小写时更糟）。
    db_path = url.split("sqlite:///", 1)[-1].replace("\\", "/")
    if db_path.lower() == dev_db.lower():
        problems.append(f"DATABASE_URL 指向开发库：{url}")
    if Path(settings.chroma_path).as_posix().lower() == dev_chroma.lower():
        problems.append(f"CHROMA_PATH 指向开发向量库：{settings.chroma_path}")
    if problems:
        print("✗ 拒绝在开发库上做评估（设计文档 §9.7）：")
        for p in problems:
            print(f"    {p}")
        print("\n先设置独立环境：")
        print("    source experiments/runs/day9_baseline/env.sh")
        raise SystemExit(2)
    print(f"环境检查通过：DATABASE_URL={url}")
    print(f"                CHROMA_PATH={settings.chroma_path}")


# ---------- 数据加载 ----------

def load_split(split: str) -> list[dict]:
    path = DATA / f"{split}.jsonl"
    if not path.exists():
        print(f"✗ 找不到 {path}")
        raise SystemExit(2)
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


# ---------- 判分 ----------

def judge(llm, item: dict, answer: str) -> dict:
    """LLM 判分。失败时返回 correct=None，绝不猜——猜测会污染统计。"""
    type_desc, type_rule = TYPE_RULES[item["type"]]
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


# ---------- 统计 ----------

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
    return summary


def print_table(summary: dict, answerable_floor: float = 0.70) -> None:
    print("\n" + "=" * 82)
    print("A 组基线：分类结果")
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
              f"{st.get(STATUS_PARTIAL, 0):>9}{st.get(STATUS_NONE, 0):>7}")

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
        print(f"\n✗ 可答类准确率 {acc:.0%} 低于门槛 {answerable_floor:.0%}——"
              f"先修 RAG，不要进入 Day 11（缺口检测建立在答不好的 RAG 上没有意义）")
    else:
        print(f"\n✓ 可答类准确率 {acc:.0%} 达到门槛 {answerable_floor:.0%}")


# ---------- 主流程 ----------

def main() -> int:
    ap = argparse.ArgumentParser(description="Day 9 A 组基线评测")
    ap.add_argument("--kb-id", required=True, help="知识库 id")
    ap.add_argument("--split", default="test", choices=["learn", "test"])
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--out", help="结果文件路径，默认 experiments/results/A_baseline_<split>.json")
    ap.add_argument("--limit", type=int, help="只跑前 N 题（调脚本用，结果文件名会加前缀）")
    ap.add_argument("--answerable-floor", type=float, default=0.70,
                    help="可答类准确率门槛，低于它返回非 0 退出码")
    ap.add_argument("--confirm-final", action="store_true",
                    help="确认这是最终评估：允许跑测试集（测试集定稿后只在最终评测打开）")
    args = ap.parse_args()

    assert_isolated_db()

    # 测试集硬栅栏（day9 devlog「测试集定稿，不再打开」的机制化）
    # 背景：测试集一旦被拿来调参/看效果，它就不再是无偏评估集，Day 31 的五组对比全部作废。
    # 三道口子：①跑测试集必须显式 --confirm-final；②results/ 下已有测试集结果就不许覆盖；
    #          ③--limit 只能用于学习集（抽几道题调脚本不能碰测试集）。
    if args.split == "test":
        if args.limit:
            raise SystemExit(
                "✗ 带 --limit 就是调脚本用的，不能跑测试集。"
                "先用 --split learn 调好，测试集只在最终评测一次性跑完。"
            )
        if not args.confirm_final:
            raise SystemExit(
                "✗ 测试集已定稿，只在最终评测时打开。\n"
                "  调参/看效果请用：--split learn\n"
                "  确实是最终评测，加：--confirm-final"
            )
        final_result = RESULTS / "A_baseline.json"
        if final_result.exists() and not args.out:
            rel = final_result.relative_to(PROJECT_ROOT).as_posix()
            raise SystemExit(
                f"✗ {rel} 已存在，测试集结果不允许覆盖。\n"
                "  如果真的需要重跑，请显式指定新的 --out 路径。"
            )

    items = load_split(args.split)
    if args.limit:
        items = items[:args.limit]

    default_name = f"A_baseline_{args.split}.json"
    results_path = Path(args.out) if args.out else RESULTS / default_name
    if not results_path.is_absolute():
        results_path = PROJECT_ROOT / results_path
    results_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"\n开始评测：{len(items)} 题，split={args.split}，top_k={args.top_k}")
    print(f"判分规则版本：{JUDGE_VERSION}\n")

    engine = get_engine()   # 只构造一次：嵌入模型冷加载 40–50 秒
    llm = engine.llm

    records = []
    started = time.perf_counter()
    for i, item in enumerate(items, 1):
        t0 = time.perf_counter()
        # record_gap=False：评测是离线跑题，不是真实使用，不往缺口表写（Day 11 起 ask 默认会记缺口）
        res = engine.ask(args.kb_id, item["question"], top_k=args.top_k, record_gap=False)
        asked_ms = int((time.perf_counter() - t0) * 1000)

        verdict = judge(llm, item, res["answer"])
        mark = "?" if verdict["correct"] is None else ("✓" if verdict["correct"] else "✗")

        records.append({
            "qid": item["qid"],
            "type": item["type"],
            "kp_id": item["kp_id"],
            "variant": item["variant"],
            "question": item["question"],
            "standard_answer": item["standard_answer"],
            "answer": res["answer"],
            "answer_status": res["answer_status"],
            "confidence": res["confidence"],
            "is_gap": res["is_gap"],
            "citation_docs": sorted({c["doc_name"] for c in res["citations"] if c.get("doc_name")}),
            "citation_count": len(res["citations"]),
            "judge": verdict,
            "elapsed_ms": asked_ms,
        })

        print(f"[{i:>2}/{len(items)}] {mark} {item['qid']} status={res['answer_status']:<7} "
              f"conf={res['confidence']:>3} {asked_ms:>5}ms  {item['question'][:34]}")

    summary = summarize(records)
    elapsed = time.perf_counter() - started
    payload = {
        "meta": {
            "day": 9,
            "group": "A",
            "description": "纯 RAG（静态知识库，只入库 ingest/ 9 份文档）",
            "split": args.split,
            "kb_id": args.kb_id,
            "top_k": args.top_k,
            "judge_version": JUDGE_VERSION,
            "rule_version_source": "app.rag.qa.RULE_VERSION",
            "database_url": settings.database_url,
            "chroma_path": settings.chroma_path,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "elapsed_sec": round(elapsed, 1),
            "model": settings.llm_model,
            "embedding_model": settings.embedding_model,
        },
        "summary": summary,
        "records": records,
    }
    results_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print_table(summary, args.answerable_floor)
    print(f"\n结果已保存：{results_path.relative_to(PROJECT_ROOT)}")
    print(f"用时 {elapsed:.0f}s（平均 {elapsed / max(len(items), 1):.1f}s/题）")

    acc = summary["answerable"]["accuracy"]
    return 0 if (acc is not None and acc >= args.answerable_floor) else 1


if __name__ == "__main__":
    raise SystemExit(main())
