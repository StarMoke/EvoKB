"""qa_records 的读取入口：统计 / 评估一律从这里取，不要直接 SELECT *。

背景：qa_records 里混着多代判定口径的数据——Day 7 初版、Day 8「以引用为准」、
Day 8.6 的回答状态（还经历了两版提示词），再加上大量调试产生的记录。
没有 rule_version 的记录是历史 / 调试数据；有 rule_version 的，也只有和当前规则一致的才可比。

注意：这只解决「不同规则代际混在一起」。它分不开「开发时手动跑的」和「评估时跑的」——
评估脚本应当用独立数据库并自己保存结果，不要读开发库的 qa_records。
"""

from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Query, Session

from app.db.models import QARecord
from app.rag.qa import RULE_VERSION


def current_rule_records(db: Session, kb_id: Optional[str] = None) -> Query:
    """只返回按「当前判定规则」产生的记录（可选再按知识库过滤）。"""
    query = db.query(QARecord).filter(
        func.json_extract(QARecord.retrieved_chunks, "$.rule_version") == RULE_VERSION
    )
    if kb_id is not None:
        query = query.filter(QARecord.kb_id == kb_id)
    return query
