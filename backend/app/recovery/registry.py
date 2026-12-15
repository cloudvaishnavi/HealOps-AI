"""Restricted registry of validated recovery actions."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.app.safety.permissions import RecoveryAction, RiskLevel
from backend.app.schemas.identity import Identifier

PROHIBITED_ACTIONS = frozenset({
    "DELETE_DATABASE",
    "DELETE_APPLICATION",
    "DELETE_USER_DATA",
    "EXECUTE_ARBITRARY_COMMAND",
    "MODIFY_PRODUCTION_CODE",
    "MODIFY_SOURCE_CODE",
    "DISABLE_SECURITY",
    "KILL_UNRELATED_PROCESS",
    "SHELL_COMMAND",
    "RUN_SCRIPT",
})


class StrictParams(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class RestartServiceParams(StrictParams):
    grace_seconds: float = Field(default=5.0, ge=1.0, le=30.0)


class RetryWithBackoffParams(StrictParams):
    target_probe: str = Field(default="health", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    max_retries: int = Field(default=3, ge=1, le=5)
    backoff_seconds: float = Field(default=1.0, ge=0.2, le=10.0)


class RestoreConfigurationParams(StrictParams):
    version: int | None = Field(default=None, ge=1)


class RollbackConfigurationParams(StrictParams):
    target_version: int | None = Field(default=None, ge=1)


class RestoreBackupParams(StrictParams):
    backup_id: Identifier | None = None


class EscalateIncidentParams(StrictParams):
    reason: str = Field(default="Manual intervention required", min_length=3, max_length=256)


@dataclass(frozen=True)
class ActionDefinition:
    action: RecoveryAction
    risk_level: RiskLevel
    executor: Literal["AGENT", "BACKEND"]
    default_requires_approval: bool
    requires_config_version: bool
    requires_backup: bool
    parameter_model: type[StrictParams]
    description: str


SUPPORTED_ACTIONS: dict[RecoveryAction, ActionDefinition] = {
    RecoveryAction.RESTART_SERVICE: ActionDefinition(
        action=RecoveryAction.RESTART_SERVICE,
        risk_level=RiskLevel.MEDIUM,
        executor="AGENT",
        default_requires_approval=False,
        requires_config_version=False,
        requires_backup=False,
        parameter_model=RestartServiceParams,
        description="Restart a configured managed application process using its locally configured startup definition.",
    ),
    RecoveryAction.RETRY_WITH_BACKOFF: ActionDefinition(
        action=RecoveryAction.RETRY_WITH_BACKOFF,
        risk_level=RiskLevel.LOW,
        executor="AGENT",
        default_requires_approval=False,
        requires_config_version=False,
        requires_backup=False,
        parameter_model=RetryWithBackoffParams,
        description="Retry an explicitly configured read-only health or readiness probe with bounded backoff.",
    ),
    RecoveryAction.RESTORE_CONFIGURATION: ActionDefinition(
        action=RecoveryAction.RESTORE_CONFIGURATION,
        risk_level=RiskLevel.MEDIUM,
        executor="BACKEND",
        default_requires_approval=True,
        requires_config_version=True,
        requires_backup=False,
        parameter_model=RestoreConfigurationParams,
        description="Restore a previously approved non-secret application configuration version.",
    ),
    RecoveryAction.ROLLBACK_CONFIGURATION: ActionDefinition(
        action=RecoveryAction.ROLLBACK_CONFIGURATION,
        risk_level=RiskLevel.MEDIUM,
        executor="BACKEND",
        default_requires_approval=True,
        requires_config_version=True,
        requires_backup=False,
        parameter_model=RollbackConfigurationParams,
        description="Roll back the most recent configuration change to the previous approved configuration version.",
    ),
    RecoveryAction.RESTORE_BACKUP: ActionDefinition(
        action=RecoveryAction.RESTORE_BACKUP,
        risk_level=RiskLevel.HIGH,
        executor="BACKEND",
        default_requires_approval=True,
        requires_config_version=False,
        requires_backup=True,
        parameter_model=RestoreBackupParams,
        description="Restore a verified application backup record where supported.",
    ),
    RecoveryAction.ESCALATE_INCIDENT: ActionDefinition(
        action=RecoveryAction.ESCALATE_INCIDENT,
        risk_level=RiskLevel.NONE,
        executor="BACKEND",
        default_requires_approval=False,
        requires_config_version=False,
        requires_backup=False,
        parameter_model=EscalateIncidentParams,
        description="Escalate an incident and mark it as requiring manual human intervention.",
    ),
}


@dataclass(frozen=True)
class ActionValidation:
    status: Literal["SUPPORTED", "UNSUPPORTED", "PROHIBITED", "INVALID_PARAMETERS"]
    action: RecoveryAction | None
    definition: ActionDefinition | None
    parameters: dict
    reason: str


def validate_action(raw_action: str | None, raw_parameters: dict | None = None) -> ActionValidation:
    if not isinstance(raw_action, str) or not raw_action.strip():
        return ActionValidation("UNSUPPORTED", None, None, {}, "Recovery action identifier is missing or empty")
    normalized = raw_action.strip().upper()
    if normalized in PROHIBITED_ACTIONS:
        return ActionValidation("PROHIBITED", None, None, {}, f"Action '{normalized}' is explicitly prohibited")
    try:
        action = RecoveryAction(normalized)
    except ValueError:
        return ActionValidation("UNSUPPORTED", None, None, {}, f"Action '{normalized}' is not in the recovery registry")
    definition = SUPPORTED_ACTIONS[action]
    try:
        validated = definition.parameter_model.model_validate(raw_parameters or {})
    except ValidationError:
        return ActionValidation("INVALID_PARAMETERS", action, definition, {}, f"Invalid parameters for '{action.value}'")
    return ActionValidation("SUPPORTED", action, definition, validated.model_dump(mode="json"), "Validated action")
