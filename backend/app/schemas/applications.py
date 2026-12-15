from enum import StrEnum
from typing import Literal

from pydantic import AnyHttpUrl, AwareDatetime, BaseModel, Field, field_validator, model_validator

from backend.app.safety.permissions import RecoveryPermissions
from backend.app.schemas.identity import Identifier, Name, StrictInput


class MonitoringMode(StrEnum):
    EXTERNAL = "EXTERNAL"
    MANAGED = "MANAGED"


class ApplicationConfig(StrictInput):
    name: Name
    base_url: AnyHttpUrl
    health_check_path: str = Field(default="/health", max_length=512)
    monitoring_mode: MonitoringMode
    agent_id: Identifier | None = None
    monitoring_interval_seconds: int = Field(default=30, ge=5, le=3600)
    technology: Name
    sandbox: bool = False
    recovery_permissions: RecoveryPermissions = Field(default_factory=RecoveryPermissions)

    @field_validator("base_url", mode="before")
    @classmethod
    def validate_raw_url(cls, value):
        if isinstance(value, str) and any(
            character.isspace() or ord(character) < 32 or character in "\\\x7f"
            for character in value
        ):
            raise ValueError("Base URL contains unsafe characters")
        return value

    @field_validator("base_url")
    @classmethod
    def validate_url(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        if (
            value.username is not None
            or value.password is not None
            or value.query is not None
            or value.fragment is not None
            or value.port == 0
        ):
            raise ValueError("Base URL must omit credentials, queries, fragments and port zero")
        return value

    @field_validator("health_check_path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        if not value.startswith("/") or value.startswith("//") or any(
            character.isspace() or ord(character) < 32 or character in "\\?#\x7f"
            for character in value
        ):
            raise ValueError("Health check path must be an absolute path without a query or fragment")
        return value

    @model_validator(mode="after")
    def validate_mode(self) -> "ApplicationConfig":
        if self.monitoring_mode == MonitoringMode.EXTERNAL:
            if self.agent_id or self.recovery_permissions.actions:
                raise ValueError("External monitoring permits neither agent binding nor recovery")
        elif not self.agent_id:
            raise ValueError("Managed monitoring requires an agent ID")
        return self

    @property
    def health_url(self) -> str:
        return str(self.base_url).rstrip("/") + self.health_check_path


class ApplicationDocument(ApplicationConfig):
    application_id: Identifier
    registered_at: AwareDatetime


class ManagedTarget(BaseModel):
    application_id: Identifier
    health_url: AnyHttpUrl
    monitoring_interval_seconds: int


class ProbeResult(BaseModel):
    checked_at: AwareDatetime
    status: Literal["HEALTHY", "UNHEALTHY", "UNREACHABLE", "REDIRECT_BLOCKED"]
    http_status: int | None = None
