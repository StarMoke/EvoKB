"""experiences 加 qa_record_id（Day 14 用户纠正 → 候选提取）

幂等基础：同一条问答被纠正两次不该生成两条候选。qa_record_id 关联触发纠正的那条问答；
manual 来源（管理员补充）不经过问答，此列为 NULL。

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


def upgrade() -> None:
    with op.batch_alter_table("experiences") as batch:
        batch.add_column(sa.Column("qa_record_id", sa.String(), nullable=True))
        batch.create_index("idx_exp_qa_record", ["qa_record_id"])


def downgrade() -> None:
    with op.batch_alter_table("experiences") as batch:
        batch.drop_index("idx_exp_qa_record")
        batch.drop_column("qa_record_id")
