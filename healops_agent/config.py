import ipaddress
import tomllib
from pathlib import Path
from typing import Literal

import httpx
from pydantic import Field, field_validator, model_validator

from .protocol import AgentRecoveryAction, Id, Label, WireModel
from .redaction import redact


def endpoint(raw: str, allow_local: bool, *, origin: bool = False) -> httpx.URL:
    if any(character.isspace() or ord(character) < 32 or character in "\\\x7f" for character in raw):
        raise ValueError("Endpoint contains invalid characters")
    url = httpx.URL(raw)
    if not url.host or url.port == 0 or url.userinfo or url.query or url.fragment:
        raise ValueError("Endpoint requires a host and must omit credentials, query strings and fragments")
    if origin and url.path != "/":
        raise ValueError("Backend URL must be an origin")
    if url.scheme == "https":
        return url
    if allow_local and url.scheme == "http":
        try:
            if ipaddress.ip_address(url.host).is_loopback:
                return url
        except ValueError:
            pass
    raise ValueError("HTTPS is required unless HTTP loopback development access is enabled")


def local_path(path: Path) -> Path:
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ValueError("Use an absolute local filesystem path")
    return path


class TargetProbe(WireModel):
    name: Label
    category: str = Field(pattern=r"^(readiness|dependency|database)$")
    url: str = Field(max_length=1024)


class ProcessTarget(WireModel):
    executable: Path
    pid: int | None = Field(default=None, gt=0)
    pid_file: Path | None = None
    required_arguments: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def explicit_identity(self):
        if (self.pid is None) == (self.pid_file is None):
            raise ValueError("Specify either pid or pid_file")
        local_path(self.executable)
        if self.pid_file is not None:
            local_path(self.pid_file)
        return self


class LogSource(WireModel):
    name: Label
    service: Label
    path: Path
    start_at_beginning: bool = False
    approved_messages: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("path")
    @classmethod
    def explicit_path(cls, value):
        return local_path(value)

    @field_validator("approved_messages")
    @classmethod
    def safe_templates(cls, messages):
        if any(not 1 <= len(message) <= 512 or redact(message) != message for message in messages):
            raise ValueError("Approved messages must be bounded and already redacted")
        return messages


class MetricsEndpoint(WireModel):
    url: str = Field(max_length=1024)
    keys: list[Label] = Field(min_length=1, max_length=16)


class RestartDefinition(WireModel):
    executable: Path
    arguments: list[str] = Field(default_factory=list, max_length=16)
    working_directory: Path
    pid_file: Path | None = None
    stop_timeout_seconds: float = Field(default=5.0, ge=1.0, le=30.0)
    startup_wait_seconds: float = Field(default=2.0, ge=0.2, le=15.0)
    environment: dict[str, str] = Field(default_factory=dict, max_length=16)

    @model_validator(mode="after")
    def validate_restart(self):
        local_path(self.executable)
        local_path(self.working_directory)
        if self.pid_file is not None:
            local_path(self.pid_file)
        for arg in self.arguments:
            if not arg or len(arg) > 256 or any(ord(c) < 32 or c == "\x7f" for c in arg):
                raise ValueError("Restart argument contains unsafe characters")
        for key, value in self.environment.items():
            if not key.isascii() or not key.replace("_", "").isalnum() or any(ord(c) < 32 for c in value):
                raise ValueError("Restart environment contains unsafe key or value")
        return self


class RetryDefinition(WireModel):
    target_probe: Label = "health"
    max_retries: int = Field(default=3, ge=1, le=5)
    backoff_seconds: float = Field(default=1.0, ge=0.2, le=10.0)


class RecoveryConfig(WireModel):
    enabled: bool = False
    allowed_actions: list[AgentRecoveryAction] = Field(default_factory=list, max_length=4)
    restart: RestartDefinition | None = None
    retry: RetryDefinition | None = None

    @model_validator(mode="after")
    def validate_recovery(self):
        if "RESTART_SERVICE" in self.allowed_actions and self.restart is None:
            raise ValueError("RESTART_SERVICE requires a locally configured [applications.recovery.restart] block")
        return self


class Application(WireModel):
    application_id: Id
    service: Label
    health_url: str = Field(max_length=1024)
    interval_seconds: int | None = Field(default=None, ge=5, le=3600)
    timeout_seconds: float = Field(default=4, ge=0.1, le=15)
    process: ProcessTarget | None = None
    probes: list[TargetProbe] = Field(default_factory=list, max_length=8)
    metrics: MetricsEndpoint | None = None
    logs: list[LogSource] = Field(default_factory=list, max_length=8)
    recovery: RecoveryConfig | None = None

    @model_validator(mode="after")
    def unique_sources(self):
        names = [probe.name for probe in self.probes]
        if len(set(names)) != len(names) or {"health", "metrics"}.intersection(names):
            raise ValueError("Optional probe names must be unique and distinct from reserved names")
        if len({log.name for log in self.logs}) != len(self.logs) or len({log.path for log in self.logs}) != len(self.logs):
            raise ValueError("Log source names and paths must be unique per application")
        if self.recovery and self.recovery.retry and self.recovery.retry.target_probe not in {"health", *names}:
            raise ValueError("Recovery retry target_probe must match 'health' or a configured probe name")
        return self


class AgentConfig(WireModel):
    backend_url: str = Field(max_length=1024)
    allow_http_loopback: bool = False
    websocket_heartbeat: bool = True
    heartbeat_seconds: float = Field(default=15, ge=2, le=60)
    assignment_refresh_seconds: float = Field(default=15, ge=2, le=300)
    recovery_poll_seconds: float = Field(default=2.0, ge=0.5, le=60.0)
    offline_assignment_seconds: int = Field(default=300, ge=0, le=3600)
    queue_events: int = Field(default=5000, ge=10, le=50000)
    queue_bytes: int = Field(default=10_000_000, ge=16384, le=100_000_000)
    log_bytes_per_poll: int = Field(default=65536, ge=8192, le=262144)
    disk_path: Path | None = None
    applications: list[Application] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def validate_scope(self):
        endpoint(self.backend_url, self.allow_http_loopback, origin=True)
        if len({app.application_id for app in self.applications}) != len(self.applications):
            raise ValueError("Application IDs must be unique")
        if self.disk_path is not None:
            local_path(self.disk_path)
        for app in self.applications:
            endpoint(app.health_url, self.allow_http_loopback)
            for probe in app.probes:
                endpoint(probe.url, self.allow_http_loopback)
            if app.metrics:
                endpoint(app.metrics.url, self.allow_http_loopback)
        return self

    @property
    def backend(self) -> httpx.URL:
        return endpoint(self.backend_url, self.allow_http_loopback, origin=True)


def load_config(path: Path) -> AgentConfig:
    with path.open("rb") as stream:
        return AgentConfig.model_validate(tomllib.load(stream))
