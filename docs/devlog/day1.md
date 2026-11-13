# Day 1 · 项目脚手架  （2026-11-12）

## 完成
- uv 初始化项目，安装 FastAPI/SQLAlchemy/pytest/ruff
- 建立目录结构（app/* / data/* / experiments/* / docs/*）
- 实现 /api/health 接口
- 配置 Ruff + pytest

## 验收结果
- 命令：`uv run uvicorn app.main:app` → 访问 /health 返回 200
- 测试：`uv run pytest` → 1 passed
- 检查：`uv run ruff check . --fix` → All checks passed

## 遇到的问题与解决
- PowerShell 不支持 `-p` 和 `touch` → 改用 `New-Item`
- pytest 找不到 app 模块 → `pyproject.toml` 加 `pythonpath = ["."]`
- Ruff 报导入格式 → `--fix` 自动修复
- Git 换行符警告（LF→CRLF）→ Windows 正常现象，不影响

## 决策
- 无

## 明天第一件事
- Day 2：SQLAlchemy 建模（9 张表）+ Alembic 迁移


## 知识点
- 装饰器：在不改动原函数内部代码的前提下，在它外面包一层，加额外动作。
- pytest会自动执行/test里面的测试文件