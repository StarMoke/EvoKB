"""§4.6 的三个后处理器（Day 28）。

## 为什么后处理而不是入库时同步做

重问缺口 = 每个缺口一次 RAG + LLM（约 3–5 秒）；一个 KB 攒 10 个缺口就是半分钟。
上传接口不该为此卡住，所以走 FastAPI `BackgroundTasks`（响应先返回，处理器随后跑）。

## 为什么处理器之间互不影响

文档入库是既成事实（chunk 已写、向量已建、可检索）。后处理失败只意味着
「还没来得及回收缺口 / 标记待复核」，下一份文档上传时会再轮到；若让它抛出去，
用户会以为上传失败，可能重复上传同一份文档。

## 本日不做「上传返回任务 id」

计划写的是「入库改为异步：上传返回任务 id，处理完成后更新文档状态」。
本轮只把**后处理**放到响应之后（`BackgroundTasks`），上传本身仍是同步切分 + 向量化：
验收点只是「上传后缺口自动 resolved」，真异步要动 `ingest_document`、`Document.status`
流转、上传测试与问答页，留 Day 30 缓冲期评估（见 devlog §2.1）。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from app.db.enums import ChunkStatus, GapStatus
from app.db.models import Chunk, Document, Experience, KnowledgeGap
from app.docupdate.versioning import find_changed_chunks, flag_related_experiences
from app.prereview.conflict import STATUS_CONFLICT, detect_conflict

logger = logging.getLogger(__name__)

# 一次上传最多重问多少个缺口：每个 = 1 次检索 + 1 次 LLM（3–5 秒）。
# 按 created_at 升序（最老的先问）——老缺口更可能是「一直等一份文档」的那批。
MAX_GAP_RECHECKS_ON_UPLOAD = 10

# 一次上传最多检查多少个 chunk 与经验冲突（与 settings.conflict_max_chunks 对齐）
MAX_CHUNKS_FOR_CONFLICT = 8

# 最高经验相似度低于它就不再送 LLM（沿用 Day 15 的 compare_tau_low = 0.5）
EXPERIENCE_CONFLICT_TAU = 0.5

AskFn = Callable[[str, str], Dict[str, Any]]


def _default_ask() -> AskFn:
    """默认重问实现：只问不记 + 读经验集合（与 Day 26 的 `_default_ask` 同口径）。

    persist=False：不写 qa_records / knowledge_gaps，否则内部检查会变成「用户提问」，
    Day 31 的问答统计与 confidence 分布全被污染；
    include_experiences=True：已有经验也算「已具备的知识」，一份新文档 + 已有经验
    共同决定缺口是否真的补上了；
    record_gap=False：即便仍答不上也不能再生成缺口。
    """

    def _ask(kb_id: str, question: str) -> Dict[str, Any]:
        from app.rag.qa import get_engine  # 延迟导入，避免顶层循环依赖

        return get_engine().ask(
            kb_id, question, persist=False, include_experiences=True, record_gap=False
        )

    return _ask


def _mark_resolved_if_answerable(
    db, gap: KnowledgeGap, ask: AskFn, resolved_by: str
) -> bool:
    """问一次，答上了就标 resolved。返回是否解决。

    Day 26 的 `injection.worker._resolve_related_gaps` 里有一份同样的判定，
    故意不抽公共模块：那边要「同簇范围 + 上限 3」，这边是「全 KB + 上限 10」，
    强行合并会让 `docupdate ↔ injection` 互相 import。**日后若出现第三处，再抽。**

    ## 归因修正（真实验收发现）

    `resolved_by` 应该表示**知识来自哪里**，不只是「哪件事触发的」。
    重问时 `include_experiences=True`，所以一条缺口可能是被**已有经验**答上的
    （触发源却是文档上传）。真实验收里就出现了：上传股权激励文档，6 条
    「加班/远程/实习」类缺口一起被关 —— 它们其实早已被 Day 27 回灌的经验解决，
    只是那条重复缺口还 open。全标 `new_document` 会让人误以为文档里写了这些内容。

    所以：`resolved_by == "new_document"` 但引用里**没有新文档 chunk** 时，
    改标 `experience_injected`。（worker 那条路径本来就是 experience_injected，不受影响。）
    """
    try:
        result = ask(gap.kb_id, gap.question)
    except Exception:  # noqa: BLE001 —— 单条缺口失败不该中断整批
        logger.exception("缺口重问失败（跳过）：%s", gap.id)
        return False

    if result.get("answer_status") != "full":
        return False

    label = resolved_by
    citations = result.get("citations") or []
    if resolved_by == "new_document" and citations:
        cited_document = any(
            (c.get("source") or "document") == "document" for c in citations
        )
        if not cited_document:
            label = "experience_injected"

    gap.status = GapStatus.RESOLVED.value
    gap.resolved_by = label
    db.commit()
    logger.info("缺口已解决（%s）：%s", label, gap.id)
    return True


def recheck_gaps_for_new_doc(
    db,
    kb_id: str,
    ask: Optional[AskFn] = None,
    limit: int = MAX_GAP_RECHECKS_ON_UPLOAD,
) -> Dict[str, int]:
    """处理器 1：用新入库的文档重问 open 缺口（§4.6 第 1 条）。

    返回 `{"resolved": n, "still_open": n, "total": n}`。
    **不抛异常**：后处理失败不该让上传报错。
    """
    ask = ask or _default_ask()
    gaps = (
        db.query(KnowledgeGap)
        .filter(
            KnowledgeGap.kb_id == kb_id,
            KnowledgeGap.status == GapStatus.OPEN.value,
        )
        .order_by(KnowledgeGap.created_at.asc(), KnowledgeGap.id.asc())
        .all()
    )
    total = len(gaps)
    if total > limit:
        logger.info(
            "open 缺口 %s 条，超过单次上限 %s，只重问最老的 %s 条（kb=%s）",
            total, limit, limit, kb_id,
        )
        gaps = gaps[:limit]

    resolved = 0
    for gap in gaps:
        if _mark_resolved_if_answerable(db, gap, ask, "new_document"):
            resolved += 1

    return {"resolved": resolved, "still_open": len(gaps) - resolved, "total": total}


# ---------- 处理器 2：新 chunk vs Verified 经验 ----------


def _reference_chunks(exp_hits: List[Dict]) -> List[Dict]:
    """把经验命中转成 `detect_conflict` 要的「参照片段」形状。

    字段名沿用 chunk 那套（chunk_id / content / header_path / document_id），
    因为冲突检测的 prompt 与归一化逻辑都按这个形状写；
    `chunk_id` 放**经验 id** —— `contradicting[].chunk_id` 会原样回传，
    我们靠它定位该把哪条经验标为待复核。放成 chunk id 就指到文档片段上去了。
    """
    refs = []
    for hit in exp_hits:
        meta = hit.get("metadata") or {}
        refs.append({
            "chunk_id": meta.get("experience_id") or hit.get("id", ""),
            "content": hit.get("content", ""),
            "header_path": meta.get("title", ""),
            "document_id": "",
            "similarity": hit.get("similarity"),
        })
    return refs


def _sync_needs_review(db, kb_id: str, experience_id: str, vector_store) -> bool:
    """置 `needs_review=True` **并重写经验向量**。返回是否真的改了。

    只写数据库等于没改：Day 27 的降权与 prompt 「待复核」标记读的都是
    经验集合里的 metadata。不同步的话，被标待复核的经验照样压着文档给答案，
    这个处理器就白做了。
    """
    from app.injection.worker import _experience_payload

    exp = db.query(Experience).filter(Experience.id == experience_id).first()
    if exp is None:
        logger.warning("待复核标记失败：经验不存在 %s", experience_id)
        return False
    if exp.needs_review:
        return False                      # 已经标过，幂等

    exp.needs_review = 1
    db.commit()
    vector_store.upsert_experiences(kb_id, [_experience_payload(exp)])
    logger.warning("经验已标记待复核（新文档内容与之矛盾）：%s", experience_id)
    return True


def check_new_chunks_against_experiences(
    db,
    kb_id: str,
    doc_id: str,
    vector_store=None,
    llm=None,
    limit: int = MAX_CHUNKS_FOR_CONFLICT,
) -> Dict[str, int]:
    """处理器 2：新 chunk 与已验证经验冲突 → 经验 `needs_review=True`（§4.6 第 2 条）。

    **方向是反的**：Day 22 的逻辑是「候选知识 vs 文档片段」，这里把
    **新 chunk 正文当候选、把相似经验当参照片段**。语义仍然成立（都在问
    「两边对同一件事的说法是否矛盾」），但读代码时别搞反。

    三道成本闸：
    1. 每文档最多 `limit=8` 个 chunk（对齐 `conflict_max_chunks`）；
    2. 每个 chunk 只取 `top_k=3` 条经验；
    3. 最高经验相似度 < `EXPERIENCE_CONFLICT_TAU(0.5)` 直接跳过，不调 LLM。

    只改 `needs_review`，**不改状态**（§5.1：内容冲突 ≠ 一定过时，交人复核）。
    返回 `{"checked": n, "flagged": n, "skipped": n}`。
    """
    if vector_store is None:
        from app.index.vector_store import get_vector_store

        vector_store = get_vector_store()

    chunks = (
        db.query(Chunk)
        .filter(
            Chunk.document_id == doc_id,
            Chunk.status == ChunkStatus.ACTIVE.value,
        )
        .order_by(Chunk.sequence.asc())
        .limit(limit)
        .all()
    )

    checked = flagged = skipped = 0
    for chunk in chunks:
        exp_hits = vector_store.search_experiences(kb_id, chunk.content, top_k=3)
        top_sim = max((h.get("similarity") or 0.0 for h in exp_hits), default=0.0)
        if not exp_hits or top_sim < EXPERIENCE_CONFLICT_TAU:
            skipped += 1
            continue

        checked += 1
        try:
            result = detect_conflict(chunk.content, _reference_chunks(exp_hits), llm=llm)
        except Exception:  # noqa: BLE001 —— 单段失败不该中断整批
            logger.exception("冲突检测失败（跳过）：chunk=%s", chunk.id)
            continue

        if result.status != STATUS_CONFLICT:
            continue
        for item in result.contradicting or []:
            exp_id = item.get("chunk_id") if isinstance(item, dict) else None
            if exp_id and _sync_needs_review(db, kb_id, exp_id, vector_store):
                flagged += 1

    return {"checked": checked, "flagged": flagged, "skipped": skipped}


# ---------- 处理器 3：过时判断（Day 29 实现） ----------


def trigger_stale_check(
    db, kb_id: str, doc_id: str, vector_store=None
) -> Dict[str, Any]:
    """处理器 3：文档改版 → 只把「内容真的变了」的旧 chunk 关联经验标待复核（§4.7）。

    流程：
    1. 取本文档的 `doc_key` / `version`；`version <= 1` → 首次上传，什么都不做；
    2. 找 `version - 1` 的上一版（**按 version 找，不按时间**：同一 doc_key 重传多次时
       按 created_at 取「上一个」会取错）；
    3. 两版 active chunk 按 `(doc_key, header_path, 小节内序号)` 对齐比 `content_hash`；
    4. 变了 / 被删的旧 chunk → `pending_review`（SQLite **+** Chroma metadata）；
    5. 这些 chunk 关联的经验 → `needs_review=1`（并同步经验向量）。

    返回统计，便于日志与验收对照 MANIFEST。
    """
    if vector_store is None:
        from app.index.vector_store import get_vector_store

        vector_store = get_vector_store()

    doc = db.query(Document).filter(Document.id == doc_id).first()
    if doc is None:
        logger.warning("过时判断跳过：文档不存在 %s", doc_id)
        return {"skipped": "no_document"}
    if not doc.doc_key:
        logger.info("过时判断跳过：文档没有 doc_key（无法跨版本对齐）%s", doc_id)
        return {"skipped": "no_doc_key"}
    if (doc.version or 1) <= 1:
        return {"skipped": "first_version"}

    previous = (
        db.query(Document)
        .filter(
            Document.kb_id == kb_id,
            Document.doc_key == doc.doc_key,
            Document.version == doc.version - 1,
        )
        .first()
    )
    if previous is None:
        logger.warning(
            "过时判断跳过：找不到上一版 doc_key=%s version=%s",
            doc.doc_key, doc.version - 1,
        )
        return {"skipped": "no_previous_version"}

    def _active_chunks(document_id):
        return (
            db.query(Chunk)
            .filter(
                Chunk.document_id == document_id,
                Chunk.status == ChunkStatus.ACTIVE.value,
            )
            .order_by(Chunk.sequence.asc())
            .all()
        )

    result = find_changed_chunks(
        _active_chunks(previous.id), _active_chunks(doc.id), doc.doc_key
    )

    changed_ids = []
    for item in result["changed"]:
        old = item["chunk"]
        old.status = ChunkStatus.PENDING_REVIEW.value
        changed_ids.append(old.id)
    if changed_ids:
        db.commit()
        # metadata 同步：检索的 where 过滤读的是 Chroma，不是 SQLite
        vector_store.update_chunk_status(
            kb_id, changed_ids, ChunkStatus.PENDING_REVIEW.value
        )

    flagged = flag_related_experiences(db, vector_store, kb_id, changed_ids)
    stats = {
        "version": doc.version,
        "changed_chunks": len(changed_ids),
        "unchanged": result["unchanged"],
        "added": result["added"],
        "experiences_flagged": len(flagged["flagged"]),
        "experiences_already_flagged": flagged["skipped_already"],
    }
    logger.info("过时判断完成：doc=%s stats=%s", doc_id, stats)
    return stats


# ---------- 总装 ----------


def run_post_ingest_handlers(
    db, kb_id: str, doc_id: str, vector_store=None, llm=None, ask: Optional[AskFn] = None
) -> Dict[str, Any]:
    """入库后处理总装：三个处理器各跑一次，互不影响。

    **每个处理器单独 try/except**：冲突检测挂了不该影响缺口重问；任何一个挂了
    也不该让「过时判断」的调用链断掉（Day 29 要靠它）。
    返回各自统计，便于日志与测试断言。
    """
    stats: Dict[str, Any] = {}

    # 三个处理器共用同一个 vector_store：它构造时会加载嵌入模型，不能每个处理器各建一个
    if vector_store is None:
        from app.index.vector_store import get_vector_store

        vector_store = get_vector_store()

    try:
        stats["gaps"] = recheck_gaps_for_new_doc(db, kb_id, ask=ask)
    except Exception:  # noqa: BLE001
        logger.exception("处理器 1（重问缺口）失败：kb=%s", kb_id)
        stats["gaps"] = {"error": "failed"}

    try:
        stats["conflicts"] = check_new_chunks_against_experiences(
            db, kb_id, doc_id, vector_store=vector_store, llm=llm
        )
    except Exception:  # noqa: BLE001
        logger.exception("处理器 2（经验冲突检测）失败：kb=%s doc=%s", kb_id, doc_id)
        stats["conflicts"] = {"error": "failed"}

    try:
        stats["stale_check"] = trigger_stale_check(
            db, kb_id, doc_id, vector_store=vector_store
        )
    except Exception:  # noqa: BLE001
        logger.exception("处理器 3（过时判断）失败：kb=%s doc=%s", kb_id, doc_id)
        stats["stale_check"] = "failed"

    return stats
