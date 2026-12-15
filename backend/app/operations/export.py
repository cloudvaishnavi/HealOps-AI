"""Safe JSON and CSV report generation excluding secrets and sensitive credentials."""

import csv
from datetime import datetime
import io
import json
from typing import Any, Literal

from backend.app.authentication.security import utc_now
from backend.app.core.config import Settings
from backend.app.operations.analytics import build_recovery_analytics
from backend.app.operations.dashboard import build_dashboard_summary
from backend.app.repositories.mongo import Repository

ReportType = Literal["application_health", "incidents", "recovery_history", "recovery_analytics"]
ExportFormat = Literal["json", "csv"]

_SENSITIVE_KEYS = {
    "_id",
    "password_hash",
    "credential_digest",
    "enrollment_digest",
    "access_token",
    "enrollment_token",
    "jwt_secret",
    "mongodb_uri",
    "api_key",
}


def sanitize_export_value(value: Any) -> Any:
    """Recursively strip secret fields and convert datetimes to UTC ISO strings."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {
            key: sanitize_export_value(val)
            for key, val in value.items()
            if key not in _SENSITIVE_KEYS and not key.endswith("_secret") and not key.endswith("_digest")
        }
    if isinstance(value, list):
        return [sanitize_export_value(item) for item in value]
    return value


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        text = json.dumps(sanitize_export_value(value), sort_keys=True)
    else:
        text = str(value)
    # Neutralize CSV formula triggers for untrusted text fields.
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def rows_to_csv(columns: list[str], rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_csv_cell(row.get(col)) for col in columns])
    return buf.getvalue()


async def build_report_export(
    *,
    repo: Repository,
    config: Settings,
    intelligence_client,
    report_type: ReportType,
    application_id: str | None = None,
    incident_id: str | None = None,
    status: str | None = None,
    days: int | None = None,
    limit: int = 200,
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    """Generate a sanitized report payload alongside flattened columns/rows for CSV export."""
    db = repo.database
    now = utc_now()
    filters = {
        "application_id": application_id,
        "incident_id": incident_id,
        "status": status,
        "days": days,
        "limit": limit,
    }

    if report_type == "application_health":
        summary = await build_dashboard_summary(repo, config, intelligence_client, application_id=application_id)
        rows = [sanitize_export_value(item) for item in summary["applications"][:limit]]
        cols = [
            "application_id",
            "name",
            "monitoring_mode",
            "technology",
            "health_status",
            "agent_id",
            "agent_status",
            "last_observed_at",
            "active_incident_id",
            "active_incident_status",
            "active_recovery_job_id",
            "calibration_status",
            "anomaly_status",
            "forecast_status",
        ]
        payload = {"report_type": report_type, "generated_at": now.isoformat(), "filters": filters, "summary": summary, "rows": rows}
        return payload, cols, rows

    if report_type == "incidents":
        query: dict[str, Any] = {}
        if application_id:
            query["application_id"] = application_id
        if incident_id:
            query["incident_id"] = incident_id
        if status:
            query["status"] = status
        raw_incidents = [
            sanitize_export_value(row)
            async for row in db.incidents.find(query).sort([("created_at", -1), ("incident_id", -1)]).limit(limit)
        ]
        rows = []
        for row in raw_incidents:
            sev = {1: "MEDIUM", 2: "HIGH", 3: "CRITICAL"}.get(row.get("severity_rank"), "UNKNOWN")
            analysis = row.get("analysis") or {}
            rows.append(
                {
                    "incident_id": row.get("incident_id"),
                    "application_id": row.get("application_id"),
                    "service_id": row.get("service_id"),
                    "service_label": row.get("service_label"),
                    "status": row.get("status"),
                    "severity": sev,
                    "triggers": row.get("triggers"),
                    "analysis_status": row.get("analysis_status"),
                    "failure_category": analysis.get("failure_category") if isinstance(analysis, dict) else None,
                    "recommended_action": analysis.get("recommended_action") if isinstance(analysis, dict) else None,
                    "policy_status": row.get("policy_status"),
                    "created_at": row.get("created_at"),
                    "analyzed_at": row.get("analyzed_at"),
                    "resolved_at": row.get("resolved_at"),
                }
            )
        cols = [
            "incident_id",
            "application_id",
            "service_id",
            "service_label",
            "status",
            "severity",
            "triggers",
            "analysis_status",
            "failure_category",
            "recommended_action",
            "policy_status",
            "created_at",
            "analyzed_at",
            "resolved_at",
        ]
        payload = {"report_type": report_type, "generated_at": now.isoformat(), "filters": filters, "count": len(rows), "rows": rows}
        return payload, cols, rows

    if report_type == "recovery_history":
        query = {}
        if application_id:
            query["application_id"] = application_id
        if incident_id:
            query["incident_id"] = incident_id
        if status:
            query["execution_status"] = status
        raw_attempts = [
            sanitize_export_value(row)
            async for row in db.recovery_attempts.find(query).sort([("created_at", -1), ("attempt_id", -1)]).limit(limit)
        ]
        rows = [
            {
                "attempt_id": row.get("attempt_id"),
                "job_id": row.get("job_id"),
                "incident_id": row.get("incident_id"),
                "application_id": row.get("application_id"),
                "agent_id": row.get("agent_id"),
                "action": row.get("action"),
                "executor": row.get("executor"),
                "trigger_mode": row.get("trigger_mode"),
                "attempt_number": row.get("attempt_number"),
                "execution_status": row.get("execution_status"),
                "verification_status": row.get("verification_status"),
                "outcome": row.get("outcome"),
                "duration_seconds": row.get("duration_seconds"),
                "error_code": row.get("error_code"),
                "started_at": row.get("started_at"),
                "finished_at": row.get("finished_at"),
                "created_at": row.get("created_at"),
            }
            for row in raw_attempts
        ]
        cols = [
            "attempt_id",
            "job_id",
            "incident_id",
            "application_id",
            "agent_id",
            "action",
            "executor",
            "trigger_mode",
            "attempt_number",
            "execution_status",
            "verification_status",
            "outcome",
            "duration_seconds",
            "error_code",
            "started_at",
            "finished_at",
            "created_at",
        ]
        payload = {"report_type": report_type, "generated_at": now.isoformat(), "filters": filters, "count": len(rows), "rows": rows}
        return payload, cols, rows

    analytics = sanitize_export_value(
        await build_recovery_analytics(db, application_id=application_id, days=days)
    )
    cols = [
        "total_detected_incidents",
        "open_incidents",
        "resolved_incidents",
        "automatic_recovery_count",
        "manual_recovery_count",
        "rollback_recovery_count",
        "total_recovery_attempts",
        "recovery_success_count",
        "recovery_failure_count",
        "recovery_pending_count",
        "recovery_success_rate",
        "mttd_seconds",
        "mttd_sample_count",
        "mttr_seconds",
        "mttr_sample_count",
        "average_recovery_duration_seconds",
        "duration_sample_count",
        "abstention_count",
    ]
    rows = [{key: analytics.get(key) for key in cols}]
    payload = {"report_type": report_type, "generated_at": now.isoformat(), "filters": filters, "analytics": analytics}
    return payload, cols, rows
