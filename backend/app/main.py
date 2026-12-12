import logging
import uuid
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.audit.router import router as audit_router
from app.clients.router import router as clients_router
from app.core import context, errors
from app.core.db import get_db
from app.core.limits import BodyLimit
from app.dashboard.router import router as dashboard_router
from app.documents.router import router as documents_router
from app.identity.router import auth as auth_router
from app.identity.router import firm as firm_router
from app.identity.router import platform as platform_router
from app.identity.router import users as users_router

API_PREFIX = "/api/v1"
_UNSAFE = frozenset({"POST", "PUT", "PATCH", "DELETE"})

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def create_app() -> FastAPI:
    app = FastAPI(title="gstin-docai API", version="0.4.4", openapi_url=f"{API_PREFIX}/openapi.json",
                  docs_url=f"{API_PREFIX}/docs", redoc_url=None)  # fmt: skip
    errors.install(app)
    app.add_middleware(BodyLimit, upload_path=rf"{API_PREFIX}/batches/[^/]+/files")

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        context.set_context(
            context.RequestContext(
                request_id=rid[:64],
                ip=request.client.host if request.client else None,
                user_agent=(request.headers.get("user-agent") or "")[:300] or None,
            )
        )
        # Same-origin guard for state-changing requests (defence in depth next to SameSite cookies + CSRF token).
        origin = request.headers.get("origin")
        if (
            request.method in _UNSAFE
            and origin is not None
            and origin.split("://", 1)[-1] != request.headers.get("host")
        ):
            return JSONResponse(
                {"error": {"code": "BAD_ORIGIN", "message": "Cross-origin request refused", "details": None,
                           "request_id": rid}},
                status_code=403,
            )  # fmt: skip
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    api = APIRouter(prefix=API_PREFIX)
    api.include_router(auth_router)
    api.include_router(users_router)
    api.include_router(firm_router)
    api.include_router(platform_router)
    api.include_router(clients_router)
    api.include_router(documents_router)
    api.include_router(dashboard_router)
    api.include_router(audit_router)

    @api.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        db = next(get_db())
        try:
            db.execute(text("select 1"))
        finally:
            db.close()
        return {"status": "ok"}

    app.include_router(api)
    return app


app = create_app()
