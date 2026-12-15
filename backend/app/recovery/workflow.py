"""Orchestrates automatic and manual recovery jobs, approvals, execution, and verification."""

from datetime import datetime, timedelta
import logging
from uuid import uuid4

from pymongo import ReturnDocument

from backend.app.authentication.security import utc_now
from backend.app.core.config import Settings
from backend.app.core.responses import ApiError, event
from backend.app.intelligence.telemetry import Evidence, read_evidence
from backend.app.operations.alerts import AlertStore, sync_agent_offline_alerts
from backend.app.recovery.policy import NON_EXECUTION_OUTCOMES, evaluate_recovery_policy
from backend.app.recovery.registry import SUPPORTED_ACTIONS, validate_action
from backend.app.repositories.mongo import Repository
from backend.app.repositories.recovery import RecoveryStore
from backend.app.safety.permissions import RecoveryAction, RecoveryPermissions
from backend.app.schemas.identity import UserDocument
from backend.app.schemas.recovery import (
    ApprovalDecisionRequest,
    ApprovalDocument,
    ManualRecoveryRequest,
    PolicyEvaluation,
    RecoveryAttemptDocument,
    RecoveryJobDocument,
    RecoveryPolicyDocument,
    RecoveryVerificationDocument,
    TriggerMode,
)
from backend.app.verification.verifier import evaluate_verification
from healops_agent.protocol import AgentJobAck, AgentJobAckReceipt, AgentJobResult, AgentRecoveryJob, AgentRecoveryPoll


class RecoveryCoordinator:
    def __init__(self, repo: Repository, settings: Settings):
        self.repo = repo
        self.db = repo.database
        self.settings = settings
        self.store = RecoveryStore(self.db)
        self.alerts = AlertStore(self.db)

    async def build_intelligence_policy_context(
        self,
        application,
        service_id: str,
        now: datetime,
        *,
        incident_id: str | None = None,
    ) -> tuple[dict, list[dict], bool]:
        policy = await self.store.get_policy(application.application_id)
        agent = await self.repo.agent(application.agent_id) if application.agent_id else None
        stop = await self.store.emergency_stop_status(application.application_id)
        caps = set(agent.metadata.capabilities.get(application.application_id, [])) if agent and agent.metadata else set()
        # Include backend-supported capabilities when verified artifacts exist.
        config_ver = await self.store.resolve_approved_config_version(application.application_id)
        if config_ver is not None:
            caps.update({"RESTORE_CONFIGURATION", "ROLLBACK_CONFIGURATION"})
        app_actions = {a.value for a in application.recovery_permissions.actions}
        policy_actions = {a.value for a in policy.allowed_actions} if (policy and policy.enabled) else set()
        allowed = sorted(app_actions & policy_actions)
        available = sorted(caps)
        approved: list[str] = []
        if incident_id:
            approvals = await self.store.list_approvals(
                application_id=application.application_id,
                incident_id=incident_id,
                status="APPROVED",
                limit=20,
            )
            approved = sorted({item.action.value for item in approvals if item.expires_at > now})

        attempts_list = await self.store.incident_attempts(incident_id) if incident_id else []
        executed = [a for a in attempts_list if a.execution_status not in NON_EXECUTION_OUTCOMES]
        recent = await self.store.recent_attempts(application.application_id, since=now - timedelta(hours=1))
        executed_recent = [a for a in recent if a.execution_status not in NON_EXECUTION_OUTCOMES]
        seconds_since = 0.0
        if executed_recent:
            latest = max(a.finished_at or a.started_at or a.created_at for a in executed_recent)
            seconds_since = max(0.0, (now - latest).total_seconds())

        context = {
            "registered_service": True,
            "allowed_actions": allowed,
            "available_actions": available,
            "approved_actions": approved,
            "verified_backup": False,
            "attempts": len(executed),
            "seconds_since_last_attempt": seconds_since,
        }
        history = await self.store.verified_recovery_history(application.application_id, service_id)
        return context, history, bool(stop["active"])

    async def evaluate_incident_recovery(
        self,
        incident: dict,
        evidence: Evidence | None,
        now: datetime,
    ) -> dict | None:
        if incident.get("status") != "OPEN":
            return None
        if incident.get("manual_intervention_required"):
            return None

        app_id = incident["application_id"]
        service_id = incident["service_id"]
        existing_active = await self.store.active_job_for_application(app_id)
        if existing_active is not None:
            return None

        # Do not start a second automatic job while an existing attempt on this incident is still verifying.
        attempts = await self.store.incident_attempts(incident["incident_id"])
        if any(item.verification_status == "PENDING" and item.execution_status == "SUCCEEDED" for item in attempts):
            return None

        analysis_status = incident.get("analysis_status")
        if not analysis_status or analysis_status == "PENDING":
            return None

        analysis = incident.get("analysis") or {}
        recommended_action = analysis.get("recommended_action")
        evaluation, policy = await self._evaluate(
            application_id=app_id,
            incident=incident,
            evidence_observed_at=evidence.latest.at if evidence else None,
            requested_action=recommended_action,
            parameters={},
            trigger_mode="AUTOMATIC",
            now=now,
        )
        await self._persist_incident_policy_state(incident, evaluation, now)

        if evaluation.decision in {"DENIED", "UNSUPPORTED"}:
            return {"decision": evaluation.decision, "reasons": [r.model_dump() for r in evaluation.reasons]}

        action = RecoveryAction(evaluation.action)
        idempotency_key = f"auto:{incident['incident_id']}:{incident.get('analysis_event_id') or len(attempts)}:{action.value}"
        return await self._dispatch_evaluated(
            incident=incident,
            evaluation=evaluation,
            policy=policy,
            action=action,
            parameters={},
            trigger_mode="AUTOMATIC",
            actor_id="system",
            idempotency_key=idempotency_key,
            now=now,
        )

    async def request_manual_recovery(
        self,
        user: UserDocument,
        body: ManualRecoveryRequest,
        now: datetime,
    ) -> dict:
        incident = await self.db.incidents.find_one({"incident_id": body.incident_id})
        if incident is None:
            raise ApiError(404, "INCIDENT_NOT_FOUND", "Incident was not found")
        app = await self.repo.application(incident["application_id"])
        evidence = await read_evidence(self.db, app, now) if app else None

        evaluation, policy = await self._evaluate(
            application_id=incident["application_id"],
            incident=incident,
            evidence_observed_at=evidence.latest.at if evidence else None,
            requested_action=body.action,
            parameters=body.parameters,
            trigger_mode="MANUAL",
            now=now,
        )
        if evaluation.decision != "AUTHORIZED":
            await self.store.record_audit(
                occurred_at=now,
                event_type="MANUAL_RECOVERY_DENIED",
                actor_type="USER",
                actor_id=user.user_id,
                application_id=incident["application_id"],
                incident_id=incident["incident_id"],
                action=body.action,
                outcome=evaluation.decision,
                reason="; ".join(r.message for r in evaluation.reasons),
                details={"username": user.username, "checks": evaluation.checks, "user_reason": body.reason},
            )
            status_code = 422 if evaluation.decision == "UNSUPPORTED" else 409
            raise ApiError(
                status_code,
                evaluation.reasons[0].code if evaluation.reasons else "RECOVERY_DENIED",
                "; ".join(r.message for r in evaluation.reasons),
            )

        validation = validate_action(evaluation.action, body.parameters)
        action = validation.action
        assert action is not None
        idempotency_key = f"manual:{incident['incident_id']}:{uuid4().hex}"
        result = await self._dispatch_evaluated(
            incident=incident,
            evaluation=evaluation,
            policy=policy,
            action=action,
            parameters=validation.parameters,
            trigger_mode="MANUAL",
            actor_id=user.user_id,
            idempotency_key=idempotency_key,
            now=now,
            manual_reason=body.reason,
        )
        if result is None:
            raise ApiError(409, "CONCURRENT_RECOVERY_ACTIVE", "A recovery job is already active for this application")
        await self.db.incidents.update_one(
            {"incident_id": incident["incident_id"]},
            {"$set": {"manual_intervention_required": False, "updated_at": now}},
        )
        return result

    async def decide_approval(
        self,
        user: UserDocument,
        approval_id: str,
        decision: str,
        body: ApprovalDecisionRequest,
        now: datetime,
    ) -> dict:
        approval = await self.store.get_approval(approval_id)
        if approval is None:
            raise ApiError(404, "APPROVAL_NOT_FOUND", "Approval request was not found")
        if approval.status != "PENDING":
            raise ApiError(409, "APPROVAL_NOT_PENDING", f"Approval is already {approval.status}")
        if approval.expires_at <= now:
            await self.db.approvals.update_one(
                {"approval_id": approval_id, "status": "PENDING"},
                {"$set": {"status": "EXPIRED", "decision_reason": "Approval expired before decision"}},
            )
            await self.db.recovery_jobs.update_one(
                {"job_id": approval.job_id, "status": "PENDING_APPROVAL"},
                {"$set": {"status": "EXPIRED", "completed_at": now, "updated_at": now}},
            )
            await self.db.recovery_attempts.update_one(
                {"job_id": approval.job_id, "execution_status": "PENDING"},
                {"$set": {"execution_status": "EXPIRED", "verification_status": "NOT_APPLICABLE",
                           "outcome": "EXPIRED", "finished_at": now, "updated_at": now}},
            )
            raise ApiError(409, "APPROVAL_EXPIRED", "Approval window has expired")

        if decision == "REJECT":
            updated = await self.db.approvals.find_one_and_update(
                {"approval_id": approval_id, "status": "PENDING"},
                {
                    "$set": {
                        "status": "REJECTED",
                        "decided_by": user.user_id,
                        "decided_by_username": user.username,
                        "decided_by_role": user.role.value,
                        "decided_at": now,
                        "decision_reason": body.reason,
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if updated is None:
                raise ApiError(409, "APPROVAL_CHANGED", "Approval changed concurrently")
            await self.db.recovery_jobs.update_one(
                {"job_id": approval.job_id, "status": "PENDING_APPROVAL"},
                {
                    "$set": {
                        "status": "REJECTED",
                        "completed_at": now,
                        "updated_at": now,
                        "cancellation_reason": f"Rejected by {user.username}: {body.reason}",
                    }
                },
            )
            await self.db.recovery_attempts.update_one(
                {"job_id": approval.job_id},
                {
                    "$set": {
                        "execution_status": "CANCELLED",
                        "verification_status": "NOT_APPLICABLE",
                        "outcome": "CANCELLED",
                        "error_code": "APPROVAL_REJECTED",
                        "error_message": body.reason,
                        "finished_at": now,
                        "updated_at": now,
                    }
                },
            )
            await self.store.record_audit(
                occurred_at=now,
                event_type="APPROVAL_REJECTED",
                actor_type="USER",
                actor_id=user.user_id,
                application_id=approval.application_id,
                incident_id=approval.incident_id,
                job_id=approval.job_id,
                approval_id=approval.approval_id,
                action=approval.action.value,
                outcome="REJECTED",
                reason=body.reason,
                details={"username": user.username, "role": user.role.value},
            )
            updated.pop("_id", None)
            return {"approval": updated, "job_status": "REJECTED"}

        # Approval granted: first record approval, then re-evaluate all safety conditions immediately before queuing/executing.
        policy = await self.store.get_policy(approval.application_id)
        ttl = body.ttl_seconds or (policy.approval_ttl_seconds if policy else 300)
        new_expiry = now + timedelta(seconds=ttl)
        approved_doc = await self.db.approvals.find_one_and_update(
            {"approval_id": approval_id, "status": "PENDING"},
            {
                "$set": {
                    "status": "APPROVED",
                    "decided_by": user.user_id,
                    "decided_by_username": user.username,
                    "decided_by_role": user.role.value,
                    "decided_at": now,
                    "decision_reason": body.reason,
                    "expires_at": new_expiry,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if approved_doc is None:
            raise ApiError(409, "APPROVAL_CHANGED", "Approval changed concurrently")
        approved_doc.pop("_id", None)
        approved_model = ApprovalDocument.model_validate(approved_doc)

        await self.store.record_audit(
            occurred_at=now,
            event_type="APPROVAL_GRANTED",
            actor_type="USER",
            actor_id=user.user_id,
            application_id=approval.application_id,
            incident_id=approval.incident_id,
            job_id=approval.job_id,
            approval_id=approval.approval_id,
            action=approval.action.value,
            outcome="APPROVED",
            reason=body.reason,
            details={"username": user.username, "role": user.role.value, "expires_at": new_expiry.isoformat()},
        )

        incident = await self.db.incidents.find_one({"incident_id": approval.incident_id})
        app = await self.repo.application(approval.application_id)
        evidence = await read_evidence(self.db, app, now) if app else None

        # Exclude the pending job itself from active concurrency lock check during re-evaluation.
        evaluation, policy = await self._evaluate(
            application_id=approval.application_id,
            incident=incident,
            evidence_observed_at=evidence.latest.at if evidence else None,
            requested_action=approval.action.value,
            parameters=approval.parameters,
            trigger_mode=approval.trigger_mode,
            now=now,
            ignore_job_id=approval.job_id,
            approved_override=approved_model,
        )
        if evaluation.decision != "AUTHORIZED":
            await self.db.recovery_jobs.update_one(
                {"job_id": approval.job_id, "status": "PENDING_APPROVAL"},
                {
                    "$set": {
                        "status": "CANCELLED",
                        "completed_at": now,
                        "updated_at": now,
                        "cancellation_reason": "; ".join(r.message for r in evaluation.reasons),
                    }
                },
            )
            await self.db.recovery_attempts.update_one(
                {"job_id": approval.job_id},
                {
                    "$set": {
                        "execution_status": "CANCELLED",
                        "verification_status": "NOT_APPLICABLE",
                        "outcome": "CANCELLED",
                        "error_code": evaluation.reasons[0].code if evaluation.reasons else "SAFETY_RECHECK_FAILED",
                        "error_message": "; ".join(r.message for r in evaluation.reasons),
                        "finished_at": now,
                        "updated_at": now,
                    }
                },
            )
            await self.store.record_audit(
                occurred_at=now,
                event_type="POLICY_DENIED",
                actor_type="SYSTEM",
                actor_id="recovery-policy",
                application_id=approval.application_id,
                incident_id=approval.incident_id,
                job_id=approval.job_id,
                approval_id=approval.approval_id,
                action=approval.action.value,
                outcome="DENIED",
                reason="; ".join(r.message for r in evaluation.reasons),
            )
            raise ApiError(
                409,
                evaluation.reasons[0].code if evaluation.reasons else "POLICY_DENIED",
                "; ".join(r.message for r in evaluation.reasons),
            )

        job_ttl = policy.job_ttl_seconds if policy else 120
        job_doc = await self.db.recovery_jobs.find_one_and_update(
            {"job_id": approval.job_id, "status": "PENDING_APPROVAL"},
            {
                "$set": {
                    "status": "QUEUED",
                    "expires_at": min(new_expiry, now + timedelta(seconds=job_ttl)),
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if job_doc is None:
            raise ApiError(409, "JOB_STATE_CHANGED", "Recovery job is no longer awaiting approval")
        job_doc.pop("_id", None)
        job = RecoveryJobDocument.model_validate(job_doc)

        if job.executor == "BACKEND":
            await self._execute_backend_job(job, now)
            job = await self.store.get_job(job.job_id) or job

        return {"approval": approved_doc, "job": job.model_dump(mode="json")}

    async def poll_agent_jobs(self, agent_id: str, now: datetime) -> AgentRecoveryPoll:
        await self.store.expire_stale_records(now)
        assigned = await self.repo.applications(None, 100, agent_id=agent_id)
        assigned_ids = {item.application_id for item in assigned}
        stop_global = await self.store.emergency_stop_status(None)

        cancelled_cursor = self.db.recovery_jobs.find({
            "agent_id": agent_id,
            "status": "CANCELLED",
            "completed_at": {"$gte": now - timedelta(minutes=5)},
        }).limit(50)
        cancelled_ids = [item["job_id"] async for item in cancelled_cursor]

        if stop_global["active"] or not assigned_ids:
            return AgentRecoveryPoll(jobs=[], cancelled_job_ids=cancelled_ids)

        dispatched: list[AgentRecoveryJob] = []
        cursor = self.db.recovery_jobs.find({
            "agent_id": agent_id,
            "executor": "AGENT",
            "application_id": {"$in": sorted(assigned_ids)},
            "status": {"$in": ["QUEUED", "DISPATCHED"]},
            "expires_at": {"$gt": now},
        }).sort("created_at", 1).limit(10)
        candidates = [item async for item in cursor]

        for raw in candidates:
            app_stop = await self.store.emergency_stop_status(raw["application_id"])
            if app_stop["active"]:
                continue
            updated = await self.db.recovery_jobs.find_one_and_update(
                {
                    "job_id": raw["job_id"],
                    "status": {"$in": ["QUEUED", "DISPATCHED"]},
                    "expires_at": {"$gt": now},
                },
                {
                    "$set": {
                        "status": "DISPATCHED",
                        "dispatched_at": raw.get("dispatched_at") or now,
                        "updated_at": now,
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if updated is None:
                continue
            if raw["status"] == "QUEUED":
                await self.store.record_audit(
                    occurred_at=now,
                    event_type="JOB_DISPATCHED",
                    actor_type="SYSTEM",
                    actor_id="recovery-dispatcher",
                    application_id=updated["application_id"],
                    incident_id=updated["incident_id"],
                    job_id=updated["job_id"],
                    action=updated["action"],
                    outcome="DISPATCHED",
                    reason=f"Dispatched recovery job to assigned agent {agent_id}",
                )
                await self.alerts.emit(
                    dedupe_key=f"RECOVERY_STARTED:{updated['job_id']}",
                    alert_type="RECOVERY_STARTED",
                    severity="INFO",
                    title=f"Recovery started ({updated['action']})",
                    message=f"Dispatched {updated['action']} job {updated['job_id']} to agent {agent_id}.",
                    occurred_at=now,
                    application_id=updated["application_id"],
                    agent_id=agent_id,
                    incident_id=updated["incident_id"],
                    job_id=updated["job_id"],
                    details={"action": updated["action"]},
                )
            dispatched.append(
                AgentRecoveryJob(
                    job_id=updated["job_id"],
                    application_id=updated["application_id"],
                    incident_id=updated["incident_id"],
                    action=updated["action"],
                    parameters=updated.get("parameters") or {},
                    execution_timeout_seconds=updated["execution_timeout_seconds"],
                    created_at=updated["created_at"],
                    expires_at=updated["expires_at"],
                )
            )
        return AgentRecoveryPoll(jobs=dispatched, cancelled_job_ids=cancelled_ids)

    async def acknowledge_agent_job(self, agent_id: str, job_id: str, ack: AgentJobAck, now: datetime) -> AgentJobAckReceipt:
        await self.store.expire_stale_records(now)
        job = await self.store.get_job(job_id)
        if job is None:
            raise ApiError(404, "JOB_NOT_FOUND", "Recovery job was not found")
        if job.agent_id != agent_id:
            raise ApiError(403, "JOB_NOT_ASSIGNED", "Recovery job belongs to another agent")
        if job.status in {"ACKNOWLEDGED", "RUNNING", "SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED", "REJECTED"}:
            return AgentJobAckReceipt(
                accepted=False,
                job_id=job_id,
                status=job.status,
                reason=f"Job is already in status '{job.status}'",
            )
        if job.expires_at <= now:
            await self._expire_single_job(job, now)
            return AgentJobAckReceipt(accepted=False, job_id=job_id, status="EXPIRED", reason="Job expired before acknowledgement")

        app = await self.repo.application(job.application_id)
        agent = await self.repo.agent(agent_id)
        stop = await self.store.emergency_stop_status(job.application_id)
        incident = await self.db.incidents.find_one({"incident_id": job.incident_id})
        policy = await self.store.get_policy(job.application_id)

        denial_reason = None
        if stop["active"]:
            denial_reason = "; ".join(stop["reasons"])
        elif app is None or app.agent_id != agent_id:
            denial_reason = "Application assignment changed before execution"
        elif agent is None or agent.revoked_at is not None or not agent.enrolled_at:
            denial_reason = "Agent is no longer valid"
        elif incident is None or incident.get("status") != "OPEN":
            denial_reason = "Incident is no longer open"
        elif policy is None or not policy.enabled or job.action not in policy.allowed_actions or job.action not in app.recovery_permissions.actions:
            denial_reason = "Recovery policy or application permissions no longer permit action"
        elif job.approval_id:
            approval = await self.store.get_approval(job.approval_id)
            if approval is None or approval.status != "APPROVED" or approval.expires_at <= now:
                denial_reason = "Scoped human approval is missing or expired"

        if denial_reason:
            await self.db.recovery_jobs.update_one(
                {"job_id": job_id, "status": {"$in": ["QUEUED", "DISPATCHED"]}},
                {
                    "$set": {
                        "status": "CANCELLED",
                        "cancelled_at": now,
                        "completed_at": now,
                        "updated_at": now,
                        "cancellation_reason": denial_reason,
                    }
                },
            )
            await self.db.recovery_attempts.update_one(
                {"job_id": job_id, "execution_status": "PENDING"},
                {
                    "$set": {
                        "execution_status": "CANCELLED",
                        "verification_status": "NOT_APPLICABLE",
                        "outcome": "CANCELLED",
                        "error_code": "PRE_EXECUTION_SAFETY_CHECK_FAILED",
                        "error_message": denial_reason,
                        "finished_at": now,
                        "updated_at": now,
                    }
                },
            )
            await self.store.record_audit(
                occurred_at=now,
                event_type="JOB_CANCELLED",
                actor_type="SYSTEM",
                actor_id="recovery-dispatcher",
                application_id=job.application_id,
                incident_id=job.incident_id,
                job_id=job_id,
                action=job.action.value,
                outcome="DENIED",
                reason=denial_reason,
            )
            return AgentJobAckReceipt(accepted=False, job_id=job_id, status="CANCELLED", reason=denial_reason)

        if job.approval_id:
            consumed = await self.db.approvals.find_one_and_update(
                {"approval_id": job.approval_id, "status": "APPROVED", "expires_at": {"$gt": now}},
                {"$set": {"status": "CONSUMED", "consumed_at": now}},
                return_document=ReturnDocument.AFTER,
            )
            if consumed is None:
                return AgentJobAckReceipt(accepted=False, job_id=job_id, status="EXPIRED", reason="Approval expired before execution")

        updated = await self.db.recovery_jobs.find_one_and_update(
            {"job_id": job_id, "status": {"$in": ["QUEUED", "DISPATCHED"]}, "expires_at": {"$gt": now}},
            {
                "$set": {
                    "status": "RUNNING",
                    "acknowledged_at": now,
                    "started_at": now,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            return AgentJobAckReceipt(accepted=False, job_id=job_id, status="CONFLICT", reason="Job state changed concurrently")

        await self.db.recovery_attempts.update_one(
            {"job_id": job_id},
            {"$set": {"execution_status": "RUNNING", "started_at": now, "updated_at": now}},
        )
        await self.store.record_audit(
            occurred_at=now,
            event_type="JOB_ACKNOWLEDGED",
            actor_type="AGENT",
            actor_id=agent_id,
            application_id=job.application_id,
            incident_id=job.incident_id,
            job_id=job_id,
            action=job.action.value,
            outcome="RUNNING",
            reason=f"Agent {agent_id} acknowledged and started execution (v{ack.agent_version})",
        )
        return AgentJobAckReceipt(accepted=True, job_id=job_id, status="RUNNING", reason="Authorized for execution")

    async def complete_agent_job(
        self,
        agent_id: str,
        job_id: str,
        result: AgentJobResult,
        now: datetime,
    ) -> RecoveryAttemptDocument:
        job = await self.store.get_job(job_id)
        if job is None:
            raise ApiError(404, "JOB_NOT_FOUND", "Recovery job was not found")
        if job.agent_id != agent_id:
            raise ApiError(403, "JOB_NOT_ASSIGNED", "Recovery job belongs to another agent")
        attempt = await self.store.get_attempt_by_job(job_id)
        if attempt is None:
            raise ApiError(404, "ATTEMPT_NOT_FOUND", "Recovery attempt record was not found")
        if job.status in {"SUCCEEDED", "FAILED", "EXPIRED", "REJECTED"}:
            return attempt

        job_status = {
            "SUCCEEDED": "SUCCEEDED",
            "FAILED": "FAILED",
            "TIMED_OUT": "FAILED",
            "CANCELLED": "CANCELLED",
            "REJECTED": "REJECTED",
        }[result.status]
        exec_status = {
            "SUCCEEDED": "SUCCEEDED",
            "FAILED": "FAILED",
            "TIMED_OUT": "TIMED_OUT",
            "CANCELLED": "CANCELLED",
            "REJECTED": "REJECTED_BY_AGENT",
        }[result.status]

        updated_job = await self.db.recovery_jobs.find_one_and_update(
            {"job_id": job_id, "status": {"$in": ["QUEUED", "DISPATCHED", "ACKNOWLEDGED", "RUNNING", "CANCELLED"]}},
            {"$set": {"status": job_status, "completed_at": now, "updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if updated_job is None:
            return await self.store.get_attempt_by_job(job_id) or attempt

        if result.status == "SUCCEEDED":
            ver_status = "PENDING"
            outcome = "ACTION_EXECUTION_SUCCEEDED"
        elif result.status == "CANCELLED":
            ver_status = "NOT_APPLICABLE"
            outcome = "CANCELLED"
        else:
            ver_status = "MANUAL_INTERVENTION_REQUIRED"
            outcome = "EXECUTION_FAILED"

        agent_payload = result.model_dump(mode="json")
        updated_attempt = await self.db.recovery_attempts.find_one_and_update(
            {"attempt_id": attempt.attempt_id},
            {
                "$set": {
                    "execution_status": exec_status,
                    "verification_status": ver_status,
                    "outcome": outcome,
                    "agent_result": agent_payload,
                    "error_code": result.error_code,
                    "error_message": result.message if result.status != "SUCCEEDED" else None,
                    "finished_at": now,
                    "duration_seconds": result.duration_seconds,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )

        await self.store.record_audit(
            occurred_at=now,
            event_type="JOB_COMPLETED",
            actor_type="AGENT",
            actor_id=agent_id,
            application_id=job.application_id,
            incident_id=job.incident_id,
            job_id=job_id,
            attempt_id=attempt.attempt_id,
            action=job.action.value,
            outcome=outcome,
            reason=result.message,
            details={"status": result.status, "duration_seconds": result.duration_seconds, "pid": result.pid},
        )
        if result.status not in {"SUCCEEDED", "CANCELLED"}:
            await self.alerts.emit(
                dedupe_key=f"RECOVERY_FAILED:{job_id}",
                alert_type="RECOVERY_FAILED",
                severity="HIGH",
                title=f"Recovery failed ({job.action.value})",
                message=f"Recovery job {job_id} ended as {result.status}: {result.message}",
                occurred_at=now,
                application_id=job.application_id,
                agent_id=agent_id,
                incident_id=job.incident_id,
                job_id=job_id,
                attempt_id=attempt.attempt_id,
                details={"status": result.status, "error_code": result.error_code},
            )

        if result.status == "SUCCEEDED":
            policy = await self.store.get_policy(job.application_id)
            v_timeout = policy.verification_timeout_seconds if policy else 60
            v_consecutive = policy.verification_consecutive_healthy if policy else 3
            verification = RecoveryVerificationDocument(
                verification_id=uuid4().hex,
                attempt_id=attempt.attempt_id,
                job_id=job_id,
                incident_id=job.incident_id,
                application_id=job.application_id,
                service_id=job.service_id,
                status="PENDING",
                required_consecutive_healthy=v_consecutive,
                observed_consecutive_healthy=0,
                observed_after=now,
                timeout_at=now + timedelta(seconds=v_timeout),
                started_at=now,
                reason="Awaiting fresh post-action health observations",
            )
            await self.store.create_verification(verification)
            await self.db.incidents.update_one(
                {"incident_id": job.incident_id, "status": "OPEN"},
                {"$set": {"recovery_status": "ACTION_EXECUTION_SUCCEEDED", "updated_at": now}},
            )
        else:
            await self.db.incidents.update_one(
                {"incident_id": job.incident_id, "status": "OPEN"},
                {
                    "$set": {
                        "recovery_status": outcome,
                        "manual_intervention_required": result.status != "CANCELLED",
                        "updated_at": now,
                    }
                },
            )

        updated_attempt.pop("_id", None)
        return RecoveryAttemptDocument.model_validate(updated_attempt)

    async def cancel_job(self, user: UserDocument, job_id: str, reason: str, now: datetime) -> RecoveryJobDocument:
        job = await self.store.get_job(job_id)
        if job is None:
            raise ApiError(404, "JOB_NOT_FOUND", "Recovery job was not found")
        if job.status in {"SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED", "REJECTED"}:
            raise ApiError(409, "JOB_TERMINAL", f"Recovery job is already in terminal state '{job.status}'")
        if job.status in {"ACKNOWLEDGED", "RUNNING"}:
            updated = await self.db.recovery_jobs.find_one_and_update(
                {"job_id": job_id, "status": {"$in": ["ACKNOWLEDGED", "RUNNING"]}},
                {"$set": {"cancellation_reason": f"Cancellation requested while running: {reason}", "updated_at": now}},
                return_document=ReturnDocument.AFTER,
            )
            await self.store.record_audit(
                occurred_at=now,
                event_type="JOB_CANCELLATION_REQUESTED",
                actor_type="USER",
                actor_id=user.user_id,
                application_id=job.application_id,
                incident_id=job.incident_id,
                job_id=job_id,
                action=job.action.value,
                outcome="RUNNING",
                reason=f"Job already running; cancellation requested ({reason})",
            )
            updated.pop("_id", None)
            return RecoveryJobDocument.model_validate(updated)

        updated = await self.db.recovery_jobs.find_one_and_update(
            {"job_id": job_id, "status": {"$in": ["PENDING_APPROVAL", "QUEUED", "DISPATCHED"]}},
            {
                "$set": {
                    "status": "CANCELLED",
                    "cancelled_at": now,
                    "completed_at": now,
                    "updated_at": now,
                    "cancellation_reason": reason,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise ApiError(409, "JOB_CHANGED", "Recovery job changed state concurrently")
        await self.db.recovery_attempts.update_one(
            {"job_id": job_id, "execution_status": "PENDING"},
            {
                "$set": {
                    "execution_status": "CANCELLED",
                    "verification_status": "NOT_APPLICABLE",
                    "outcome": "CANCELLED",
                    "error_code": "CANCELLED_BY_USER",
                    "error_message": reason,
                    "finished_at": now,
                    "updated_at": now,
                }
            },
        )
        await self.db.approvals.update_one(
            {"job_id": job_id, "status": {"$in": ["PENDING", "APPROVED"]}},
            {"$set": {"status": "CANCELLED", "decision_reason": reason}},
        )
        await self.store.record_audit(
            occurred_at=now,
            event_type="JOB_CANCELLED",
            actor_type="USER",
            actor_id=user.user_id,
            application_id=job.application_id,
            incident_id=job.incident_id,
            job_id=job_id,
            action=job.action.value,
            outcome="CANCELLED",
            reason=reason,
            details={"username": user.username},
        )
        updated.pop("_id", None)
        return RecoveryJobDocument.model_validate(updated)

    async def evaluate_verification_record(
        self, verification: RecoveryVerificationDocument, now: datetime
    ) -> RecoveryVerificationDocument:
        """Evaluate one verification record and handle completion alerts and failure follow-ups."""
        updated = await evaluate_verification(self.repo, self.store, verification, now)
        if updated.status == "VERIFIED" and verification.status != "VERIFIED":
            await self.alerts.emit(
                dedupe_key=f"RECOVERY_SUCCEEDED:{updated.attempt_id}",
                alert_type="RECOVERY_SUCCEEDED",
                severity="INFO",
                title="Application recovery verified",
                message=f"Attempt {updated.attempt_id} recovered incident {updated.incident_id} cleanly.",
                occurred_at=now,
                application_id=updated.application_id,
                incident_id=updated.incident_id,
                job_id=updated.job_id,
                attempt_id=updated.attempt_id,
            )
        elif updated.status in {"FAILED", "TIMED_OUT"} and verification.status not in {"FAILED", "TIMED_OUT"}:
            await self.alerts.emit(
                dedupe_key=f"RECOVERY_FAILED:{updated.job_id}",
                alert_type="RECOVERY_FAILED",
                severity="HIGH",
                title="Recovery verification failed",
                message=f"Verification for attempt {updated.attempt_id} ended as {updated.status}.",
                occurred_at=now,
                application_id=updated.application_id,
                incident_id=updated.incident_id,
                job_id=updated.job_id,
                attempt_id=updated.attempt_id,
                details={"verification_status": updated.status, "failure_reason": updated.reason},
            )
            await self._handle_verification_failure(updated, now)
        return updated

    async def tick(self, now: datetime) -> None:
        await self.store.expire_stale_records(now)
        await sync_agent_offline_alerts(self.db, self.settings.heartbeat_timeout_seconds, now)

        # Execute any queued backend-side jobs (e.g. escalation or config restore/rollback).
        queued_backend = self.db.recovery_jobs.find({"executor": "BACKEND", "status": "QUEUED"}).limit(10)
        async for raw in queued_backend:
            raw.pop("_id", None)
            await self._execute_backend_job(RecoveryJobDocument.model_validate(raw), now)

        # Evaluate pending verifications against fresh telemetry.
        pending_verifications = self.db.recovery_verifications.find({"status": "PENDING"}).limit(25)
        async for raw in pending_verifications:
            raw.pop("_id", None)
            verification = RecoveryVerificationDocument.model_validate(raw)
            await self.evaluate_verification_record(verification, now)

        # Evaluate open incidents eligible for automatic policy check.
        open_incidents = self.db.incidents.find({"status": "OPEN", "analysis_status": "PROCEED_TO_POLICY_CHECK"}).limit(20)
        async for incident in open_incidents:
            app = await self.repo.application(incident["application_id"])
            if app is None:
                continue
            evidence = await read_evidence(self.db, app, now)
            await self.evaluate_incident_recovery(incident, evidence, now)

    async def _evaluate(
        self,
        *,
        application_id: str,
        incident: dict | None,
        evidence_observed_at: datetime | None,
        requested_action: str | None,
        parameters: dict | None,
        trigger_mode: TriggerMode,
        now: datetime,
        ignore_job_id: str | None = None,
        approved_override: ApprovalDocument | None = None,
    ) -> tuple[PolicyEvaluation, RecoveryPolicyDocument | None]:
        app = await self.repo.application(application_id)
        agent = await self.repo.agent(app.agent_id) if (app and app.agent_id) else None
        policy = await self.store.get_policy(application_id)
        stop = await self.store.emergency_stop_status(application_id)
        active_job = await self.store.active_job_for_application(application_id)
        if active_job and ignore_job_id and active_job.job_id == ignore_job_id:
            active_job = None
        incident_attempts = await self.store.incident_attempts(incident["incident_id"]) if incident else []
        recent_attempts = await self.store.recent_attempts(application_id, since=now - timedelta(hours=1))
        if ignore_job_id:
            incident_attempts = [item for item in incident_attempts if item.job_id != ignore_job_id]
            recent_attempts = [item for item in recent_attempts if item.job_id != ignore_job_id]

        action_enum = None
        validation = validate_action(requested_action, parameters)
        if validation.action is not None:
            action_enum = validation.action

        approved_record = approved_override
        if approved_record is None and incident and action_enum:
            approved_record = await self.store.latest_valid_approval(
                incident_id=incident["incident_id"],
                application_id=application_id,
                action=action_enum,
                now=now,
            )

        has_config = False
        if action_enum in {RecoveryAction.RESTORE_CONFIGURATION, RecoveryAction.ROLLBACK_CONFIGURATION}:
            resolved = await self.store.resolve_approved_config_version(
                application_id,
                version=(parameters or {}).get("version") or (parameters or {}).get("target_version"),
                before_latest=(action_enum == RecoveryAction.ROLLBACK_CONFIGURATION),
            )
            has_config = resolved is not None

        evaluation = evaluate_recovery_policy(
            application=app,
            agent=agent,
            heartbeat_timeout_seconds=self.settings.heartbeat_timeout_seconds,
            incident=incident,
            evidence_observed_at=evidence_observed_at,
            policy=policy,
            emergency_stop=stop,
            active_job=active_job,
            incident_attempts=incident_attempts,
            recent_attempts=recent_attempts,
            approved_record=approved_record,
            has_verified_config=has_config,
            has_verified_backup=False,
            requested_action=requested_action,
            parameters=parameters,
            trigger_mode=trigger_mode,
            # The persisted server-side heartbeat may have arrived during the reads above.
            now=utc_now(),
        )
        return evaluation, policy

    async def _persist_incident_policy_state(self, incident: dict, evaluation: PolicyEvaluation, now: datetime) -> None:
        reasons_dump = [r.model_dump() for r in evaluation.reasons]
        prior_status = incident.get("policy_status")
        prior_reasons = incident.get("policy_reasons")
        await self.db.incidents.update_one(
            {"incident_id": incident["incident_id"]},
            {
                "$set": {
                    "policy_status": evaluation.decision,
                    "policy_action": evaluation.action,
                    "policy_reasons": reasons_dump,
                    "policy_checks": evaluation.checks,
                    "policy_evaluated_at": now,
                    "updated_at": now,
                }
            },
        )
        if prior_status != evaluation.decision or prior_reasons != reasons_dump:
            await self.store.record_audit(
                occurred_at=now,
                event_type=f"POLICY_{evaluation.decision}",
                actor_type="SYSTEM",
                actor_id="recovery-policy",
                application_id=incident["application_id"],
                incident_id=incident["incident_id"],
                action=evaluation.action,
                outcome=evaluation.decision,
                reason="; ".join(r.message for r in evaluation.reasons),
                details={"checks": evaluation.checks},
            )

    async def _dispatch_evaluated(
        self,
        *,
        incident: dict,
        evaluation: PolicyEvaluation,
        policy: RecoveryPolicyDocument | None,
        action: RecoveryAction,
        parameters: dict,
        trigger_mode: TriggerMode,
        actor_id: str,
        idempotency_key: str,
        now: datetime,
        manual_reason: str | None = None,
    ) -> dict | None:
        definition = SUPPORTED_ACTIONS[action]
        app = await self.repo.application(incident["application_id"])
        attempts = await self.store.incident_attempts(incident["incident_id"])
        attempt_number = len(attempts) + 1
        job_id = uuid4().hex
        attempt_id = uuid4().hex
        job_ttl = policy.job_ttl_seconds if policy else 120
        exec_timeout = policy.execution_timeout_seconds if policy else 30

        approval_doc: ApprovalDocument | None = None
        approval_id: str | None = None
        if evaluation.decision == "APPROVAL_REQUIRED":
            approval_ttl = policy.approval_ttl_seconds if policy else 300
            approval_id = uuid4().hex
            job_status = "PENDING_APPROVAL"
            expires_at = now + timedelta(seconds=approval_ttl)
            approval_doc = ApprovalDocument(
                approval_id=approval_id,
                job_id=job_id,
                incident_id=incident["incident_id"],
                application_id=incident["application_id"],
                service_id=incident["service_id"],
                action=action,
                parameters=parameters,
                trigger_mode=trigger_mode,
                status="PENDING",
                requested_by=actor_id,
                requested_at=now,
                expires_at=expires_at,
            )
        else:
            existing_approval = await self.store.latest_valid_approval(
                incident_id=incident["incident_id"],
                application_id=incident["application_id"],
                action=action,
                now=now,
            )
            if existing_approval:
                approval_id = existing_approval.approval_id
            job_status = "QUEUED"
            expires_at = now + timedelta(seconds=job_ttl)

        job = RecoveryJobDocument(
            job_id=job_id,
            idempotency_key=idempotency_key,
            application_id=incident["application_id"],
            service_id=incident["service_id"],
            incident_id=incident["incident_id"],
            agent_id=app.agent_id if app else None,
            policy_id=policy.policy_id if policy else None,
            approval_id=approval_id,
            action=action,
            executor=definition.executor,
            parameters=parameters,
            trigger_mode=trigger_mode,
            risk_level=definition.risk_level,
            status=job_status,
            attempt_number=attempt_number,
            execution_timeout_seconds=exec_timeout,
            requested_by=actor_id,
            created_at=now,
            updated_at=now,
            expires_at=expires_at,
        )
        attempt = RecoveryAttemptDocument(
            attempt_id=attempt_id,
            job_id=job_id,
            incident_id=incident["incident_id"],
            application_id=incident["application_id"],
            service_id=incident["service_id"],
            agent_id=app.agent_id if app else None,
            policy_id=policy.policy_id if policy else None,
            approval_id=approval_id,
            action=action,
            executor=definition.executor,
            parameters=parameters,
            trigger_mode=trigger_mode,
            attempt_number=attempt_number,
            execution_status="PENDING",
            verification_status="PENDING" if definition.executor == "AGENT" else "NOT_APPLICABLE",
            outcome="PENDING",
            policy_decision=evaluation.model_dump(mode="json"),
            created_at=now,
            updated_at=now,
        )
        created = await self.store.create_recovery_bundle(job=job, attempt=attempt, approval=approval_doc)
        if not created:
            return None

        if approval_doc is not None:
            await self.db.incidents.update_one(
                {"incident_id": incident["incident_id"]},
                {"$set": {"recovery_status": "PENDING_APPROVAL", "updated_at": now}},
            )
            await self.store.record_audit(
                occurred_at=now,
                event_type="APPROVAL_REQUESTED",
                actor_type="SYSTEM" if actor_id == "system" else "USER",
                actor_id=actor_id,
                application_id=incident["application_id"],
                incident_id=incident["incident_id"],
                job_id=job_id,
                attempt_id=attempt_id,
                approval_id=approval_id,
                action=action.value,
                outcome="PENDING_APPROVAL",
                reason="Human approval required before dispatching recovery job",
            )
            await self.alerts.emit(
                dedupe_key=f"HUMAN_APPROVAL_REQUIRED:{approval_id}",
                alert_type="HUMAN_APPROVAL_REQUIRED",
                severity="WARNING",
                title=f"Human approval required ({action.value})",
                message=f"Approval {approval_id} requested for incident {incident['incident_id']}.",
                occurred_at=now,
                application_id=incident["application_id"],
                agent_id=incident.get("agent_id"),
                incident_id=incident["incident_id"],
                job_id=job_id,
                attempt_id=attempt_id,
                approval_id=approval_id,
                details={"action": action.value},
            )
            return {"job": job.model_dump(mode="json"), "attempt": attempt.model_dump(mode="json"),
                    "approval": approval_doc.model_dump(mode="json")}

        await self.db.incidents.update_one(
            {"incident_id": incident["incident_id"]},
            {"$set": {"recovery_status": "QUEUED", "updated_at": now}},
        )
        await self.store.record_audit(
            occurred_at=now,
            event_type="RECOVERY_AUTHORIZED",
            actor_type="SYSTEM" if actor_id == "system" else "USER",
            actor_id=actor_id,
            application_id=incident["application_id"],
            incident_id=incident["incident_id"],
            job_id=job_id,
            attempt_id=attempt_id,
            approval_id=approval_id,
            action=action.value,
            outcome="QUEUED",
            reason=manual_reason or "Policy authorized recovery execution",
            details={"trigger_mode": trigger_mode},
        )

        if definition.executor == "BACKEND":
            await self._execute_backend_job(job, now)
            job = await self.store.get_job(job_id) or job
            attempt = await self.store.get_attempt(attempt_id) or attempt

        return {"job": job.model_dump(mode="json"), "attempt": attempt.model_dump(mode="json")}

    async def _execute_backend_job(self, job: RecoveryJobDocument, now: datetime) -> None:
        stop = await self.store.emergency_stop_status(job.application_id)
        if stop["active"]:
            await self.db.recovery_jobs.update_one(
                {"job_id": job.job_id, "status": "QUEUED"},
                {"$set": {"status": "CANCELLED", "cancelled_at": now, "completed_at": now, "updated_at": now,
                           "cancellation_reason": "; ".join(stop["reasons"])}},
            )
            return

        claimed = await self.db.recovery_jobs.find_one_and_update(
            {"job_id": job.job_id, "status": "QUEUED"},
            {"$set": {"status": "RUNNING", "started_at": now, "updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if claimed is None:
            return

        await self.db.recovery_attempts.update_one(
            {"job_id": job.job_id},
            {"$set": {"execution_status": "RUNNING", "started_at": now, "updated_at": now}},
        )
        if job.action == RecoveryAction.ESCALATE_INCIDENT:
            reason = str(job.parameters.get("reason") or "Incident escalated for manual intervention")
            await self.db.recovery_jobs.update_one(
                {"job_id": job.job_id},
                {"$set": {"status": "SUCCEEDED", "completed_at": now, "updated_at": now}},
            )
            await self.db.recovery_attempts.update_one(
                {"job_id": job.job_id},
                {"$set": {"execution_status": "SUCCEEDED", "verification_status": "MANUAL_INTERVENTION_REQUIRED",
                           "outcome": "MANUAL_INTERVENTION_REQUIRED", "finished_at": now,
                           "duration_seconds": 0.0, "updated_at": now}},
            )
            await self.db.incidents.update_one(
                {"incident_id": job.incident_id, "status": "OPEN"},
                {"$set": {"manual_intervention_required": True, "recovery_status": "MANUAL_INTERVENTION_REQUIRED",
                           "updated_at": now}},
            )
            await self.store.record_audit(
                occurred_at=now, event_type="INCIDENT_ESCALATED", actor_type="SYSTEM", actor_id="recovery-engine",
                application_id=job.application_id, incident_id=job.incident_id, job_id=job.job_id,
                action=job.action.value, outcome="MANUAL_INTERVENTION_REQUIRED", reason=reason,
            )
            await self.alerts.emit(
                dedupe_key=f"RECOVERY_FAILED:{job.job_id}",
                alert_type="RECOVERY_FAILED",
                severity="HIGH",
                title="Incident escalated for manual intervention",
                message=reason,
                occurred_at=now,
                application_id=job.application_id,
                incident_id=job.incident_id,
                job_id=job.job_id,
                details={"action": job.action.value},
            )
            return

        await self.alerts.emit(
            dedupe_key=f"RECOVERY_STARTED:{job.job_id}",
            alert_type="RECOVERY_STARTED",
            severity="INFO",
            title=f"Recovery started ({job.action.value})",
            message=f"Executing {job.action.value} job {job.job_id} on backend.",
            occurred_at=now,
            application_id=job.application_id,
            incident_id=job.incident_id,
            job_id=job.job_id,
            details={"action": job.action.value},
        )

        # RESTORE_CONFIGURATION / ROLLBACK_CONFIGURATION
        target_version = job.parameters.get("version") or job.parameters.get("target_version")
        config_doc = await self.store.resolve_approved_config_version(
            job.application_id,
            version=target_version,
            before_latest=(job.action == RecoveryAction.ROLLBACK_CONFIGURATION and target_version is None),
        )
        app = await self.repo.application(job.application_id)
        if config_doc is None or app is None:
            await self.db.recovery_jobs.update_one(
                {"job_id": job.job_id},
                {"$set": {"status": "FAILED", "completed_at": now, "updated_at": now}},
            )
            await self.db.recovery_attempts.update_one(
                {"job_id": job.job_id},
                {"$set": {"execution_status": "FAILED", "verification_status": "MANUAL_INTERVENTION_REQUIRED",
                           "outcome": "EXECUTION_FAILED", "error_code": "CONFIG_VERSION_UNAVAILABLE",
                           "error_message": "Approved configuration version unavailable", "finished_at": now, "updated_at": now}},
            )
            await self.alerts.emit(
                dedupe_key=f"RECOVERY_FAILED:{job.job_id}",
                alert_type="RECOVERY_FAILED",
                severity="HIGH",
                title=f"Recovery failed ({job.action.value})",
                message="Approved configuration version unavailable.",
                occurred_at=now,
                application_id=job.application_id,
                incident_id=job.incident_id,
                job_id=job.job_id,
                details={"error_code": "CONFIG_VERSION_UNAVAILABLE"},
            )
            return

        updated_app = app.model_copy(
            update={
                "monitoring_interval_seconds": config_doc.monitoring_interval_seconds,
                "health_check_path": config_doc.health_check_path,
                "recovery_permissions": RecoveryPermissions(actions=set(config_doc.recovery_actions)),
            }
        )
        await self.repo.replace_application(updated_app, external_only=False)
        await self.db.recovery_jobs.update_one(
            {"job_id": job.job_id},
            {"$set": {"status": "SUCCEEDED", "completed_at": now, "updated_at": now}},
        )
        attempt = await self.db.recovery_attempts.find_one_and_update(
            {"job_id": job.job_id},
            {"$set": {"execution_status": "SUCCEEDED", "verification_status": "PENDING",
                       "outcome": "ACTION_EXECUTION_SUCCEEDED",
                       "agent_result": {"restored_version": config_doc.version, "sha256": config_doc.sha256},
                       "finished_at": now, "duration_seconds": 0.0, "updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        policy = await self.store.get_policy(job.application_id)
        verification = RecoveryVerificationDocument(
            verification_id=uuid4().hex,
            attempt_id=attempt["attempt_id"],
            job_id=job.job_id,
            incident_id=job.incident_id,
            application_id=job.application_id,
            service_id=job.service_id,
            status="PENDING",
            required_consecutive_healthy=policy.verification_consecutive_healthy if policy else 3,
            observed_consecutive_healthy=0,
            observed_after=now,
            timeout_at=now + timedelta(seconds=policy.verification_timeout_seconds if policy else 60),
            started_at=now,
            reason=f"Configuration restored to approved v{config_doc.version}; awaiting fresh health verification",
        )
        await self.store.create_verification(verification)
        await self.store.record_audit(
            occurred_at=now,
            event_type="CONFIG_ROLLED_BACK" if job.action == RecoveryAction.ROLLBACK_CONFIGURATION else "CONFIG_RESTORED",
            actor_type="SYSTEM",
            actor_id="recovery-engine",
            application_id=job.application_id,
            incident_id=job.incident_id,
            job_id=job.job_id,
            attempt_id=attempt["attempt_id"],
            action=job.action.value,
            outcome="ACTION_EXECUTION_SUCCEEDED",
            reason=f"Restored approved configuration version {config_doc.version}",
            details={"version_id": config_doc.version_id, "sha256": config_doc.sha256},
        )

    async def _handle_verification_failure(self, verification: RecoveryVerificationDocument, now: datetime) -> None:
        policy = await self.store.get_policy(verification.application_id)
        incident = await self.db.incidents.find_one({"incident_id": verification.incident_id})
        if policy and policy.rollback_on_verification_failure and incident and incident.get("status") == "OPEN":
            evaluation, _ = await self._evaluate(
                application_id=verification.application_id,
                incident=incident,
                evidence_observed_at=now,
                requested_action=RecoveryAction.ROLLBACK_CONFIGURATION.value,
                parameters={},
                trigger_mode="ROLLBACK",
                now=now,
            )
            if evaluation.decision == "AUTHORIZED":
                await self._dispatch_evaluated(
                    incident=incident,
                    evaluation=evaluation,
                    policy=policy,
                    action=RecoveryAction.ROLLBACK_CONFIGURATION,
                    parameters={},
                    trigger_mode="ROLLBACK",
                    actor_id="system",
                    idempotency_key=f"rollback:{verification.attempt_id}",
                    now=now,
                )
                return

        await self.store.record_audit(
            occurred_at=now,
            event_type="INCIDENT_ESCALATED",
            actor_type="SYSTEM",
            actor_id="recovery-verifier",
            application_id=verification.application_id,
            incident_id=verification.incident_id,
            job_id=verification.job_id,
            attempt_id=verification.attempt_id,
            outcome="MANUAL_INTERVENTION_REQUIRED",
            reason=f"Verification ended as {verification.status}; manual intervention required",
        )

    async def _expire_single_job(self, job: RecoveryJobDocument, now: datetime) -> None:
        await self.db.recovery_jobs.update_one(
            {"job_id": job.job_id, "status": {"$in": ["PENDING_APPROVAL", "QUEUED", "DISPATCHED"]}},
            {"$set": {"status": "EXPIRED", "completed_at": now, "updated_at": now,
                       "cancellation_reason": "Job expired before execution"}},
        )
        await self.db.recovery_attempts.update_one(
            {"job_id": job.job_id, "execution_status": "PENDING"},
            {"$set": {"execution_status": "EXPIRED", "verification_status": "NOT_APPLICABLE",
                       "outcome": "EXPIRED", "error_code": "JOB_EXPIRED",
                       "error_message": "Job expired before execution", "finished_at": now, "updated_at": now}},
        )
        event(logging.INFO, "recovery_job_expired", job_id=job.job_id)
