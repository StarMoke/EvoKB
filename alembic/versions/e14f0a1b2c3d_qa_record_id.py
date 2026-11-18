"""experiences 加 qa_record_id + 外键 + 部分唯一索引（Day 14 用户纠正 → 候选提取）

幂等基础：同一条问答同时只能有**一条进行中**（candidate / verified）的 correction 候选；
被驳回（rejected）或过时（deprecated）后可以重新纠正，所以用「部分唯一索引」而不是普通唯一约束。

Revision ID: e14f0a1b2c3d
Revises: d12e0f1a2b3c
Create Date: 2026-11-17

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e14f0a1b2c3d"
down_revision: Union[str, Sequence[str], None] = "d12e0f1a2b3c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIVE_WHERE = "source = 'correction' AND status IN ('candidate','verified')"


def upgrade() -> None:
    with op.batch_alter_table("experiences") as batch:
        batch.add_column(sa.Column("qa_record_id", sa.String(), nullable=True))
        batch.create_foreign_key(
            "fk_exp_qa_record", "qa_records", ["qa_record_id"], ["id"]
        )
        batch.create_index(
            "uq_exp_qa_record_active",
            ["qa_record_id"],
            unique=True,
            sqlite_where=sa.text(_ACTIVE_WHERE),
        )


def downgrade() -> None:
    with op.batch_alter_table("experiences") as batch:
        batch.drop_index("uq_exp_qa_record_active")
        batch.drop_constraint("fk_exp_qa_record", type_="foreignkey")
        batch.drop_column("qa_record_id")
