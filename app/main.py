from fastapi import FastAPI

from app.config import settings
from app.api.kb import router as kb_router
from app.api.qa import router as qa_router

app = FastAPI(title=settings.app_name)

# 注册路由
app.include_router(kb_router)
app.include_router(qa_router)


@app.get("/api/health")
def health():
    """健康检查接口，返回系统状态"""
    return {
        "status": "ok",
        "version": settings.version,
        "config_loaded": settings.app_name is not None
    }