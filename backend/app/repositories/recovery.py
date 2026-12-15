"""MongoDB persistence and atomic state transitions for Phase E recovery."""

from datetime import datetime, timedelta
from hashlib import sha256
import json
from typing import Any
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from backend.app.safety.permissions import RecoveryAction
from backend.app.schemas.identity import UserDocument
from backend.app.schemas.recovery import (
    ACTIVE_JOB_STATUSES,
    ApprovalDocument,
    AuditEventDocument,
    ConfigurationVersionCreate,
    ConfigurationVersionDocument,
    EmergencyStopDocument,
    RecoveryAttemptDocument,
    RecoveryJobDocument,
    RecoveryPolicyConfig,
    RecoveryPolicyDocument,
    RecoveryVerificationDocument,
)


def strip_id(record: dict | None) -> dict | None:
    if record is None:
        return None
    return {key: value for key, value in record.items() if key != "_id"}


def model_or_none(model, record: dict | None):
    cleaned = strip_id(record)
    return model.model_validate(cleaned) if cleaned is not None else None


def stop_scope(application_id: str | None) -> str:
    return f"APP:{application_id}" if application_id else "GLOBAL"


class RecoveryStore:
    def __init__(self, database: AsyncDatabase):
        self.db = database

    async def record_audit(
        self,
        *,
        occurred_at: datetime,
        event_type: str,
        actor_type: str,
        actor_id: str,
        outcome: str,
        reason: str,
        application_id: str | None = None,
        incident_id: str | None = None,
        job_id: str | None = None,
        attempt_id: str | None = None,
        approval_id: str | None = None,
        action: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditEventDocument:
        doc = AuditEventDocument(
            event_id=uuid4().hex,
            occurred_at=occurred_at,
            event_type=event_type,
            actor_type=actor_type,
            actor_id=actor_id,
            application_id=application_id,
            incident_id=incident_id,
            job_id=job_id,
            attempt_id=attempt_id,
            approval_id=approval_id,
            action=action,
            outcome=outcome,
            reason=reason[:512],
            details=details or {},
        )
        await self.db.audit_events.insert_one(doc.model_dump(mode="json") | {"occurred_at": doc.occurred_at})
        return doc

    async def list_audit(
        self,
        *,
        application_id: str | None = None,
        incident_id: str | None = None,
        event_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AuditEventDocument]:
        filters: dict[str, Any] = {}
        if application_id:
            filters["application_id"] = application_id
        if incident_id:
            filters["incident_id"] = incident_id
        if event_type:
            filters["event_type"] = event_type
        cursor = (
            self.db.audit_events.find(filters)
            .sort([("occurred_at", -1), ("event_id", -1)])
            .skip(offset)
            .limit(limit)
        )
        return [AuditEventDocument.model_validate(strip_id(item)) async for item in cursor]

    async def get_policy(self, application_id: str) -> RecoveryPolicyDocument | None:
        return model_or_none(
            RecoveryPolicyDocument,
            await self.db.recovery_policies.find_one({"application_id": application_id}),
        )

    async def upsert_policy(
        self,
        application_id: str,
        config: RecoveryPolicyConfig,
        actor_id: str,
        now: datetime,
    ) -> RecoveryPolicyDocument:
        existing = await self.get_policy(application_id)
        policy_id = existing.policy_id if existing else uuid4().hex
        created_at = existing.created_at if existing else now
        doc = RecoveryPolicyDocument(
            policy_id=policy_id,
            application_id=application_id,
            updated_by=actor_id,
            created_at=created_at,
            updated_at=now,
            **config.model_dump(),
        )
        payload = doc.model_dump(mode="json") | {"created_at": created_at, "updated_at": now}
        await self.db.recovery_policies.update_one(
            {"application_id": application_id},
            {"$set": payload},
            upsert=True,
        )
        return doc

    async def get_emergency_stop(self, application_id: str | None = None) -> EmergencyStopDocument | None:
        return model_or_none(
            EmergencyStopDocument,
            await self.db.emergency_stops.find_one({"scope": stop_scope(application_id)}),
        )

    async def emergency_stop_status(self, application_id: str | None = None) -> dict[str, Any]:
        global_stop = await self.get_emergency_stop(None)
        app_stop = await self.get_emergency_stop(application_id) if application_id else None
        reasons = []
        if global_stop and global_stop.active:
            reasons.append(f"Global emergency stop active: {global_stop.reason}")
        if app_stop and app_stop.active:
            reasons.append(f"Application emergency stop active: {app_stop.reason}")
        return {
            "active": bool((global_stop and global_stop.active) or (app_stop and app_stop.active)),
            "global_active": bool(global_stop and global_stop.active),
            "app_active": bool(app_stop and app_stop.active),
            "global_stop": global_stop.model_dump(mode="json") if global_stop else None,
            "application_stop": app_stop.model_dump(mode="json") if app_stop else None,
            "reasons": reasons,
        }

    async def activate_emergency_stop(
        self,
        *,
        application_id: str | None,
        actor: UserDocument,
        reason: str,
        now: datetime,
    ) -> dict[str, Any]:
        scope = stop_scope(application_id)
        doc = EmergencyStopDocument(
            scope=scope,
            application_id=application_id,
            active=True,
            reason=reason,
            activated_by=actor.user_id,
            activated_by_username=actor.username,
            activated_at=now,
            resumed_by=None,
            resumed_by_username=None,
            resumed_at=None,
            resume_reason=None,
            updated_at=now,
        )
        payload = doc.model_dump(mode="json") | {"activated_at": now, "updated_at": now}
        await self.db.emergency_stops.update_one({"scope": scope}, {"$set": payload}, upsert=True)

        job_filter: dict[str, Any] = {"status": {"$in": ["PENDING_APPROVAL", "QUEUED", "DISPATCHED"]}}
        if application_id:
            job_filter["application_id"] = application_id

        cancelled_jobs: list[dict[str, Any]] = []
        while True:
            cancelled = await self.db.recovery_jobs.find_one_and_update(
                job_filter,
                {
                    "$set": {
                        "status": "CANCELLED",
                        "cancelled_at": now,
                        "completed_at": now,
                        "updated_at": now,
                        "cancellation_reason": f"Emergency stop activated: {reason}",
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if cancelled is None:
                break
            cancelled_jobs.append(cancelled)
            await self.db.recovery_attempts.update_one(
                {"job_id": cancelled["job_id"], "execution_status": "PENDING"},
                {
                    "$set": {
                        "execution_status": "CANCELLED",
                        "verification_status": "NOT_APPLICABLE",
                        "outcome": "CANCELLED",
                        "error_code": "EMERGENCY_STOP",
                        "error_message": f"Cancelled before execution: {reason}",
                        "finished_at": now,
                        "updated_at": now,
                    }
                },
            )
            await self.db.approvals.update_one(
                {"job_id": cancelled["job_id"], "status": {"$in": ["PENDING", "APPROVED"]}},
                {
                    "$set": {
                        "status": "CANCELLED",
                        "decision_reason": f"Emergency stop activated: {reason}",
                    }
                },
            )

        running_filter: dict[str, Any] = {"status": {"$in": ["ACKNOWLEDGED", "RUNNING"]}}
        if application_id:
            running_filter["application_id"] = application_id
        running_count = await self.db.recovery_jobs.count_documents(running_filter)

        await self.record_audit(
            occurred_at=now,
            event_type="EMERGENCY_STOP_ENABLED",
            actor_type="USER",
            actor_id=actor.user_id,
            application_id=application_id,
            outcome="ALLOWED",
            reason=reason,
            details={
                "scope": scope,
                "username": actor.username,
                "cancelled_job_ids": [item["job_id"] for item in cancelled_jobs],
                "in_flight_jobs_not_forcibly_terminated": running_count,
            },
        )
        return {
            "stop": doc.model_dump(mode="json"),
            "cancelled_job_ids": [item["job_id"] for item in cancelled_jobs],
            "in_flight_jobs_not_forcibly_terminated": running_count,
        }

    async def resume_emergency_stop(
        self,
        *,
        application_id: str | None,
        actor: UserDocument,
        reason: str,
        now: datetime,
    ) -> EmergencyStopDocument | None:
        scope = stop_scope(application_id)
        updated = await self.db.emergency_stops.find_one_and_update(
            {"scope": scope, "active": True},
            {
                "$set": {
                    "active": False,
                    "resumed_by": actor.user_id,
                    "resumed_by_username": actor.username,
                    "resumed_at": now,
                    "resume_reason": reason,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        doc = model_or_none(EmergencyStopDocument, updated)
        if doc is None:
            return await self.get_emergency_stop(application_id)
        await self.record_audit(
            occurred_at=now,
            event_type="EMERGENCY_STOP_RESUMED",
            actor_type="USER",
            actor_id=actor.user_id,
            application_id=application_id,
            outcome="ALLOWED",
            reason=reason,
            details={"scope": scope, "username": actor.username},
        )
        return doc

    async def active_job_for_application(self, application_id: str) -> RecoveryJobDocument | None:
        return model_or_none(
            RecoveryJobDocument,
            await self.db.recovery_jobs.find_one(
                {"application_id": application_id, "status": {"$in": list(ACTIVE_JOB_STATUSES)}}
            ),
        )

    async def get_job(self, job_id: str) -> RecoveryJobDocument | None:
        return model_or_none(RecoveryJobDocument, await self.db.recovery_jobs.find_one({"job_id": job_id}))

    async def list_jobs(
        self,
        *,
        application_id: str | None = None,
        incident_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[RecoveryJobDocument]:
        filters: dict[str, Any] = {}
        if application_id:
            filters["application_id"] = application_id
        if incident_id:
            filters["incident_id"] = incident_id
        if status:
            filters["status"] = status
        cursor = (
            self.db.recovery_jobs.find(filters)
            .sort([("created_at", -1), ("job_id", -1)])
            .skip(offset)
            .limit(limit)
        )
        return [RecoveryJobDocument.model_validate(strip_id(item)) async for item in cursor]

    async def get_attempt(self, attempt_id: str) -> RecoveryAttemptDocument | None:
        return model_or_none(
            RecoveryAttemptDocument,
            await self.db.recovery_attempts.find_one({"attempt_id": attempt_id}),
        )

    async def get_attempt_by_job(self, job_id: str) -> RecoveryAttemptDocument | None:
        return model_or_none(
            RecoveryAttemptDocument,
            await self.db.recovery_attempts.find_one({"job_id": job_id}),
        )

    async def list_attempts(
        self,
        *,
        application_id: str | None = None,
        incident_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[RecoveryAttemptDocument]:
        filters: dict[str, Any] = {}
        if application_id:
            filters["application_id"] = application_id
        if incident_id:
            filters["incident_id"] = incident_id
        cursor = (
            self.db.recovery_attempts.find(filters)
            .sort([("created_at", -1), ("attempt_id", -1)])
            .skip(offset)
            .limit(limit)
        )
        return [RecoveryAttemptDocument.model_validate(strip_id(item)) async for item in cursor]

    async def recent_attempts(self, application_id: str, *, since: datetime) -> list[RecoveryAttemptDocument]:
        cursor = self.db.recovery_attempts.find(
            {"application_id": application_id, "created_at": {"$gte": since}}
        ).sort([("created_at", -1), ("attempt_id", -1)])
        return [RecoveryAttemptDocument.model_validate(strip_id(item)) async for item in cursor]

    async def incident_attempts(self, incident_id: str) -> list[RecoveryAttemptDocument]:
        cursor = self.db.recovery_attempts.find({"incident_id": incident_id}).sort([("created_at", -1), ("attempt_id", -1)])
        return [RecoveryAttemptDocument.model_validate(strip_id(item)) async for item in cursor]

    async def verified_recovery_history(self, application_id: str, service_id: str) -> list[dict[str, Any]]:
        cursor = self.db.recovery_attempts.find(
            {
                "application_id": application_id,
                "service_id": service_id,
                "verification_status": {"$in": ["VERIFIED", "FAILED", "TIMED_OUT"]},
            }
        ).sort([("created_at", -1), ("attempt_id", -1)]).limit(50)
        history: list[dict[str, Any]] = []
        seen_actions: set[tuple[str, str]] = set()
        async for raw in cursor:
            item = strip_id(raw)
            action = item["action"]
            if action == "ESCALATE_INCIDENT":
                continue
            key = (item["incident_id"], action)
            if key in seen_actions:
                continue
            seen_actions.add(key)
            incident = await self.db.incidents.find_one({"incident_id": item["incident_id"]})
            category = (incident or {}).get("analysis", {}).get("failure_category") or "UNKNOWN"
            if category in {"UNKNOWN", "NORMAL"}:
                continue
            history.append({
                "incident_id": item["incident_id"],
                "application_id": application_id,
                "service_id": service_id,
                "failure_category": category,
                "action": action,
                "success": item["verification_status"] == "VERIFIED",
                "duration_seconds": float(item.get("duration_seconds") or 0.0),
                "verified": True,
                "timestamp": (item.get("finished_at") or item["created_at"]).isoformat(),
            })
        return history

    async def get_approval(self, approval_id: str) -> ApprovalDocument | None:
        return model_or_none(ApprovalDocument, await self.db.approvals.find_one({"approval_id": approval_id}))

    async def latest_valid_approval(
        self,
        *,
        incident_id: str,
        application_id: str,
        action: RecoveryAction,
        now: datetime,
    ) -> ApprovalDocument | None:
        return model_or_none(
            ApprovalDocument,
            await self.db.approvals.find_one(
                {
                    "incident_id": incident_id,
                    "application_id": application_id,
                    "action": action.value,
                    "status": "APPROVED",
                    "expires_at": {"$gt": now},
                }
            ),
        )

    async def list_approvals(
        self,
        *,
        application_id: str | None = None,
        incident_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ApprovalDocument]:
        filters: dict[str, Any] = {}
        if application_id:
            filters["application_id"] = application_id
        if incident_id:
            filters["incident_id"] = incident_id
        if status:
            filters["status"] = status
        cursor = (
            self.db.approvals.find(filters)
            .sort([("requested_at", -1), ("approval_id", -1)])
            .skip(offset)
            .limit(limit)
        )
        return [ApprovalDocument.model_validate(strip_id(item)) async for item in cursor]

    async def create_recovery_bundle(
        self,
        *,
        job: RecoveryJobDocument,
        attempt: RecoveryAttemptDocument,
        approval: ApprovalDocument | None = None,
    ) -> bool:
        job_payload = job.model_dump(mode="json") | {
            "created_at": job.created_at,
            "updated_at": job.updated_at,
            "expires_at": job.expires_at,
        }
        attempt_payload = attempt.model_dump(mode="json") | {
            "created_at": attempt.created_at,
            "updated_at": attempt.updated_at,
        }
        try:
            await self.db.recovery_jobs.insert_one(job_payload)
        except DuplicateKeyError:
            return False
        try:
            await self.db.recovery_attempts.insert_one(attempt_payload)
            if approval is not None:
                approval_payload = approval.model_dump(mode="json") | {
                    "requested_at": approval.requested_at,
                    "expires_at": approval.expires_at,
                }
                await self.db.approvals.insert_one(approval_payload)
        except Exception:
            await self.db.recovery_jobs.delete_one({"job_id": job.job_id})
            await self.db.recovery_attempts.delete_one({"attempt_id": attempt.attempt_id})
            raise
        return True

    async def expire_stale_records(self, now: datetime) -> dict[str, list[str]]:
        expired_jobs: list[str] = []
        expired_approvals: list[str] = []

        while True:
            job = await self.db.recovery_jobs.find_one_and_update(
                {
                    "status": {"$in": ["PENDING_APPROVAL", "QUEUED", "DISPATCHED"]},
                    "expires_at": {"$lte": now},
                },
                {
                    "$set": {
                        "status": "EXPIRED",
                        "completed_at": now,
                        "updated_at": now,
                        "cancellation_reason": "Recovery job expired before execution",
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if job is None:
                break
            expired_jobs.append(job["job_id"])
            await self.db.recovery_attempts.update_one(
                {"job_id": job["job_id"], "execution_status": "PENDING"},
                {
                    "$set": {
                        "execution_status": "EXPIRED",
                        "verification_status": "NOT_APPLICABLE",
                        "outcome": "EXPIRED",
                        "error_code": "JOB_EXPIRED",
                        "error_message": "Recovery job expired before execution",
                        "finished_at": now,
                        "updated_at": now,
                    }
                },
            )
            await self.db.approvals.update_one(
                {"job_id": job["job_id"], "status": "PENDING"},
                {"$set": {"status": "EXPIRED", "decision_reason": "Approval window expired"}},
            )
            await self.record_audit(
                occurred_at=now,
                event_type="JOB_EXPIRED",
                actor_type="SYSTEM",
                actor_id="recovery-engine",
                application_id=job["application_id"],
                incident_id=job["incident_id"],
                job_id=job["job_id"],
                action=job["action"],
                outcome="EXPIRED",
                reason="Recovery job exceeded TTL before acknowledgement",
            )

        while True:
            approval = await self.db.approvals.find_one_and_update(
                {"status": {"$in": ["PENDING", "APPROVED"]}, "expires_at": {"$lte": now}},
                {"$set": {"status": "EXPIRED"}},
                return_document=ReturnDocument.AFTER,
            )
            if approval is None:
                break
            expired_approvals.append(approval["approval_id"])
            await self.record_audit(
                occurred_at=now,
                event_type="APPROVAL_EXPIRED",
                actor_type="SYSTEM",
                actor_id="recovery-engine",
                application_id=approval["application_id"],
                incident_id=approval["incident_id"],
                job_id=approval["job_id"],
                approval_id=approval["approval_id"],
                action=approval["action"],
                outcome="EXPIRED",
                reason="Approval expired before execution",
            )
        return {"expired_jobs": expired_jobs, "expired_approvals": expired_approvals}

    async def create_verification(self, verification: RecoveryVerificationDocument) -> None:
        payload = verification.model_dump(mode="json") | {
            "observed_after": verification.observed_after,
            "timeout_at": verification.timeout_at,
            "started_at": verification.started_at,
        }
        await self.db.recovery_verifications.insert_one(payload)

    async def get_verification(self, attempt_id: str) -> RecoveryVerificationDocument | None:
        return model_or_none(
            RecoveryVerificationDocument,
            await self.db.recovery_verifications.find_one({"attempt_id": attempt_id}),
        )

    async def list_verifications(
        self,
        *,
        application_id: str | None = None,
        incident_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[RecoveryVerificationDocument]:
        filters: dict[str, Any] = {}
        if application_id:
            filters["application_id"] = application_id
        if incident_id:
            filters["incident_id"] = incident_id
        if status:
            filters["status"] = status
        cursor = (
            self.db.recovery_verifications.find(filters)
            .sort([("started_at", -1), ("verification_id", -1)])
            .skip(offset)
            .limit(limit)
        )
        return [RecoveryVerificationDocument.model_validate(strip_id(item)) async for item in cursor]

    async def create_config_version(
        self,
        application_id: str,
        body: ConfigurationVersionCreate,
        actor_id: str,
        now: datetime,
    ) -> ConfigurationVersionDocument:
        latest = await self.db.configuration_versions.find_one(
            {"application_id": application_id},
        )
        cursor = self.db.configuration_versions.find({"application_id": application_id}).sort("version", -1).limit(1)
        items = [strip_id(row) async for row in cursor]
        next_version = (items[0]["version"] + 1) if items else 1
        canonical = json.dumps(
            {
                "monitoring_interval_seconds": body.monitoring_interval_seconds,
                "health_check_path": body.health_check_path,
                "recovery_actions": sorted(action.value for action in body.recovery_actions),
            },
            sort_keys=True,
        ).encode()
        doc = ConfigurationVersionDocument(
            version_id=uuid4().hex,
            application_id=application_id,
            version=next_version,
            monitoring_interval_seconds=body.monitoring_interval_seconds,
            health_check_path=body.health_check_path,
            recovery_actions=body.recovery_actions,
            approved=body.approved,
            notes=body.notes,
            sha256=sha256(canonical).hexdigest(),
            created_by=actor_id,
            created_at=now,
        )
        await self.db.configuration_versions.insert_one(doc.model_dump(mode="json") | {"created_at": now})
        return doc

    async def list_config_versions(self, application_id: str) -> list[ConfigurationVersionDocument]:
        cursor = self.db.configuration_versions.find({"application_id": application_id}).sort("version", -1).limit(50)
        return [ConfigurationVersionDocument.model_validate(strip_id(item)) async for item in cursor]

    async def resolve_approved_config_version(
        self, application_id: str, *, version: int | None = None, before_latest: bool = False
    ) -> ConfigurationVersionDocument | None:
        if version is not None:
            raw = await self.db.configuration_versions.find_one(
                {"application_id": application_id, "version": version, "approved": True}
            )
            return model_or_none(ConfigurationVersionDocument, raw)
        cursor = (
            self.db.configuration_versions.find({"application_id": application_id, "approved": True})
            .sort("version", -1)
            .limit(2 if before_latest else 1)
        )
        items = [ConfigurationVersionDocument.model_validate(strip_id(row)) async for row in cursor]
        if before_latest:
            return items[1] if len(items) >= 2 else (items[0] if items else None)
        return items[0] if items else None
