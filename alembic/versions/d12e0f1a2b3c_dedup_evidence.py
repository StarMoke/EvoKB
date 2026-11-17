"""knowledge_gaps 加 dedup_evidence（Day 12 判重留痕）

判重合并/新建时记下证据（和谁比、相似度、LLM 理由、是否 dedup_failed），
给 Day 19 的 trace 接口留数据，也方便 Day 13 缺口页回查误合并原因。

Revision ID: d12e0f1a2b3c
Revises: c3a9f1e7b2d4
Create Date: 2026-11-16

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "d12e0f1a2b3c"
down_revision: Union[str, Sequence[str], None] = "c3a9f1e7b2d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("knowledge_gaps") as batch:
        batch.add_column(sa.Column("dedup_evidence", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("knowledge_gaps") as batch:
        batch.drop_column("dedup_evidence")
