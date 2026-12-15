"""Phase F endpoints for operational dashboard, recovery analytics, incident timeline, alerts, and safe exports."""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi import Response as HTTPResponse

from backend.app.api.dependencies import Config, SignedIn, Store, Writer
from backend.app.authentication.security import utc_now
from backend.app.core.responses import ApiError, Response
from backend.app.operations.alerts import AlertSeverity, AlertStore, AlertType, sync_agent_offline_alerts
from backend.app.operations.analytics import build_recovery_analytics
from backend.app.operations.dashboard import build_dashboard_summary
from backend.app.operations.export import ExportFormat, ReportType, build_report_export, rows_to_csv
from backend.app.operations.telemetry_view import build_application_telemetry
from backend.app.operations.timeline import build_incident_timeline
from backend.app.schemas.identity import Identifier

router = APIRouter(tags=["Operations and reporting"])


@router.get("/dashboard", response_model=Response[dict])
async def operational_dashboard(
    _: SignedIn,
    repo: Store,
    config: Config,
    request: Request,
    application_id: Identifier | None = None,
):
    if application_id is not None and await repo.application(application_id) is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application was not found")
    data = await build_dashboard_summary(
        repo,
        config,
        request.app.state.intelligence,
        application_id=application_id,
    )
    return Response(data=data)


@router.get("/applications/{application_id}/telemetry", response_model=Response[dict])
async def application_telemetry(
    application_id: Identifier,
    _: SignedIn,
    repo: Store,
    config: Config,
    limit: Annotated[int, Query(ge=1, le=100)] = 40,
):
    app = await repo.application(application_id)
    if app is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application was not found")
    data = await build_application_telemetry(repo, config, app, utc_now(), limit=limit)
    return Response(data=data)


@router.get("/analytics/recovery", response_model=Response[dict])
async def recovery_analytics(
    _: SignedIn,
    repo: Store,
    application_id: Identifier | None = None,
    days: Annotated[int | None, Query(ge=1, le=365)] = None,
):
    if application_id is not None and await repo.application(application_id) is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application was not found")
    data = await build_recovery_analytics(
        repo.database,
        application_id=application_id,
        days=days,
    )
    return Response(data=data)


@router.get("/incidents/{incident_id}/timeline", response_model=Response[dict])
async def incident_timeline(incident_id: Identifier, _: SignedIn, repo: Store):
    timeline = await build_incident_timeline(repo.database, incident_id)
    if timeline is None:
        raise ApiError(404, "INCIDENT_NOT_FOUND", "Incident was not found")
    return Response(data=timeline)


@router.get("/alerts", response_model=Response[list[dict]])
async def list_alerts(
    _: SignedIn,
    repo: Store,
    config: Config,
    application_id: Identifier | None = None,
    alert_type: AlertType | None = None,
    severity: AlertSeverity | None = None,
    unread_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=5000)] = 0,
):
    await sync_agent_offline_alerts(repo.database, config.heartbeat_timeout_seconds, utc_now())
    items = await AlertStore(repo.database).list_alerts(
        application_id=application_id,
        alert_type=alert_type,
        severity=severity,
        unread_only=unread_only,
        limit=limit,
        offset=offset,
    )
    return Response(data=[item.model_dump(mode="json") for item in items])


@router.get("/alerts/summary", response_model=Response[dict])
async def alerts_summary(
    _: SignedIn,
    repo: Store,
    config: Config,
    application_id: Identifier | None = None,
):
    await sync_agent_offline_alerts(repo.database, config.heartbeat_timeout_seconds, utc_now())
    return Response(data=await AlertStore(repo.database).summary(application_id=application_id))


@router.post("/alerts/{alert_id}/read", response_model=Response[dict])
async def mark_alert_read(alert_id: Identifier, user: Writer, repo: Store):
    updated = await AlertStore(repo.database).mark_read(alert_id, user, utc_now())
    if updated is None:
        raise ApiError(404, "ALERT_NOT_FOUND", "Alert was not found")
    return Response(data=updated.model_dump(mode="json"))


@router.post("/alerts/read-all", response_model=Response[dict])
async def mark_all_alerts_read(
    user: Writer,
    repo: Store,
    application_id: Identifier | None = None,
):
    if application_id is not None and await repo.application(application_id) is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application was not found")
    count = await AlertStore(repo.database).mark_all_read(user, utc_now(), application_id=application_id)
    return Response(data={"marked_read": count, "application_id": application_id})


@router.get("/reports/export")
async def export_report(
    _: SignedIn,
    repo: Store,
    config: Config,
    request: Request,
    report_type: ReportType,
    format: ExportFormat = "json",
    application_id: Identifier | None = None,
    incident_id: Identifier | None = None,
    status: Annotated[str | None, Query(max_length=40)] = None,
    days: Annotated[int | None, Query(ge=1, le=365)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
):
    if application_id is not None and await repo.application(application_id) is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application was not found")
    payload, columns, rows = await build_report_export(
        repo=repo,
        config=config,
        intelligence_client=request.app.state.intelligence,
        report_type=report_type,
        application_id=application_id,
        incident_id=incident_id,
        status=status,
        days=days,
        limit=limit,
    )
    if format == "csv":
        csv_body = rows_to_csv(columns, rows)
        filename = f"healops-{report_type}.csv"
        return HTTPResponse(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return Response(data=payload)
