import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.correct import router as correct_router
from app.api.eval import router as eval_router
from app.api.experiences import router as experiences_router
from app.api.gaps import router as gaps_router
from app.api.injection import router as injection_router
from app.api.kb import router as kb_router
from app.api.qa import router as qa_router
from app.config import settings
from app.rag.qa import get_engine

logger = logging.getLogger("uvicorn.error")  # 同 app/llm/client.py：借用 uvicorn 的日志器


@asynccontextmanager
async def lifespan(app: FastAPI):
    """服务启动时先把嵌入模型加载好：否则第一个请求要白等几十秒。

    uvicorn 要等这里跑完才开始接请求，所以 /api/health 一能访问就说明模型已就绪。
    测试里设 PRELOAD_MODELS=false 跳过（见 tests/conftest.py）。
    """
    if settings.preload_models:
        start = time.perf_counter()
        logger.info("预加载嵌入模型…")
        get_engine()
        logger.info("预加载完成，用时 %.1fs", time.perf_counter() - start)
    yield


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.middleware("http")
async def require_api_key(request: Request, call_next):
    """最小鉴权：`settings.api_key` 非空时要求 `X-API-Key`（默认空 = 不鉴权）。

    为什么用中间件而不是每个路由加依赖：一个地方就能覆盖全部 `/api/*`，也不会漏掉
    以后新增的路由。`/api/health` 放行——否则监控/负载均衡探活会被 401 掉。
    多用户/权限、角色隔离属非目标（设计文档 §1.3）。
    """
    expected = settings.api_key.strip()
    if not expected:
        return await call_next(request)
    path = request.url.path
    if request.method == "OPTIONS" or path == "/api/health" or not path.startswith("/api"):
        return await call_next(request)
    if request.headers.get("x-api-key") != expected:
        return JSONResponse(
            status_code=401,
            content={"detail": "缺少或错误的 X-API-Key（服务端已开启最小鉴权）"},
        )
    return await call_next(request)

# 注册路由
app.include_router(kb_router)
app.include_router(qa_router)
app.include_router(gaps_router)
app.include_router(correct_router)
app.include_router(experiences_router)
app.include_router(injection_router)
app.include_router(eval_router)


@app.get("/api/health")
def health():
    """健康检查接口，返回系统状态"""
    return {
        "status": "ok",
        "version": settings.version,
        "config_loaded": settings.app_name is not None
    }
