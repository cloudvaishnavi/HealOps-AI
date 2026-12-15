"""Unified operational health dashboard built strictly from persisted records and live readiness."""

from datetime import datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from backend.app.agents.status import agent_view
from backend.app.authentication.security import utc_now
from backend.app.core.config import Settings
from backend.app.intelligence.client import IntelligenceRejected, IntelligenceUnavailable
from backend.app.intelligence.telemetry import FRESH_SECONDS, MIN_CALIBRATION, read_evidence
from backend.app.operations.alerts import AlertStore, clear_intelligence_unavailable_alert, record_intelligence_unavailable_alert
from backend.app.repositories.mongo import Repository
from backend.app.repositories.recovery import RecoveryStore
from backend.app.schemas.applications import ApplicationDocument, MonitoringMode
from backend.app.schemas.identity import AgentDocument
from backend.app.schemas.recovery import ACTIVE_JOB_STATUSES

_TERMINAL_EXEC_FAILURES = {"FAILED", "TIMED_OUT", "EXPIRED", "CANCELLED", "REJECTED_BY_AGENT"}
_TERMINAL_VERIF_FAILURES = {"FAILED", "TIMED_OUT", "MANUAL_INTERVENTION_REQUIRED"}


def _strip_id(record: dict | None) -> dict | None:
    if record is None:
        return None
    return {key: value for key, value in record.items() if key != "_id"}


def _derive_service_id(application_id: str, agent_id: str | None, service_label: str | None) -> str | None:
    if not agent_id or not service_label:
        return None
    return uuid5(NAMESPACE_URL, f"healops:{application_id}:{agent_id}:{service_label}").hex


async def check_intelligence_status(client, database, now: datetime) -> dict[str, Any]:
    """Probe the unified intelligence /ready endpoint safely without raising on unavailability."""
    if not client.configured:
        return {"status": "UNCONFIGURED", "configured": False, "loaded_components": None, "checked_at": now.isoformat()}
    try:
        result = await client.request("/ready")
    except IntelligenceUnavailable:
        await record_intelligence_unavailable_alert(database, now, reason="Intelligence /ready unreachable or failed")
        return {"status": "UNAVAILABLE", "configured": True, "loaded_components": None, "checked_at": now.isoformat()}
    except IntelligenceRejected:
        return {"status": "ABSTAINED", "configured": True, "loaded_components": None, "checked_at": now.isoformat()}

    loaded = result.get("loaded_models")
    if type(loaded) is not int or not 0 <= loaded <= 6:
        return {"status": "ABSTAINED", "configured": True, "loaded_components": None, "checked_at": now.isoformat()}
    is_ready = result.get("ready") is True and loaded == 6
    if is_ready:
        await clear_intelligence_unavailable_alert(database, now)
    return {
        "status": "READY" if is_ready else "UNAVAILABLE",
        "configured": True,
        "loaded_components": loaded,
        "checked_at": now.isoformat(),
    }


def _extract_risk_prediction(incident: dict[str, Any] | None, service_id: str | None) -> dict[str, Any] | None:
    if incident is None:
        return None
    analysis = incident.get("analysis") or {}
    if not isinstance(analysis, dict):
        return None
    svc_intel = analysis.get("service_intelligence")
    forecast = None
    if isinstance(svc_intel, dict):
        entry = svc_intel.get(service_id) if service_id else None
        if not isinstance(entry, dict) and len(svc_intel) == 1:
            entry = next(iter(svc_intel.values()))
        if isinstance(entry, dict) and isinstance(entry.get("3"), dict):
            forecast = entry["3"]
    if forecast is None and isinstance(analysis.get("failure_forecast"), dict):
        forecast = analysis["failure_forecast"]
    if not isinstance(forecast, dict):
        return None

    observed_at = incident.get("analyzed_at") or incident.get("updated_at") or incident.get("created_at")
    return {
        "incident_id": incident.get("incident_id"),
        "status": forecast.get("status"),
        "risk_level": forecast.get("risk_level"),
        "failure_probability": forecast.get("failure_probability"),
        "expected_failures": forecast.get("expected_failures"),
        "predicted_failures": forecast.get("predicted_failures"),
        "horizon_seconds": forecast.get("horizon_seconds"),
        "model_id": forecast.get("model_id", "healops_model_3"),
        "version": forecast.get("version"),
        "observed_at": observed_at.isoformat() if isinstance(observed_at, datetime) else observed_at,
    }


def _classify_app_health(
    *,
    app: ApplicationDocument,
    agent_status_str: str | None,
    latest_observed_at: datetime | None,
    latest_probe_healthy: bool | None,
    open_incident: dict[str, Any] | None,
    anomaly_status: str | None,
    has_active_job: bool,
    now: datetime,
) -> str:
    if app.monitoring_mode == MonitoringMode.EXTERNAL:
        if latest_observed_at is None:
            return "OFFLINE"
    elif agent_status_str != "ONLINE":
        return "OFFLINE"

    freshness_limit = max(FRESH_SECONDS, app.monitoring_interval_seconds * 3)
    if latest_observed_at is None or (now - latest_observed_at).total_seconds() > freshness_limit:
        return "OFFLINE"
    if (
        (open_incident and (open_incident.get("severity_rank") or 0) >= 2)
        or latest_probe_healthy is False
        or anomaly_status == "ANOMALY"
    ):
        return "UNHEALTHY"
    if open_incident is not None or anomaly_status == "WARNING" or has_active_job:
        return "DEGRADED"
    return "HEALTHY"


async def build_dashboard_summary(
    repo: Repository,
    config: Settings,
    intelligence_client,
    *,
    application_id: str | None = None,
) -> dict[str, Any]:
    """Aggregate application health, incidents, recovery jobs, agents, intelligence, and predictions."""
    now = utc_now()
    db = repo.database
    if application_id is not None:
        single = await repo.application(application_id)
        apps = [single] if single is not None else []
    else:
        apps = await repo.applications(None, 200)

    agent_ids = sorted({app.agent_id for app in apps if app.agent_id})
    agents_by_id: dict[str, tuple[AgentDocument, str]] = {}
    if application_id is None:
        agent_cursor = db.agents.find({}).limit(500)
    else:
        agent_cursor = db.agents.find({"agent_id": {"$in": agent_ids}}) if agent_ids else db.agents.find({"agent_id": "__none__"})
    async for raw_agent in agent_cursor:
        cleaned = _strip_id(raw_agent)
        if cleaned is None:
            continue
        agent = AgentDocument.model_validate(cleaned)
        view = agent_view(agent, config.heartbeat_timeout_seconds)
        agents_by_id[agent.agent_id] = (agent, view.status)

    inc_filter = {"application_id": application_id} if application_id else {}
    incidents = [_strip_id(row) async for row in db.incidents.find(inc_filter).sort("created_at", -1).limit(5000)]
    job_filter = {"application_id": application_id} if application_id else {}
    jobs = [_strip_id(row) async for row in db.recovery_jobs.find(job_filter).sort("created_at", -1).limit(2000)]
    attempts = [_strip_id(row) async for row in db.recovery_attempts.find(job_filter).limit(5000)]

    health_counts = {"healthy": 0, "degraded": 0, "unhealthy": 0, "offline": 0}
    cal_counts = {"calibrated": 0, "required": 0, "not_applicable": 0, "total": len(apps)}
    cal_details: list[dict[str, Any]] = []
    predictions: list[dict[str, Any]] = []
    app_cards: list[dict[str, Any]] = []

    for app in apps:
        app_incidents = [item for item in incidents if item["application_id"] == app.application_id]
        open_inc = next((item for item in app_incidents if item.get("status") == "OPEN"), None)
        latest_analyzed = next((item for item in app_incidents if item.get("analysis") is not None), None)
        app_active_job = next(
            (item for item in jobs if item["application_id"] == app.application_id and item.get("status") in ACTIVE_JOB_STATUSES),
            None,
        )

        agent_status_str = None
        if app.agent_id and app.agent_id in agents_by_id:
            agent_status_str = agents_by_id[app.agent_id][1]

        evidence = await read_evidence(db, app, now) if app.monitoring_mode == MonitoringMode.MANAGED else None
        service_id = evidence.service_id if evidence else (open_inc.get("service_id") if open_inc else None)
        latest_observed_at = evidence.latest.at if evidence else None
        latest_probe_healthy = evidence.latest.healthy if evidence else None

        if latest_observed_at is None:
            latest_probes = (
                await db.telemetry.find({"application_id": app.application_id, "kind": "probe"})
                .sort("observed_at", -1)
                .limit(1)
                .to_list(length=1)
            )
            if latest_probes:
                latest_observed_at = latest_probes[0].get("observed_at")
                latest_probe_healthy = latest_probes[0].get("result") == "HEALTHY"
                if service_id is None:
                    service_id = _derive_service_id(app.application_id, app.agent_id, latest_probes[0].get("service"))

        state = await db.diagnosis_state.find_one({"_id": service_id}) if service_id else None
        cal_doc = (state or {}).get("calibration")
        anomaly_status = (state or {}).get("anomaly_status") if (evidence and evidence.fresh(now) and evidence.latest.metrics is not None) else None

        if app.monitoring_mode != MonitoringMode.MANAGED:
            cal_status = "NOT_APPLICABLE"
            cal_counts["not_applicable"] += 1
        elif cal_doc and cal_doc.get("status") == "CALIBRATED":
            cal_status = "CALIBRATED"
            cal_counts["calibrated"] += 1
        else:
            cal_status = "CALIBRATION_REQUIRED"
            cal_counts["required"] += 1

        healthy_samples = len(evidence.calibration_rows()) if (evidence and evidence.fresh(now)) else 0
        cal_details.append(
            {
                "application_id": app.application_id,
                "name": app.name,
                "service_id": service_id,
                "status": cal_status,
                "healthy_samples_available": healthy_samples,
                "healthy_samples_required": MIN_CALIBRATION,
            }
        )

        health_status = _classify_app_health(
            app=app,
            agent_status_str=agent_status_str,
            latest_observed_at=latest_observed_at,
            latest_probe_healthy=latest_probe_healthy,
            open_incident=open_inc,
            anomaly_status=anomaly_status,
            has_active_job=app_active_job is not None,
            now=now,
        )
        health_counts[health_status.lower()] += 1

        risk_prediction = _extract_risk_prediction(latest_analyzed, service_id)
        predictions.append(
            {
                "application_id": app.application_id,
                "name": app.name,
                "service_id": service_id,
                "available": risk_prediction is not None,
                "status": "AVAILABLE" if risk_prediction is not None else "Not Available",
                "prediction": risk_prediction,
            }
        )

        forecast_ready = bool(evidence and evidence.fresh(now) and evidence.history())
        app_cards.append(
            {
                "application_id": app.application_id,
                "name": app.name,
                "monitoring_mode": app.monitoring_mode.value,
                "technology": app.technology,
                "base_url": str(app.base_url),
                "health_check_path": app.health_check_path,
                "monitoring_interval_seconds": app.monitoring_interval_seconds,
                "health_status": health_status,
                "agent_id": app.agent_id,
                "agent_status": agent_status_str,
                "last_observed_at": latest_observed_at.isoformat() if isinstance(latest_observed_at, datetime) else None,
                "active_incident_id": open_inc["incident_id"] if open_inc else None,
                "active_incident_status": open_inc["status"] if open_inc else None,
                "active_recovery_job_id": app_active_job["job_id"] if app_active_job else None,
                "active_recovery_job_status": app_active_job["status"] if app_active_job else None,
                "calibration_status": cal_status,
                "anomaly_status": anomaly_status or "Not Available",
                "forecast_status": "HISTORY_READY" if forecast_ready else "INSUFFICIENT_DATA",
                "latest_risk_prediction": risk_prediction,
            }
        )

    active_incidents = sum(1 for item in incidents if item.get("status") == "OPEN")
    resolved_incidents = sum(1 for item in incidents if item.get("status") == "RESOLVED")
    active_jobs = [item for item in jobs if item.get("status") in ACTIVE_JOB_STATUSES]

    succeeded_recoveries = sum(
        1 for att in attempts if att.get("verification_status") == "VERIFIED" or att.get("outcome") == "RECOVERY_VERIFIED"
    )
    failed_recoveries = sum(
        1
        for att in attempts
        if att.get("execution_status") in _TERMINAL_EXEC_FAILURES or att.get("verification_status") in _TERMINAL_VERIF_FAILURES
    )

    connected_agents = sum(1 for _, status in agents_by_id.values() if status == "ONLINE")
    offline_agents = len(agents_by_id) - connected_agents

    intelligence_status = await check_intelligence_status(intelligence_client, db, now)
    emergency_stop = await RecoveryStore(db).emergency_stop_status()
    alert_summary = await AlertStore(db).summary(application_id=application_id)

    return {
        "generated_at": now.isoformat(),
        "total_applications": len(apps),
        "applications_by_health": health_counts,
        "incidents": {
            "active": active_incidents,
            "resolved": resolved_incidents,
            "total": len(incidents),
        },
        "recovery_jobs": {
            "active": len(active_jobs),
            "queued": sum(1 for item in active_jobs if item.get("status") == "QUEUED"),
            "dispatched": sum(1 for item in active_jobs if item.get("status") in {"DISPATCHED", "ACKNOWLEDGED"}),
            "running": sum(1 for item in active_jobs if item.get("status") == "RUNNING"),
            "pending_approval": sum(1 for item in active_jobs if item.get("status") == "PENDING_APPROVAL"),
        },
        "recoveries": {
            "succeeded": succeeded_recoveries,
            "failed": failed_recoveries,
            "total": len(attempts),
        },
        "agents": {
            "connected": connected_agents,
            "offline": offline_agents,
            "total": len(agents_by_id),
        },
        "intelligence": intelligence_status,
        "calibration_readiness": cal_counts | {"applications": cal_details},
        "latest_risk_predictions": predictions,
        "alerts": alert_summary,
        "emergency_stop": emergency_stop,
        "applications": app_cards,
    }
