# Day 5 · 结构切分与向量索引  （2026-11-13）

## 完成
- 新建 `app/ingest/splitter.py`：Markdown 按标题层级切分
  - `MarkdownHeaderTextSplitter` 切 `#` / `##` / `###`
  - 返回 `(chunk_text, header_path)`，如 `"差旅管理制度 > 住宿标准 > 一线城市"`
  - `strip_headers=False`：保留标题行，chunk 单独看也完整
  - 超长小节（> 800 字）用 `RecursiveCharacterTextSplitter` 兜底再切，但保留同一个 `header_path`
- 改 `app/ingest/loader.py`：`split_by_structure()` 新增 `file_name` 参数，Markdown 走结构切分，其他格式退回固定长度
- 新建 `scripts/upload_corpus.py`：批量上传 `data/corpus/ingest/` 全部文档到 Chroma
- 新建 `scripts/check_retrieval.py`：检索精度验证（7 个用例，含缺口类对照）
- 修正 `confidence` 计算：`1 - min(distance)` → 按最大相似度算，缺口阈值 60 → 70
- 换 `HuggingFaceEmbeddings` 包：`langchain-community` → `langchain-huggingface`

## 验收结果
- 入库：15 份文档 / 270 chunks，全部成功
- **header_path 覆盖率：270/270（100%）**（Day 3 时全是空字符串）
- chunk 长度：单文档 14–20 个 chunk，最长 390 字（未触发兜底切分）
- 检索验证（`check_retrieval.py`）：
  - "出差住宿费超标了怎么处理？" → top1 `HR-2024-001 > 第四章 住宿标准 > 4.2 超标住宿`，sim=0.506 ✅
  - "怎么申请 IT 账号？" → top1 `IT-2024-001 > 第一章 账号管理 > 1.1 账号申请`，sim=0.386 ✅
  - "P3 等级的年薪范围是多少？"（缺口）→ top1 sim=0.228，明显低于正常问题 ✅
- 正常问题最高相似度均值 0.399，缺口类 0.228–0.469，**区分度不稳定**
- `uv run pytest` → 2 passed
- `uv run ruff check .` → All checks passed

## 遇到的问题与解决
- **在 PowerShell 里粘 bash heredoc**：`cat > file << 'EOF'` 和 `&&` 都不可用，导致整个 Python 文件被逐行当命令执行
  - 解决：改用编辑器 / write 工具建文件，不再往终端粘多行代码
- **`ModuleNotFoundError: No module named 'app'`**：`python scripts/xxx.py` 只把 `scripts/` 加进 `sys.path`
  - 解决：脚本顶部注入项目根到 `sys.path`（`Path(__file__).parents[1]`）
  - 注意：`pyproject.toml` 里的 `pythonpath = ["."]` 只对 pytest 生效
- **`UnicodeEncodeError: 'gbk' codec`**：控制台默认 GBK，打印 `¥` 等字符报错
  - 解决：运行时设 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8`
- **`langchain-community` 即将退役**：`HuggingFaceEmbeddings`、`PyPDFLoader` 都在弃用
  - 解决：embeddings 已换 `langchain-huggingface`；PDF/Docx loader 暂留，等真要处理 PDF 时再迁

## 发现的数据问题（Day 6 前必须处理）
- **`ingest/` 里有近重复文档**：`01_差旅管理制度.md` 与 `HR-2024-001-差旅管理制度v1.md` 是同一主题的两套写法（内容不同但覆盖相同），检索时两个文件互相稀释排名
  - 影响：直接影响检索精度和后续缺口判定
  - 待定：只保留一套（建议保留编号版 `01-06`，语义更完整），或明确两套的定位差异
- **缺口靠相似度区分不可靠**：正常问题 0.399 vs 缺口 0.228/0.469，区分度只有 ~0.05
  - "加班调休"那条其实库里有内容（`03_考勤 > 4.3 调休规则`），是测试用例设计错了，不算缺口
  - 结论：单靠相似度阈值判缺口不够，Day 6 之后需要结合 LLM 的「我不知道」判定（结构化输出）

## 决策
- 切分策略：Markdown 一律按标题切（边界稳定，过时判断靠它，见设计文档 §4.7）；非 Markdown 退回固定长度
- 兜底阈值：小节超过 800 字才二次切分，避免小节被切碎导致 header_path 失去意义
- 向量库：Chroma 持久化到 `D:/evokb/chroma_data`，集合按 `{kb_id}_documents` / `{kb_id}_experiences` 分离
- 入库粒度：一份文档 = 一个 `Document` + N 个 `Chunk`，`sequence` 记录文档内顺序

## 明天第一件事
- Day 6：构造测试问题集（≥60 道：可答 / 缺口 / 过时 / 无答案 四类）
- 前置：先处理 `ingest/` 的近重复文档，否则问题集的"标准答案"会对不上

## 知识点
- `MarkdownHeaderTextSplitter`：按标题切，元数据里带 `H1/H2/H3`，需要自己拼成路径
- `strip_headers=False`：保留标题行，chunk 脱离上下文也能读懂
- 结构切分 vs 固定长度切分：前者边界稳定（改一句话只影响所在小节），后者会让后面所有 chunk 边界移位、哈希全变
- Chroma `distance` 是距离（越小越相似），`1 - distance` 才是相似度；`n_results` 不能超过集合实际数量
- Python 脚本 `sys.path[0]` 是脚本所在目录，不是当前工作目录

## 疑问点
- 相似度 0.4 左右的分值是否偏低？bge-small-zh-v1.5 对长中文 query 的表现一般，是否要换 `bge-base-zh` 或 `bge-m3`？
- 缺口检测的 confidence 阈值 70 尚未用真实数据校准，等 Day 6 问题集出来后要重新定
- `chroma_data/` 目前进了 git 追踪，是否该 ignore？
