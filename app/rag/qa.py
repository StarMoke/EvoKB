import hashlib
import json
import logging
import re
import threading
import uuid
from functools import lru_cache
from typing import Dict, List, Optional

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate

from app.config import settings
from app.db.models import Document, QARecord
from app.db.session import SessionLocal
from app.graphs.gap_graph import run_gap_graph
from app.index.vector_store import get_vector_store
from app.llm.client import get_llm

logger = logging.getLogger(__name__)

NO_ANSWER = "我不知道"

# 引用标记：兼容半角 / 全角括号、逗号 / 顿号分隔的多个编号、连续区间。
# 例：[1]  【1】  [1,2]  [1，2]  [1、2]  [1-3]  [1][2]
# 编号限 1–3 位，所以 [2024] 这类年份不会被当成引用。
_NUM = r"\d{1,3}"
_RANGE_SEP = r"[-–—~～]"
_LIST_SEP = r"[,，、;；]"
_ITEM = rf"{_NUM}(?:\s*{_RANGE_SEP}\s*{_NUM})?"
CITATION_RE = re.compile(rf"[\[【［]\s*({_ITEM}(?:\s*{_LIST_SEP}\s*{_ITEM})*)\s*[\]】］]")
MAX_RANGE_SPAN = 20  # [1-99] 这种夸张区间当作不是引用

# 回答状态：模型在第一行自报，系统据此判缺口（比只认「我不知道」可靠）
STATUS_FULL = "full"  # 资料足以完整回答
STATUS_PARTIAL = "partial"  # 只能回答一部分，或只有相关但不是所问的内容
STATUS_NONE = "none"  # 资料里没有
_STATUS_LABELS = {"完整": STATUS_FULL, "部分": STATUS_PARTIAL, "无": STATUS_NONE}
STATUS_RE = re.compile(r"^\s*[\[【]\s*状态\s*[:：]\s*(完整|部分|无)\s*[\]】]\s*")

# 没有状态标记时的兜底：答案里出现这些说法，说明资料没覆盖到问题
REFUSAL_HINTS = (
    "资料中没有", "资料里没有", "资料中未", "资料未", "文档中未", "文档未",
    "未找到", "未提及", "没有相关", "无法回答", "无法确定",
)

SYSTEM_PROMPT = """你是企业知识库助手。请严格根据给定资料回答问题。

规则：
1. 只使用资料中的内容，禁止编造、推测、补全
2. 每条结论后面用方括号标注来源编号，例如：住宿标准为每晚 500 元 [1]
3. 回答的第一行必须是状态标记，三选一，单独占一行：
   [状态:完整]  资料里有直接、明确回答问题的内容，不需要任何推断
   [状态:部分]  资料只能回答问题的一部分，或只有相关但并非所问的内容，
               或者要靠推断才能得出答案；先给出资料明确写了的部分，
               再写出「资料中没有……」说明缺的是什么
   [状态:无]    资料里没有能回答问题的内容；第二行只输出一句话：我不知道
4. 资料没有明确写出的情况，不要推断成「不扣」「不需要」「没有限制」之类的结论；
   资料只规定了 A，就不要替它补上 B
5. 不要输出"根据资料显示"之类的开场白，直接给结论
6. 资料里有两种来源：文档片段（《文档名》）和【已验证经验 #id / 审核人 / 时间】。
   两者矛盾时：
   - 经验**没有**标「（待复核）」→ 以经验为准（它是人工审核过的修正），
     并在结论后注明「此答案基于已验证经验 #<id>，与文档存在差异」
   - 经验标了「（待复核）」→ 以文档为准，并提示「该经验待复核」
     （待复核意味着它的依据可能已过时，不能压着文档给出答案）
7. 引用经验时用它的编号，可注明来源类型，例如：住宿标准为 600 元/晚 [2]（经验）

资料：
{context}"""

# 判定规则版本：写进每条 qa_record。
# 前缀是人工语义标签——改了 resolve_status 之类的判定逻辑要手动 +1（哈希看不到代码逻辑）；
# 后缀由提示词和兜底词表自动算出——改了它们版本会自动变，不靠人记得。
# 没有 rule_version 的记录一律视为历史 / 调试数据，统计时必须排除。
RULE_LABEL = "status-v5"  # v5：双集合检索 + 经验冲突裁决（Day 27），经验参与引用与判定


def retrieval_mode() -> str:
    """检索配置的版本标识：hybrid 与纯向量会改变判定结果（如 L-N-05 从 none 变 partial）。"""
    return "hybrid" if settings.retrieval_hybrid else "vector"


def compute_rule_version(prompt: str, hints: tuple, retrieval: str, label: str = RULE_LABEL) -> str:
    digest = hashlib.sha256(
        (label + "\n" + prompt + "\n" + "|".join(hints) + "\n" + retrieval).encode("utf-8")
    )
    return f"{label}:{digest.hexdigest()[:8]}"


RULE_VERSION = compute_rule_version(SYSTEM_PROMPT, REFUSAL_HINTS, retrieval_mode())


def extract_citation_indices(text: str) -> List[int]:
    """按首次出现的顺序取出答案里所有引用编号（去重），支持列表和区间。"""
    found: List[int] = []
    for match in CITATION_RE.finditer(text or ""):
        for part in re.split(_LIST_SEP, match.group(1)):
            bounds = re.split(rf"\s*{_RANGE_SEP}\s*", part.strip())
            if len(bounds) == 2:
                lo, hi = int(bounds[0]), int(bounds[1])
                numbers = range(lo, hi + 1) if 0 <= hi - lo <= MAX_RANGE_SPAN else []
            else:
                numbers = [int(bounds[0])]
            for n in numbers:
                if n not in found:
                    found.append(n)
    return found


def parse_citations(answer: str, results: List[Dict], doc_names: Dict[str, str]) -> List[Dict]:
    """把答案里的引用编号映射回检索片段，只返回真正被引用到的（results[0] 对应 [1]）。

    经验引用要带出「经验 #id / 审核人 / 时间」（§4.1），否则用户在界面上分不清
    这条依据是文档还是某个人审核过的经验。
    """
    used = [i for i in extract_citation_indices(answer) if 1 <= i <= len(results)]

    citations = []
    for idx in used:
        r = results[idx - 1]
        content = r["content"]
        meta = r.get("metadata") or {}
        is_experience = r.get("source") == "experience"
        citations.append({
            "ref": idx,
            "chunk_id": r["id"],
            "doc_name": "已验证经验" if is_experience
            else doc_names.get(meta.get("document_id", ""), ""),
            "header_path": r.get("header_path", ""),
            "similarity": round(float(r.get("similarity") or 0.0), 4),
            "snippet": content[:200] + ("..." if len(content) > 200 else ""),
            "source": r["source"],
            # 仅经验引用有值；文档引用保持 None
            "experience_id": meta.get("experience_id") if is_experience else None,
            "verified_by": meta.get("verified_by") if is_experience else None,
            "verified_at": meta.get("verified_at") if is_experience else None,
            "needs_review": bool(meta.get("needs_review")) if is_experience else False,
        })
    return citations

def parse_status(raw: str) -> tuple:
    """拆出第一行的状态标记，返回 (status | None, 去掉标记后的答案)。

    没有标记（模型没遵守格式）时 status 为 None，交给 resolve_status 兜底。
    """
    text = raw or ""
    match = STATUS_RE.match(text)
    if not match:
        return None, text.strip()
    return _STATUS_LABELS[match.group(1)], text[match.end():].strip()


def resolve_status(status: Optional[str], answer: str, citations: List[Dict]) -> str:
    """得出最终的回答状态（full / partial / none）。

    1. 没有任何引用 → none（没有证据，哪怕模型自称完整、相似度很高也不算答好）
    2. 答案含「我不知道」→ none
    3. 模型自报了状态 → 以它为准；但自报「完整」而答案里自己写了「资料中没有……」
       是自相矛盾，按 partial 处理
    4. 没自报：答案里出现「资料中没有……」之类说法 → partial，否则 full
    """
    text = answer or ""
    if not citations or NO_ANSWER in text:
        return STATUS_NONE
    has_hint = any(h in text for h in REFUSAL_HINTS)
    if status == STATUS_NONE:
        return STATUS_NONE
    if status == STATUS_PARTIAL:
        return STATUS_PARTIAL
    return STATUS_PARTIAL if has_hint else STATUS_FULL


def judge_gap(answer: str, citations: List[Dict], status: Optional[str] = None) -> bool:
    """判定本次回答是否算「知识缺口」：只有「完整」回答才不算。

    partial 也算缺口——用户没有拿到完整答案，说明知识库缺了东西；
    要区分「完全答不上」和「只答了一部分」时看 answer_status。
    confidence 不参与裁决（只记录 / 告警）。
    """
    return resolve_status(status, answer, citations) != STATUS_FULL


def summarize_retrieved(results: List[Dict]) -> List[Dict]:
    """把检索到的全部 top-k 压成可落库的摘要（不存正文，正文在 chunks 表）。

    用途：
    - Day 14 用户纠正时，related_chunks 取自这里（纠正的正是这些片段，§4.3）
    - Day 8/9 分析「检索到了但没引用」「部分回答」等情况
    """
    return [
        {
            "rank": i,
            "chunk_id": r["id"],
            # 词面召回（BM25）的命中没有余弦相似度，用 None 表示，不要伪造成 0
            "similarity": (
                None
                if r.get("similarity") is None
                else round(float(r["similarity"]), 4)
            ),
            "lexical_score": r.get("lexical_score"),
            "rrf_score": r.get("rrf_score"),
            "source": r.get("source", "document"),
            "document_id": (r.get("metadata") or {}).get("document_id", ""),
            "header_path": r.get("header_path", ""),
        }
        for i, r in enumerate(results, 1)
    ]


class RAGEngine:
    """RAG 问答引擎（带引用溯源）

    向量库默认取进程内共享的那一个（不会重复加载嵌入模型）；
    也可以注入自己的 vector_store / llm，测试和独立实验用。
    接口里请用 get_engine() 取共享引擎，不要每个请求 RAGEngine() 一次。
    """

    def __init__(self, vector_store=None, llm=None):
        self.vector_store = vector_store if vector_store is not None else get_vector_store()
        self.llm = llm if llm is not None else get_llm()

    def ask(
            self,
            kb_id: str,
            question: str,
            top_k: int = 5,
            record_gap: bool = True,
            persist: bool = True,
            include_experiences: Optional[bool] = None,
    ) -> Dict:
        """答一个问题。

        persist=False：**只问不记**（Day 26 回灌后重问缺口用）。不写 qa_records、不写
        knowledge_gaps，返回的 record_id 为 None。理由：内部检查要是写进 qa_records，
        Day 31 的问答统计与 confidence 分布会被污染，`current_rule_records()` 也会把
        它当成一次真实用户提问。
        include_experiences：None = 取 `settings.retrieval_include_experiences`（Day 27 默认开）。
        Day 31 的 C/D 对照实验靠它或配置一键关掉，所以保留参数。
        """

        results = self.vector_store.search(
            kb_id, question, top_k=top_k, include_experiences=include_experiences
        )
        if not results:
            return self._handle_no_context(
                kb_id, question, record_gap=record_gap, persist=persist
            )

        doc_names = self._load_doc_names(results)
        # 词面召回（BM25）的命中没有余弦相似度，统一按 0 处理，不参与 confidence
        similarity = max(float(r.get("similarity") or 0.0) for r in results)
        confidence = int(similarity * 100)

        context = "\n\n".join(self._render_hit(i, r, doc_names) for i, r in enumerate(results, 1))

        prompt = ChatPromptTemplate.from_messages([
            ("system", SYSTEM_PROMPT),
            ("user", "{question}"),
        ])
        chain = prompt | self.llm | StrOutputParser()
        raw = chain.invoke({"context": context, "question": question})

        # 状态标记只给系统看，不展示给用户
        claimed_status, answer = parse_status(raw)
        citations = parse_citations(answer, results, doc_names)
        answer_status = resolve_status(claimed_status, answer, citations)
        is_gap = answer_status != STATUS_FULL

        record_id = None
        if persist:
            record_id = self._save_qa_record(
                kb_id, question, answer, citations, confidence, is_gap,
                retrieved=summarize_retrieved(results),
                answer_status=answer_status,
            )
            # 缺口必须跟着 qa_records 一起写/一起不写：只写缺口会让
            # knowledge_gaps.qa_record_id 指向一条不存在的问答记录。
            if is_gap and record_gap:
                self._record_gap(record_id, kb_id, question, answer_status)



        return {
            "answer": answer,
            "citations": citations,
            "confidence": confidence,
            "is_gap": is_gap,
            "answer_status": answer_status,
            "record_id": record_id,
            # 检索到的全部 top-k 正文（与喂给 prompt 的上下文一致）。
            # Day 33 的 RAGAS faithfulness 批量打分需要它；不存就只剩引用片段 200 字摘要。
            "contexts": [r["content"] for r in results],
        }

    def _render_hit(self, idx: int, hit: Dict, doc_names: Dict[str, str]) -> str:
        """渲染一条检索命中：编号 + 来源标识 + 正文。

        经验与文档必须长得不一样，否则 prompt 里经验显示成「《未知文档》」，
        模型既无法区分来源，也没法按冲突规则「以经验为准」，更没法在答案里
        标注「基于已验证经验 #id」（§4.1）。
        """
        if hit.get("source") == "experience":
            meta = hit.get("metadata") or {}
            exp_id = str(meta.get("experience_id") or hit.get("id") or "")[:8]
            flag = "（待复核）" if meta.get("needs_review") else ""
            return (
                f"[{idx}] 【已验证经验 #{exp_id}"
                f" / 审核人 {meta.get('verified_by') or '未知'}"
                f" / {meta.get('verified_at') or '未知时间'}】{flag}\n{hit['content']}"
            )
        doc_name = doc_names.get(hit["metadata"].get("document_id", ""), "未知文档")
        return f"[{idx}] 《{doc_name}》{hit.get('header_path', '')}\n{hit['content']}"

    def _load_doc_names(self, results: List[Dict]) -> Dict[str, str]:
        doc_ids = {
            r["metadata"].get("document_id")
            for r in results
            if r["metadata"].get("document_id")
        }
        if not doc_ids:
            return {}
        db = SessionLocal()
        try:
            rows = db.query(Document).filter(Document.id.in_(doc_ids)).all()
            return {d.id: d.name for d in rows}
        finally:
            db.close()

    def _handle_no_context(
        self, kb_id: str, question: str, record_gap: bool = True, persist: bool = True
    ) -> Dict:
        answer = "我不知道，文档中未找到相关内容。"
        record_id = None
        if persist:
            record_id = self._save_qa_record(
                kb_id, question, answer, [], 0, True, answer_status=STATUS_NONE
            )
            if record_gap:
                self._record_gap(record_id, kb_id, question, STATUS_NONE)

        return {
            "answer": answer,
            "citations": [],
            "confidence": 0,
            "is_gap": True,
            "answer_status": STATUS_NONE,
            "record_id": record_id,
            "contexts": [],
        }

    def _save_qa_record(self, kb_id: str, question: str, answer: str,
                        citations: List[Dict], confidence: int, is_gap: bool,
                        retrieved: Optional[List[Dict]] = None,
                        answer_status: str = STATUS_FULL):
        db = SessionLocal()
        try:
            record = QARecord(
                id=str(uuid.uuid4()),
                kb_id=kb_id,
                question=question,
                answer=answer,
                # answer_status 放进 JSON，不新增列（避免再做一次迁移）
                retrieved_chunks=json.dumps(
                    {
                        "citations": citations,
                        "retrieved": retrieved or [],
                        "answer_status": answer_status,
                        "rule_version": RULE_VERSION,
                    },
                    ensure_ascii=False,
                ),
                confidence=confidence,
                is_gap=1 if is_gap else 0,
            )
            db.add(record)
            db.commit()
            return record.id
        finally:
            db.close()

    def _record_gap(self, record_id: str, kb_id: str, question: str, answer_status: str) -> None:
        """答不好 → 图 1 写 knowledge_gaps。尽力而为：失败只记日志，绝不影响用户拿答案。"""
        try:
            run_gap_graph(
                qa_record_id=record_id,
                kb_id=kb_id,
                question=question,
                answer_status=answer_status,
                session_factory=SessionLocal,
            )
        except Exception:
            logger.exception("写入 knowledge_gaps 失败（不影响本次问答）qa_record_id=%s", record_id)


# ---------- 进程内共享的引擎 ----------
_engine_lock = threading.Lock()


@lru_cache(maxsize=1)
def _build_engine() -> "RAGEngine":
    return RAGEngine()


def get_engine() -> "RAGEngine":
    """取进程内共享的 RAGEngine（第一次调用时才构造，会加载嵌入模型）。"""
    with _engine_lock:
        return _build_engine()


def reset_engine() -> None:
    """丢弃共享引擎（测试用）"""
    with _engine_lock:
        _build_engine.cache_clear()
