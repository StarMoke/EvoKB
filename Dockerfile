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
    HF_HOME=/app/.hf

WORKDIR /app

# ── 层 1：依赖 ────────────────────────────────────────────────
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# ── 层 2：预下载嵌入模型（默认 BAAI/bge-small-zh-v1.5，约 95MB）──
# 构建期需要能访问 huggingface.co；如果下载失败，可在 build 时通过
# --build-arg HF_ENDPOINT=https://hf-mirror.com 换镜像站
ARG HF_ENDPOINT=https://huggingface.co
RUN HF_ENDPOINT=${HF_ENDPOINT} uv run --no-dev python -c "\
from sentence_transformers import SentenceTransformer; \
SentenceTransformer('BAAI/bge-small-zh-v1.5')"

# ── 层 3：代码与数据 ────────────────────────────────────────
COPY app ./app
COPY ui ./ui
COPY alembic ./alembic
COPY alembic.ini ./
COPY scripts ./scripts
COPY data ./data
RUN uv sync --frozen --no-dev

EXPOSE 8000
CMD ["uv", "run", "--no-dev", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
