from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class RecoveryAction(StrEnum):
    RESTART_SERVICE = "RESTART_SERVICE"
    RETRY_WITH_BACKOFF = "RETRY_WITH_BACKOFF"
    RESTORE_CONFIGURATION = "RESTORE_CONFIGURATION"
    ROLLBACK_CONFIGURATION = "ROLLBACK_CONFIGURATION"
    RESTORE_BACKUP = "RESTORE_BACKUP"
    ESCALATE_INCIDENT = "ESCALATE_INCIDENT"


class RiskLevel(StrEnum):
    NONE = "NONE"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class RecoveryPermissions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actions: set[RecoveryAction] = Field(default_factory=set)
