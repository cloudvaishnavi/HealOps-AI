from contextlib import asynccontextmanager
import asyncio
import logging
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.app.api import (
    agent_recovery, agent_socket, agents, applications, auth, incidents, operations, recovery, telemetry,
)
from backend.app.authentication.security import bootstrap_admin
from backend.app.core.config import Settings
from backend.app.core.responses import ErrorResponse, Response, error_response, event, install_error_handlers
from backend.app.database.mongo import Mongo
from backend.app.intelligence.client import IntelligenceClient
from backend.app.intelligence.diagnosis import run_diagnosis
from backend.app.repositories.mongo import Repository

API_PREFIX = "/api/v1"
API_VERSION = "0.1.0"
ERRORS = {status: {"model": ErrorResponse} for status in (401, 403, 404, 409, 422, 500, 503)}


class LiveStatus(BaseModel):
    status: Literal["LIVE"] = "LIVE"


class SystemStatus(BaseModel):
    status: Literal["READY", "DEGRADED"]
    database: Literal["READY", "UNAVAILABLE", "UNCONFIGURED"]
    dashboard_auth_configured: bool
    fault_injection_enabled: Literal[False] = False
    version: str = API_VERSION


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings if settings is not None else Settings()

    async def bootstrap(database):
        await bootstrap_admin(config, Repository(database))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        mongo = Mongo(config, bootstrap)
        app.state.mongo = mongo
        intelligence = IntelligenceClient(
            config.intelligence_url,
            config.intelligence_api_key.get_secret_value() if config.intelligence_api_key else None,
            config.intelligence_timeout_seconds,
        )
        app.state.intelligence = intelligence
        diagnosis = None
        logging.basicConfig(level=logging.WARNING, format="%(message)s")
        logging.getLogger("healops").setLevel(logging.INFO)
        try:
            database_ready = await mongo.ready()
            event(logging.INFO, "application_started", database_ready=database_ready, version=API_VERSION)
            if config.diagnosis_enabled:
                diagnosis = asyncio.create_task(
                    run_diagnosis(mongo, intelligence, config.diagnosis_interval_seconds, config)
                )
            yield
        finally:
            if diagnosis:
                diagnosis.cancel()
                await asyncio.gather(diagnosis, return_exceptions=True)
            await intelligence.close()
            await mongo.close()
            event(logging.INFO, "application_stopped")

    app = FastAPI(title="HealOps AI", version=API_VERSION, lifespan=lifespan, responses=ERRORS)
    app.state.settings = config
    app.add_middleware(
        CORSMiddleware, allow_origins=config.cors_origins,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    install_error_handlers(app)

    @app.middleware("http")
    async def log_request(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception as exc:
            # Keep unhandled errors from emitting raw exception details through the ASGI server.
            event(logging.ERROR, "unexpected_error", error_type=type(exc).__name__)
            response = error_response(500, "INTERNAL_ERROR", "Internal server error")
        route = request.scope.get("route")
        event(logging.INFO, "request_completed", method=request.method,
              route=getattr(route, "path", None), status=response.status_code)
        return response

    @app.get("/health/live", tags=["System"], response_model=Response[LiveStatus])
    async def live():
        return Response(data=LiveStatus())

    async def current_status(request: Request) -> SystemStatus:
        database_ready = await request.app.state.mongo.ready()
        auth_configured = config.jwt_secret is not None
        return SystemStatus(
            status="READY" if database_ready and auth_configured else "DEGRADED",
            database="READY" if database_ready else "UNAVAILABLE" if config.mongodb_uri else "UNCONFIGURED",
            dashboard_auth_configured=auth_configured,
        )

    @app.get("/health/ready", tags=["System"], response_model=Response[SystemStatus],
             responses={503: {"model": Response[SystemStatus]}})
    async def ready(request: Request):
        status = await current_status(request)
        if status.status != "READY":
            return JSONResponse(status_code=503, content=Response(data=status).model_dump(mode="json"))
        return Response(data=status)

    @app.get(API_PREFIX + "/system/status", tags=["System"], response_model=Response[SystemStatus])
    async def system_status(request: Request):
        return Response(data=await current_status(request))

    app.include_router(auth.router, prefix=API_PREFIX)
    app.include_router(applications.router, prefix=API_PREFIX)
    app.include_router(agent_recovery.router, prefix=API_PREFIX)
    app.include_router(agents.router, prefix=API_PREFIX)
    app.include_router(agent_socket.router, prefix=API_PREFIX)
    app.include_router(telemetry.router, prefix=API_PREFIX)
    app.include_router(incidents.router, prefix=API_PREFIX)
    app.include_router(recovery.router, prefix=API_PREFIX)
    app.include_router(operations.router, prefix=API_PREFIX)
    return app
