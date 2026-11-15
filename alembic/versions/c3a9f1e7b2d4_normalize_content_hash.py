"""chunks.content_hash 改为「规范化空白后」的 SHA-256（数据迁移，不改表结构）

此前 content_hash = sha256(原文)，换行 / 缩进 / 全角空格这类排版变化也会让哈希变化，
Day 29 的过时判断会产生大量误报。新口径见 app/ingest/hashing.py。
库里已有的 chunk 必须用同一口径重算，否则新旧版本的哈希没有可比性。

可逆：旧口径就是 sha256(content)（content 即当时参与哈希的 chunk 文本）。
规范化函数在这里内联一份：历史迁移要冻结当时的行为，不依赖会演进的业务代码。

Revision ID: c3a9f1e7b2d4
Revises: b7e1c2d9a4f0
Create Date: 2026-11-15

"""
import hashlib
import re
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "c3a9f1e7b2d4"
down_revision: Union[str, Sequence[str], None] = "b7e1c2d9a4f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INVISIBLE = re.compile(r"[\ufeff\u200b]")
_WHITESPACE = re.compile(r"\s+")


def _new_hash(text: str) -> str:
    normalized = _WHITESPACE.sub(" ", _INVISIBLE.sub("", text or "")).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _old_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _rehash(fn) -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, content, content_hash FROM chunks")).fetchall()
    for chunk_id, content, current in rows:
        new = fn(content)
        if new != current:
            conn.execute(
                sa.text("UPDATE chunks SET content_hash = :h WHERE id = :i"),
                {"h": new, "i": chunk_id},
            )


def upgrade() -> None:
    _rehash(_new_hash)


def downgrade() -> None:
    _rehash(_old_hash)
