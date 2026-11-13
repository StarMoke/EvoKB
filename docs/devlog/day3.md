# Day 3 · LangChain RAG 基础实现  （2026-11-12）

## 完成
- 安装依赖：`langchain`、`langchain-community`、`langchain-text-splitters`、`chromadb`、`pypdf`、`python-docx`、`sentence-transformers`、`python-multipart`
- 创建 `app/config.py` 扩展：LLM 配置、嵌入模型配置、Chroma 路径
- 创建 `app/llm/client.py`：封装 Ollama LLM 和 HuggingFace 嵌入模型
- 创建 `app/ingest/loader.py`：文档摄取（PDF/Word 提取 + 结构切分 + 入库）
- 创建 `app/index/vector_store.py`：Chroma 向量库封装（双集合：documents + experiences）
- 创建 `app/rag/qa.py`：RAG 问答引擎（检索 + LLM 生成 + confidence 计算 + 缺口判定）
- 创建 `app/api/kb.py`：知识库管理接口（创建知识库 + 上传文档）
- 创建 `app/api/qa.py`：问答接口
- 注册路由到 `app/main.py`
- 已配置 DeepSeek API

## 验收结果
- 导入测试：`uv run python -c "from app.main import app; print('Import OK')"` → 通过
- 服务启动：`uv run uvicorn app.main:app --reload`
- API 文档：访问 `http://localhost:8000/docs` → 能看到 `/api/kb`、`/api/kb/{kb_id}/documents`、`/api/ask` 接口

## 遇到的问题与解决
- `ChatOllama` 导入错误：新版 langchain-community 改为 `from langchain_community.llms import Ollama`
- 缺少 `python-multipart`：文件上传需要，`uv add python-multipart` 解决
- 需要创建 `__init__.py`：让子目录成为 Python 包

## 决策
- LLM 选型：先用 DeepSeek API（用户已配置），备选本地 Ollama
- 嵌入模型：`BAAI/bge-small-zh-v1.5`（中文小模型，本地运行）
- 向量库：Chroma（零部署，存到 `D:/evokb/chroma_data`）
- 文档切分：Day 3 用 `RecursiveCharacterTextSplitter`（固定长度），Day 5 改为标题切分
- Confidence 计算：`1 - min(distance)` 转相似度，低于 60 或答案含"我不知道"判为缺口
- 上传文件暂存：`D:/evokb/uploads`，处理后删除

## 明天第一件事
- Day 4：准备实验语料（15 份企业文档，留出 30%）

## 知识点
- LangChain LCEL：`prompt | llm | parser` 管道式调用
- Chroma `get_or_create_collection`：集合不存在时自动创建
- `embed_documents` vs `embed_query`：批量文档嵌入 vs 单条查询嵌入
- HuggingFace Embeddings：本地模型，首次运行会下载到 `~/.cache/huggingface`
- FastAPI `UploadFile`：需要 `python-multipart` 解析 multipart/form-data
- SQLAlchemy 会话生命周期：`try/finally` 保证 `db.close()`

## 疑问点
- DeepSeek API 已配置但未测试实际问答（Day 4 验证）
- 嵌入模型首次运行会下载模型文件（约 150MB），需等待
