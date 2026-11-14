"""documents.doc_key + 评分字段改 Float

- documents 新增 doc_key（跨版本不变的文档编号），并按文件名回填已有数据
- evaluations.score、experiences.confidence：Integer(0-100) → Float(0-1)，保留 RAGAS 原始精度

Revision ID: b7e1c2d9a4f0
Revises: 083de58ca132
Create Date: 2026-11-14

"""
import re
from pathlib import Path
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b7e1c2d9a4f0"
down_revision: Union[str, Sequence[str], None] = "083de58ca132"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 回填规则与 app/ingest/doc_key.py 一致；这里内联一份，保证迁移脚本不随业务代码变化
_CODE_RE = re.compile(r"^([A-Za-z]+-\d{4}-\d{3})")
_VERSION_SUFFIX_RE = re.compile(r"[\s_\-]?[vV]\d+$")


def _doc_key(file_name: str) -> str:
    stem = Path(file_name).stem.strip()
    m = _CODE_RE.match(stem)
    return m.group(1).upper() if m else _VERSION_SUFFIX_RE.sub("", stem).strip()


def upgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("doc_key", sa.String(length=200), nullable=True))
        batch.create_index("idx_document_kb_key", ["kb_id", "doc_key"])

    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, name FROM documents")).fetchall()
    for doc_id, name in rows:
        conn.execute(
            sa.text("UPDATE documents SET doc_key = :k WHERE id = :i"),
            {"k": _doc_key(name), "i": doc_id},
        )

    with op.batch_alter_table("evaluations") as batch:
        batch.alter_column("score", existing_type=sa.Integer(), type_=sa.Float())
    with op.batch_alter_table("experiences") as batch:
        batch.alter_column("confidence", existing_type=sa.Integer(), type_=sa.Float())


def downgrade() -> None:
    with op.batch_alter_table("experiences") as batch:
        batch.alter_column("confidence", existing_type=sa.Float(), type_=sa.Integer())
    with op.batch_alter_table("evaluations") as batch:
        batch.alter_column("score", existing_type=sa.Float(), type_=sa.Integer())

    with op.batch_alter_table("documents") as batch:
        batch.drop_index("idx_document_kb_key")
        batch.drop_column("doc_key")
