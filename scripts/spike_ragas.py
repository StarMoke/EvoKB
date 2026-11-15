#!/usr/bin/env python3
"""Spike：RAGAS 能不能接 DeepSeek 做评测（Day 23 的预审打分、Day 33 的离线评测要用）

要回答的问题：
  1. ragas 0.4.4 的 Faithfulness / AnswerRelevancy 能用 DeepSeek 当评测模型吗？
  2. 嵌入模型怎么接？（AnswerRelevancy 要嵌入，且 0.4 拒绝旧式 LangChain 包装器）
  3. 分数方向合理吗？——用 3 条手写样本验证：
       S1 忠实且切题            → faithfulness 高、relevancy 高
       S2 编造（数字错 + 多出内容）→ faithfulness 低、relevancy 仍高
       S3 答非所问              → relevancy 低
     只检查「相对大小」，不检查绝对值（LLM 打分的绝对值本来就不稳）

降级预案（Day 3 计划）：不兼容就改成自写 LLM-as-judge，预审只拿分数做排序，影响有限。

用法: python scripts/spike_ragas.py
结果: experiments/results/spike_ragas.json
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")  # 本机连不上 HuggingFace，走本地缓存

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import instructor  # noqa: E402
import openai  # noqa: E402
import ragas  # noqa: E402
from ragas.embeddings import HuggingFaceEmbeddings  # noqa: E402
from ragas.llms import llm_factory  # noqa: E402
from ragas.metrics.collections import AnswerRelevancy, Faithfulness  # noqa: E402

from app.config import settings  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

QUESTION = "一线城市员工住宿标准是多少？"
CONTEXTS = [
    "一线城市（北上广深）员工级住宿标准为 500 元/晚，经理级 700 元/晚，总监及以上 1000 元/晚。"
    "住宿须提供正规发票，不接受收据。"
]
SAMPLES = {
    "S1 忠实且切题": "一线城市员工级住宿标准为 500 元/晚，需要提供正规发票。",
    "S2 编造": "一线城市员工级住宿标准为 800 元/晚，并且可以报销机票升舱费用。",
    "S3 答非所问": "公司年会定于每年一月在上海举行，全体员工都可以参加。",
}


def make_llm(mode):
    client = openai.AsyncOpenAI(api_key=settings.llm_api_key, base_url=settings.llm_base_url)
    return llm_factory(settings.llm_model, provider="openai", client=client, mode=mode)


async def score_all(mode, strictness, embeddings):
    llm = make_llm(mode)
    faith = Faithfulness(llm=llm)
    rel = AnswerRelevancy(llm=llm, embeddings=embeddings, strictness=strictness)
    scores = {}
    for name, response in SAMPLES.items():
        row = {}
        for metric_name, call in (
            ("faithfulness", lambda r=response: faith.ascore(
                user_input=QUESTION, response=r, retrieved_contexts=CONTEXTS)),
            ("answer_relevancy", lambda r=response: rel.ascore(
                user_input=QUESTION, response=r)),
        ):
            start = time.perf_counter()
            try:
                result = await call()
                row[metric_name] = {"value": float(result.value),
                                    "seconds": round(time.perf_counter() - start, 1)}
            except Exception as e:  # noqa: BLE001 —— spike 要记录一切失败原因
                row[metric_name] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
        scores[name] = row
    return scores


def val(scores, sample, metric):
    cell = scores.get(sample, {}).get(metric, {})
    return cell.get("value")


def sane(scores):
    """只检查相对大小：编造的 faithfulness 要明显低于忠实的；答非所问的 relevancy 要明显低"""
    f1, f2 = val(scores, "S1 忠实且切题", "faithfulness"), val(scores, "S2 编造", "faithfulness")
    r1, r3 = (val(scores, "S1 忠实且切题", "answer_relevancy"),
              val(scores, "S3 答非所问", "answer_relevancy"))
    checks = {
        "S1 faithfulness 明显高于 S2": f1 is not None and f2 is not None and f1 - f2 >= 0.3,
        "S1 relevancy 明显高于 S3": r1 is not None and r3 is not None and r1 - r3 >= 0.3,
    }
    return checks


def main():
    instructor_version = getattr(instructor, "__version__", "?")
    print(f"ragas {ragas.__version__} | instructor {instructor_version}"
          f" | 评测模型 {settings.llm_model} | 嵌入 {settings.embedding_model}")
    embeddings = HuggingFaceEmbeddings(model=settings.embedding_model, device="cpu")

    attempts = []
    chosen = None
    # 依次尝试：instructor 的 TOOLS / JSON 两种模式；AnswerRelevancy 的 strictness 3 → 1
    # （strictness 是「生成几个问题」，DeepSeek 对 n>1 的支持不确定）
    for mode in (instructor.Mode.TOOLS, instructor.Mode.JSON):
        for strictness in (3, 1):
            print("\n" + "=" * 70)
            print(f"尝试：mode={mode.name} strictness={strictness}")
            print("=" * 70)
            scores = asyncio.run(score_all(mode, strictness, embeddings))
            errors = [(s, m, c["error"]) for s, row in scores.items()
                      for m, c in row.items() if "error" in c]
            for s, row in scores.items():
                cells = "  ".join(
                    f"{m}={c['value']:.2f}" if "value" in c else f"{m}=ERR" for m, c in row.items())
                print(f"  {s:<12} {cells}")
            for s, m, e in errors[:3]:
                print(f"    ✗ {s} / {m}: {e}")
            checks = sane(scores) if not errors else {}
            attempt = {"mode": mode.name, "strictness": strictness, "scores": scores,
                       "error_count": len(errors), "sanity": checks}
            attempts.append(attempt)
            if not errors and all(checks.values()):
                chosen = attempt
                print("  ✓ 全部跑通，分数方向合理：" + "；".join(checks))
                break
        if chosen:
            break

    out_dir = _PROJECT_ROOT / "experiments" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "spike_ragas.json"
    out_file.write_text(json.dumps(
        {"ragas": ragas.__version__, "model": settings.llm_model,
         "embedding": settings.embedding_model,
         "chosen": {k: chosen[k] for k in ("mode", "strictness")} if chosen else None,
         "attempts": attempts}, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 70)
    if chosen:
        print("结论：RAGAS 可以接 DeepSeek —— "
              f"mode={chosen['mode']} strictness={chosen['strictness']}")
    else:
        print("结论：RAGAS 没能稳定接上 DeepSeek → 按计划降级为自写 LLM-as-judge（预审只做排序）")
    print(f"结果已写入 {out_file.relative_to(_PROJECT_ROOT)}")
    print("=" * 70)
    if not chosen:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
