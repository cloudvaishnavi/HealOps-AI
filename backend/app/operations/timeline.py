"""Chronological unified incident timeline built from persisted incident, telemetry, and recovery records."""

from datetime import datetime
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

_STAGE_PRIORITY = {
    "MONITORING_EVIDENCE": 10,
    "INCIDENT_DETECTED": 20,
    "INTELLIGENCE_ANALYSIS": 30,
    "ROOT_CAUSE_DIAGNOSIS": 40,
    "RECOVERY_RECOMMENDATION": 50,
    "POLICY_DECISION": 60,
    "HUMAN_APPROVAL": 70,
    "AGENT_EXECUTION": 80,
    "RECOVERY_VERIFICATION": 90,
    "INCIDENT_RESOLVED": 100,
}


def _strip_id(record: dict) -> dict:
    return {key: value for key, value in record.items() if key != "_id"}


def _iso(value: datetime | str | None) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        return value
    return None


def _sort_key(item: dict[str, Any]) -> tuple[str, int, str]:
    return (
        item.get("timestamp") or "",
        _STAGE_PRIORITY.get(item.get("stage", ""), 999),
        item.get("event_id") or "",
    )


def _audit_stage(event_type: str) -> str:
    if event_type in {"POLICY_AUTHORIZED", "POLICY_APPROVAL_REQUIRED", "POLICY_DENIED", "POLICY_UNSUPPORTED", "RECOVERY_AUTHORIZED", "MANUAL_RECOVERY_DENIED"}:
        return "POLICY_DECISION"
    if event_type.startswith("APPROVAL_"):
        return "HUMAN_APPROVAL"
    if event_type.startswith("VERIFICATION_"):
        return "RECOVERY_VERIFICATION"
    if event_type == "INCIDENT_RESOLVED":
        return "INCIDENT_RESOLVED"
    return "AGENT_EXECUTION"


def _sanitize_telemetry_details(row: dict[str, Any]) -> dict[str, Any]:
    kind = row.get("kind")
    details: dict[str, Any] = {"kind": kind, "service": row.get("service")}
    if kind == "probe":
        details |= {
            "probe": row.get("probe"),
            "category": row.get("category"),
            "result": row.get("result"),
            "status_code": row.get("status_code"),
            "latency_ms": row.get("latency_ms"),
        }
    elif kind == "log":
        details |= {"severity": row.get("severity"), "message": row.get("message")}
    elif kind == "host":
        details |= {
            "cpu_percent": row.get("cpu_percent"),
            "memory_percent": row.get("memory_percent"),
            "disk_percent": row.get("disk_percent"),
        }
    elif kind == "process":
        details |= {"cpu_percent": row.get("cpu_percent"), "memory_rss_bytes": row.get("memory_rss_bytes")}
    elif kind == "application":
        details["values"] = row.get("values")
    return details


async def build_incident_timeline(database: AsyncDatabase, incident_id: str) -> dict[str, Any] | None:
    """Assemble an ordered, deduplicated incident lifecycle timeline from persisted records."""
    raw_incident = await database.incidents.find_one({"incident_id": incident_id})
    if raw_incident is None:
        return None
    inc = _strip_id(raw_incident)
    entries: list[dict[str, Any]] = []

    created_at = inc.get("created_at")
    if created_at is not None:
        entries.append(
            {
                "event_id": f"incident-detected:{incident_id}",
                "stage": "INCIDENT_DETECTED",
                "timestamp": _iso(created_at),
                "actor_type": "SYSTEM",
                "actor_id": "diagnosis-worker",
                "outcome": inc.get("status"),
                "summary": f"Incident opened on triggers {', '.join(inc.get('triggers') or []) or 'UNKNOWN'}.",
                "details": {
                    "triggers": list(inc.get("triggers") or []),
                    "severity_rank": inc.get("severity_rank"),
                    "service_id": inc.get("service_id"),
                    "service_label": inc.get("service_label"),
                },
            }
        )

    evidence_ids = list(
        dict.fromkeys(
            (inc.get("latest_evidence_ids") or [])
            + ((inc.get("analysis_inputs") or {}).get("telemetry_event_ids") or [])
        )
    )
    if evidence_ids:
        cursor = (
            database.telemetry.find(
                {"application_id": inc["application_id"], "event_id": {"$in": evidence_ids}}
            )
            .sort("observed_at", 1)
            .limit(100)
        )
        async for row in cursor:
            cleaned = _strip_id(row)
            obs_ts = _iso(cleaned.get("observed_at"))
            if not obs_ts:
                continue
            entries.append(
                {
                    "event_id": f"evidence:{cleaned['event_id']}",
                    "stage": "MONITORING_EVIDENCE",
                    "timestamp": obs_ts,
                    "actor_type": "AGENT",
                    "actor_id": cleaned.get("agent_id") or inc.get("agent_id") or "agent",
                    "outcome": cleaned.get("result") or cleaned.get("severity") or "OBSERVED",
                    "summary": f"Telemetry {cleaned.get('kind')} observation recorded.",
                    "details": _sanitize_telemetry_details(cleaned),
                }
            )

    analyzed_at = inc.get("analyzed_at")
    analysis = inc.get("analysis") or {}
    analysis_status = inc.get("analysis_status")
    if analyzed_at is not None or analysis_status is not None:
        ts = _iso(analyzed_at or inc.get("updated_at") or created_at)
        entries.append(
            {
                "event_id": f"intelligence-analysis:{incident_id}",
                "stage": "INTELLIGENCE_ANALYSIS",
                "timestamp": ts,
                "actor_type": "INTELLIGENCE",
                "actor_id": "unified-intelligence",
                "outcome": analysis_status,
                "summary": f"Intelligence analysis completed with status {analysis_status or 'UNKNOWN'}.",
                "details": {
                    "analysis_status": analysis_status,
                    "mode": analysis.get("mode"),
                    "failure_category": analysis.get("failure_category"),
                    "recovery_authorized": False,
                    "execution_performed": False,
                },
            }
        )
        rca = analysis.get("root_cause_analysis")
        if isinstance(rca, dict):
            entries.append(
                {
                    "event_id": f"root-cause:{incident_id}",
                    "stage": "ROOT_CAUSE_DIAGNOSIS",
                    "timestamp": ts,
                    "actor_type": "INTELLIGENCE",
                    "actor_id": rca.get("model_id") or "healops_model_4",
                    "outcome": rca.get("status"),
                    "summary": f"Root cause analysis: {rca.get('status', 'UNKNOWN')}.",
                    "details": rca,
                }
            )
        rec = analysis.get("recovery_recommendation")
        if isinstance(rec, dict):
            entries.append(
                {
                    "event_id": f"recovery-recommendation:{incident_id}",
                    "stage": "RECOVERY_RECOMMENDATION",
                    "timestamp": ts,
                    "actor_type": "INTELLIGENCE",
                    "actor_id": rec.get("model_id") or "healops_model_5",
                    "outcome": rec.get("status"),
                    "summary": f"Recovery recommendation: {rec.get('recommended_action') or rec.get('status', 'NONE')}.",
                    "details": {
                        "recovery_recommendation": rec,
                        "uncertainty_assessment": analysis.get("uncertainty_assessment"),
                    },
                }
            )

    seen_audit_ids: set[str] = set()
    recorded_stages: set[tuple[str, str]] = set()
    audit_cursor = (
        database.audit_events.find({"incident_id": incident_id})
        .sort([("occurred_at", 1), ("event_id", 1)])
        .limit(500)
    )
    async for raw_audit in audit_cursor:
        audit = _strip_id(raw_audit)
        if audit["event_id"] in seen_audit_ids:
            continue
        seen_audit_ids.add(audit["event_id"])
        stage = _audit_stage(audit["event_type"])
        entries.append(
            {
                "event_id": f"audit:{audit['event_id']}",
                "stage": stage,
                "timestamp": _iso(audit.get("occurred_at")),
                "actor_type": audit.get("actor_type"),
                "actor_id": audit.get("actor_id"),
                "outcome": audit.get("outcome"),
                "summary": f"{audit['event_type']}: {audit.get('reason')}",
                "details": {
                    "event_type": audit.get("event_type"),
                    "action": audit.get("action"),
                    "job_id": audit.get("job_id"),
                    "attempt_id": audit.get("attempt_id"),
                    "approval_id": audit.get("approval_id"),
                    **(audit.get("details") or {}),
                },
            }
        )
        for ref_key in ("approval_id", "job_id", "attempt_id"):
            if audit.get(ref_key):
                recorded_stages.add((audit["event_type"], audit[ref_key]))

    # Supplement with state tables if specific lifecycle timestamps do not yet have audit records.
    approvals_cursor = database.approvals.find({"incident_id": incident_id}).sort("requested_at", 1).limit(50)
    async for raw_app in approvals_cursor:
        app = _strip_id(raw_app)
        if ("APPROVAL_REQUESTED", app["approval_id"]) not in recorded_stages:
            entries.append(
                {
                    "event_id": f"approval-req:{app['approval_id']}",
                    "stage": "HUMAN_APPROVAL",
                    "timestamp": _iso(app.get("requested_at")),
                    "actor_type": "SYSTEM" if app.get("requested_by") == "system" else "USER",
                    "actor_id": app.get("requested_by"),
                    "outcome": app.get("status"),
                    "summary": f"Human approval requested for {app.get('action')}.",
                    "details": {"approval_id": app["approval_id"], "action": app.get("action"), "status": app.get("status")},
                }
            )
        if app.get("decided_at") and (f"APPROVAL_{app.get('status')}", app["approval_id"]) not in recorded_stages and (
            app.get("status") != "APPROVED" or ("APPROVAL_GRANTED", app["approval_id"]) not in recorded_stages
        ):
            entries.append(
                {
                    "event_id": f"approval-dec:{app['approval_id']}",
                    "stage": "HUMAN_APPROVAL",
                    "timestamp": _iso(app.get("decided_at")),
                    "actor_type": "USER" if app.get("decided_by") else "SYSTEM",
                    "actor_id": app.get("decided_by") or "recovery-engine",
                    "outcome": app.get("status"),
                    "summary": f"Approval {app.get('status')}: {app.get('decision_reason') or 'No reason recorded'}.",
                    "details": {
                        "approval_id": app["approval_id"],
                        "decided_by": app.get("decided_by"),
                        "decided_by_username": app.get("decided_by_username"),
                    },
                }
            )

    attempts_cursor = database.recovery_attempts.find({"incident_id": incident_id}).sort("created_at", 1).limit(50)
    async for raw_att in attempts_cursor:
        att = _strip_id(raw_att)
        if att.get("finished_at") and ("JOB_COMPLETED", att["job_id"]) not in recorded_stages and (
            "INCIDENT_ESCALATED", att["job_id"]
        ) not in recorded_stages:
            entries.append(
                {
                    "event_id": f"attempt:{att['attempt_id']}",
                    "stage": "AGENT_EXECUTION",
                    "timestamp": _iso(att.get("finished_at") or att.get("updated_at")),
                    "actor_type": att.get("executor"),
                    "actor_id": att.get("agent_id") or "recovery-engine",
                    "outcome": att.get("execution_status"),
                    "summary": f"{att.get('action')} finished with status {att.get('execution_status')}.",
                    "details": {
                        "attempt_id": att["attempt_id"],
                        "job_id": att["job_id"],
                        "action": att.get("action"),
                        "duration_seconds": att.get("duration_seconds"),
                        "error_code": att.get("error_code"),
                    },
                }
            )

    verif_cursor = database.recovery_verifications.find({"incident_id": incident_id}).sort("started_at", 1).limit(50)
    async for raw_ver in verif_cursor:
        ver = _strip_id(raw_ver)
        ver_ts = ver.get("verified_at") or ver.get("completed_at") or ver.get("updated_at") or ver.get("started_at")
        entries.append(
            {
                "event_id": f"verification:{ver['verification_id']}",
                "stage": "RECOVERY_VERIFICATION",
                "timestamp": _iso(ver_ts),
                "actor_type": "SYSTEM",
                "actor_id": "recovery-verifier",
                "outcome": ver.get("status"),
                "summary": (
                    f"Verification {ver.get('status')} "
                    f"({ver.get('observed_consecutive_healthy', 0)}/{ver.get('required_consecutive_healthy', 0)} healthy observations): "
                    f"{ver.get('reason') or ''}".strip()
                ),
                "details": {
                    "verification_id": ver["verification_id"],
                    "attempt_id": ver.get("attempt_id"),
                    "status": ver.get("status"),
                    "observed_consecutive_healthy": ver.get("observed_consecutive_healthy"),
                    "required_consecutive_healthy": ver.get("required_consecutive_healthy"),
                    "reason": ver.get("reason"),
                },
            }
        )

    if inc.get("status") == "RESOLVED" and inc.get("resolved_at") is not None:
        entries.append(
            {
                "event_id": f"incident-resolved:{incident_id}",
                "stage": "INCIDENT_RESOLVED",
                "timestamp": _iso(inc["resolved_at"]),
                "actor_type": "SYSTEM",
                "actor_id": "recovery-verifier" if inc.get("resolved_by_verification_id") else "diagnosis-worker",
                "outcome": "RESOLVED",
                "summary": "Incident marked RESOLVED after verification or healthy recovery.",
                "details": {
                    "resolved_by_attempt_id": inc.get("resolved_by_attempt_id"),
                    "resolved_by_verification_id": inc.get("resolved_by_verification_id"),
                },
            }
        )

    entries.sort(key=_sort_key)
    return {
        "incident_id": incident_id,
        "application_id": inc["application_id"],
        "service_id": inc.get("service_id"),
        "service_label": inc.get("service_label"),
        "status": inc.get("status"),
        "analysis_status": analysis_status,
        "policy_status": inc.get("policy_status"),
        "created_at": _iso(created_at),
        "resolved_at": _iso(inc.get("resolved_at")),
        "event_count": len(entries),
        "events": entries,
    }
