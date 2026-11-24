"""换 qid 负样本实验：R2「张冠李戴」到底有没有区分力？

仿真口径（与线上一致）：
- related_chunks 由**原问题**检索得到（线上 qa_records 里存的是问出来的片段）
- 正样本：问题 + 它自己的纠正
- 负样本：问题 Y + 别的知识点的纠正 X（真实文本，不是手写构造）

判据（R2 三角校验的三种结果）：anchor（数字/职务锚定）/ closer_to_doc / suspect。
看点：负样本的 suspect 率是否明显高于正样本 —— 若是，R2 有区分力；若否，它只能当噪声。
"""

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = __import__("io").TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

from app.prereview.conflict import retrieve_chunks  # noqa: E402
from app.prereview.evidence import check_evidence  # noqa: E402

KB_ID = "3218b7fe-cb18-44b7-a9e4-48b748f0950d"

records = [json.loads(line) for line in
           (ROOT / "data/corrections/labeled.jsonl").read_text(encoding="utf-8").splitlines()
           if line.strip()]
tune = [r for r in records if r["split"] == "tune"]
by_kp = {}
for r in tune:
    by_kp.setdefault(r["kp_id"], []).append(r)

# 负样本：把每条纠正挂到「另一个知识点」的问题上（按 kp 排序后偏移，保证 kp 不同）
kp_order = sorted(by_kp)
partner = {}
for i, kp in enumerate(kp_order):
    partner[kp] = kp_order[(i + 1) % len(kp_order)]

results = []
for rec in tune:
    other = by_kp[partner[rec["kp_id"]]][0]

    # 正样本：自己的问题 + 自己的纠正
    chunks_pos = retrieve_chunks(KB_ID, rec["origin"], related_chunk_ids=None)
    contents_pos = {c["chunk_id"]: c["content"] for c in chunks_pos}
    pos = check_evidence(rec["origin"], rec["correction"], list(contents_pos),
                         chunk_loader=lambda ids, d=contents_pos: {k: d[k] for k in ids if k in d})

    # 负样本：别人的问题检索出的片段 + 自己的纠正
    chunks_neg = retrieve_chunks(KB_ID, other["origin"], related_chunk_ids=None)
    contents_neg = {c["chunk_id"]: c["content"] for c in chunks_neg}
    neg = check_evidence(other["origin"], rec["correction"], list(contents_neg),
                         chunk_loader=lambda ids, d=contents_neg: {k: d[k] for k in ids if k in d})

    results.append({
        "cid": rec["cid"],
        "pos_verdict": pos.detail["r2_verdict"],
        "neg_verdict": neg.detail["r2_verdict"],
        "pos_warn": bool(pos.warnings),
        "neg_warn": bool(neg.warnings),
        "pos_sim_q": pos.detail.get("sim_q"),
        "pos_sim_doc": pos.detail.get("sim_doc"),
    })

pos_c = Counter(r["pos_verdict"] for r in results)
neg_c = Counter(r["neg_verdict"] for r in results)
n = len(results)
print(f"样本 {n} 条（正样本 = 原问题；负样本 = 换到别的知识点的问题 + 原检索口径）\n")
print(f"{'结果':<16}{'正样本':>8}{'负样本':>8}")
for verdict in ("anchor", "closer_to_doc", "suspect"):
    print(f"{verdict:<16}{pos_c.get(verdict, 0):>8}{neg_c.get(verdict, 0):>8}")
print()
print(f"正样本 suspect 率：{pos_c.get('suspect', 0)}/{n} = {pos_c.get('suspect', 0) / n:.1%}")
print(f"负样本 suspect 率：{neg_c.get('suspect', 0)}/{n} = {neg_c.get('suspect', 0) / n:.1%}")
pos_warn = sum(1 for r in results if r["pos_warn"])
neg_warn = sum(1 for r in results if r["neg_warn"])
print("\n【当前规则：与问题和片段都不像才提醒】")
print(f"  正样本提醒：{pos_warn}/{n} = {pos_warn / n:.1%}（都是误报）")
print(f"  负样本提醒：{neg_warn}/{n} = {neg_warn / n:.1%}（真张冠李戴被提醒）")
prec = neg_warn / (neg_warn + pos_warn) if neg_warn + pos_warn else 0.0
print(f"  精度 {prec:.2f} / 召回 {neg_warn / n:.2f}")

# 以 suspect 为「报警」的混淆矩阵（正样本 = 不该报警）
tp = neg_c.get("suspect", 0)          # 真张冠李戴被报警
fp = pos_c.get("suspect", 0)          # 合法纠正被报警
fn = n - tp                            # 漏掉的真负样本
precision = tp / (tp + fp) if tp + fp else 0.0
recall = tp / n
print(f"\n若把 suspect 当「报警」：precision {precision:.2f} / recall {recall:.2f}"
      f"（调参集上报警即误伤，所以 fp 就是误报）")
print("对照：结论见 ADR 0010 §2.3 —— 这个信号不足以当拦截条件。")

out = ROOT / "experiments" / "results" / "evidence_negative_swap.json"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps({"n": n, "pos": pos_c, "neg": neg_c,
                           "pos_warn": pos_warn, "neg_warn": neg_warn, "records": results},
                          ensure_ascii=False, indent=2), encoding="utf-8")
print("写入", out)
