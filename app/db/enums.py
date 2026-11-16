from enum import Enum


class ExperienceStatus(str, Enum):
    """经验状态"""
    CANDIDATE = "candidate"
    VERIFIED = "verified"
    DEPRECATED = "deprecated"
    REJECTED = "rejected"

class ExperienceSource(str, Enum):
    """经验来源"""
    CORRECTION = "correction"
    MANUAL = "manual"

class ExperienceRelation(str, Enum):
    """经验关系"""
    NEW = "new"
    UPDATE = "update"
    CONFLICT = "conflict"

class PreReviewStatus(str, Enum):
    """预审状态"""
    PASS = "pass"
    FLAG = "flag"
    BLOCK = "block"

class ChunkStatus(str, Enum):
    """chunk 状态"""
    ACTIVE = "active"
    PENDING_REVIEW = "pending_review"
    DEPRECATED = "deprecated"

class DocumentStatus(str, Enum):
    """文档状态"""
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"

class GapReason(str, Enum):
    """缺口原因（与回答状态一一对应，见 Day 11 / ADR 0003）

    - none：answer_status == none（资料里没有）
    - partial：answer_status == partial（只答了一部分）
    - wrong_answer：用户点「答错了」（Day 14 接入）

    注意：不再有 low_confidence——confidence 不参与缺口判定，只做告警（ADR 0003）。
    """
    NONE = "none"
    PARTIAL = "partial"
    WRONG_ANSWER = "wrong_answer"

class GapStatus(str, Enum):
    """缺口状态"""
    OPEN = "open"
    RESOLVED = "resolved"

class InjectionStatus(str, Enum):
    """回灌任务状态"""
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"