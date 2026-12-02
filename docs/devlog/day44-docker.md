# Docker 化（Day 44 补做）

> 背景：本地开发一直用 `uv run`，Docker 是为了「一条命令跑起来 + 环境可复制」。
> 过程中踩了 4 个坑，全部记在下面，避免下次重犯。

## 产出的文件

| 文件 | 作用 |
|---|---|
| `Dockerfile` | 单镜像，api / ui 靠 `command` 区分 |
| `docker-compose.yml` | 两个服务（api:8000、ui:8501）+ 健康检查 + volume |
| `.dockerignore` | 排除 `.venv` / `db` / `chroma_data` / `.env` / `experiments/runs` |

## 关键设计

1. **分层顺序**：`COPY pyproject.toml uv.lock` → `uv sync` → 再 `COPY` 代码。
   改一个 `.py` 只重建最后一层（秒级），不重装 torch。
2. **模型烤进镜像**：本地 `SentenceTransformer.save('.model/bge-small-zh-v1.5')` 导出实体文件
   （92MB），`COPY` 进镜像 + `ENV EMBEDDING_MODEL=/app/models/...`。构建期**完全不联网**。
3. **数据全部在 `/data`**：SQLite / Chroma / uploads / LLM 缓存都指过去，由 `./data-docker` 挂载。
   容器删了数据还在。
4. **`.env` 不进镜像**：key 通过 compose 的 `env_file` 注入。

## 踩的四个坑

### 1. Docker Desktop 的代理导致所有下载超时（最坑）

```
OverrideProxyHTTP = http://127.0.0.1:7897
```

Docker Desktop 把宿主机代理地址配成 `127.0.0.1:7897`，但**在构建容器里 `127.0.0.1` 指向容器自己**，
于是每个包的下载都在连一个不存在的地址 → 重试 3 次 × 40s = 124.9s 后失败。

```
error: Failed to download `googleapis-common-protos==1.76.0`
cause: Request failed after 3 retries in 124.9s
cause: operation timed out
```

**修法**：把 `%APPDATA%\Docker\settings-store.json` 的 `ProxyHTTPMode` 改成 `system`、
清空 `OverrideProxyHTTP/HTTPS`，然后**必须杀掉整个进程树再启动**（`-Restart` 参数无效）：

```powershell
@("Docker Desktop","com.docker.backend","com.docker.build") | ForEach-Object {
  Get-Process -Name $_ -ErrorAction SilentlyContinue | Stop-Process -Force
}
Start-Process "C:\Program Files\Docker\Docker\Docker Desktop.exe"
```

> 验证：`docker run --rm python:3.13-slim python -c "import os; print({k:v for k,v in os.environ.items() if 'proxy' in k.lower()})"`
> 应输出 `{}`。

### 2. torch 默认带 CUDA，镜像 5GB

`torch` 从 PyPI 拉的是 CUDA 版，会带 `nvidia-cublas`(600MB) / `nvidia-cudnn`(700MB) 等，
合计 2–3GB。本项目全程 CPU 推理（bge-small-zh 只有 92MB）。

**修法**：`pyproject.toml` 加 CPU 索引 + 显式声明 torch：

```toml
dependencies = [..., "torch>=2.15.0"]

[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = { index = "pytorch-cpu" }
```

结果：`Removed nvidia-* × 7 + triton`，`torch 2.15.0 → 2.15.0+cpu`。

### 3. `uv.lock` 会自己改回 pythonhosted

`UV_DEFAULT_INDEX=清华` 只在当次命令生效。**下次跑 `uv run` 时 uv 会自动 relock，把 2712 个 URL 写回 `files.pythonhosted.org`**，
国内下载就又开始超时。

**修法**：把默认索引写进 `pyproject.toml`（而不是环境变量）：

```toml
[[tool.uv.index]]
name = "tsinghua"
url = "https://pypi.tuna.tsinghua.edu.cn/simple"
default = true
```

修后 `uv.lock` 里 tuna 2879 处、pythonhosted 0 处，且多次 `uv run` 不再漂移。

### 4. 镜像里留了 1.9GB 的 uv 缓存 + `.env` 覆盖了 ENV

**缓存**：`uv sync` 把下载的 wheel 留在 `/root/.cache`（1.9GB）。加 `rm -rf /root/.cache/uv` 后
镜像 5.95GB → **3.48GB**。

**ENV 被覆盖**：compose 的 `env_file: .env` 里有 `EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5`，
**优先级高于 Dockerfile 的 ENV**，导致容器仍去找在线模型 → 启动失败。
必须在 compose 的 `environment` 里显式覆盖（`environment` > `env_file` > `Dockerfile ENV`）。

## 最终状态

```
镜像：3.48GB（.venv 2.3G + 模型 92M + 基础 178M）
构建：首次约 10 分钟（下载 170 个包），之后改代码秒级
启动：约 25 秒 healthy（模型冷加载）
```

## 使用

```powershell
docker compose build              # 首次
docker compose up -d
docker compose exec -T api uv run alembic upgrade head           # 空库要先建表
docker compose exec -T api uv run python scripts/upload_corpus.py # 首次入库
curl http://127.0.0.1:8000/api/health
```

## 验收（容器内实测）

| 项 | 结果 |
|---|---|
| `/api/health` | `{"status":"ok","version":"0.1.0","config_loaded":true}` |
| 「一线城市员工住宿标准」 | `full`，引用 `差旅管理制度 > 第四章 住宿标准 > 4.1 国内住宿` |
| 「差旅费报销 8000 元审批」 | `full`，引用 `§6.3 审批权限`，答「部门总监」 |
| 「经济补偿金有没有上限」 | `full`，同时引用 `§5.1 经济补偿金` + `§5.2 补偿金上限` |
| 「公司有没有通勤班车」（缺口） | `none`，答「我不知道」 |
| 入库 | 9 份 / 135 chunks，一致性 PASS |

## 待办

- [ ] `ui` 服务尚未构建验证（`docker compose build ui` 会复用同一镜像，应该没问题）
- [ ] 空库自动跑迁移：现在要手动 `alembic upgrade head`，可以加到 entrypoint
- [ ] 镜像还能瘦：`uv sync` 后删测试文件、用 `--no-editable` 等，收益有限不着急