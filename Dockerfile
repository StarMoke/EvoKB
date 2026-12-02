# EvoKB 运行镜像（FastAPI + Streamlit 共用同一个镜像，靠 command 区分）
#
# 设计要点：
# 1. 先拷依赖清单再拷代码 —— 改 .py 只重建最后一层（秒级），不用重装 torch
# 2. 构建期预下载嵌入模型 —— 运行期设 HF_HUB_OFFLINE=1，避免国内连不上 HF
# 3. 不 COPY .env —— key 通过 compose 的 env_file 注入，不进镜像层
# 4. 数据（SQLite / Chroma / 上传 / 缓存）全部指向 /data，由 volume 挂载

FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple \
    UV_HTTP_TIMEOUT=180 \
    UV_CONCURRENT_DOWNLOADS=8 \
    HF_HOME=/app/.hf

WORKDIR /app

# ── 层 1：依赖 ────────────────────────────────────────────────
COPY pyproject.toml uv.lock ./
# rm -rf 缓存：uv 默认把下载的 wheel 也留在 /root/.cache（本例 1.9GB），
# 镜像里不需要——需要时能从索引重新下。不删的话镜像从 ~4GB 涨到 6GB。
RUN uv sync --frozen --no-dev --no-install-project && rm -rf /root/.cache/uv

# ── 层 2：烤入嵌入模型（构建期不联网）──────────────────────
# 为什么不用 RUN 下载：容器内访问 huggingface.co 不稳定，hf-mirror 对匿名请求返 403。
# 改为在本地用 SentenceTransformer.save() 导出实体文件（.model/bge-small-zh-v1.5，约 92MB），
# 再 COPY 进镜像。好处：构建完全离线、可重复、不会因网络问题失败。
# 更新模型：本地重新 save 一次，再重建镜像。
COPY .model/bge-small-zh-v1.5 /app/models/bge-small-zh-v1.5
ENV EMBEDDING_MODEL=/app/models/bge-small-zh-v1.5

# ── 层 3：代码与数据 ────────────────────────────────────────
COPY app ./app
COPY ui ./ui
COPY alembic ./alembic
COPY alembic.ini ./
COPY scripts ./scripts
COPY data ./data
RUN uv sync --frozen --no-dev && rm -rf /root/.cache/uv

EXPOSE 8000
CMD ["uv", "run", "--no-dev", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
