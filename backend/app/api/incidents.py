from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request

from backend.app.api.dependencies import SignedIn, Store, Writer
from backend.app.authentication.security import utc_now
from backend.app.core.responses import ApiError, Response
from backend.app.intelligence.client import IntelligenceRejected, IntelligenceUnavailable
from backend.app.intelligence.diagnosis import Diagnosis
from backend.app.intelligence.telemetry import MIN_CALIBRATION, read_evidence
from backend.app.schemas.applications import MonitoringMode
from backend.app.schemas.identity import Identifier

router = APIRouter(tags=["Intelligence and incidents"])


def public_incident(document: dict) -> dict:
    result = {key: value for key, value in document.items() if key != "_id"}
    result["severity"] = {1: "MEDIUM", 2: "HIGH", 3: "CRITICAL"}.get(result.get("severity_rank"), "UNKNOWN")
    return result


@router.get("/incidents", response_model=Response[list[dict]])
async def incidents(
    user: SignedIn, repo: Store, application_id: Identifier | None = None,
    status: Literal["OPEN", "RESOLVED"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0, le=5000)] = 0,
):
    filters = {}
    if application_id:
        filters["application_id"] = application_id
    if status:
        filters["status"] = status
    cursor = repo.database.incidents.find(filters).sort([("created_at", -1), ("incident_id", -1)]).skip(offset).limit(limit)
    return Response(data=[public_incident(item) async for item in cursor])


@router.get("/incidents/{incident_id}", response_model=Response[dict])
async def incident(incident_id: Identifier, user: SignedIn, repo: Store):
    result = await repo.database.incidents.find_one({"incident_id": incident_id})
    if result is None:
        raise ApiError(404, "INCIDENT_NOT_FOUND", "Incident was not found")
    return Response(data=public_incident(result))


async def application_evidence(repo, application_id):
    app = await repo.application(application_id)
    if app is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application was not found")
    if app.monitoring_mode != MonitoringMode.MANAGED:
        return None
    return await read_evidence(repo.database, app, utc_now())


@router.get("/intelligence/ready", response_model=Response[dict])
async def intelligence_ready(user: SignedIn, request: Request):
    try:
        result = await request.app.state.intelligence.request("/ready")
    except IntelligenceUnavailable:
        return Response(data={"status": "UNAVAILABLE", "loaded_components": None})
    except IntelligenceRejected:
        return Response(data={"status": "ABSTAINED", "loaded_components": None})
    loaded = result.get("loaded_models")
    if type(loaded) is not int or not 0 <= loaded <= 6:
        return Response(data={"status": "ABSTAINED", "loaded_components": None})
    return Response(data={"status": "READY" if result.get("ready") is True and loaded == 6 else "UNAVAILABLE",
                          "loaded_components": loaded})


@router.get("/intelligence/{application_id}/status", response_model=Response[dict])
async def intelligence_status(application_id: Identifier, user: SignedIn, repo: Store, request: Request):
    evidence = await application_evidence(repo, application_id)
    if evidence and not await Diagnosis(repo, request.app.state.intelligence).current_assignment(evidence):
        evidence = None
    state = await repo.database.diagnosis_state.find_one({"_id": evidence.service_id}) if evidence else None
    calibration = (state or {}).get("calibration")
    healthy_count = len(evidence.calibration_rows()) if evidence and evidence.fresh(utc_now()) else 0
    latest_complete = evidence and evidence.fresh(utc_now()) and evidence.latest.metrics is not None
    return Response(data={
        "application_id": application_id, "service_id": evidence.service_id if evidence else None,
        "intelligence_configured": request.app.state.intelligence.configured,
        "healthy_samples_available": healthy_count, "healthy_samples_required": MIN_CALIBRATION,
        "calibration": calibration or {"status": "CALIBRATION_REQUIRED"},
        "forecast": "HISTORY_READY" if evidence and evidence.fresh(utc_now()) and evidence.history() else "INSUFFICIENT_DATA",
        "latest_anomaly_status": (state or {}).get("anomaly_status") if latest_complete else "INSUFFICIENT_DATA",
    })


@router.post("/intelligence/{application_id}/calibrate", response_model=Response[dict])
async def calibrate(application_id: Identifier, user: Writer, repo: Store, request: Request):
    evidence = await application_evidence(repo, application_id)
    if evidence is None:
        return Response(data={"status": "INSUFFICIENT_DATA", "healthy_samples": 0, "required_samples": MIN_CALIBRATION})
    try:
        result = await Diagnosis(repo, request.app.state.intelligence).calibrate(evidence, utc_now())
    except IntelligenceUnavailable:
        result = {"status": "UNAVAILABLE"}
    except IntelligenceRejected:
        result = {"status": "ABSTAINED"}
    return Response(data=result)
