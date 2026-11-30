# Day 35 · 交付：README / 面试稿 / 演示脚本 / 干净目录验证（2026-11-30）

> 目标（计划 Day 35）：README、演示材料、把实验数字填进简历表述、`docs/interview.md`、
> 清理 + 全量测试 + tag `v1.0`。
> 验收：§10.1 全部勾选（演示视频除外，需人工录制）；换一台机器按 README 能跑起来。

---

## 1. 交付物

| 文件 | 内容 |
|---|---|
| `README.md` | 一句话定位 + 差异化、ASCII 架构图、快速开始（**实测耗时**）、核心设计 6 项、实验结论、局限与已知问题、文档索引 |
| `.env.example` | **仓库里原来根本没有**（Day 0 计划列了，35 天没人建），快速开始第一步就靠它 |
| `docs/interview.md` | 设计文档 §10.3 的七个预埋点，每个 3–5 句，全部引用 `report_data.json` 的真实数字 |
| `docs/demo_script.md` | 6 幕录制脚本（含「先建演示库」的命令与 4 个已知坑） |
| `tests/test_readme_quickstart.py` | 6 条守护：`.env.example` 存在、README 数字与 `report_data.json` 一致、无「显著/完美」这类过度声明、C 组「仅供参考」、进程内 HNSW 已写明 |
| 修 `tests/test_config_paths.py` | 断言写死了本机仓库路径，换目录必红（见 §3） |

## 2. 实测耗时（Windows 11 / SSD / 依赖与模型已缓存）

| 步骤 | 耗时 |
|---|---|
| `uv sync` | 16–38 秒（两次干净 clone 分别 16.1s / 38.0s） |
| `alembic upgrade head` | 6–15 秒 |
| 入库 9 份文档（`scripts/upload_corpus.py data/corpus`） | **5 分 25 秒**（135 chunk + 嵌入模型冷加载） |
| 起后端到 `/api/health` 200（`PRELOAD_MODELS=true`） | **1 分 35 秒** |
| 单次提问 | 1–2 秒 |

**首次总共约 8 分钟**（不含下载），全新机器加 10–20 分钟下载依赖 + Python + bge 模型。
所以 README 里如实写「8–30 分钟」，**没有按最初设想的「5 分钟」硬凑**。

## 3. 干净目录验证抓到的四个真问题

### 3.0 两个「只在新 clone 里红」的问题

1. **`.gitignore` 是 GBK 编码**（历史遗留），D35 追加的行是 UTF-8 → 一个文件两种编码，
   `read_text(encoding="utf-8")` 直接抛 `UnicodeDecodeError`。已整体转成 UTF-8（忽略规则重验无变化）。
2. **测试自己依赖行尾**：`.gitignore` 在 clone 里是 CRLF，`^\\.env$` 正则匹配不上（`$` 后面多了 `\r`）。
   改成按行 `strip()` 后做集合比较。本机 LF 全绿、clone 里红——这正是干净目录验证的意义。

### 3.1 没配 Key 时服务根本起不来（README 原稿写错了）

原稿写「没配 Key 时 `/api/health` 能起来，只是提问会 401」。实测（clone 里不放 `.env`）：

```
openai.OpenAIError: Missing credentials...
ERROR:    Application startup failed. Exiting.
```

原因：`PRELOAD_MODELS=true` 的启动预加载会构造 `RAGEngine` → `get_llm()` → `ChatOpenAI` 校验 api_key。
**服务直接退出**，不是 401。README 已改成「Key 不是可选项」。

### 3.2 有测试把仓库路径写死

`tests/test_config_paths.py::test_defaults_match_the_previous_hardcoded_locations`
断言 `PROJECT_ROOT == "d:/evokb"`。在临时目录 clone 后必失败（跑 771 条，唯一一条红）。
它的本意是「默认值跟项目根走」，不是「项目根在 D 盘」——改成断言默认路径 == 项目根下的三个位置 + 是绝对路径。

**这就是干净目录验证的价值**：本机全绿的 771 条，在别的目录下会红一条。

## 4. 干净目录验证结果

流程严格按 README：`git clone` → `uv sync` → `cp .env.example .env`（填 Key）→
`alembic upgrade head` → `pytest` → 起服务 → 提问。

| 项 | 结果 |
|---|---|
| `uv sync` | ✅（Python 3.13 用本机解释器；uv 自动下载在国内网络会卡，README 写了绕法） |
| `alembic upgrade head` | ✅ 9 张表迁移到底 |
| `pytest -q` | ✅ **777 passed**（第三轮：修完 CRLF 与 GBK 两个问题后重跑） |
| `/api/health` | ✅ 200，`{"status":"ok",...}` |
| `/api/ask`（中文问题） | ✅ `status=full`，1 条引用指向 `HR-2024-001 §4.1 国内住宿` |
| `.env` 是否进仓库 | ✅ `git ls-files` 里没有（只有 `alembic/env.py`、`runs/day9_baseline/env.sh`） |
| 数据是否随仓库走 | ✅ `data/` 33 个文件；`*.db` / `chroma_data/` / `.venv` 均未提交 |

⚠ 踩到的坑与 README 已记录的一致，无新增：**uv 下载 Python 3.13 会卡**（用 `uv sync --python` 绕开）。

## 5. 文档同步

- 设计文档 v1.7：§10.1 八条逐条核对接勾（第 7 条演示视频待录）；§10.2 修正覆盖口径
  （原「44–60%」把 C 组 40% 包进去了 → 改为「回灌三组 40–47%、补文档 60%」）；§12 加 v1.7 修订行
- 实施计划 §1.3：Day 34 报告、Day 35 交付两行补上
- `docs/adr/README.md`：索引已在 Day 32 补 0013

## 6. 遗留

1. **演示视频待录**（唯一未完成项）：脚本 `docs/demo_script.md`，录完放 `docs/videos/day35-demo.mp4`。
   演示库不随仓库走，脚本第 0 步有 `check_m5_loop.py --prepare-only` 的重建命令。
2. **`uv sync` 在国内网络会卡在 Python 下载**：README 给了 `--python` 与 `UV_PYTHON_DOWNLOADS=never` 两种绕法，
   但没有在脚本层面做自动回退（不值当为一个下载问题写逻辑）。
3. **演示视频没录 → §10.1 第 7 条保持未勾**，tag `v1.0` 先打（代码/文档/README 已验证），
   video 属于「文档材料」，不是验收门槛。
4. **`.gitignore` 编码历史问题**：已统一 UTF-8；如果以后有人用 GBK 编辑器打开再保存，
   `tests/test_readme_quickstart.py` 会直接报解码错误（这是有意的：尽早暴露）。

## 7. 收尾

- 全量测试 777 通过、`ruff check .` 干净
- tag `v1.0`（`m1-static-rag` → `m2-gaps` → `m3-review` → `m4-prereview` → `m5-loop` → `v1.0`）
- 35 天计划完成：M0–M6 全部里程碑 + 五组对照实验 + 报告
