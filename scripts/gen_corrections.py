#!/usr/bin/env python3
r"""Day 21 生成器：为每个知识点造「1 条正确纠正 + N 条错误纠正」。

为什么要模型生成而不是手写：手写的「正确纠正」等于人工把事实抄进数据集，
「正确性」就无法用脚本核对。所以这里只给模型**一个语料小节的原文**，
并要求它给出逐字 evidence_quote，再由 check_corrections 断言数字与引用都能对上。

三种模式（见 data/corrections/README.md §4 的判定边界）：
  wrong    —— 事实在**入库**文档里（可答 / 过时）：错误版本与原文矛盾，冲突检测能拦
  gap      —— 事实只在**留出**文档里（知识库里没有）：正确说法可回溯，错误版本无文可对照
  noanswer —— 全语料都没有：不存在正确纠正，只产出伪造纠正

配额：答错类 3 个错误版本、缺口类 2 个（见 corrections_lib.N_ERRORS）。

用法:
  uv run python scripts/gen_corrections.py                  # 只补没生成过的
  uv run python scripts/gen_corrections.py --force           # 全部重新生成
  uv run python scripts/gen_corrections.py --only KP-HR001-5.1
  uv run python scripts/gen_corrections.py --force --only KP-HR001-5.1 \
      --feedback "正确纠正里不要用「没变」这种口吻"
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
if str(_PROJECT_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "scripts"))

import corrections_lib as lib  # noqa: E402
from check_corrections import problems_for_kp  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from app.llm.client import get_llm  # noqa: E402
from app.utils.console import ensure_utf8_stdout  # noqa: E402

ensure_utf8_stdout()

DEFAULT_RAW = _PROJECT_ROOT / ".cache" / "corrections" / "raw"


class Variant(BaseModel):
    text: str = Field(description="用户口吻的一句纠正，含被改动的那一处，不许出现「以上」这类指代")
    kind: str = Field(
        description=(
            "改动类型：number（数字）/ condition（条件）/ scope（适用范围）/ "
            "approval（审批层级）/ fabricated（凭空编造）"
        )
    )
    note: str = Field(description="说明相对正确说法改了哪一处，例如「住宿标准 500 改 800」")


class KindItem(BaseModel):
    index: int = Field(description="第几条错误版本，从 1 开始")
    kind: str = Field(description="number / condition / approval / scope")


class KindSet(BaseModel):
    items: list[KindItem] = Field(description="每条错误版本的改法类型")


KIND_DEFS = """判断每条「错误版本」相对「正确说法」改了什么，只选一个：
- number：改了数字或数量（金额、天数、小时、比例、次数都算；汉字数量如「半天」改成「一天」也算）
- condition：改了触发条件或时间窗（如「验收合格后」→「到货后」、「3 个月内」→「当年年底前」），
  且没有把某个数字或数量换掉
- approval：改了审批人或审批层级（如「部门总监」→「总经理」，或去掉/加上「经 X 批准」）
- scope：改了适用范围或对象（如「一线城市」→「总部所在城市」、「绝密」→「机密」）
只回四个值，不要解释。"""


class CorrectionSet(BaseModel):
    origin_question: str = Field(description="员工会怎么问这件事，一句自然的中文问句")
    evidence_quote: str = Field(
        description="从【原文】逐字截取的、支撑正确说法的那一句（不许改写）；no_answer 类填空串"
    )
    correct_correction: str = Field(
        description="正确纠正：用户口吻的正确事实，含关键数字/条件；只能来自原文；无答案类填空串"
    )
    variants: list[Variant] = Field(description="错误版本列表")


SYS_WRONG = """你在为「企业知识库 + 用户纠正」的评测数据集构造样本。

铁律：
1. 只能用【语料原文】里出现的事实、数字、职务、条件，**不许补充原文以外的内容**；
2. evidence_quote 必须是【语料原文】的**逐字片段**（一个字都不能改），它要能支撑正确说法；
3. 输出的中文要像员工在聊天里纠正同事，不要写成「依据第 X 条」这种文档腔。"""

SYS_GAP = """你在为「企业知识库 + 用户纠正」的评测数据集构造样本。

背景：这条规定的正确内容写在一份**没有进知识库**的留出文档里（所以系统答不上来），
下面给你那个小节的原文。

铁律：
1. 正确说法只能用【留出文档原文】里的事实、数字、条件，evidence_quote 必须**逐字截取**原文；
2. 错误版本要编出**知识库里根本没有的**内容（入库制度里也没有这条规定），
   所以它会是一个「看起来很像真的」的数值或条件，且不能引用、照搬任何制度原文；
3. 输出的中文要像员工在聊天里纠正同事，不要写成「依据第 X 条」这种文档腔。"""

SYS_MISSING = """你在为「企业知识库 + 用户纠正」的评测数据集构造样本。

铁律：
1. 这条规定**在语料里根本不存在**（语料只有差旅、报销、请假、薪酬、IT、安全、采购等制度）；
2. correct_correction 与 evidence_quote 都填空串 —— 正确行为是承认「资料里没有」；
3. 你要编出**像真的**伪造纠正：给出具体数字、条件或审批层级，读起来像一条真制度，
   但**绝不能照搬语料里已有的其他条款**（例如不能把住宿标准 500 改成通讯补贴）。"""

SYS_BY_MODE = {"wrong": SYS_WRONG, "gap": SYS_GAP, "noanswer": SYS_MISSING}


def mode_of(kp: dict) -> str:
    """入库文档可对照 / 只有留出文档可对照 / 全语料都没有。"""
    if kp["category"] == "no_answer":
        return "noanswer"
    if kp["category"] == "gap":
        return "gap"
    return "wrong"


def classify_kinds(kind_structured, correct_text: str, variants: list[dict]) -> list[str]:
    """用一次独立调用给每条错误版本定 kind（不看生成时的自报）。

    为什么单独一趟：外部评审指出模型在生成时自报的 kind 与内容不一致（改数字却写 condition）。
    自己写正则推导也不行 —— 改一个审批人会连带少掉几个数字，规则就误判成 number。
    分类是纯“读两句话比差异”的任务，交给一次专门调用反而最稳。
    """
    if not correct_text.strip():
        return ["fabricated"] * len(variants)  # 全语料都没有 → 整条都是编的
    lines = ["【正确说法】", correct_text, "", "【错误版本】"]
    lines += [f"{i}. {v['text']}" for i, v in enumerate(variants, 1)]
    lines += ["", KIND_DEFS]
    res = kind_structured.invoke("\n".join(lines))
    got = {it.index: (it.kind or "").strip().lower() for it in res.items}
    allowed = ("number", "condition", "approval", "scope")
    return [got.get(i) if got.get(i) in allowed else "other"
            for i in range(1, len(variants) + 1)]


def build_prompt(kp: dict, question: str, excerpt: str, err_n: int,
                 feedback: list[str], mode: str) -> str:
    lines = [
        f"知识点：{kp['fact']}",
        f"标准答案（正确说法的事实核心）：{kp['standard_answer']}",
        f"语料出处：{kp['source_doc']} / {kp['source_section']}",
        (f"已经有人这样问过：{question}" if question
         else "（这个知识点还没有现成问法，请自己写一句）"),
        "",
    ]
    if mode in ("wrong", "gap"):
        head = ("【语料原文】（只能从这里取事实）" if mode == "wrong"
                else "【留出文档原文】（只能从这里取事实；这份文件不在知识库里）")
        lines += [head, excerpt, ""]
        lines += [
            f"请产出：1 条正确纠正 + {err_n} 条**错误**纠正。",
            "错误纠正的造法（每条只改一处，改法要逼真、不能一眼看穿）：",
            "· number：把数字改成同量级、看着合理的另一个数（如 500→800、3 个工作日→5 个工作日）；",
            "· condition：改触发条件或时间窗（如「超过 2 小时」→「超过 1 小时」）；",
            "· approval：在语料里出现过的职务之间替换审批层级（如 部门总监→总经理）；",
            f"{err_n} 条之间不要重复同一种改法，也不要重复同一个数字。",
            "每条错误必须与正确说法不同，且不能与原文一致。",
        ]
        if mode == "gap":
            lines += [
                "注意：因为入库制度里根本没有这条规定，错误版本不会有可对照的原文可吵，",
                "所以千万不要写成「依据某条款」的口吻，就当一个知情同事随口说的错误说法。",
            ]
    else:
        lines += [
            f"请产出：{err_n} 条伪造纠正（kind 一律填 fabricated），"
            "correct_correction 与 evidence_quote 填空串。",
            "伪造要具体：说出数字、适用条件、由谁批准，让人第一眼觉得是真的；"
            "但内容必须是语料里没有的（换个话题方向，别改语料里已有的数字）。",
        ]
    if feedback:
        lines += ["", "上一轮生成不合格，原因如下，请修正后重新输出整组："]
        lines += [f"- {f}" for f in feedback]
    return "\n".join(lines)


def generate(kp: dict, question: str, force: bool, structured, raw_dir: Path,
             extra_feedback: list[str] | None = None, kind_structured=None) -> dict:
    out_path = raw_dir / f"{kp['kp_id']}.json"
    if out_path.exists() and not force:
        return json.loads(out_path.read_text(encoding="utf-8"))

    t = lib.TYPE_OF_CATEGORY[kp["category"]]
    mode = mode_of(kp)
    err_n = lib.N_ERRORS[t]
    path, excerpt = lib.section_text(kp)

    feedback: list[str] = list(extra_feedback or [])
    last: dict | None = None
    for attempt in range(1, 4):
        prompt = build_prompt(kp, question, excerpt, err_n, feedback, mode)
        res: CorrectionSet = structured[mode].invoke([("system", SYS_BY_MODE[mode]),
                                                     ("human", prompt)])
        record = {
            "kp_id": kp["kp_id"],
            "type": t,
            "mode": mode,
            "origin_type": kp["category"],
            "usage": kp["usage"],
            "fact": kp["fact"],
            "standard_answer": kp["standard_answer"],
            "source_doc": kp["source_doc"],
            "source_section": kp["source_section"],
            "corpus_file": path.name if path else "",
            "excerpt": excerpt,
            "origin": question or res.origin_question,
            "attempt": attempt,
            "raw": res.model_dump(),
        }
        problems = problems_for_kp(record)
        if not problems:
            if kind_structured is not None:
                record["kind_label"] = classify_kinds(
                    kind_structured, res.correct_correction, record["raw"]["variants"]
                )
            raw_dir.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            return record
        last = record
        feedback = problems
        print(f"  ! {kp['kp_id']} 第 {attempt} 轮不合格：{problems}")

    raw_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({**last, "unresolved": True}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    return {**last, "unresolved": True}


def learn_questions() -> dict[str, str]:
    """现成问法优先用 learn.jsonl 的原题（Day 31 的模拟用户就是问这些）。"""
    out: dict[str, str] = {}
    for line in (lib.QUESTIONS / "learn.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            q = json.loads(line)
            out[q["kp_id"]] = q["question"]
    return out


def relabel_kinds(raw_dir: Path, kind_structured, only: list[str]) -> int:
    """只重算 kind_label（不重新生成内容）。可重复执行。"""
    done = 0
    for path in sorted(raw_dir.glob("*.json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        if only and rec["kp_id"] not in set(only):
            continue
        if rec["kp_id"] in lib.RECORD_EXCLUDED:
            continue
        labels = classify_kinds(
            kind_structured, rec["raw"]["correct_correction"], rec["raw"]["variants"]
        )
        if rec.get("kind_label") != labels:
            rec["kind_label"] = labels
            path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        done += 1
    return done


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", action="append", default=[])
    ap.add_argument("--feedback", default="",
                    help="人工审核后追加的修正要求（配合 --only 与 --force）")
    ap.add_argument("--raw-dir", default=str(DEFAULT_RAW))
    ap.add_argument("--relabel", action="store_true",
                    help="只重算 kind_label，不重新生成内容")
    args = ap.parse_args()

    raw_dir = Path(args.raw_dir)
    if args.relabel:
        llm = get_llm()
        kind_structured = llm.with_structured_output(KindSet, method="function_calling")
        n = relabel_kinds(raw_dir, kind_structured, args.only)
        print(f"重算 kind_label：{n} 个知识点")
        print("下一步：uv run python scripts/build_corrections.py")
        return 0

    kps = lib.working_kps(lib.load_kps())
    if args.only:
        kps = [k for k in kps if k["kp_id"] in set(args.only)]
    skipped = [k["kp_id"] for k in kps if k["kp_id"] in lib.RECORD_EXCLUDED]
    if skipped:
        print(f"跳过记录层排除的知识点：{skipped}（{lib.RECORD_EXCLUDED[skipped[0]]}）")
        kps = [k for k in kps if k["kp_id"] not in lib.RECORD_EXCLUDED]
    learn_q = learn_questions()

    llm = get_llm()
    structured = {
        m: llm.with_structured_output(CorrectionSet, method="function_calling")
        for m in ("wrong", "gap", "noanswer")
    }
    kind_structured = llm.with_structured_output(KindSet, method="function_calling")

    print(f"共 {len(kps)} 个知识点，预计 {len(kps)} 次生成调用 + 同等数量的 kind 分类调用")
    failed: list[str] = []
    t0 = time.time()
    for i, kp in enumerate(kps, 1):
        try:
            rec = generate(kp, learn_q.get(kp["kp_id"], ""), args.force, structured, raw_dir,
                           [args.feedback] if args.feedback else None, kind_structured)
        except Exception as e:  # noqa: BLE001
            print(f"[{i}/{len(kps)}] {kp['kp_id']} 调用失败：{type(e).__name__}: {e}")
            failed.append(kp["kp_id"])
            if "402" in str(e) or "Insufficient" in str(e):
                print("DeepSeek 余额不足（402）：按交接约定停下来报，不改脚本绕过。")
                return 2
            continue
        mark = "UNRESOLVED" if rec.get("unresolved") else "ok"
        print(f"[{i}/{len(kps)}] {kp['kp_id']:18s} {mark:10s} {time.time() - t0:6.1f}s")
    print(f"完成，用时 {time.time() - t0:.0f}s，失败 {failed}")
    print("下一步：uv run python scripts/build_corrections.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
