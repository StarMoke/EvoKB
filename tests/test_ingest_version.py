"""ingest 的核心路径：同一 doc_key 再次上传 → version 递增

为什么必须测：Day 29「文档更新 → 只影响相关经验」靠 (doc_key, version) 定位
新旧两版。version 不递增，过时判断就没有新旧可比。

隔离方式沿用 tests/test_content_hash.py：独立临时 sqlite + monkeypatch
loader 里的 SessionLocal，不碰 conftest 的临时库，也不碰真实数据。
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, Chunk, Document, KnowledgeBase
from app.ingest import loader as loader_module


@pytest.fixture()
def ingest_env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'v.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(loader_module, "SessionLocal", factory)

    db = factory()
    db.add(KnowledgeBase(id="kb1", name="版本测试"))
    db.commit()
    db.close()
    return tmp_path, factory


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _get_doc(factory, doc_id):
    db = factory()
    try:
        return db.query(Document).filter(Document.id == doc_id).one()
    finally:
        db.close()


def test_same_doc_key_increments_version(ingest_env):
    tmp_path, factory = ingest_env
    name_v1 = "HR-2024-001-差旅管理制度v1.md"
    name_v2 = "HR-2024-001-差旅管理制度v2.md"
    first = loader_module.ingest_document(
        "kb1",
        _write(tmp_path, name_v1, "# 差旅管理制度\n\n## 第一章 总则\n内容 A\n"),
        name_v1,
    )
    second = loader_module.ingest_document(
        "kb1",
        _write(tmp_path, name_v2, "# 差旅管理制度\n\n## 第一章 总则\n内容 B\n"),
        name_v2,
    )

    d1, d2 = _get_doc(factory, first), _get_doc(factory, second)
    assert d1.doc_key == d2.doc_key == "HR-2024-001"
    assert d1.version == 1
    assert d2.version == 2


def test_old_version_chunks_stay_active(ingest_env):
    """Day 29 才做过时处理，现在旧版 chunk 必须仍然 active"""
    tmp_path, factory = ingest_env
    first = loader_module.ingest_document(
        "kb1",
        _write(tmp_path, "IT-2024-001-账号v1.md", "# 账号制度\n\n## 第一章 账号\n旧内容\n"),
        "IT-2024-001-账号v1.md",
    )
    loader_module.ingest_document(
        "kb1",
        _write(tmp_path, "IT-2024-001-账号v2.md", "# 账号制度\n\n## 第一章 账号\n新内容\n"),
        "IT-2024-001-账号v2.md",
    )

    db = factory()
    try:
        statuses = [
            c.status for c in db.query(Chunk).filter(Chunk.document_id == first).all()
        ]
        assert statuses and all(s == "active" for s in statuses)
    finally:
        db.close()


def test_different_doc_key_does_not_share_version(ingest_env):
    tmp_path, factory = ingest_env
    id_a = loader_module.ingest_document(
        "kb1",
        _write(tmp_path, "HR-2024-002-补充v1.md", "# 补充\n\n## 第一章\n内容\n"),
        "HR-2024-002-补充v1.md",
    )
    id_b = loader_module.ingest_document(
        "kb1",
        _write(tmp_path, "FIN-2024-001-报销v1.md", "# 报销\n\n## 第一章\n内容\n"),
        "FIN-2024-001-报销v1.md",
    )

    assert _get_doc(factory, id_a).version == 1
    assert _get_doc(factory, id_b).version == 1


def test_chunk_sequence_is_document_wide(ingest_env):
    """ADR 0002：sequence 是整篇文档内的顺序号，从 0 连续递增（不是小节内序号）"""
    tmp_path, factory = ingest_env
    doc_id = loader_module.ingest_document(
        "kb1",
        _write(
            tmp_path,
            "IT-2024-002-安全v1.md",
            "# 安全制度\n\n## 第一章 账号\n### 1.1 申请\n内容一\n\n### 1.2 安全\n内容二\n\n"
            "## 第二章 设备\n### 2.1 发放\n内容三\n",
        ),
        "IT-2024-002-安全v1.md",
    )

    db = factory()
    try:
        seqs = [
            c.sequence
            for c in db.query(Chunk)
            .filter(Chunk.document_id == doc_id)
            .order_by(Chunk.sequence)
            .all()
        ]
    finally:
        db.close()

    assert len(seqs) >= 3, f"切分过粗，只有 {len(seqs)} 个 chunk"
    assert seqs == list(range(len(seqs))), f"sequence 不是连续递增：{seqs}"
