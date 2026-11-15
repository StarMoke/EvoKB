# Day 8.7 · 存储位置可配置 + 测试隔离（2026-11-15）

> day8.6 的遗留：评估脚本不能读开发库的 `qa_records`，要用独立数据库——这依赖「路径写死」那一条（评审第 6 条）。
> 不先做，Day 9 的基线和开发数据会混在一起，Day 31 的「每组实验独立库」也会悄悄失效（所有组写进同一个库）。

## 问题

代码里有 4 处写死的绝对路径，且测试直接写真实数据库：

| 位置 | 写死的内容 |
|---|---|
| `app/db/session.py` | `sqlite:///D:/evokb/evokb.db` |
| `app/config.py` | `chroma_path = "D:/evokb/chroma_data"` |
| `app/api/kb.py` | `Path("D:/evokb/uploads")` |
| `scripts/upload_corpus.py` | `"D:/evokb/data/corpus"` |

另外 `tests/test_models.py` 对真实库 `create_all` 并写入 / 删除记录；`.env` 按当前工作目录查找，换个目录运行就读不到。

## 做法

**配置**（`app/config.py`）：新增 `database_url`、`upload_dir`，与 `chroma_path` 一起默认放在项目根目录下，可用环境变量 `DATABASE_URL` / `CHROMA_PATH` / `UPLOAD_DIR` 覆盖。默认值解析出来仍是原来的位置（`D:/evokb/...`），现有数据不受影响。`.env` 改为按项目根目录定位。

**使用方**：`session.py` 读 `settings.database_url`（alembic 经由 `session.DATABASE_URL`，自动跟随环境变量）；`kb.py` 用 `settings.upload_dir`（顺手 `mkdir(parents=True)`）；`upload_corpus.py` 默认项目内 `data/corpus`，可传参覆盖。

**测试隔离**（`tests/conftest.py`）：在 `app.*` 导入之前把四项存储位置（数据库、向量库、上传目录、LLM 缓存）指向临时目录；再加一道会话级守卫，万一隔离失效（比如有人提前 import 了 app）直接报错拒绝运行，而不是默默写进真实数据。

**防回退**：
- `test_no_hardcoded_paths.py`：扫描 `app/`、`scripts/`、`alembic/` 里的盘符绝对路径，出现即失败
- `test_config_paths.py`：默认值在项目根下 / 与旧位置一致 / 环境变量能覆盖每一项 / `.env` 不依赖 cwd / session 使用配置 / 测试期间指向临时存储

## 验收结果

```
ruff: All checks passed     pytest: 90 passed（原 83，新增 7）
```

| 验证 | 结果 |
|---|---|
| 跑完整测试套件前后，真实库 `evokb.db` 的 sha256 | **完全一致**（之前 `test_models` 会改它） |
| 故意破坏隔离前提（注释掉 conftest 里的 `DATABASE_URL` 注入）再跑 | **守卫报错、退出码 1**——守卫不是摆设 |
| `DATABASE_URL=<临时库> alembic upgrade head` | 在临时库建出 10 张表，两个迁移都执行成功 |
| 在临时库里新建知识库 | 临时库 1 条；真实库 0 条；真实库哈希不变 |
| 不设环境变量，默认配置 | 仍读到真实库：9 份文档 / 135 个片段 |

## 遇到的问题与解决

- **`str(engine.url)` 会把盘符冒号转义成 `%3A`**：测试里直接和 `settings.database_url` 比较会误报失败。改成比较 `make_url(...).database` 解析后的路径。是测试写得粗，不是代码问题
- **验证脚本里 `mktemp -d` 给的是 Git Bash 的 `/tmp/...`**，原生 Windows 的 Python 解析不了（落到 `D:\tmp\...`，目录不存在 → `unable to open database file`）。用 `cygpath -m` 转成 `C:/Users/...` 就好。写进经验：在 Git Bash 里给 Python / alembic 传路径要用 Windows 格式
- 我的一个测试预期写错过（「一律答我不知道」的系统在不可答题上本来就该得分），见 day8.6，已改

## 怎么用（Day 9 / Day 31）

```bash
# 评估前：建一套全新的库
set DATABASE_URL=sqlite:///C:/exp/A/kb.db
set CHROMA_PATH=C:/exp/A/chroma
uv run alembic upgrade head
uv run python scripts/upload_corpus.py        # 语料入这套库
uv run python your_eval_script.py             # 评估只读写这套库
```

每组实验换一组环境变量即可，互不污染。评估结果由评估脚本自己保存成文件，不要回头从开发库的 `qa_records` 里汇总。

## 仍未处理（评审清单里 Day 9 之后的几条）

- 第 7 条：每次请求重建 `RAGEngine` 重新加载 embedding 模型；`upload_document` 是 `async def` 却做同步重活
- 第 3 条：Day 3 的技术 spike（结构化输出、RAGAS + DeepSeek、LangGraph） → **已处理，见 `day8.9-spike.md`**
- 第 10 条：设计文档 §6.2 / embedding 选型未同步，需补 ADR
- 小问题：上传接口直接用 `file.filename` 拼路径（路径穿越，`../`）；引用正则不认 `【1】` / `[1,2]`；`content_hash` 未规范化空白；`.idea/` 被追踪；`src/evokb`、根目录 `__init__.py` 残留；ruff `select` 配置位置

## 知识点

- **配置优先级**：pydantic-settings 里环境变量 > `.env` 文件 > 代码默认值，所以测试 / 实验用环境变量覆盖，不会被 `.env` 顶回去
- **隔离要「失败即关闭」**：只靠「大家记得用临时库」不可靠，要有守卫在隔离失效时直接拒绝运行
- **默认值保持旧位置**：改配置时先确认默认值解析结果与原来相同，否则等于「数据消失」
- 「绝对路径」类问题用测试拦，比用 code review 拦稳定
