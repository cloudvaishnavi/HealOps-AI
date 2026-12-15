"""Post-action health verification based on fresh observations."""

from datetime import datetime, timedelta
from pymongo import ReturnDocument

from backend.app.intelligence.telemetry import FRESH_SECONDS, assemble
from backend.app.repositories.mongo import Repository
from backend.app.repositories.recovery import RecoveryStore
from backend.app.schemas.recovery import RecoveryVerificationDocument, VerificationCheckSample

FAILURE_VERIFICATION_THRESHOLD = 2
HEALTHY_PROCESS_STATES = {"running", "sleeping", "disk-sleep", "idle", "waiting", "waking"}


def is_sample_verified_healthy(sample, process_rows: list[dict]) -> tuple[bool, VerificationCheckSample]:
    probe = sample.probe
    probe_ok = sample.healthy
    matching_proc = None
    for row in reversed(process_rows):
        if 0 <= (sample.at - row["observed_at"]).total_seconds() <= 2.5:
            matching_proc = row
            break
    proc_status = matching_proc.get("status") if matching_proc else None
    proc_ok = matching_proc is None or (isinstance(proc_status, str) and proc_status in HEALTHY_PROCESS_STATES)
    error_rate = sample.metrics.get("error_rate") if sample.metrics else None
    metrics_ok = error_rate is None or (type(error_rate) in (int, float) and error_rate == 0)
    healthy = bool(probe_ok and proc_ok and metrics_ok)
    check = VerificationCheckSample(
        observed_at=sample.at,
        healthy=healthy,
        probe_status=probe.get("result", "UNKNOWN"),
        http_status=probe.get("status_code"),
        process_status=proc_status,
        error_rate=error_rate,
        telemetry_event_ids=list(sample.supporting_ids),
    )
    return healthy, check


def clears_model_anomaly(state, sample_checks, observed_after: datetime, now: datetime) -> bool:
    result = (state or {}).get("anomaly_evaluation")
    if not isinstance(result, dict) or result.get("model_id") != "healops_model_1":
        return False
    status = result.get("status")
    if status not in ("HEALTHY", "WARNING") or result.get("is_anomaly") is not False:
        return False
    if result.get("is_warning") is not (status == "WARNING") or state.get("anomaly_status") != status:
        return False
    observed = result.get("observed_at")
    if not isinstance(observed, datetime) or observed.utcoffset() is None:
        return False
    if observed <= observed_after or not 0 <= (now - observed).total_seconds() <= FRESH_SECONDS:
        return False
    return any(
        sample.at == observed
        and sample.probe["event_id"] == result.get("probe_event_id")
        and check.healthy
        and check.process_status in HEALTHY_PROCESS_STATES
        and type(check.error_rate) in (int, float) and check.error_rate == 0
        and any(probe.get("category") == "readiness" for probe in sample.checks)
        for sample, check in sample_checks
    )


async def evaluate_verification(
    repo: Repository,
    recovery_store: RecoveryStore,
    verification: RecoveryVerificationDocument,
    now: datetime,
) -> RecoveryVerificationDocument:
    if verification.status != "PENDING":
        return verification

    db = repo.database
    app = await repo.application(verification.application_id)
    if app is None:
        return await _finalize_verification(
            db,
            recovery_store,
            verification,
            status="FAILED",
            outcome="RECOVERY_VERIFICATION_FAILED",
            reason="Application registration no longer exists during verification",
            now=now,
        )

    rows = await db.telemetry.find({
        "application_id": app.application_id,
        "agent_id": app.agent_id,
        "observed_at": {"$gt": verification.observed_after - timedelta(seconds=30), "$lte": now},
    }).sort("observed_at", 1).limit(500).to_list(length=500)

    evidence = assemble(app, rows) if app.agent_id else None
    process_rows = [
        row for row in rows if evidence and row["kind"] == "process" and row["service"] == evidence.service_label
        and row["observed_at"] > verification.observed_after
    ]
    fresh_samples = [
        sample for sample in (evidence.samples if evidence and evidence.service_id == verification.service_id else [])
        if sample.at > verification.observed_after and 0 <= (now - sample.at).total_seconds() <= FRESH_SECONDS
    ]

    checks: list[VerificationCheckSample] = []
    consecutive_healthy = 0
    consecutive_failed = 0
    for sample in fresh_samples:
        ok, check = is_sample_verified_healthy(sample, process_rows)
        checks.append(check)
        if ok:
            consecutive_healthy += 1
            consecutive_failed = 0
        else:
            consecutive_failed += 1
            consecutive_healthy = 0

    if consecutive_healthy >= verification.required_consecutive_healthy:
        incident = await db.incidents.find_one({"incident_id": verification.incident_id})
        if incident and "MODEL_ANOMALY" in incident.get("triggers", []):
            state = await db.diagnosis_state.find_one({"_id": verification.service_id})
            required = verification.required_consecutive_healthy
            latest_frames = zip(fresh_samples[-required:], checks[-required:], strict=True)
            if not clears_model_anomaly(state, latest_frames, verification.observed_after, now):
                if now >= verification.timeout_at:
                    return await _finalize_verification(
                        db, recovery_store, verification,
                        status="TIMED_OUT",
                        outcome="VERIFICATION_TIMED_OUT",
                        reason="Health probes recovered but anomaly detection did not clear before timeout",
                        now=now, checks=checks, observed_healthy=consecutive_healthy,
                    )
                return await _update_progress(db, verification, consecutive_healthy, checks)

        return await _finalize_verification(
            db,
            recovery_store,
            verification,
            status="VERIFIED",
            outcome="RECOVERY_VERIFIED",
            reason=f"Verified {consecutive_healthy} consecutive fresh healthy checks after recovery",
            now=now,
            checks=checks,
            observed_healthy=consecutive_healthy,
        )

    if consecutive_failed >= FAILURE_VERIFICATION_THRESHOLD:
        return await _finalize_verification(
            db,
            recovery_store,
            verification,
            status="FAILED",
            outcome="RECOVERY_VERIFICATION_FAILED",
            reason=f"Fresh health checks continued failing after recovery ({consecutive_failed} consecutive failures)",
            now=now,
            checks=checks,
            observed_healthy=consecutive_healthy,
        )

    if now >= verification.timeout_at:
        return await _finalize_verification(
            db,
            recovery_store,
            verification,
            status="TIMED_OUT",
            outcome="VERIFICATION_TIMED_OUT",
            reason="Verification timeout elapsed before consecutive healthy checks were confirmed",
            now=now,
            checks=checks,
            observed_healthy=consecutive_healthy,
        )

    return await _update_progress(db, verification, consecutive_healthy, checks)


async def _update_progress(
    db,
    verification: RecoveryVerificationDocument,
    observed_healthy: int,
    checks: list[VerificationCheckSample],
) -> RecoveryVerificationDocument:
    serialized_checks = [item.model_dump(mode="json") for item in checks[-10:]]
    updated = await db.recovery_verifications.find_one_and_update(
        {"verification_id": verification.verification_id, "status": "PENDING"},
        {"$set": {"observed_consecutive_healthy": observed_healthy, "checks": serialized_checks}},
        return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        return verification
    updated.pop("_id", None)
    return RecoveryVerificationDocument.model_validate(updated)


async def _finalize_verification(
    db,
    recovery_store: RecoveryStore,
    verification: RecoveryVerificationDocument,
    *,
    status: str,
    outcome: str,
    reason: str,
    now: datetime,
    checks: list[VerificationCheckSample] | None = None,
    observed_healthy: int = 0,
) -> RecoveryVerificationDocument:
    serialized_checks = [item.model_dump(mode="json") for item in (checks or [])[-10:]]
    update_fields = {
        "status": status,
        "observed_consecutive_healthy": observed_healthy,
        "checks": serialized_checks,
        "completed_at": now,
        "reason": reason,
    }
    if status == "VERIFIED":
        update_fields["verified_at"] = now
    updated = await db.recovery_verifications.find_one_and_update(
        {"verification_id": verification.verification_id, "status": "PENDING"},
        {"$set": update_fields},
        return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        return verification

    await db.recovery_attempts.update_one(
        {"attempt_id": verification.attempt_id},
        {
            "$set": {
                "verification_status": status,
                "outcome": outcome,
                "updated_at": now,
            }
        },
    )

    if status == "VERIFIED":
        await db.incidents.update_one(
            {"incident_id": verification.incident_id, "status": "OPEN"},
            {
                "$set": {
                    "status": "RESOLVED",
                    "resolved_at": now,
                    "updated_at": now,
                    "recovery_status": "RECOVERY_VERIFIED",
                    "resolution_reason": "VERIFIED_RECOVERY",
                    "manual_intervention_required": False,
                }
            },
        )
        await recovery_store.record_audit(
            occurred_at=now,
            event_type="VERIFICATION_SUCCEEDED",
            actor_type="SYSTEM",
            actor_id="recovery-verifier",
            application_id=verification.application_id,
            incident_id=verification.incident_id,
            job_id=verification.job_id,
            attempt_id=verification.attempt_id,
            outcome="VERIFIED",
            reason=reason,
            details={"consecutive_healthy": observed_healthy},
        )
        await recovery_store.record_audit(
            occurred_at=now,
            event_type="INCIDENT_RESOLVED",
            actor_type="SYSTEM",
            actor_id="recovery-verifier",
            application_id=verification.application_id,
            incident_id=verification.incident_id,
            job_id=verification.job_id,
            attempt_id=verification.attempt_id,
            outcome="RESOLVED",
            reason="Incident resolved only after post-recovery health verification succeeded",
        )
    else:
        await recovery_store.record_audit(
            occurred_at=now,
            event_type="VERIFICATION_FAILED" if status == "FAILED" else "VERIFICATION_TIMED_OUT",
            actor_type="SYSTEM",
            actor_id="recovery-verifier",
            application_id=verification.application_id,
            incident_id=verification.incident_id,
            job_id=verification.job_id,
            attempt_id=verification.attempt_id,
            outcome=status,
            reason=reason,
        )
        await db.incidents.update_one(
            {"incident_id": verification.incident_id, "status": "OPEN"},
            {
                "$set": {
                    "updated_at": now,
                    "recovery_status": outcome,
                    "manual_intervention_required": True,
                }
            },
        )

    updated.pop("_id", None)
    return RecoveryVerificationDocument.model_validate(updated)
