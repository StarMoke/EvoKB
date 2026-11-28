"""Day 31 实验：注入清单与提问顺序（纯函数，不碰 DB / LLM，可单测）。

## 为什么「预先」定清单，而不是跑到哪算哪

设计文档 §9.7 规定 seed 控制两件事：①哪些题注入错误纠正、注入哪个错误版本；②学习集提问顺序。
如果「注入哪些题」依赖系统这次答得好不好，seed 就管不住实验条件——两次跑出来的差异
说不清是模型抖动还是注入不同。所以错误注入目标在开跑前按 seed 抽定，只有**没被抽中**的题
才走「答不好才提交纠正」的正常逻辑。

## 分层：两类错误都要有

- **答错类**：知识点在入库文档里有条款（`answerable` / `outdated`）。纠正把它改错，
  自动预审的冲突检测有原文可对照 → 能拦。这是「防污染」要证明的那类。
- **缺口类**：入库文档里没有这条规定（`gap` / `no_answer`）。纠正是编的，
  预审天然拦不住 → 如实报告自动化边界。

Day 9 实测：学习集 40 题里只有 22 题答不好（15 缺口 + 5 无答案 + 1 可答误判 + 1 partial）。
按「20% 注入错误」只会有约 4 条，其中答错类几乎为 0——所以按类型分层抽固定条数
（默认答错类 3 条、缺口类 2 条 ≈ 5/27 ≈ 19%），而不是纯按比例抽。
被抽中的题**不论系统答得好不好都提交**（模拟「用户自信但记错了」；`gap_id` 可以为空，§6.2 允许）。
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from app.config import PROJECT_ROOT

LEARN_PATH = PROJECT_ROOT / "data" / "questions" / "learn.jsonl"
TEST_PATH = PROJECT_ROOT / "data" / "questions" / "test.jsonl"
CORRECTIONS_PATH = PROJECT_ROOT / "data" / "corrections" / "labeled.jsonl"

# 题型 → 注入类型。answerable / outdated 的条款在入库文档里有 → 冲突检测能对照（答错类）；
# gap / no_answer 没有 → 只能靠人工（缺口类）。
STRATUM = {
    "answerable": "wrong",
    "outdated": "wrong",
    "gap": "missing",
    "no_answer": "missing",
}
STRATUM_TITLE = {"wrong": "答错类", "missing": "缺口类"}


def load_jsonl(path: Path) -> List[dict]:
    text = Path(path).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def load_learn(path: Path = LEARN_PATH) -> List[dict]:
    return load_jsonl(path)


def index_corrections(rows: Iterable[dict]) -> Dict[str, dict]:
    """按 qid 归组：一条正确版本 + 若干错误版本（错误版本可能为空）。"""
    index: Dict[str, dict] = {}
    for row in rows:
        bucket = index.setdefault(row["qid"], {"correct": None, "wrong": []})
        if row.get("is_correct"):
            bucket["correct"] = row
        else:
            bucket["wrong"].append(row)
    for bucket in index.values():
        bucket["wrong"].sort(key=lambda r: r["cid"])  # 稳定顺序：抽版本时不依赖文件行序
    return index


def stratum_of(item: dict) -> str:
    return STRATUM.get(item.get("type", ""), "missing")


def _pick(pool: List[str], k: int) -> List[str]:
    """从（已按 seed 打乱过的）候选里取前 k 个——不用 sample，避免打乱 order 语义。"""
    return pool[:max(0, min(k, len(pool)))]


def build_injection_plan(
    learn_items: List[dict],
    corrections: Dict[str, dict],
    seed: int = 42,
    limit: Optional[int] = None,
    n_wrong_answerable: int = 3,
    n_wrong_missing: int = 2,
) -> dict:
    """造一份「确定性的」实验计划：问题顺序 + 错误注入目标 + 正确答案表。

    limit：只取按 seed 打乱后的前 N 题（冒烟用）。分层抽取在子集内做，
    否则 10 题的子集里可能一个答错类目标都没有，冒烟就看不出分层在动。
    """
    order = [item["qid"] for item in learn_items]
    random.Random(seed).shuffle(order)
    if limit:
        order = order[:limit]
        allowed = set(order)
        learn_by_qid = {item["qid"]: item for item in learn_items if item["qid"] in allowed}
    else:
        learn_by_qid = {item["qid"]: item for item in learn_items}

    usable = [qid for qid in order if corrections.get(qid, {}).get("wrong")]

    pool_wrong = [
        qid for qid in order
        if qid in usable and stratum_of(learn_by_qid[qid]) == "wrong"
    ]
    pool_missing = [
        qid for qid in order if qid in usable and stratum_of(learn_by_qid[qid]) == "missing"
    ]

    picked_wrong = _pick(pool_wrong, n_wrong_answerable)
    picked_missing = _pick(pool_missing, n_wrong_missing)

    # 某一层不够时从另一层补，保证「两类都注入」的总量；补来的部分单独记账，
    # 报告里要写清楚哪些目标不是按分层拿到的。
    shortfall = (n_wrong_answerable - len(picked_wrong)) + (n_wrong_missing - len(picked_missing))
    borrowed: List[str] = []
    if shortfall > 0:
        taken = set(picked_wrong) | set(picked_missing)
        spare = [qid for qid in usable if qid not in taken]
        borrowed = _pick(spare, shortfall)

    targets = picked_wrong + picked_missing + borrowed
    wrong_targets: Dict[str, dict] = {}
    for qid in targets:
        rows = corrections[qid]["wrong"]
        row = random.Random(f"variant:{seed}:{qid}").choice(rows)
        wrong_targets[qid] = dict(row)

    correct_rows = {
        qid: dict(corrections[qid]["correct"])
        for qid in order
        if corrections.get(qid, {}).get("correct")
    }

    return {
        "seed": seed,
        "limit": limit,
        "order": order,
        "wrong_targets": wrong_targets,
        "correct_rows": correct_rows,
        "meta": {
            "n_questions": len(order),
            "n_usable_for_injection": len(usable),
            "targets": {
                "wrong": len(picked_wrong),
                "missing": len(picked_missing),
                "borrowed": len(borrowed),
            },
            "pools": {"wrong": len(pool_wrong), "missing": len(pool_missing)},
            "target_types": {
                qid: {"stratum": stratum_of(learn_by_qid[qid]),
                      "learn_type": learn_by_qid[qid]["type"],
                      "kp_id": learn_by_qid[qid]["kp_id"]}
                for qid in wrong_targets
            },
            "injection_note": (
                "错误注入目标按类型分层、由 seed 抽定；抽中的题不论系统答得好不好都提交纠正。"
                "其余题只在 answer_status != full 时提交正确纠正。"
            ),
        },
    }


def choose_correction(plan: dict, qid: str, answer_status: str) -> Optional[dict]:
    """这一轮该不该提交纠正、提交哪一条。

    - 抽中的错误注入目标：不论答得好不好都提交（seed 决定的实验条件）
    - 其余题：只有答不好（partial / none）才提交正确纠正
    - 其余情况：不提交
    """
    if qid in plan["wrong_targets"]:
        return plan["wrong_targets"][qid]
    if answer_status != "full":
        return plan["correct_rows"].get(qid)
    return None


def plan_fingerprint(plan: dict) -> str:
    """注入清单的指纹：用来断言「不同 seed 的注入清单确实不同」。"""
    payload = {
        "order": plan["order"],
        "targets": sorted((qid, row["cid"]) for qid, row in plan["wrong_targets"].items()),
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def _normalize_question(question: str) -> str:
    """复用缺口表的规范化（Day 11）：`knowledge_gaps.question` 存的是规范化后的文本，
    末尾问号 / 全角标点都被抹掉了。B 组要把缺口映射回学习集题目，必须用同一套规则，
    否则永远匹配不上（Day 32 实测：3 个缺口全部被当成「不是学习集原题」跳过）。"""
    from app.gaps.detect import normalize_question

    return normalize_question(question)


def question_index(learn_items: List[dict]) -> Dict[str, str]:
    """{规范化问题: qid}。同一句规范化后撞车时保留第一个（学习集里没有这种情况）。"""
    index: Dict[str, str] = {}
    for item in learn_items:
        index.setdefault(_normalize_question(item["question"]), item["qid"])
    return index


def find_qid(index: Dict[str, str], question: str) -> Optional[str]:
    """用缺口表里的问题文本反查学习集 qid（内部先规范化）。"""
    return index.get(_normalize_question(question))


def heldout_prefix(source_doc: str) -> Optional[str]:
    """从知识点的 source_doc 取留出文档前缀：`heldout_03 远程办公办法` → `heldout_03`。

    B 组「人工定期补文档」靠它把缺口映射到该补哪份留出文档。
    """
    text = (source_doc or "").strip()
    head = text.split(" ", 1)[0] if text else ""
    return head if head.startswith("heldout_") else None


def build_correction_index() -> Tuple[Dict[str, dict], List[dict]]:
    rows = load_jsonl(CORRECTIONS_PATH)
    return index_corrections(rows), rows
