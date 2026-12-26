"""FastAPI 应用入口（组合根）。"""
import logging

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from apps.api.deps import require_bearer_token
from apps.api.routes.chat import router as chat_router
from apps.api.routes.evolution import router as evolution_router
from apps.api.routes.graph import router as graph_router
from apps.api.routes.memory import router as memory_router
from apps.api.routes.selfedit import router as selfedit_router
from apps.api.routes.selfreview import router as selfreview_router
from infrastructure.config.settings import get_settings
from infrastructure.database.session import check_database
from infrastructure.observability.logging import RedactingFilter, configure_logging

logger = logging.getLogger(__name__)

settings = get_settings()
configure_logging(settings.log_level)
logging.getLogger().addFilter(RedactingFilter())

# 自动文档默认不注册：docs_url/redoc_url/openapi_url 传 None 后，FastAPI 不会生成对应路由，
# 访问 /docs、/redoc、/openapi.json 会直接返回 404，而不是仅靠前端隐藏入口。
app = FastAPI(
    title="Personal Agent",
    version="0.6.0",
    docs_url="/docs" if settings.enable_api_docs else None,
    redoc_url="/redoc" if settings.enable_api_docs else None,
    openapi_url="/openapi.json" if settings.enable_api_docs else None,
)
app.include_router(chat_router)
app.include_router(memory_router)
app.include_router(evolution_router)
app.include_router(graph_router)
app.include_router(selfedit_router)
app.include_router(selfreview_router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error("unhandled error path=%s type=%s", request.url.path, type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "service": settings.app_name}


@app.get("/ready")
async def ready() -> JSONResponse:
    try:
        db_status = await check_database()
    except Exception as exc:
        logger.warning("readiness check failed type=%s", type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": {"connected": False}},
        )
    return JSONResponse(
        status_code=200,
        content={"status": "ready", "database": db_status},
    )


@app.get("/api/v1/ping")
async def ping(_token: str = Depends(require_bearer_token)) -> dict:
    return {"pong": True}
