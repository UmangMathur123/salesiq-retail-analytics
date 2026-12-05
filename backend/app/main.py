"""FastAPI application entrypoint for Smart Sales Intelligence Platform (SSIP)."""

import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select

from app.api.errors import APIError, api_error_handler, http_exception_handler
from app.api.routes_analytics import router as analytics_router
from app.api.routes_auth import router as auth_router
from app.api.routes_connections import router as connections_router
from app.api.routes_decision import router as decision_router
from app.api.routes_mlops import router as mlops_router
from app.api.routes_workspaces import router as workspaces_router
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger, request_id_ctx
from app.core.security import hash_password
from app.db.models import User, UserRole
from app.db.session import AsyncSessionLocal, init_db_async

settings = get_settings()
configure_logging()
logger = get_logger(__name__)


async def _ensure_initial_users() -> None:
    """Seed starter accounts on a fresh database when AUTO_SEED_USERS=true."""
    async with AsyncSessionLocal() as session:
        user_count = (await session.execute(select(func.count(User.user_id)))).scalar_one() or 0
        if user_count > 0:
            return
        for email, pwd, role in (
            ("admin@ssip.example.com", "AdminPass123!", UserRole.ADMIN),
            ("analyst@ssip.example.com", "AnalystPass123!", UserRole.ANALYST),
            ("viewer@ssip.example.com", "ViewerPass123!", UserRole.VIEWER),
        ):
            session.add(User(email=email, password_hash=hash_password(pwd), role=role, active=True))
        await session.commit()
        logger.info("ssip_initial_users_seeded")


@asynccontextmanager
async def lifespan(_: FastAPI):
    app_settings = get_settings()
    await init_db_async()
    if app_settings.auto_seed_users:
        await _ensure_initial_users()
    logger.info("ssip_api_started", env=app_settings.app_env, stores=app_settings.stores_list)
    yield


def create_app() -> FastAPI:
    app_settings = get_settings()
    app = FastAPI(
        title=app_settings.app_name,
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins_list,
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

    prefix = app_settings.api_v1_prefix
    app.include_router(auth_router, prefix=prefix)
    app.include_router(analytics_router, prefix=prefix)
    app.include_router(decision_router, prefix=prefix)
    app.include_router(mlops_router, prefix=prefix)
    app.include_router(connections_router, prefix=prefix)
    app.include_router(workspaces_router, prefix=prefix)

    if app_settings.frontend_dist_dir:
        dist_root = Path(app_settings.frontend_dist_dir).resolve()
        index_file = dist_root / "index.html"
        if dist_root.is_dir() and index_file.is_file():
            assets_dir = dist_root / "assets"
            if assets_dir.is_dir():
                app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

            @app.get("/{full_path:path}", include_in_schema=False)
            async def serve_spa(full_path: str):
                if full_path.startswith("api/") or full_path in ("docs", "redoc", "openapi.json"):
                    raise HTTPException(status_code=404, detail="Not Found")
                if full_path:
                    candidate = (dist_root / full_path).resolve()
                    if str(candidate).startswith(str(dist_root)) and candidate.is_file():
                        return FileResponse(str(candidate))
                return FileResponse(str(index_file))

    return app


app = create_app()
