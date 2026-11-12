from fastapi import FastAPI

from app.config import settings

app = FastAPI(title=settings.app_name)

@app.get("/api/health")
def health():
    """健康检查接口，返回系统状态"""
    return {
        "status": "ok",
        "version": settings.version,
        "config_loaded": settings.app_name is not None
    }