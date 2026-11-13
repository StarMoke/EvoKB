import uuid
from sqlalchemy.orm import Session

from app.db.models import KnowledgeBase, Base
from app.db.session import engine


def test_create_kb():
    """测试创建知识库并读取"""
    # 确保表存在
    Base.metadata.create_all(bind=engine)

    # 创建会话
    from app.db.session import SessionLocal
    db = SessionLocal()

    try:
        # 插入一条知识库记录
        kb = KnowledgeBase(
            id=str(uuid.uuid4()),
            name="测试知识库",
            description="这是一个测试"
        )
        db.add(kb)
        db.commit()
        db.refresh(kb)

        # 读取
        result = db.query(KnowledgeBase).filter(KnowledgeBase.name == "测试知识库").first()
        assert result is not None
        assert result.name == "测试知识库"

        # 清理
        db.delete(result)
        db.commit()
    finally:
        db.close()