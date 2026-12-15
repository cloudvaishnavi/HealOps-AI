from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, FiniteFloat, JsonValue

from backend.app.intelligence.contracts import ModelResult
from backend.app.safety.permissions import RecoveryAction
from backend.app.schemas.identity import Identifier, Name


class Record(BaseModel):
    record_id: Identifier
    created_at: AwareDatetime


class ApplicationRecord(Record):
    application_id: Identifier


class Service(ApplicationRecord):
    name: Name
    agent_id: Identifier | None = None


class Dependency(ApplicationRecord):
    source_service_id: Identifier
    target_service_id: Identifier


class HealthCheck(ApplicationRecord):
    service_id: Identifier | None = None
    status: Literal["HEALTHY", "UNHEALTHY", "UNREACHABLE", "REDIRECT_BLOCKED"]
    http_status: int | None = Field(default=None, ge=100, le=599)
    latency_ms: FiniteFloat | None = Field(default=None, ge=0)


class SystemMetric(ApplicationRecord):
    service_id: Identifier | None = None
    name: Name
    value: FiniteFloat
    unit: Name


class ErrorLog(ApplicationRecord):
    service_id: Identifier | None = None
    severity: Literal["WARNING", "ERROR", "CRITICAL"]
    message: str
    source: Name


class Incident(ApplicationRecord):
    service_id: Identifier | None = None
    status: Literal["OPEN", "RESOLVED"]
    resolved_at: AwareDatetime | None = None


class RootCauseAnalysis(ApplicationRecord):
    incident_id: Identifier
    service_id: Identifier | None = None
    evidence_ids: list[Identifier]


class RecoveryPolicy(ApplicationRecord):
    action: RecoveryAction
    approval_required: Literal[True] = True
    enabled: bool = False


class RecoveryAttempt(ApplicationRecord):
    incident_id: Identifier
    policy_id: Identifier
    status: Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED", "BLOCKED"]


class RecoveryVerification(ApplicationRecord):
    attempt_id: Identifier
    health_check_ids: list[Identifier]
    status: Literal["PASSED", "FAILED", "INCONCLUSIVE"]


class ConfigurationVersion(ApplicationRecord):
    service_id: Identifier
    version: int = Field(ge=1)
    backup_id: Identifier


class ResourceBackup(ApplicationRecord):
    storage_key: Name
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Approval(ApplicationRecord):
    attempt_id: Identifier
    decided_by: Identifier | None = None
    status: Literal["PENDING", "APPROVED", "DENIED"]


class AuditLog(Record):
    actor_id: Identifier
    action: Name
    resource_id: Identifier
    outcome: Literal["ALLOWED", "DENIED", "FAILED"]


class Notification(Record):
    user_id: Identifier
    incident_id: Identifier
    read_at: AwareDatetime | None = None


class ChaosExperiment(ApplicationRecord):
    status: Literal["DISABLED"] = "DISABLED"
    name: Name


class Prediction(ApplicationRecord, ModelResult[JsonValue]):
    model_id: Identifier


class ModelRegistry(Record):
    name: Name
    version: Name
    artifact_key: Name | None = None
    status: Literal["MODEL_NOT_READY"] = "MODEL_NOT_READY"


class CircuitBreaker(ApplicationRecord):
    policy_id: Identifier
    state: Literal["CLOSED", "OPEN", "HALF_OPEN"]


class StoredSetting(Record):
    key: Name
    value: JsonValue
