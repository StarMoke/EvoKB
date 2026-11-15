"""content_hash：排版变化（空白、换行、全角空格）不改变哈希，内容变化必须改变哈希

这是 Day 29 精准过时的根基：哈希对排版敏感 → 满屏误报；对内容不敏感 → 漏报。
不可见字符一律用 chr() 构造，不在源码里放字面字符。
"""

import hashlib
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, Chunk, KnowledgeBase
from app.ingest import loader as loader_module
from app.ingest.hashing import content_hash, normalize_for_hash

BOM = chr(0xFEFF)
ZWSP = chr(0x200B)
IDEOGRAPHIC_SPACE = chr(0x3000)
NBSP = chr(0xA0)


@pytest.mark.parametrize(
    "variant",
    [
        "住宿 500 元",
        "住宿  500   元",  # 多个空格
        "住宿\n500\n元",  # 换行
        "住宿\r\n500\r\n元",  # CRLF
        "  住宿 500 元  ",  # 首尾空白
        "住宿\t500\t元",  # 制表符
        "住宿" + IDEOGRAPHIC_SPACE + "500" + IDEOGRAPHIC_SPACE + "元",  # 全角空格
        "住宿" + NBSP + "500" + NBSP + "元",  # 不换行空格
        "住宿 500 元\n\n\n",  # 多余空行
    ],
)
def test_layout_changes_do_not_change_hash(variant):
    assert content_hash(variant) == content_hash("住宿 500 元")


def test_invisible_characters_are_ignored_without_adding_a_space():
    assert content_hash("a" + ZWSP + "b") == content_hash("ab")
    assert content_hash(BOM + "ab") == content_hash("ab")
    assert content_hash("a" + ZWSP + "b") != content_hash("a b")


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("住宿 500 元", "住宿 600 元"),  # 数字变了
        ("住宿 500 元", "住宿 500 美元"),  # 单位变了
        ("员工级 500 元", "经理级 500 元"),  # 适用对象变了
        ("住宿 500 元", "住宿500元"),  # 去掉空格会改变分词，算内容变化
    ],
)
def test_content_changes_do_change_hash(a, b):
    assert content_hash(a) != content_hash(b)


def test_full_width_digits_are_not_folded():
    """不做 NFKC：全角数字宁可当作内容变了去复核，也不悄悄抹平"""
    assert content_hash("500") != content_hash("５００")


def test_hash_shape_and_determinism():
    h = content_hash("任意内容")
    assert len(h) == 64
    assert set(h) <= set("0123456789abcdef")
    assert h == content_hash("任意内容")


def test_empty_and_none():
    assert content_hash("") == content_hash(None) == hashlib.sha256(b"").hexdigest()
    assert normalize_for_hash("  \n\t ") == ""


# ---------- 迁移里内联的那份必须和业务函数一致（建立时刻） ----------


def _load_migration():
    path = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
            / "c3a9f1e7b2d4_normalize_content_hash.py")
    spec = importlib.util.spec_from_file_location("mig_c3a9f1e7b2d4", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_inline_hash_matches_app_function():
    mig = _load_migration()
    samples = ["住宿 500 元", "a\n b\t c", "x" + ZWSP + "y", IDEOGRAPHIC_SPACE + "z", ""]
    for s in samples:
        assert mig._new_hash(s) == content_hash(s)


def test_migration_old_hash_is_plain_sha256_of_content():
    """可逆性依赖这一点：旧口径就是 sha256(content)"""
    mig = _load_migration()
    assert mig._old_hash("住宿 500 元") == hashlib.sha256("住宿 500 元".encode()).hexdigest()


# ---------- 入库路径真的用了新哈希 ----------

DOC_A = "# 制度\n\n## 第一章\n\n住宿 500 元。\n\n## 第二章\n\n餐饮 100 元。\n"
# 同样的内容，只是排版不同：多余空行、行尾空格、多个空格、制表符
DOC_B = "# 制度\n\n\n## 第一章   \n\n住宿   500 元。  \n\n\n## 第二章\n\n餐饮\t100 元。\n"
DOC_C = "# 制度\n\n## 第一章\n\n住宿 600 元。\n\n## 第二章\n\n餐饮 100 元。\n"  # 内容变了


@pytest.fixture()
def ingest_env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(loader_module, "SessionLocal", factory)
    db = factory()
    db.add(KnowledgeBase(id="kb1", name="t"))
    db.commit()
    db.close()
    return tmp_path, factory


def _ingest(env, name, text):
    tmp_path, factory = env
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    doc_id = loader_module.ingest_document("kb1", str(path), name)
    db = factory()
    try:
        rows = db.query(Chunk).filter(Chunk.document_id == doc_id).order_by(Chunk.sequence).all()
        return [(c.header_path, c.content, c.content_hash) for c in rows]
    finally:
        db.close()


def test_ingest_stores_normalized_hash(ingest_env):
    for _, content, stored in _ingest(ingest_env, "a.md", DOC_A):
        assert stored == content_hash(content)


def test_layout_only_edit_keeps_every_chunk_hash(ingest_env):
    a = _ingest(ingest_env, "a.md", DOC_A)
    b = _ingest(ingest_env, "b.md", DOC_B)
    assert [(p, h) for p, _, h in a] == [(p, h) for p, _, h in b]


def test_content_edit_changes_only_the_affected_chunk(ingest_env):
    a = _ingest(ingest_env, "a.md", DOC_A)
    c = _ingest(ingest_env, "c.md", DOC_C)
    changed = [pa for (pa, _, ha), (_, _, hc) in zip(a, c) if ha != hc]
    assert changed == ["制度 > 第一章"]
