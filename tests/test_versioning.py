"""Day 29：版本对齐算法（纯函数，不碰数据库/向量库）。

最关键的一条是 `test_sequence_shift_does_not_count_as_change` ——
它锁住「不能用 chunks.sequence 对齐」这个 ADR 0002 的判断：
上游多一节会让后面所有 sequence 偏移，用 sequence 对位就会把「挪了位置」
判成「删了又加」，一次改动扩散成整篇过时。
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, Chunk, Experience, KnowledgeBase
from app.docupdate.versioning import (
    compute_intra_section_seq,
    find_changed_chunks,
    flag_related_experiences,
)

DOC_KEY = "HR-2024-001"


class FakeStore:
    """只记写进来的向量（经验 metadata 同步靠它断言）。"""

    def __init__(self):
        self.upserted = []

    def upsert_experiences(self, kb_id, items):
        self.upserted.extend(items)
        return [i["id"] for i in items]


@pytest.fixture()
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'ver.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    session = factory()
    session.add(KnowledgeBase(id="kb1", name="库"))
    session.commit()
    yield session
    session.close()


def chunk(seq, header_path, content_hash, cid=None):
    return Chunk(id=cid or f"c{seq}", document_id="doc",
                 content=f"内容 {seq}", content_hash=content_hash,
                 header_path=header_path, sequence=seq, status="active")


def test_intra_section_seq_regroups_by_header_path():
    """小节内序号是「组内第几个」，不是全文 sequence。"""
    chunks = [
        chunk(0, "第一章 > 1.1", "h0"),
        chunk(1, "第一章 > 1.1", "h1"),
        chunk(2, "第一章 > 1.2", "h2"),
    ]
    index = compute_intra_section_seq(chunks, DOC_KEY)

    assert index[(DOC_KEY, "第一章 > 1.1", 0)].id == "c0"
    assert index[(DOC_KEY, "第一章 > 1.1", 1)].id == "c1"
    assert index[(DOC_KEY, "第一章 > 1.2", 0)].id == "c2"     # ← 不是 2


def test_sequence_shift_does_not_count_as_change():
    """上游多一节 → sequence 全部后移，但内容没变 → 一处都不该判变化。

    如果有人把对齐改成直接用 sequence，这个用例会立刻红
    （旧版两条会被判成「removed」，新版两条判成「added」）。
    """
    old = [
        chunk(0, "第一章 > 1.1", "ha"),
        chunk(1, "第一章 > 1.1", "hb"),
    ]
    new = [
        chunk(0, "新增 > 0.0", "hnew"),      # ← 前置插入一节，后面全偏移
        chunk(1, "第一章 > 1.1", "ha"),
        chunk(2, "第一章 > 1.1", "hb"),
    ]

    result = find_changed_chunks(old, new, DOC_KEY)

    assert result["changed"] == []
    assert result["unchanged"] == 2
    assert result["added"] == 1


def test_content_hash_change_marks_old_chunk():
    old = [chunk(0, "第一章 > 1.1", "h_old")]
    new = [chunk(0, "第一章 > 1.1", "h_new")]

    result = find_changed_chunks(old, new, DOC_KEY)

    assert len(result["changed"]) == 1
    assert result["changed"][0]["reason"] == "content_changed"
    assert result["changed"][0]["chunk"].id == "c0"


def test_removed_section_marks_old_chunk():
    old = [
        chunk(0, "第一章 > 1.1", "ha"),
        chunk(1, "第一章 > 1.2", "hb"),
    ]
    new = [chunk(0, "第一章 > 1.1", "ha")]

    result = find_changed_chunks(old, new, DOC_KEY)

    assert len(result["changed"]) == 1
    assert result["changed"][0]["reason"] == "removed"
    assert result["changed"][0]["chunk"].header_path == "第一章 > 1.2"


def test_added_section_does_not_change_old_chunks():
    old = [chunk(0, "第一章 > 1.1", "ha")]
    new = [
        chunk(0, "第一章 > 1.1", "ha"),
        chunk(1, "第一章 > 1.9", "hnew"),
    ]

    result = find_changed_chunks(old, new, DOC_KEY)

    assert result["changed"] == []
    assert result["added"] == 1
    assert result["unchanged"] == 1


# ---------- 传导到经验（需要真 DB）----------

def add_exp(db, exp_id, related, needs_review=0, status="verified"):
    db.add(Experience(id=exp_id, kb_id="kb1", title="t", content="c", status=status,
                      needs_review=needs_review,
                      related_chunks=json.dumps(related, ensure_ascii=False)))
    db.commit()


def test_flags_experience_whose_chunk_changed(db):
    """核心：经验依据的 chunk 变了 → 经验待复核，且向量 metadata 同步。"""
    add_exp(db, "e1", ["c1", "c2"])
    store = FakeStore()

    result = flag_related_experiences(db, store, "kb1", {"c1"})

    assert result == {"flagged": ["e1"], "skipped_already": 0}
    assert db.query(Experience).filter(Experience.id == "e1").one().needs_review == 1
    assert store.upserted[0]["metadata"]["needs_review"] is True


def test_unrelated_experience_is_untouched(db):
    """只关联了没变的 chunk → 不动，也不写向量（否则会白发一次嵌入）。"""
    add_exp(db, "e1", ["c9"])
    store = FakeStore()

    result = flag_related_experiences(db, store, "kb1", {"c1"})

    assert result["flagged"] == []
    assert db.query(Experience).filter(Experience.id == "e1").one().needs_review == 0
    assert store.upserted == []


def test_manual_experience_without_related_chunks_is_skipped(db):
    """manual 补充没有 related_chunks（Day 14 只在纠正路径写）。"""
    add_exp(db, "e1", [])
    store = FakeStore()

    assert flag_related_experiences(db, store, "kb1", {"c1"})["flagged"] == []
    assert store.upserted == []


def test_already_flagged_experience_is_idempotent(db):
    """已待复核：不重复标、不重复写向量，计数进 skipped_already。"""
    add_exp(db, "e1", ["c1"], needs_review=1)
    store = FakeStore()

    result = flag_related_experiences(db, store, "kb1", {"c1"})

    assert result == {"flagged": [], "skipped_already": 1}
    assert store.upserted == []


def test_candidate_experience_is_not_flagged(db):
    """候选还没回灌，标它没意义（也不该混进审核台待复核列表）。"""
    add_exp(db, "e1", ["c1"], status="candidate")
    store = FakeStore()

    assert flag_related_experiences(db, store, "kb1", {"c1"})["flagged"] == []


def test_broken_related_chunks_json_is_tolerated(db):
    add_exp(db, "e1", [])
    db.query(Experience).filter(Experience.id == "e1").update({"related_chunks": "{坏"})
    db.commit()

    assert flag_related_experiences(db, FakeStore(), "kb1", {"c1"}) == {
        "flagged": [], "skipped_already": 0
    }
