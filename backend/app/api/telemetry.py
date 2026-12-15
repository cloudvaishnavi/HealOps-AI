import asyncio
from datetime import timedelta

from fastapi import APIRouter, Request
from pydantic import ValidationError
from pymongo import UpdateOne
from pymongo.errors import BulkWriteError

from backend.app.api.dependencies import AgentToken, Config, Store, bearer_value
from backend.app.authentication.security import digest, invalid_credentials, utc_now
from backend.app.core.responses import ApiError, Response
from backend.app.schemas.applications import MonitoringMode
from healops_agent.protocol import LogEvent, MAX_BATCH_BYTES, TelemetryBatch, TelemetryReceipt
from healops_agent.redaction import redact

router = APIRouter(prefix="/agents", tags=["Agent telemetry"])


async def read_batch(request: Request) -> TelemetryBatch:
    size = request.headers.get("content-length")
    if size is not None and (not size.isascii() or not size.isdecimal() or len(size) > 9):
        raise ApiError(400, "INVALID_CONTENT_LENGTH", "Invalid Content-Length")
    if size is not None and int(size) > MAX_BATCH_BYTES:
        raise ApiError(413, "BATCH_TOO_LARGE", "Telemetry body is too large")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise ApiError(415, "UNSUPPORTED_CONTENT_TYPE", "Telemetry requires application/json")
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        raise ApiError(415, "UNSUPPORTED_CONTENT_ENCODING", "Telemetry requires an uncompressed body")
    body = bytearray()
    try:
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BATCH_BYTES:
                    raise ApiError(413, "BATCH_TOO_LARGE", "Telemetry body is too large")
                body.extend(chunk)
    except TimeoutError:
        raise ApiError(408, "BATCH_TIMEOUT", "Telemetry upload timed out") from None
    try:
        return TelemetryBatch.model_validate_json(body)
    except ValidationError:
        raise ApiError(422, "INVALID_TELEMETRY", "Telemetry does not match schema version 1") from None


@router.post("/telemetry", response_model=Response[TelemetryReceipt])
async def receive_telemetry(request: Request, token: AgentToken, repo: Store, config: Config):
    agent = await repo.authenticate_agent(digest(bearer_value(token, 128)))
    if agent is None:
        raise invalid_credentials()
    batch = await read_batch(request)
    application = await repo.application(batch.application_id)
    if application is None or application.agent_id != agent.agent_id or application.monitoring_mode != MonitoringMode.MANAGED:
        raise ApiError(403, "APPLICATION_NOT_ASSIGNED", "Application is not assigned to this agent")

    now = utc_now()
    expires = now + timedelta(days=config.telemetry_retention_days)
    operations = []
    for observation in batch.events:
        if observation.observed_at > now + timedelta(minutes=5):
            raise ApiError(422, "INVALID_OBSERVED_AT", "Observation is too far in the future")
        document = observation.model_dump(mode="json") | {
            "application_id": batch.application_id, "agent_id": agent.agent_id,
            "observed_at": observation.observed_at, "received_at": now, "expires_at": expires,
        }
        if isinstance(observation, LogEvent):
            document["message"] = redact(observation.message)
        key = {"_id": f"{agent.agent_id}:{observation.event_id}"}
        operations.append(UpdateOne(key, {"$setOnInsert": document}, upsert=True))

    try:
        result = await repo.database.telemetry.bulk_write(operations, ordered=False)
        inserted = result.upserted_count
    except BulkWriteError as error:
        details = error.details
        conflicts = details.get("writeErrors", [])
        if not conflicts or details.get("writeConcernErrors") or any(item["code"] != 11000 for item in conflicts):
            raise
        inserted = details["nUpserted"]
    return Response(data=TelemetryReceipt(inserted=inserted, duplicates=len(batch.events) - inserted))
