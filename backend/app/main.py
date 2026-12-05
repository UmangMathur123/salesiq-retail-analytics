"""FastAPI application entrypoint for Smart Sales Intelligence Platform (SSIP)."""

import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api.errors import APIError, api_error_handler, http_exception_handler
from app.api.routes_analytics import router as analytics_router
from app.api.routes_auth import router as auth_router
from app.api.routes_connections import router as connections_router
from app.api.routes_decision import router as decision_router
from app.api.routes_mlops import router as mlops_router
from app.api.routes_workspaces import router as workspaces_router
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger, request_id_ctx
from app.db.session import init_db_async

settings = get_settings()
configure_logging()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db_async()
    logger.info("ssip_api_started", env=settings.app_env, stores=settings.stores_list)
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_ctx.set(req_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            request_id_ctx.reset(token)

    app.add_exception_handler(APIError, api_error_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)

    prefix = settings.api_v1_prefix
    app.include_router(auth_router, prefix=prefix)
    app.include_router(analytics_router, prefix=prefix)
    app.include_router(decision_router, prefix=prefix)
    app.include_router(mlops_router, prefix=prefix)
    app.include_router(connections_router, prefix=prefix)
    app.include_router(workspaces_router, prefix=prefix)
    return app


app = create_app()
