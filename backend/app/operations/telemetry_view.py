"""Read-only telemetry and log assembly for dashboard inspection without fabricating unmeasured points."""

from datetime import datetime
from typing import Any

from backend.app.agents.status import agent_view
from backend.app.core.config import Settings
from backend.app.intelligence.telemetry import FRESH_SECONDS, assemble, interval_counters
from backend.app.repositories.mongo import Repository
from backend.app.schemas.applications import ApplicationDocument, MonitoringMode


def _strip_id(record: dict) -> dict:
    return {key: value for key, value in record.items() if key != "_id"}


def _raw_sample_point(
    app: ApplicationDocument,
    sample,
    rows_for_window: list[dict[str, Any]],
    prev_app_row: dict[str, Any] | None,
) -> dict[str, Any]:
    metrics = sample.metrics
    probe = sample.probe
    host_row = next((r for r in reversed(rows_for_window) if r.get("kind") == "host" and r.get("observed_at") <= sample.at), None)
    proc_row = next((r for r in reversed(rows_for_window) if r.get("kind") == "process" and r.get("observed_at") <= sample.at), None)
    app_row = next((r for r in rows_for_window if r.get("kind") == "application" and r.get("observed_at") >= sample.at), None)

    cpu_pct = metrics["cpu_percent"] if metrics else (host_row.get("cpu_percent") if host_row else None)
    mem_pct = metrics["memory_percent"] if metrics else (host_row.get("memory_percent") if host_row else None)
    disk_pct = metrics["disk_percent"] if metrics else (host_row.get("disk_percent") if host_row else None)
    proc_cpu = metrics["process_cpu_percent"] if metrics else (proc_row.get("cpu_percent") if proc_row else None)
    proc_mem_mb = (
        metrics["process_memory_mb"]
        if metrics
        else (
            proc_row["memory_rss_bytes"] / (1024 * 1024)
            if proc_row and isinstance(proc_row.get("memory_rss_bytes"), (int, float))
            else None
        )
    )
    rps = metrics["requests_per_second"] if metrics else None
    err_rate = metrics["error_rate"] if metrics else None
    if rps is None and prev_app_row is not None and app_row is not None:
        rates = interval_counters(prev_app_row, app_row)
        if rates is not None:
            rps, err_rate = rates

    return {
        "observed_at": sample.at.isoformat(),
        "healthy": sample.healthy,
        "health_result": probe.get("result"),
        "http_status": probe.get("status_code"),
        "latency_ms": probe.get("latency_ms"),
        "process_status": proc_row.get("status") if proc_row else None,
        "cpu_percent": cpu_pct,
        "memory_percent": mem_pct,
        "disk_percent": disk_pct,
        "process_cpu_percent": proc_cpu,
        "process_memory_mb": round(proc_mem_mb, 3) if isinstance(proc_mem_mb, (int, float)) else None,
        "requests_per_second": round(rps, 4) if isinstance(rps, (int, float)) else None,
        "error_rate": round(err_rate, 6) if isinstance(err_rate, (int, float)) else None,
    }


async def build_application_telemetry(
    repo: Repository,
    config: Settings,
    app: ApplicationDocument,
    now: datetime,
    *,
    limit: int = 50,
) -> dict[str, Any]:
    """Return actual measured telemetry samples, agent heartbeat, logs, and freshness status."""
    db = repo.database
    agent_doc = await repo.agent(app.agent_id) if app.agent_id else None
    agent_summary = None
    if agent_doc is not None:
        view = agent_view(agent_doc, config.heartbeat_timeout_seconds)
        agent_summary = {
            "agent_id": view.agent_id,
            "name": view.name,
            "status": view.status,
            "last_heartbeat_at": view.last_heartbeat_at.isoformat() if view.last_heartbeat_at else None,
            "revoked_at": view.revoked_at.isoformat() if view.revoked_at else None,
            "agent_version": view.metadata.agent_version if view.metadata else None,
        }

    fresh_window = max(FRESH_SECONDS, app.monitoring_interval_seconds * 3)
    if app.monitoring_mode != MonitoringMode.MANAGED or not app.agent_id:
        return {
            "application_id": app.application_id,
            "name": app.name,
            "monitoring_mode": app.monitoring_mode.value,
            "agent": agent_summary,
            "fresh_window_seconds": fresh_window,
            "fresh": False,
            "stale": False,
            "latest_observed_at": None,
            "latest": None,
            "samples": [],
            "logs": [],
            "intelligence": None,
        }

    raw_limit = max(limit * 8, 400)
    rows = [
        _strip_id(row)
        async for row in db.telemetry.find({"application_id": app.application_id, "agent_id": app.agent_id})
        .sort("observed_at", -1)
        .limit(raw_limit)
    ]
    rows.reverse()

    evidence = assemble(app, rows)
    points: list[dict[str, Any]] = []
    latest_observed_at = None
    fresh = False
    stale = False
    logs: list[dict[str, Any]] = []
    intel_info = None

    if evidence is not None and evidence.samples:
        app_rows = [r for r in rows if r.get("kind") == "application" and r.get("service") == evidence.service_label]
        scoped_non_log = [r for r in rows if r.get("kind") != "log" and r.get("service") == evidence.service_label]
        selected_samples = evidence.samples[-limit:]
        for sample in selected_samples:
            window_rows = [
                r for r in scoped_non_log
                if abs((r["observed_at"] - sample.at).total_seconds()) <= 2.5
            ]
            curr_app = next((r for r in app_rows if abs((r["observed_at"] - sample.at).total_seconds()) <= 2.5), None)
            prev_app = None
            if curr_app is not None:
                idx = app_rows.index(curr_app)
                if idx > 0:
                    prev_app = app_rows[idx - 1]
            points.append(_raw_sample_point(app, sample, window_rows, prev_app))

        latest_dt = evidence.latest.at
        latest_observed_at = latest_dt.isoformat()
        age = (now - latest_dt).total_seconds()
        fresh = 0 <= age <= fresh_window
        stale = not fresh

        logs = [
            {
                "event_id": item.get("event_id"),
                "observed_at": item["observed_at"].isoformat() if isinstance(item.get("observed_at"), datetime) else item.get("observed_at"),
                "severity": item.get("severity"),
                "service": item.get("service"),
                "message": item.get("message"),
                "source": item.get("source"),
            }
            for item in evidence.logs[-50:]
        ]

        state = await db.diagnosis_state.find_one({"_id": evidence.service_id})
        intel_info = {
            "service_id": evidence.service_id,
            "service_label": evidence.service_label,
            "calibration": (state or {}).get("calibration") or {"status": "CALIBRATION_REQUIRED"},
            "anomaly_status": (state or {}).get("anomaly_status") if (fresh and evidence.latest.metrics is not None) else None,
            "anomaly_evaluation": (state or {}).get("anomaly_evaluation"),
            "forecast_ready": bool(fresh and evidence.history()),
        }

    return {
        "application_id": app.application_id,
        "name": app.name,
        "monitoring_mode": app.monitoring_mode.value,
        "agent": agent_summary,
        "fresh_window_seconds": fresh_window,
        "fresh": fresh,
        "stale": stale,
        "latest_observed_at": latest_observed_at,
        "latest": points[-1] if points else None,
        "samples": points,
        "logs": list(reversed(logs)),
        "intelligence": intel_info,
    }
