
import logging
import threading

from contextlib import asynccontextmanager

from fastapi import (
    FastAPI,
    Depends,
    HTTPException,
    Request
)

from api.authentication import verify_api_key

from api.schemas import (
    CalibrationRequest,
    AnalysisRequest,
    LogRequest,
    AnomalyRequest,
    ForecastRequest,
    RootCauseRequest,
    RecoveryRequest,
    UncertaintyRequest
)

from engine.orchestrator import (
    HealOpsIntelligenceEngine
)

logger = logging.getLogger("healops.api")


def create_app(calibration_store=None):

    @asynccontextmanager
    async def lifespan(app):

        app.state.engine = HealOpsIntelligenceEngine(
            calibration_store=calibration_store
        )

        app.state.inference_lock = threading.RLock()

        yield

        app.state.engine.close()

    app = FastAPI(
        title="HealOps Unified Intelligence API",
        description=(
            "Six-component application failure "
            "intelligence and recovery recommendation service. "
            "Does not authorize or execute recovery."
        ),
        version="1.0.0",
        lifespan=lifespan
    )

    auth = [Depends(verify_api_key)]

    def execute(request, function):

        try:

            with request.app.state.inference_lock:

                return function(
                    request.app.state.engine
                )

        except (ValueError, KeyError, TypeError):

            raise HTTPException(
                status_code=422,
                detail="Invalid inference input"
            )

        except Exception:

            logger.exception(
                "Intelligence inference failed"
            )

            raise HTTPException(
                status_code=500,
                detail="Intelligence inference failed"
            )

    @app.get("/health")
    def health():

        return {
            "status": "online",
            "service": "HealOps Intelligence",
            "version": "1.0.0"
        }

    @app.get("/ready", dependencies=auth)
    def readiness(request: Request):

        return (
            request.app.state.engine
            .adapters.registry.health()
        )

    @app.post(
        "/v1/calibrate",
        dependencies=auth
    )
    def calibrate(
        body: CalibrationRequest,
        request: Request
    ):

        profile = execute(
            request,
            lambda engine: engine.calibrate(
                body.application_id,
                body.service_id,
                body.healthy_samples
            )
        )

        return {
            "status": "CALIBRATED",
            "application_id": body.application_id,
            "service_id": body.service_id,
            "profile": profile,
            "recovery_authorized": False
        }

    @app.post(
        "/v1/analyze",
        dependencies=auth
    )
    def analyze(
        body: AnalysisRequest,
        request: Request
    ):

        return execute(
            request,
            lambda engine: engine.analyze(
                body.model_dump()
            )
        )

    @app.post(
        "/v1/models/anomaly",
        dependencies=auth
    )
    def anomaly(
        body: AnomalyRequest,
        request: Request
    ):

        return execute(
            request,
            lambda engine: engine.adapters.anomaly(
                body.metrics,
                engine.calibrations.load(
                    body.application_id,
                    body.service_id
                )
            )
        )

    @app.post(
        "/v1/models/log",
        dependencies=auth
    )
    def classify_log(
        body: LogRequest,
        request: Request
    ):

        return execute(
            request,
            lambda engine:
                engine.adapters.classify_log(
                    body.message
                )
        )

    @app.post(
        "/v1/models/forecast",
        dependencies=auth
    )
    def forecast(
        body: ForecastRequest,
        request: Request
    ):

        return execute(
            request,
            lambda engine: engine.adapters.forecast(
                body.history,
                body.thresholds
            )
        )

    @app.post(
        "/v1/models/root-cause",
        dependencies=auth
    )
    def root_cause(
        body: RootCauseRequest,
        request: Request
    ):

        return execute(
            request,
            lambda engine: engine.adapters.diagnose(
                body.services,
                body.dependencies,
                body.health_states,
                body.evidence
            )
        )

    @app.post(
        "/v1/models/recovery",
        dependencies=auth
    )
    def recovery(
        body: RecoveryRequest,
        request: Request
    ):

        return execute(
            request,
            lambda engine: engine.adapters.recommend(
                body.context,
                body.history
            )
        )

    @app.post(
        "/v1/models/uncertainty",
        dependencies=auth
    )
    def uncertainty(
        body: UncertaintyRequest,
        request: Request
    ):

        return execute(
            request,
            lambda engine: engine.adapters.assess(
                body.context,
                body.evidence
            )
        )

    return app


app = create_app()
