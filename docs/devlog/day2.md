# Day 2 · 数据库建模与迁移  （2026-11-12）

## 完成
- 创建 `app/db/enums.py`：定义 9 个 Enum 类（经验状态、来源、关系等）
- 创建 `app/db/models.py`：实现 9 张表的 SQLAlchemy 模型
  - knowledge_bases（知识库）
  - documents（文档）
  - chunks（切片，含 content_hash + header_path）
  - qa_records（问答记录）
  - knowledge_gaps（知识缺口，含 cluster_id + qa_record_id）
  - experiences（经验条目，核心表，含 pre_review_status + needs_review + related_chunks）
  - status_changes（状态变更记录）
  - injection_tasks（回灌任务，含 injection_key 幂等键）
  - evaluations（评测记录）
- 创建 `app/db/session.py`：数据库连接管理（DATABASE_URL 指向 D:\evokb\evokb.db）
- Alembic 初始化与配置
  - `alembic init alembic`
  - 修改 `alembic/env.py`：导入 Base + DATABASE_URL
- 生成并执行第一次迁移
  - `alembic revision --autogenerate -m "init tables"`
  - `alembic upgrade head`
- 编写 `tests/test_models.py`：测试插入和读取知识库记录
- 修复 Pydantic 和 datetime 警告

## 验收结果
- 数据库创建成功：`D:\evokb\evokb.db`
- 表数量验证：10 张（9 张业务表 + alembic_version）
- 测试：`uv run pytest tests/test_models.py -v` → 1 passed

## 遇到的问题与解决
- PowerShell 创建目录命令不同：用 `New-Item -ItemType Directory` 替代 `mkdir -p`
- PowerShell 创建空文件：用 `New-Item -ItemType File` 替代 `touch`
- pytest 找不到 app 模块：在 Day 1 已通过 `pythonpath = ["."]` 解决
- Pydantic 警告（class-based config 已废弃）：改用 `model_config = ConfigDict(env_file=".env")`
- datetime.utcnow() 警告：改用 `datetime.now(datetime.UTC)`

## 决策
- 数据库选择 SQLite 存放在 D 盘（`D:/evokb/evokb.db`）
- 所有时间字段用 ISO 8601 字符串存储（SQLite 原生无 datetime 类型）
- 布尔字段用整数 0/1 存储（SQLite 原生无 boolean 类型）
- JSON 字段用 Text 存储（retrieved_chunks、evidence、related_chunks 等）
- 外键约束全部定义（ForeignKey），支持级联删除（cascade="all, delete-orphan"）
- 索引策略：为常查询字段（kb_id、status、cluster_id）建立索引

## 明天第一件事
- Day 3：LangChain RAG 基础实现（文档上传 + 向量索引 + 问答接口）

## 知识点
- SQLAlchemy declarative_base：定义模型基类，所有表继承它
- relationship：定义表之间的 ORM 关系（一对多、多对一）
- cascade="all, delete-orphan"：级联删除，删除父记录时子记录也删除
- Alembic autogenerate：自动检测模型与数据库的差异，生成迁移脚本
- Alembic upgrade head：执行所有未应用的迁移，同步到最新状态
- 幂等键（injection_key）：保证回灌任务不会重复执行（UNIQUE 约束）

## 疑问点
- Alembic = 变更记录本 + 执行器。
- 记录本：`alembic/versions/` 里一串脚本，每一次表结构变更一条，按版本号串成历史；
- 执行器：`upgrade` 按记录本往前翻页（应用变更），`downgrade` 往回翻页（撤销变更）；