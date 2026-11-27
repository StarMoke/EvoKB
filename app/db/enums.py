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

class Trigger(str, Enum):
    """状态变更的触发来源（写进 status_changes.trigger）

    取值与设计文档 §5 一致。Day 26 若需要「系统自动废弃旧经验」再补 system。
    """
    MANUAL_REVIEW = "manual_review"      # 审核台人工通过
    REJECT = "reject"                    # 人工驳回
    DOCUMENT_UPDATE = "document_update"  # 文档变化触发待复核 / 过时（Day 29）
    SYSTEM = "system"                    # 系统自动（Day 26 回灌时废弃旧经验）
    MANUAL_DEPRECATE = "manual_deprecate"  # Day 29 审核台人工判定「依据已过时」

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
    - wrong_answer：用户点「答错了」（**推后到 Day 26 接入**）

    为什么 wrong_answer 要推后：这类缺口来自一条本来被判 full 的回答，
    Day 26 / Day 28 判缺口 resolved 的标准是「重问后答上了」——对 none / partial 没问题，
    但对 wrong_answer 会误关：重问依然会得 full，缺口会被立刻标成已解决，
    而答案其实还是错的。它的 resolved 判据必须是「重问后答案体现了纠正内容且引用对应经验」，
    这条规则要在 Day 26 设计，不能复用「答上了」。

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