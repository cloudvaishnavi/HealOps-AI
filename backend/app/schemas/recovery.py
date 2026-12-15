"""Pydantic contracts for Phase E recovery policies, jobs, approvals, verifications, and audit events."""

from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from backend.app.safety.permissions import RecoveryAction, RiskLevel
from backend.app.schemas.identity import Identifier, StrictInput

PolicyDecisionStatus = Literal["AUTHORIZED", "APPROVAL_REQUIRED", "DENIED", "UNSUPPORTED"]
TriggerMode = Literal["AUTOMATIC", "MANUAL", "ROLLBACK"]
JobStatus = Literal[
    "PENDING_APPROVAL",
    "QUEUED",
    "DISPATCHED",
    "ACKNOWLEDGED",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "EXPIRED",
    "CANCELLED",
    "REJECTED",
]
ACTIVE_JOB_STATUSES = ("PENDING_APPROVAL", "QUEUED", "DISPATCHED", "ACKNOWLEDGED", "RUNNING")
DISPATCHABLE_JOB_STATUSES = ("QUEUED", "DISPATCHED")
ExecutionStatus = Literal[
    "PENDING",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "TIMED_OUT",
    "EXPIRED",
    "CANCELLED",
    "REJECTED_BY_AGENT",
]
VerificationStatus = Literal[
    "PENDING",
    "VERIFIED",
    "FAILED",
    "TIMED_OUT",
    "MANUAL_INTERVENTION_REQUIRED",
    "NOT_APPLICABLE",
]
AttemptOutcome = Literal[
    "PENDING",
    "ACTION_EXECUTION_SUCCEEDED",
    "RECOVERY_VERIFIED",
    "RECOVERY_VERIFICATION_FAILED",
    "VERIFICATION_TIMED_OUT",
    "MANUAL_INTERVENTION_REQUIRED",
    "EXECUTION_FAILED",
    "CANCELLED",
    "EXPIRED",
]


class RecoveryPolicyConfig(StrictInput):
    enabled: bool = False
    auto_recovery_enabled: bool = False
    allowed_actions: list[RecoveryAction] = Field(default_factory=list, max_length=16)
    approval_required_actions: list[RecoveryAction] = Field(
        default_factory=lambda: [
            RecoveryAction.RESTORE_CONFIGURATION,
            RecoveryAction.ROLLBACK_CONFIGURATION,
            RecoveryAction.RESTORE_BACKUP,
        ],
        max_length=16,
    )
    require_approval_for_risk_levels: list[RiskLevel] = Field(
        default_factory=lambda: [RiskLevel.HIGH],
        max_length=4,
    )
    max_attempts_per_incident: int = Field(default=3, ge=1, le=10)
    max_attempts_per_hour: int = Field(default=5, ge=1, le=50)
    cooldown_seconds: int = Field(default=60, ge=5, le=3600)
    job_ttl_seconds: int = Field(default=120, ge=15, le=900)
    execution_timeout_seconds: int = Field(default=30, ge=5, le=300)
    verification_timeout_seconds: int = Field(default=60, ge=10, le=600)
    verification_consecutive_healthy: int = Field(default=3, ge=1, le=10)
    max_observation_age_seconds: int = Field(default=55, ge=10, le=300)
    approval_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    rollback_on_verification_failure: bool = False


class RecoveryPolicyDocument(RecoveryPolicyConfig):
    policy_id: Identifier
    application_id: Identifier
    updated_by: Identifier | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class PolicyReason(BaseModel):
    code: str
    message: str


class PolicyEvaluation(BaseModel):
    decision: PolicyDecisionStatus
    action: str | None = None
    risk_level: RiskLevel | None = None
    requires_approval: bool = True
    reasons: list[PolicyReason]
    checks: dict[str, bool]
    evaluated_at: AwareDatetime


class RecoveryJobDocument(BaseModel):
    job_id: Identifier
    idempotency_key: str = Field(min_length=8, max_length=160)
    application_id: Identifier
    service_id: Identifier
    incident_id: Identifier
    agent_id: Identifier | None = None
    policy_id: Identifier | None = None
    approval_id: Identifier | None = None
    action: RecoveryAction
    executor: Literal["AGENT", "BACKEND"]
    parameters: dict[str, Any] = Field(default_factory=dict)
    trigger_mode: TriggerMode
    risk_level: RiskLevel
    status: JobStatus
    attempt_number: int = Field(ge=1)
    execution_timeout_seconds: int = Field(ge=5, le=300)
    requested_by: Identifier | Literal["system"]
    created_at: AwareDatetime
    updated_at: AwareDatetime
    expires_at: AwareDatetime
    dispatched_at: AwareDatetime | None = None
    acknowledged_at: AwareDatetime | None = None
    started_at: AwareDatetime | None = None
    completed_at: AwareDatetime | None = None
    cancelled_at: AwareDatetime | None = None
    cancellation_reason: str | None = None


class RecoveryAttemptDocument(BaseModel):
    attempt_id: Identifier
    job_id: Identifier
    incident_id: Identifier
    application_id: Identifier
    service_id: Identifier
    agent_id: Identifier | None = None
    policy_id: Identifier | None = None
    approval_id: Identifier | None = None
    action: RecoveryAction
    executor: Literal["AGENT", "BACKEND"]
    parameters: dict[str, Any] = Field(default_factory=dict)
    trigger_mode: TriggerMode
    attempt_number: int = Field(ge=1)
    execution_status: ExecutionStatus
    verification_status: VerificationStatus
    outcome: AttemptOutcome
    policy_decision: dict[str, Any]
    agent_result: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    duration_seconds: float | None = Field(default=None, ge=0)
    created_at: AwareDatetime
    updated_at: AwareDatetime


class ApprovalDocument(BaseModel):
    approval_id: Identifier
    job_id: Identifier
    incident_id: Identifier
    application_id: Identifier
    service_id: Identifier
    action: RecoveryAction
    parameters: dict[str, Any] = Field(default_factory=dict)
    trigger_mode: TriggerMode
    status: Literal["PENDING", "APPROVED", "REJECTED", "EXPIRED", "CONSUMED", "CANCELLED"]
    requested_by: Identifier | Literal["system"]
    requested_at: AwareDatetime
    expires_at: AwareDatetime
    decided_by: Identifier | None = None
    decided_by_username: str | None = None
    decided_by_role: str | None = None
    decided_at: AwareDatetime | None = None
    decision_reason: str | None = None
    consumed_at: AwareDatetime | None = None


class ApprovalDecisionRequest(StrictInput):
    reason: str = Field(min_length=3, max_length=256)
    ttl_seconds: int | None = Field(default=None, ge=30, le=3600)


class ManualRecoveryRequest(StrictInput):
    incident_id: Identifier
    action: str = Field(min_length=1, max_length=64)
    parameters: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(min_length=3, max_length=256)


class CancelJobRequest(StrictInput):
    reason: str = Field(default="Cancelled by authorized user", min_length=3, max_length=256)


class VerificationCheckSample(BaseModel):
    observed_at: AwareDatetime
    healthy: bool
    probe_status: str
    http_status: int | None = None
    process_status: str | None = None
    error_rate: float | None = None
    telemetry_event_ids: list[str] = Field(default_factory=list)


class RecoveryVerificationDocument(BaseModel):
    verification_id: Identifier
    attempt_id: Identifier
    job_id: Identifier
    incident_id: Identifier
    application_id: Identifier
    service_id: Identifier
    status: VerificationStatus
    required_consecutive_healthy: int = Field(ge=1)
    observed_consecutive_healthy: int = Field(default=0, ge=0)
    observed_after: AwareDatetime
    timeout_at: AwareDatetime
    started_at: AwareDatetime
    verified_at: AwareDatetime | None = None
    completed_at: AwareDatetime | None = None
    checks: list[VerificationCheckSample] = Field(default_factory=list)
    reason: str


class EmergencyStopRequest(StrictInput):
    application_id: Identifier | None = None
    reason: str = Field(min_length=3, max_length=256)


class EmergencyStopDocument(BaseModel):
    scope: str
    application_id: Identifier | None = None
    active: bool
    reason: str
    activated_by: Identifier
    activated_by_username: str | None = None
    activated_at: AwareDatetime
    resumed_by: Identifier | None = None
    resumed_by_username: str | None = None
    resumed_at: AwareDatetime | None = None
    resume_reason: str | None = None
    updated_at: AwareDatetime


class AuditEventDocument(BaseModel):
    event_id: Identifier
    occurred_at: AwareDatetime
    event_type: str
    actor_type: Literal["USER", "SYSTEM", "AGENT"]
    actor_id: str
    application_id: Identifier | None = None
    incident_id: Identifier | None = None
    job_id: Identifier | None = None
    attempt_id: Identifier | None = None
    approval_id: Identifier | None = None
    action: str | None = None
    outcome: str
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)


class ConfigurationVersionCreate(StrictInput):
    monitoring_interval_seconds: int = Field(ge=5, le=3600)
    health_check_path: str = Field(min_length=1, max_length=512)
    recovery_actions: list[RecoveryAction] = Field(default_factory=list, max_length=16)
    approved: bool = True
    notes: str = Field(default="Saved configuration snapshot", min_length=1, max_length=256)


class ConfigurationVersionDocument(BaseModel):
    version_id: Identifier
    application_id: Identifier
    version: int = Field(ge=1)
    monitoring_interval_seconds: int
    health_check_path: str
    recovery_actions: list[RecoveryAction]
    approved: bool
    notes: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_by: Identifier
    created_at: AwareDatetime
