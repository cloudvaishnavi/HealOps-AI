"""Recovery analytics computed strictly from persisted incidents, attempts, and telemetry."""

from datetime import datetime, timedelta
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from backend.app.authentication.security import utc_now

_TERMINAL_EXEC_FAILURES = {"FAILED", "TIMED_OUT", "EXPIRED", "CANCELLED", "REJECTED_BY_AGENT"}
_TERMINAL_VERIF_FAILURES = {"FAILED", "TIMED_OUT", "MANUAL_INTERVENTION_REQUIRED"}
_TERMINAL_FAILURE_OUTCOMES = {
    "EXECUTION_FAILED",
    "RECOVERY_VERIFICATION_FAILED",
    "VERIFICATION_TIMED_OUT",
    "MANUAL_INTERVENTION_REQUIRED",
}


def _strip_id(record: dict) -> dict:
    return {key: value for key, value in record.items() if key != "_id"}


def _attempt_duration_seconds(attempt: dict[str, Any]) -> float | None:
    raw = attempt.get("duration_seconds")
    if isinstance(raw, (int, float)) and raw >= 0:
        return float(raw)
    started = attempt.get("started_at")
    finished = attempt.get("finished_at")
    if isinstance(started, datetime) and isinstance(finished, datetime) and finished >= started:
        return (finished - started).total_seconds()
    return None


def _classify_attempt_outcome(attempt: dict[str, Any]) -> str:
    verif = attempt.get("verification_status")
    exec_status = attempt.get("execution_status")
    outcome = attempt.get("outcome")
    if verif == "VERIFIED" or outcome == "RECOVERY_VERIFIED":
        return "SUCCEEDED"
    if (
        exec_status in _TERMINAL_EXEC_FAILURES
        or verif in _TERMINAL_VERIF_FAILURES
        or outcome in _TERMINAL_FAILURE_OUTCOMES
    ):
        return "FAILED"
    return "PENDING"


async def _known_failure_onset(
    database: AsyncDatabase, incident: dict[str, Any], max_pre_window: timedelta = timedelta(hours=1)
) -> datetime | None:
    explicit = incident.get("failure_onset_at")
    created_at = incident.get("created_at")
    if not isinstance(created_at, datetime):
        return None
    if isinstance(explicit, datetime) and explicit <= created_at:
        return explicit

    event_ids = list(
        dict.fromkeys(
            (incident.get("latest_evidence_ids") or [])
            + ((incident.get("analysis_inputs") or {}).get("telemetry_event_ids") or [])
        )
    )
    unhealthy_times: list[datetime] = []
    if event_ids:
        rows = (
            await database.telemetry.find(
                {
                    "application_id": incident["application_id"],
                    "event_id": {"$in": event_ids},
                }
            )
            .limit(200)
            .to_list(length=200)
        )
        for row in rows:
            obs = row.get("observed_at")
            if not isinstance(obs, datetime) or obs > created_at:
                continue
            if created_at - obs > max_pre_window:
                continue
            is_unhealthy_probe = row.get("kind") == "probe" and row.get("result") != "HEALTHY"
            is_failure_log = row.get("kind") == "log" and row.get("severity") in {"ERROR", "CRITICAL"}
            if is_unhealthy_probe or is_failure_log:
                unhealthy_times.append(obs)
    return min(unhealthy_times) if unhealthy_times else None


async def build_recovery_analytics(
    database: AsyncDatabase,
    *,
    application_id: str | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    """Compute operational recovery analytics with documented denominators and zero fabricated values."""
    now = utc_now()
    since = now - timedelta(days=days) if days is not None else None

    inc_filter: dict[str, Any] = {}
    att_filter: dict[str, Any] = {}
    if application_id:
        inc_filter["application_id"] = application_id
        att_filter["application_id"] = application_id
    if since is not None:
        inc_filter["created_at"] = {"$gte": since}
        att_filter["created_at"] = {"$gte": since}

    incidents = [
        _strip_id(row)
        async for row in database.incidents.find(inc_filter).sort("created_at", 1).limit(5000)
    ]
    attempts = [
        _strip_id(row)
        async for row in database.recovery_attempts.find(att_filter).sort("created_at", 1).limit(5000)
    ]

    total_detected_incidents = len(incidents)
    open_incidents = sum(1 for item in incidents if item.get("status") == "OPEN")
    resolved_incidents = sum(1 for item in incidents if item.get("status") == "RESOLVED")
    abstention_count = sum(1 for item in incidents if item.get("analysis_status") in {"ABSTAIN", "ABSTAINED"})

    mttd_values: list[float] = []
    mttr_values: list[float] = []
    trend_buckets: dict[str, dict[str, int]] = {}

    for inc in incidents:
        created_at = inc.get("created_at")
        if isinstance(created_at, datetime):
            day_key = created_at.date().isoformat()
            bucket = trend_buckets.setdefault(
                day_key, {"date": day_key, "detected": 0, "resolved": 0, "abstained": 0, "open": 0}
            )
            bucket["detected"] += 1
            if inc.get("status") == "RESOLVED":
                bucket["resolved"] += 1
            else:
                bucket["open"] += 1
            if inc.get("analysis_status") in {"ABSTAIN", "ABSTAINED"}:
                bucket["abstained"] += 1

        resolved_at = inc.get("resolved_at")
        if inc.get("status") == "RESOLVED" and isinstance(created_at, datetime) and isinstance(resolved_at, datetime):
            if resolved_at >= created_at:
                mttr_values.append((resolved_at - created_at).total_seconds())

        onset = await _known_failure_onset(database, inc)
        if onset is not None and isinstance(created_at, datetime) and created_at >= onset:
            mttd_values.append((created_at - onset).total_seconds())

    automatic_recovery_count = sum(1 for a in attempts if a.get("trigger_mode") == "AUTOMATIC")
    manual_recovery_count = sum(1 for a in attempts if a.get("trigger_mode") == "MANUAL")
    rollback_recovery_count = sum(1 for a in attempts if a.get("trigger_mode") == "ROLLBACK")

    success_count = 0
    failure_count = 0
    pending_count = 0
    durations: list[float] = []
    action_dist: dict[str, dict[str, Any]] = {}

    for att in attempts:
        action = str(att.get("action") or "UNKNOWN")
        entry = action_dist.setdefault(
            action,
            {"action": action, "total": 0, "automatic": 0, "manual": 0, "rollback": 0, "succeeded": 0, "failed": 0, "pending": 0},
        )
        entry["total"] += 1
        mode = att.get("trigger_mode")
        if mode == "AUTOMATIC":
            entry["automatic"] += 1
        elif mode == "MANUAL":
            entry["manual"] += 1
        elif mode == "ROLLBACK":
            entry["rollback"] += 1

        outcome_class = _classify_attempt_outcome(att)
        if outcome_class == "SUCCEEDED":
            success_count += 1
            entry["succeeded"] += 1
        elif outcome_class == "FAILED":
            failure_count += 1
            entry["failed"] += 1
        else:
            pending_count += 1
            entry["pending"] += 1

        dur = _attempt_duration_seconds(att)
        if dur is not None:
            durations.append(dur)

    completed_attempts = success_count + failure_count
    recovery_success_rate = round(success_count / completed_attempts, 4) if completed_attempts > 0 else None
    mttd_seconds = round(sum(mttd_values) / len(mttd_values), 3) if mttd_values else None
    mttr_seconds = round(sum(mttr_values) / len(mttr_values), 3) if mttr_values else None
    average_recovery_duration_seconds = round(sum(durations) / len(durations), 3) if durations else None

    return {
        "generated_at": now.isoformat(),
        "scope": {"application_id": application_id, "days": days},
        "total_detected_incidents": total_detected_incidents,
        "open_incidents": open_incidents,
        "resolved_incidents": resolved_incidents,
        "automatic_recovery_count": automatic_recovery_count,
        "manual_recovery_count": manual_recovery_count,
        "rollback_recovery_count": rollback_recovery_count,
        "total_recovery_attempts": len(attempts),
        "recovery_success_count": success_count,
        "recovery_failure_count": failure_count,
        "recovery_pending_count": pending_count,
        "completed_recovery_attempts": completed_attempts,
        "recovery_success_rate": recovery_success_rate,
        "mttd_seconds": mttd_seconds,
        "mttd_sample_count": len(mttd_values),
        "mttr_seconds": mttr_seconds,
        "mttr_sample_count": len(mttr_values),
        "average_recovery_duration_seconds": average_recovery_duration_seconds,
        "duration_sample_count": len(durations),
        "abstention_count": abstention_count,
        "incident_trends": [trend_buckets[key] for key in sorted(trend_buckets)],
        "recovery_action_distribution": sorted(
            action_dist.values(), key=lambda row: (-row["total"], row["action"])
        ),
        "definitions": {
            "recovery_success_rate": "recovery_success_count / (recovery_success_count + recovery_failure_count); null when completed_recovery_attempts == 0.",
            "recovery_success_count": "Recovery attempts with verification_status == VERIFIED or outcome == RECOVERY_VERIFIED.",
            "recovery_failure_count": "Recovery attempts with terminal execution failure or failed/timed-out/escalated verification.",
            "mttd_seconds": "Mean of (incident.created_at - earliest linked unhealthy probe/log observed_at) over incidents with known pre-detection failure onset; null when mttd_sample_count == 0.",
            "mttr_seconds": "Mean of (incident.resolved_at - incident.created_at) over RESOLVED incidents; null when mttr_sample_count == 0.",
            "average_recovery_duration_seconds": "Mean execution duration_seconds across attempts with measured execution start and finish timestamps; null when duration_sample_count == 0.",
            "abstention_count": "Detected incidents whose intelligence analysis_status is ABSTAIN or ABSTAINED.",
        },
    }
