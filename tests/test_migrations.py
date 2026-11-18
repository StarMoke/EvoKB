"""迁移的自动化验证（Day 14 新增）。

背景：Day 14 的迁移此前只手工在临时库跑过一次，没有任何自动化。
Day 12 的 dedup_evidence 也是同样情况。这个文件把两件事锁住：

1. `alembic upgrade head` 能在空库上跑通，且最终结构符合模型声明
   （experiences.qa_record_id 列 / 指向 qa_records 的外键 / 部分唯一索引带 WHERE）
2. `downgrade` 能回退，列、外键、索引都被删掉

做法：起子进程跑 `alembic`，用 DATABASE_URL 指向 tmp_path。
不用 in-process 的方式，是因为 alembic/env.py 在导入时就绑定了 DATABASE_URL，
当前进程里 app.db.session 已经指向测试库，改起来容易误伤。
"""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]

HEAD_REVISION = "e14f0a1b2c3d"
PREV_REVISION = "d12e0f1a2b3c"


@pytest.fixture()
def migrated_db(tmp_path):
    """在 tmp_path 上跑 upgrade head，返回 (db_path, 环境变量)。"""
    db_path = tmp_path / "migrate.db"
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "CHROMA_PATH": (tmp_path / "chroma").as_posix(),
        "UPLOAD_DIR": (tmp_path / "uploads").as_posix(),
        "LLM_CACHE_PATH": (tmp_path / "llm_cache.db").as_posix(),
        "PRELOAD_MODELS": "false",
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, f"upgrade 失败：\n{result.stdout}\n{result.stderr}"
    return db_path, env


def _alembic(env, *args):
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _connect(db_path):
    return sqlite3.connect(db_path.as_posix())


def test_upgrade_reaches_head_and_records_revision(migrated_db):
    db_path, _ = migrated_db
    conn = _connect(db_path)
    try:
        version = conn.execute("select version_num from alembic_version").fetchone()[0]
    finally:
        conn.close()
    assert version == HEAD_REVISION


def test_experiences_has_qa_record_id_column(migrated_db):
    db_path, _ = migrated_db
    conn = _connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("pragma table_info(experiences)")}
    finally:
        conn.close()
    assert "qa_record_id" in columns


def test_qa_record_id_has_foreign_key_to_qa_records(migrated_db):
    db_path, _ = migrated_db
    conn = _connect(db_path)
    try:
        fks = conn.execute("pragma foreign_key_list(experiences)").fetchall()
    finally:
        conn.close()
    # (id, seq, table, from, to, on_update, on_delete, match)
    targets = {(row[2], row[3], row[4]) for row in fks}
    assert ("qa_records", "qa_record_id", "id") in targets


def test_partial_unique_index_exists_with_where_clause(migrated_db):
    db_path, _ = migrated_db
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "select sql from sqlite_master where type='index' "
            "and name='uq_exp_qa_record_active'"
        ).fetchall()
        index_list = conn.execute("pragma index_list(experiences)").fetchall()
    finally:
        conn.close()

    assert rows, "缺少索引 uq_exp_qa_record_active"
    sql = rows[0][0]
    assert "UNIQUE" in sql.upper()
    assert "WHERE" in sql.upper()          # 部分索引，不是全表唯一
    assert "candidate" in sql and "verified" in sql

    unique_flags = {row[1]: row[2] for row in index_list}
    assert unique_flags.get("uq_exp_qa_record_active") == 1


def test_day12_dedup_evidence_column_present_at_head(migrated_db):
    """Day 12 的迁移也一起验证：真实库还停在 c3a9f1e7b2d4，届时两条都会补上。"""
    db_path, _ = migrated_db
    conn = _connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("pragma table_info(knowledge_gaps)")}
    finally:
        conn.close()
    assert "dedup_evidence" in columns


def test_downgrade_removes_column_foreign_key_and_index(migrated_db):
    db_path, env = migrated_db

    result = _alembic(env, "downgrade", PREV_REVISION)
    assert result.returncode == 0, f"downgrade 失败：\n{result.stdout}\n{result.stderr}"

    conn = _connect(db_path)
    try:
        version = conn.execute("select version_num from alembic_version").fetchone()[0]
        columns = {row[1] for row in conn.execute("pragma table_info(experiences)")}
        fks = conn.execute("pragma foreign_key_list(experiences)").fetchall()
        idx = conn.execute(
            "select name from sqlite_master where name='uq_exp_qa_record_active'"
        ).fetchall()
    finally:
        conn.close()

    assert version == PREV_REVISION
    assert "qa_record_id" not in columns
    assert all(row[3] != "qa_record_id" for row in fks)
    assert idx == []
    # Day 12 的列不受影响（只回退 Day 14 这一条）
    conn = _connect(db_path)
    try:
        gap_columns = {row[1] for row in conn.execute("pragma table_info(knowledge_gaps)")}
    finally:
        conn.close()
    assert "dedup_evidence" in gap_columns


def test_partial_index_allows_recorrection_but_blocks_duplicate_active(migrated_db):
    """索引语义：进行中只能一条；被驳回后可以再插一条。"""
    db_path, _ = migrated_db
    conn = _connect(db_path)
    try:
        conn.execute("pragma foreign_keys = off")
        conn.execute(
            "insert into knowledge_bases (id, name) values ('kb1', 't')"
        )
        conn.execute(
            "insert into qa_records (id, kb_id, question) values ('r1', 'kb1', 'q')"
        )

        def insert(exp_id, status):
            conn.execute(
                "insert into experiences "
                "(id, kb_id, qa_record_id, content, source, status) "
                "values (?, 'kb1', 'r1', 'c', 'correction', ?)",
                (exp_id, status),
            )

        insert("e1", "candidate")

        # 第二条进行中的 → 撞唯一索引
        with pytest.raises(sqlite3.IntegrityError):
            insert("e2", "candidate")

        # 被驳回的那条不占用索引，可以再纠正
        conn.execute("update experiences set status='rejected' where id='e1'")
        insert("e3", "candidate")
        conn.commit()
    finally:
        conn.close()
