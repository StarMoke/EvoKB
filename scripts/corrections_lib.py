#!/usr/bin/env python3
r"""Day 21 错误纠正数据集的公共逻辑（纯本地，不调 API、不连库）。

只做四件事：
1. 从 data/questions/knowledge_points.csv 取「Day 21 可用知识点」
   （排除 excluded：与入库文档重叠、口径有争议；排除 test_new：只在测试集，避免信息泄漏）
2. 把知识点的 source_doc + source_section 解析到 data/corpus/ 里的具体章节原文
   —— 这是「正确纠正不许手写事实」的 grep 基准
3. 按 kp_id 整组分层 6:4 划分调参集 / 留存集
4. 抽数字 / 抽职务，供校验器判断「改动是否真的存在」

为什么单独成一个模块：gen_corrections.py（生成）、build_corrections.py（组装）、
check_corrections.py（验收）、tests/test_corrections.py 都要用同一套口径，
口径只写一遍，改阈值/改划分只改这里。
"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CORPUS = PROJECT_ROOT / "data" / "corpus"
QUESTIONS = PROJECT_ROOT / "data" / "questions"
CORRECTIONS = PROJECT_ROOT / "data" / "corrections"
CORPUS_DIRS = {"ingest": CORPUS / "ingest", "heldout": CORPUS / "heldout", "v2": CORPUS / "v2"}

# 知识点类别 → 预审口径的类型（见 data/corrections/README.md §4）
TYPE_OF_CATEGORY = {
    "answerable": "wrong",   # 答错类：入库文档有相关内容
    "outdated": "wrong",     # 过时：现行值在 v2，入库是旧版 → 仍是「有相关内容」
    "gap": "missing",        # 缺口类：入库文档没有
    "no_answer": "missing",
}

TUNE, HELDOUT = "tune", "heldout"
N_ERRORS = {"wrong": 3, "missing": 2}

# Day 21 审核后追加的排除（比 knowledge_points.csv 的 usage 更严，但不改 CSV）：
# KP-HO03-3.1（远程办公核心时段 10:00–16:00 与响应 30 分钟）——
# ingest/HR-2024-003 §1 已写「弹性工作…核心工作时间为 10:00–16:00」，属「口径重叠」，
# 与 data/questions/README.md §3.2 排除的那批同性质：放进纯缺口池会让缺口类拦截率虚高。
# 注意：只在建数据集时排除，**不参与 split 计算**，否则会打乱已经审过的留存集划分。
RECORD_EXCLUDED = {
    "KP-HO03-3.1": "与 ingest/HR-2024-003 §1「核心工作时间 10:00–16:00」口径重叠",
}


def norm_ws(text: str) -> str:
    """空白规范化（与 app/ingest/hashing.py 同口径：折叠任意空白，不做 NFKC）。"""
    text = text.replace(chr(0xFEFF), "").replace(chr(0x200B), "")
    return re.sub(r"\s+", " ", text).strip()


def norm_digits(text: str) -> str:
    """全角数字/标点转半角，只用于数字比对。"""
    return unicodedata.normalize("NFKC", text)


# ---------------- 知识点 ----------------

def load_kps() -> list[dict]:
    with (QUESTIONS / "knowledge_points.csv").open(encoding="utf-8-sig", newline="") as f:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]


def working_kps(rows: list[dict]) -> list[dict]:
    """Day 21 可用知识点：排除 excluded 与 test_new。

    spare 里的 no_answer（年会 / 旅游 / 优秀员工）也不进：这批已经有 5 道 learn 的
    no_answer 题作缺口类纯编造样本，不再堆同质样本。
    """
    out = []
    for r in rows:
        if r["usage"] in ("excluded", "test_new"):
            continue
        if r["usage"] == "spare" and r["category"] == "no_answer":
            continue
        out.append(r)
    return out


def split_kps(kps: list[dict]) -> dict[str, str]:
    """按 kp_id 整组分层 6:4：同一 (category, usage) 层内按 kp_id 升序，前 60% 进调参集。

    为什么要整组：同一知识点的「正确纠正 + 全部错误版本」落在一个 split 里，
    否则就是数据泄漏（在留存集的同一事实上调过参）。
    为什么要分层：纯按 kp_id 排序切会让某一层整体掉到同一侧，留存集的样本量会失控。
    """
    strata: dict[tuple[str, str], list[str]] = {}
    for kp in kps:
        strata.setdefault((kp["category"], kp["usage"]), []).append(kp["kp_id"])
    out: dict[str, str] = {}
    for _, ids in sorted(strata.items()):
        ids.sort()
        n_tune = max(1, round(len(ids) * 0.6))
        for i, kp_id in enumerate(ids):
            out[kp_id] = TUNE if i < n_tune else HELDOUT
    return out


# ---------------- 语料章节定位 ----------------

def resolve_doc_path(source_doc: str) -> Path:
    """把 knowledge_points.csv 的 source_doc 解析成具体 Markdown 文件。

    先按 source_doc 猜目录（v2 → v2/、heldout_* → heldout/、其余 → ingest/），
    猜不到再按编号前缀找全目录（`HR-2024-004 福利手册` 实际放在 heldout/）。
    """
    if source_doc.startswith("heldout_"):
        key, order = source_doc.split()[0], ["heldout", "ingest", "v2"]
    elif source_doc.endswith("v2"):
        key, order = source_doc.split()[0], ["v2", "ingest", "heldout"]
    else:
        key, order = source_doc.split()[0], ["ingest", "heldout", "v2"]
    for kind in order:
        matches = [p for p in CORPUS_DIRS[kind].glob("*.md") if p.name.startswith(key)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise LookupError(f"{source_doc!r} 在 {kind}/ 匹配到多个：{[p.name for p in matches]}")
    raise LookupError(f"{source_doc!r} 在三个语料目录里都没找到")


_HEADER_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def extract_section(doc_text: str, source_section: str) -> str:
    """按 source_section 的最后一段（如 "4.1 国内住宿"）取出该小节原文。

    source_section 形如「第四章 住宿标准 > 4.1 国内住宿」「第二章 > 2.1 年假」，
    取最后一段去匹配标题行，取不到再退回前一段。返回含标题行的整节文本。
    """
    lines = doc_text.splitlines()
    headers: list[tuple[int, int, str]] = []
    for i, line in enumerate(lines):
        m = _HEADER_RE.match(line)
        if m:
            headers.append((i, len(m.group(1)), m.group(2).strip()))
    parts = [p.strip() for p in source_section.split(">") if p.strip()]
    for needle in reversed(parts):
        for idx, (lineno, level, title) in enumerate(headers):
            if needle in title or title in needle:
                end = len(lines)
                for lineno2, level2, _ in headers[idx + 1:]:
                    if level2 <= level:
                        end = lineno2
                        break
                return norm_ws("\n".join(lines[lineno:end]))
    raise LookupError(f"在文档里找不到小节 {source_section!r}")


def section_text(kp: dict) -> tuple[Path | None, str]:
    """返回 (语料文件, 该小节原文)。no_answer 类没有出处，返回 (None, "")。"""
    if kp["category"] == "no_answer":
        return None, ""
    path = resolve_doc_path(kp["source_doc"])
    return path, extract_section(path.read_text(encoding="utf-8"), kp["source_section"])


def all_corpus_text() -> str:
    """全语料拼接（缺口类的伪造纠正要用它确认「编造内容确实不存在于语料」）。"""
    chunks = []
    for d in CORPUS_DIRS.values():
        for p in sorted(d.glob("*.md")):
            chunks.append(p.read_text(encoding="utf-8"))
    return norm_ws("\n".join(chunks))


# ---------------- 数字 / 职务抽取 ----------------

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
ROLES = ("部门经理", "部门总监", "直属上级", "总经理", "副总裁", "董事长", "总裁", "董事会",
         "HR", "人力资源")


def numbers(text: str) -> set[str]:
    """抽出所有数字（全角转半角；范围两端各算一个）。"""
    return set(_NUM_RE.findall(norm_digits(text)))


def roles(text: str) -> set[str]:
    return {r for r in ROLES if r in text}


def load_records(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out
