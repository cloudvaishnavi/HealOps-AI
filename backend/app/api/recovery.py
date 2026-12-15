"""Dashboard APIs for recovery policies, approvals, manual recovery, verification, emergency stop, and audit."""

from typing import Annotated, Literal

from fastapi import APIRouter, Query

from backend.app.api.dependencies import Administrator, Config, SignedIn, Store, Writer
from backend.app.authentication.security import utc_now
from backend.app.core.responses import ApiError, Response
from backend.app.recovery.registry import PROHIBITED_ACTIONS, SUPPORTED_ACTIONS
from backend.app.recovery.workflow import RecoveryCoordinator
from backend.app.repositories.recovery import RecoveryStore
from backend.app.schemas.applications import MonitoringMode
from backend.app.schemas.identity import Identifier
from backend.app.schemas.recovery import (
    ApprovalDecisionRequest,
    CancelJobRequest,
    ConfigurationVersionCreate,
    EmergencyStopRequest,
    ManualRecoveryRequest,
    RecoveryPolicyConfig,
    RecoveryPolicyDocument,
)
from backend.app.verification.verifier import evaluate_verification

router = APIRouter(tags=["Recovery"])


@router.get("/recovery/actions", response_model=Response[dict])
async def list_supported_actions(_: SignedIn):
    return Response(
        data={
            "supported_actions": [
                {
                    "action": item.action.value,
                    "risk_level": item.risk_level.value,
                    "executor": item.executor,
                    "default_requires_approval": item.default_requires_approval,
                    "requires_config_version": item.requires_config_version,
                    "requires_backup": item.requires_backup,
                    "description": item.description,
                }
                for item in SUPPORTED_ACTIONS.values()
            ],
            "prohibited_actions": sorted(PROHIBITED_ACTIONS),
        }
    )


@router.get("/recovery/policies/{application_id}", response_model=Response[dict])
async def get_policy(application_id: Identifier, _: SignedIn, repo: Store):
    app = await repo.application(application_id)
    if app is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application does not exist")
    store = RecoveryStore(repo.database)
    policy = await store.get_policy(application_id)
    if policy is None:
        default = RecoveryPolicyConfig().model_dump(mode="json")
        return Response(data={"configured": False, "application_id": application_id, **default})
    return Response(data={"configured": True, **policy.model_dump(mode="json")})


@router.put("/recovery/policies/{application_id}", response_model=Response[RecoveryPolicyDocument])
async def upsert_policy(application_id: Identifier, body: RecoveryPolicyConfig, user: Administrator, repo: Store):
    app = await repo.application(application_id)
    if app is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application does not exist")
    if app.monitoring_mode != MonitoringMode.MANAGED:
        raise ApiError(422, "MANAGED_REQUIRED", "Recovery policies apply only to MANAGED applications")
    unsupported = [action for action in body.allowed_actions if action not in SUPPORTED_ACTIONS]
    if unsupported:
        raise ApiError(422, "UNSUPPORTED_ACTION", "Recovery policy contains unsupported actions")
    now = utc_now()
    store = RecoveryStore(repo.database)
    policy = await store.upsert_policy(application_id, body, user.user_id, now)
    await store.record_audit(
        occurred_at=now,
        event_type="POLICY_UPDATED",
        actor_type="USER",
        actor_id=user.user_id,
        application_id=application_id,
        outcome="ALLOWED",
        reason="Recovery policy updated",
        details={
            "username": user.username,
            "enabled": policy.enabled,
            "auto_recovery_enabled": policy.auto_recovery_enabled,
            "allowed_actions": [a.value for a in policy.allowed_actions],
        },
    )
    return Response(data=policy)


@router.get("/recovery/jobs", response_model=Response[list[dict]])
async def list_jobs(
    _: SignedIn,
    repo: Store,
    application_id: Identifier | None = None,
    incident_id: Identifier | None = None,
    status: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0, le=5000)] = 0,
):
    store = RecoveryStore(repo.database)
    await store.expire_stale_records(utc_now())
    jobs = await store.list_jobs(
        application_id=application_id, incident_id=incident_id, status=status, limit=limit, offset=offset
    )
    return Response(data=[item.model_dump(mode="json") for item in jobs])


@router.get("/recovery/jobs/{job_id}", response_model=Response[dict])
async def get_job(job_id: Identifier, _: SignedIn, repo: Store):
    store = RecoveryStore(repo.database)
    await store.expire_stale_records(utc_now())
    job = await store.get_job(job_id)
    if job is None:
        raise ApiError(404, "JOB_NOT_FOUND", "Recovery job was not found")
    attempt = await store.get_attempt_by_job(job_id)
    verification = await store.get_verification(attempt.attempt_id) if attempt else None
    return Response(
        data={
            "job": job.model_dump(mode="json"),
            "attempt": attempt.model_dump(mode="json") if attempt else None,
            "verification": verification.model_dump(mode="json") if verification else None,
        }
    )


@router.post("/recovery/jobs/{job_id}/cancel", response_model=Response[dict])
async def cancel_job(job_id: Identifier, body: CancelJobRequest, user: Writer, repo: Store, config: Config):
    coordinator = RecoveryCoordinator(repo, config)
    job = await coordinator.cancel_job(user, job_id, body.reason, utc_now())
    return Response(data=job.model_dump(mode="json"))


@router.get("/recovery/attempts", response_model=Response[list[dict]])
async def list_attempts(
    _: SignedIn,
    repo: Store,
    application_id: Identifier | None = None,
    incident_id: Identifier | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0, le=5000)] = 0,
):
    store = RecoveryStore(repo.database)
    items = await store.list_attempts(
        application_id=application_id, incident_id=incident_id, limit=limit, offset=offset
    )
    return Response(data=[item.model_dump(mode="json") for item in items])


@router.get("/incidents/{incident_id}/recovery", response_model=Response[dict])
async def incident_recovery_history(incident_id: Identifier, _: SignedIn, repo: Store):
    incident = await repo.database.incidents.find_one({"incident_id": incident_id})
    if incident is None:
        raise ApiError(404, "INCIDENT_NOT_FOUND", "Incident was not found")
    store = RecoveryStore(repo.database)
    await store.expire_stale_records(utc_now())
    jobs = await store.list_jobs(incident_id=incident_id, limit=50)
    attempts = await store.list_attempts(incident_id=incident_id, limit=50)
    approvals = await store.list_approvals(incident_id=incident_id, limit=50)
    verifications = await store.list_verifications(incident_id=incident_id, limit=50)
    audit = await store.list_audit(incident_id=incident_id, limit=100)
    return Response(
        data={
            "incident_id": incident_id,
            "incident_status": incident.get("status"),
            "policy_status": incident.get("policy_status"),
            "policy_action": incident.get("policy_action"),
            "policy_reasons": incident.get("policy_reasons", []),
            "recovery_status": incident.get("recovery_status"),
            "manual_intervention_required": bool(incident.get("manual_intervention_required", False)),
            "jobs": [item.model_dump(mode="json") for item in jobs],
            "attempts": [item.model_dump(mode="json") for item in attempts],
            "approvals": [item.model_dump(mode="json") for item in approvals],
            "verifications": [item.model_dump(mode="json") for item in verifications],
            "audit_events": [item.model_dump(mode="json") for item in audit],
        }
    )


@router.get("/recovery/approvals", response_model=Response[list[dict]])
async def list_approvals(
    _: SignedIn,
    repo: Store,
    application_id: Identifier | None = None,
    incident_id: Identifier | None = None,
    status: Literal["PENDING", "APPROVED", "REJECTED", "EXPIRED", "CONSUMED", "CANCELLED"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0, le=5000)] = 0,
):
    store = RecoveryStore(repo.database)
    await store.expire_stale_records(utc_now())
    items = await store.list_approvals(
        application_id=application_id, incident_id=incident_id, status=status, limit=limit, offset=offset
    )
    return Response(data=[item.model_dump(mode="json") for item in items])


@router.post("/recovery/approvals/{approval_id}/approve", response_model=Response[dict])
async def approve_recovery(
    approval_id: Identifier, body: ApprovalDecisionRequest, user: Writer, repo: Store, config: Config
):
    coordinator = RecoveryCoordinator(repo, config)
    return Response(data=await coordinator.decide_approval(user, approval_id, "APPROVE", body, utc_now()))


@router.post("/recovery/approvals/{approval_id}/reject", response_model=Response[dict])
async def reject_recovery(
    approval_id: Identifier, body: ApprovalDecisionRequest, user: Writer, repo: Store, config: Config
):
    coordinator = RecoveryCoordinator(repo, config)
    return Response(data=await coordinator.decide_approval(user, approval_id, "REJECT", body, utc_now()))


@router.post("/recovery/manual", status_code=201, response_model=Response[dict])
async def manual_recovery(body: ManualRecoveryRequest, user: Writer, repo: Store, config: Config):
    coordinator = RecoveryCoordinator(repo, config)
    return Response(data=await coordinator.request_manual_recovery(user, body, utc_now()))


@router.get("/recovery/verifications", response_model=Response[list[dict]])
async def list_verifications(
    _: SignedIn,
    repo: Store,
    application_id: Identifier | None = None,
    incident_id: Identifier | None = None,
    status: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0, le=5000)] = 0,
):
    store = RecoveryStore(repo.database)
    items = await store.list_verifications(
        application_id=application_id, incident_id=incident_id, status=status, limit=limit, offset=offset
    )
    return Response(data=[item.model_dump(mode="json") for item in items])


@router.get("/recovery/verifications/{attempt_id}", response_model=Response[dict])
async def get_verification(attempt_id: Identifier, _: SignedIn, repo: Store):
    store = RecoveryStore(repo.database)
    verification = await store.get_verification(attempt_id)
    if verification is None:
        raise ApiError(404, "VERIFICATION_NOT_FOUND", "Recovery verification was not found")
    return Response(data=verification.model_dump(mode="json"))


@router.post("/recovery/verifications/{attempt_id}/evaluate", response_model=Response[dict])
async def evaluate_verification_now(attempt_id: Identifier, _: Writer, repo: Store, config: Config):
    store = RecoveryStore(repo.database)
    verification = await store.get_verification(attempt_id)
    if verification is None:
        raise ApiError(404, "VERIFICATION_NOT_FOUND", "Recovery verification was not found")
    updated = await RecoveryCoordinator(repo, config).evaluate_verification_record(verification, utc_now())
    return Response(data=updated.model_dump(mode="json"))


@router.get("/recovery/emergency-stop", response_model=Response[dict])
async def emergency_stop_status(
    _: SignedIn, repo: Store, application_id: Identifier | None = None
):
    store = RecoveryStore(repo.database)
    return Response(data=await store.emergency_stop_status(application_id))


@router.post("/recovery/emergency-stop", response_model=Response[dict])
async def activate_emergency_stop(body: EmergencyStopRequest, user: Writer, repo: Store):
    if body.application_id is not None and await repo.application(body.application_id) is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application does not exist")
    store = RecoveryStore(repo.database)
    result = await store.activate_emergency_stop(
        application_id=body.application_id, actor=user, reason=body.reason, now=utc_now()
    )
    return Response(data=result)


@router.post("/recovery/emergency-stop/resume", response_model=Response[dict])
async def resume_emergency_stop(body: EmergencyStopRequest, user: Administrator, repo: Store):
    if body.application_id is not None and await repo.application(body.application_id) is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application does not exist")
    store = RecoveryStore(repo.database)
    result = await store.resume_emergency_stop(
        application_id=body.application_id, actor=user, reason=body.reason, now=utc_now()
    )
    return Response(
        data={
            "resumed": True,
            "scope": f"APP:{body.application_id}" if body.application_id else "GLOBAL",
            "stop": result.model_dump(mode="json") if result else None,
        }
    )


@router.get("/recovery/audit", response_model=Response[list[dict]])
async def list_audit_events(
    _: SignedIn,
    repo: Store,
    application_id: Identifier | None = None,
    incident_id: Identifier | None = None,
    event_type: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=5000)] = 0,
):
    store = RecoveryStore(repo.database)
    items = await store.list_audit(
        application_id=application_id, incident_id=incident_id, event_type=event_type, limit=limit, offset=offset
    )
    return Response(data=[item.model_dump(mode="json") for item in items])


@router.get("/recovery/applications/{application_id}/configurations", response_model=Response[list[dict]])
async def list_configuration_versions(application_id: Identifier, _: SignedIn, repo: Store):
    if await repo.application(application_id) is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application does not exist")
    store = RecoveryStore(repo.database)
    items = await store.list_config_versions(application_id)
    return Response(data=[item.model_dump(mode="json") for item in items])


@router.post("/recovery/applications/{application_id}/configurations", status_code=201, response_model=Response[dict])
async def create_configuration_version(
    application_id: Identifier, body: ConfigurationVersionCreate, user: Administrator, repo: Store
):
    app = await repo.application(application_id)
    if app is None:
        raise ApiError(404, "APPLICATION_NOT_FOUND", "Application does not exist")
    if app.monitoring_mode != MonitoringMode.MANAGED:
        raise ApiError(422, "MANAGED_REQUIRED", "Configuration versioning applies only to MANAGED applications")
    now = utc_now()
    store = RecoveryStore(repo.database)
    doc = await store.create_config_version(application_id, body, user.user_id, now)
    await store.record_audit(
        occurred_at=now,
        event_type="CONFIG_VERSION_SAVED",
        actor_type="USER",
        actor_id=user.user_id,
        application_id=application_id,
        outcome="ALLOWED",
        reason=f"Saved configuration version {doc.version}",
        details={"version_id": doc.version_id, "approved": doc.approved, "sha256": doc.sha256},
    )
    return Response(data=doc.model_dump(mode="json"))
