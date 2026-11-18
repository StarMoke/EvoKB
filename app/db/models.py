from datetime import datetime, timezone

from sqlalchemy import Column, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import declarative_base, relationship

from app.db.enums import ChunkStatus, DocumentStatus

Base = declarative_base()


class KnowledgeBase(Base):
    """知识库表"""
    __tablename__ = "knowledge_bases"

    id = Column(String, primary_key=True)
    name = Column(String(200), nullable=False)
    description = Column(Text)
    created_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())

    # 关联
    documents = relationship("Document", back_populates="kb", cascade="all, delete-orphan")


class Document(Base):
    """文档表"""
    __tablename__ = "documents"

    id = Column(String, primary_key=True)
    kb_id = Column(String, ForeignKey("knowledge_bases.id"), nullable=False)
    name = Column(String(500), nullable=False)
    # 跨版本不变的逻辑编号（如 HR-2024-001），v1/v2 共用，用于版本对齐（§4.7）
    doc_key = Column(String(200))
    file_type = Column(String(50))
    status = Column(String(20), default=DocumentStatus.PENDING.value)
    version = Column(Integer, default=1)  # 同一 kb 内同一 doc_key 的第几版
    created_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())
    updated_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())

    # 关联
    kb = relationship("KnowledgeBase", back_populates="documents")
    chunks = relationship("Chunk", back_populates="document", cascade="all, delete-orphan")

    # 索引
    __table_args__ = (
        Index("idx_document_kb", "kb_id"),
        Index("idx_document_status", "status"),
        Index("idx_document_kb_key", "kb_id", "doc_key"),
    )


class Chunk(Base):
    """切片表"""
    __tablename__ = "chunks"

    id = Column(String, primary_key=True)
    document_id = Column(String, ForeignKey("documents.id"), nullable=False)
    content = Column(Text, nullable=False)
    # 规范化空白后的 SHA-256（app/ingest/hashing.py）
    content_hash = Column(String(64), nullable=False)
    header_path = Column(String(500))  # 标题路径，如"差旅制度 > 住宿标准 > 一线城市"
    # 整篇文档里的顺序号（第几个 chunk），**不是**小节内序号：上游多一节会让后面全部偏移。
    # Day 29 对齐新旧版本时要按 header_path 分组重新计算小节内序号（ADR 0002）
    sequence = Column(Integer, default=0)
    status = Column(String(20), default=ChunkStatus.ACTIVE.value)
    vector_id = Column(String)  # Chroma 里的 id
    created_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())

    # 关联
    document = relationship("Document", back_populates="chunks")

    # 索引
    __table_args__ = (
        Index("idx_chunk_document", "document_id"),
        Index("idx_chunk_status", "status"),
        Index("idx_chunk_hash", "content_hash"),
    )

class QARecord(Base):
    """问答记录表"""
    __tablename__ = "qa_records"

    id = Column(String, primary_key=True)
    kb_id = Column(String, ForeignKey("knowledge_bases.id"), nullable=False)
    question = Column(Text, nullable=False)
    answer = Column(Text)
    retrieved_chunks = Column(Text)  # JSON 字符串，存引用列表
    confidence = Column(Integer, default=0)  # 0-100
    is_gap = Column(Integer, default=0)  # 0/1 (SQLite 用整数模拟布尔)
    created_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())

    __table_args__ = (
        Index("idx_qa_kb", "kb_id"),
        Index("idx_qa_gap", "is_gap"),
    )


class KnowledgeGap(Base):
    """知识缺口表

    存法（Day 11 定）：**每次答不好记一行**，同簇共享 cluster_id。
    - count 列恒为 1（占位）；真实计数用 `GROUP BY cluster_id` 聚合，勿依赖本列。
    - 选「每行记一次」而非「每簇一行」：Day 14 用户纠正要拿到「那一次」的
      qa_record_id 去取 related_chunks，每簇一行会丢掉后续出现的检索证据。
    """
    __tablename__ = "knowledge_gaps"

    id = Column(String, primary_key=True)
    kb_id = Column(String, ForeignKey("knowledge_bases.id"), nullable=False)
    qa_record_id = Column(String, ForeignKey("qa_records.id"))
    question = Column(Text, nullable=False)
    # none / partial / wrong_answer（见 GapReason；Day 11 起 low_confidence 不再作为缺口原因）
    reason = Column(String(50))
    cluster_id = Column(String)  # 同类问题共用的簇 id（Day 11 精确匹配占位，Day 12 换聚类）
    count = Column(Integer, default=1)  # 恒为 1（占位）；真实计数 = GROUP BY cluster_id
    # JSON：判重留痕（和谁比、相似度、LLM 理由、是否 dedup_failed），Day 19 trace 用（Day 12 加）
    dedup_evidence = Column(Text)
    status = Column(String(20), default="open")  # open / resolved
    resolved_by = Column(String(50))  # new_document / manual / experience_injected
    created_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())

    __table_args__ = (
        Index("idx_gap_kb_cluster", "kb_id", "cluster_id"),
        Index("idx_gap_status", "status"),
    )


class Experience(Base):
    """经验条目表（核心表）"""
    __tablename__ = "experiences"

    id = Column(String, primary_key=True)
    kb_id = Column(String, ForeignKey("knowledge_bases.id"), nullable=False)
    gap_id = Column(String, ForeignKey("knowledge_gaps.id"))
    # 同一问答同时只能有一条「进行中」的 correction 候选（部分唯一索引，见 __table_args__）；
    # 被驳回 / 过时后可重新纠正。manual 来源为 NULL。
    qa_record_id = Column(String, ForeignKey("qa_records.id"))
    title = Column(String(500))
    content = Column(Text, nullable=False)
    source = Column(String(50))  # correction / manual
    relation = Column(String(50))  # new / update / conflict
    target_experience_id = Column(String, ForeignKey("experiences.id"))
    status = Column(String(50), default="candidate")
    pre_review_status = Column(String(20))  # pass / flag / block
    pre_review_reason = Column(Text)
    scope = Column(Text)  # JSON
    evidence = Column(Text)  # JSON
    related_chunks = Column(Text)  # JSON，过时判断用
    needs_review = Column(Integer, default=0)  # 待复核标记
    confidence = Column(Float)  # 评测分数（0-1），仅排序用
    reject_reason = Column(Text)
    verified_by = Column(String(200))
    verified_at = Column(String)
    deprecated_at = Column(String)
    created_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())

    __table_args__ = (
        Index("idx_exp_kb_status", "kb_id", "status"),
        Index("idx_exp_prereview", "pre_review_status"),
        # 部分唯一索引：只约束「进行中」的纠正候选，SQLite 支持 WHERE 子句的部分索引。
        # 没有它的话，并发两个请求「先查后写」都会查不到，各写一条重复候选。
        Index(
            "uq_exp_qa_record_active",
            "qa_record_id",
            unique=True,
            sqlite_where=text(
                "source = 'correction' AND status IN ('candidate','verified')"
            ),
        ),
    )


class StatusChange(Base):
    """状态变更记录表"""
    __tablename__ = "status_changes"

    id = Column(String, primary_key=True)
    experience_id = Column(String, ForeignKey("experiences.id"), nullable=False)
    from_status = Column(String(50))
    to_status = Column(String(50), nullable=False)
    trigger = Column(String(100))  # manual_review / document_update / reject
    operator = Column(String(200))
    created_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())

    __table_args__ = (
        Index("idx_change_exp", "experience_id"),
    )


class InjectionTask(Base):
    """回灌任务表"""
    __tablename__ = "injection_tasks"

    id = Column(String, primary_key=True)
    experience_id = Column(String, ForeignKey("experiences.id"), nullable=False)
    injection_key = Column(String(200), unique=True, nullable=False)  # 幂等键
    status = Column(String(20), default="pending")
    retry_count = Column(Integer, default=0)
    created_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())
    updated_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())

    __table_args__ = (
        Index("idx_injection_status", "status"),
    )


class Evaluation(Base):
    """评测记录表"""
    __tablename__ = "evaluations"

    id = Column(String, primary_key=True)
    target_type = Column(String(50), nullable=False)  # qa_record / experience
    target_id = Column(String, nullable=False)
    metric = Column(String(100))  # faithfulness / answer_relevancy 等
    score = Column(Float)  # 0-1，保留 RAGAS 原始精度
    tool = Column(String(50))  # ragas
    created_at = Column(String, default=lambda: datetime.now(timezone.utc).isoformat())

    __table_args__ = (
        Index("idx_eval_target", "target_type", "target_id"),
    )