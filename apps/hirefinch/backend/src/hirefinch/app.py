"""HTTP server. Run with: uvicorn --factory hirefinch.app:create_app"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text

from .api import ROUTERS
from .api.auth import SecurityMiddleware
from .config import Settings, get_settings
from .db import paths
from .errors import ServiceError
from .runtime import Runtime, build_runtime
from .logs import RequestIdMiddleware
from .logs import configure as configure_logs
from .scheduler import RECOVERY_GRACE, ensure_tasks, run_forever, scheduler_problems
from .services.applications import recover_incomplete
from .services.accounts import ensure_superadmin_role
from .config import BRAND

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, *, runtime: Runtime | None = None) -> FastAPI:
    settings = settings or get_settings()
    paths.configure(settings.data_dir, settings.artifacts_dir)
    configure_logs(settings.log_format)
    rt = runtime or build_runtime(settings)

    schedules = settings.role != "api"  # the worker (or the one process) owns scheduled work and recovery

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with rt.sessionmaker() as db:
            recovered = 0
            if schedules:
                # Before anything else can submit. SQLite means a single instance: every "started" attempt is
                # ours and was interrupted. With PostgreSQL other instances may be mid-submit, so only stale
                # ones; the scheduler's outbox task picks up the rest later.
                single = settings.db_url.startswith("sqlite")
                recovered = await recover_incomplete(db, older_than=None if single else RECOVERY_GRACE)
            await ensure_superadmin_role(db, settings)
            await db.commit()
        if recovered:
            log.warning("%d interrupted submission(s) need verification; none were resubmitted", recovered)
        task = None
        if schedules:
            await ensure_tasks(rt)
        stop = asyncio.Event()
        if schedules and settings.scheduler_enabled:
            task = asyncio.create_task(run_forever(rt, stop))
        log.info("started as %s%s", settings.role, "" if task else " (scheduler off)")
        yield
        stop.set()
        if task is not None:
            # A run still going after 10 s is cancelled; it frees its lease on the way out.
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(task, timeout=10)
        await rt.close()

    show_docs = settings.environment != "production"
    app = FastAPI(title=BRAND, lifespan=lifespan, docs_url="/api/docs" if show_docs else None, redoc_url=None,
                  openapi_url="/api/openapi.json" if show_docs else None)
    app.state.settings = settings
    app.state.runtime = rt
    app.add_middleware(SecurityMiddleware)
    app.add_middleware(RequestIdMiddleware)  # outermost: every log line of a request carries its ID

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse({"error": exc.code, "message": exc.message}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": list(e.get("loc", [])), "msg": str(e.get("msg", "")).removeprefix("Value error, ")}
                   for e in exc.errors()]
        # "phone: use digits…" rather than ": Value error, phone: …" for checks that span a whole form
        return JSONResponse({"error": "invalid_request", "message": "; ".join(
            (f"{field}: {d['msg']}" if (field := ".".join(str(x) for x in d["loc"][1:])) else d["msg"]) for d in details),
            "detail": details}, status_code=422)

    @app.post("/api/client-errors", status_code=204, include_in_schema=False)
    async def client_error(request: Request) -> None:
        """Browser errors (a page that crashed on someone's phone), written to the server log only.
        Rate-limited per address and size-capped; nothing is stored or echoed back."""
        ip = request.client.host if request.client else "unknown"
        if not await rt.limiter.hit(f"client-error:{ip}", 30, 3600):
            return None
        try:
            data = await request.json()
        except Exception:
            return None
        fields = {k: str(data.get(k, ""))[:limit] for k, limit in (("message", 500), ("where", 200), ("path", 200),
                                                                    ("agent", 300), ("stack", 1500))} if isinstance(data, dict) else {}
        logging.getLogger("hirefinch.client").warning("browser error on %s: %s | %s | %s\n%s", fields.get("path"),
                                                      fields.get("message"), fields.get("where"), fields.get("agent"),
                                                      fields.get("stack"))
        return None

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/healthz/scheduler")
    async def scheduler_health() -> JSONResponse:
        """For an uptime check on the instance that runs the scheduler: 503 when a task is overdue or its lease is stuck."""
        problems = await scheduler_problems(rt)
        return JSONResponse({"status": "ok" if not problems else "degraded", "problems": problems},
                            status_code=200 if not problems else 503)

    @app.get("/readyz")
    async def ready() -> JSONResponse:
        try:
            async with rt.sessionmaker() as db:
                await db.execute(text("SELECT 1"))
        except Exception:
            return JSONResponse({"status": "database unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    if settings.role != "worker":  # a worker answers only the health checks above
        for router in ROUTERS:
            app.include_router(router)
    return app
