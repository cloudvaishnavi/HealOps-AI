"""Versioned models shared by the standalone agent and the ingestion API."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, field_validator, model_validator,
)

Id = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Label = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
Percent = Annotated[FiniteFloat, Field(ge=0, le=100)]
Positive = Annotated[FiniteFloat, Field(ge=0)]
Count = Annotated[int, Field(ge=0, le=2**63 - 1)]
MAX_BATCH_EVENTS = 100
MAX_BATCH_BYTES = 256 * 1024
AGENT_SOCKET_PATH = "/api/v1/agents/ws"
AGENT_SOCKET_SUBPROTOCOL = "healops.agent.v1"


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class AgentMetadata(WireModel):
    agent_version: Label
    host_id: Id
    capabilities: dict[Id, list[Label]] = Field(default_factory=dict, max_length=64)


class AgentHello(WireModel):
    type: Literal["hello"] = "hello"
    agent_id: Id
    protocol_version: Literal[1] = 1
    metadata: AgentMetadata | None = None


class AgentHeartbeat(WireModel):
    type: Literal["heartbeat"] = "heartbeat"


class HeartbeatAccepted(WireModel):
    type: Literal["heartbeat.accepted"] = "heartbeat.accepted"
    received_at: AwareDatetime


class Observation(WireModel):
    event_id: Id
    observed_at: AwareDatetime
    service: Label

    @field_validator("observed_at")
    @classmethod
    def use_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class HostMetric(Observation):
    kind: Literal["host"] = "host"
    cpu_percent: Percent | None
    memory_percent: Percent
    memory_available_bytes: Count
    memory_total_bytes: Count
    disk_percent: Percent | None
    disk_free_bytes: Count | None
    disk_total_bytes: Count | None
    network_sent_bytes: Count | None
    network_received_bytes: Count | None


class ProcessMetric(Observation):
    kind: Literal["process"] = "process"
    status: Label
    pid: Count | None = None
    cpu_percent: Positive | None = None
    memory_rss_bytes: Count | None = None
    uptime_seconds: Positive | None = None
    observed_restarts: Count


class ProbeMetric(Observation):
    kind: Literal["probe"] = "probe"
    probe: Label
    category: Literal["health", "readiness", "dependency", "database", "metrics"]
    result: Literal["HEALTHY", "UNHEALTHY", "TIMEOUT", "UNREACHABLE", "REDIRECT_BLOCKED"]
    status_code: Annotated[int, Field(ge=100, le=599)] | None
    latency_ms: Positive
    consecutive_failures: Count


class ApplicationMetric(Observation):
    kind: Literal["application"] = "application"
    values: dict[Label, FiniteFloat] = Field(min_length=1, max_length=16)


class LogEvent(Observation):
    kind: Literal["log"] = "log"
    severity: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "UNKNOWN"]
    source: Label
    message: str = Field(max_length=512)
    timestamp_source: Literal["log", "agent"]


TelemetryEvent = Annotated[
    HostMetric | ProcessMetric | ProbeMetric | ApplicationMetric | LogEvent, Field(discriminator="kind")
]


class TelemetryBatch(WireModel):
    schema_version: Literal[1] = 1
    application_id: Id
    events: list[TelemetryEvent] = Field(min_length=1, max_length=MAX_BATCH_EVENTS)

    @model_validator(mode="after")
    def unique_events(self):
        if len({event.event_id for event in self.events}) != len(self.events):
            raise ValueError("Event IDs must be unique within a batch")
        return self


class TelemetryReceipt(WireModel):
    inserted: int
    duplicates: int


AgentRecoveryAction = Literal["RESTART_SERVICE", "RETRY_WITH_BACKOFF"]


class AgentRecoveryJob(WireModel):
    job_id: Id
    application_id: Id
    incident_id: Id
    action: AgentRecoveryAction
    parameters: dict[str, str | int | float | bool] = Field(default_factory=dict)
    execution_timeout_seconds: int = Field(ge=5, le=300)
    created_at: AwareDatetime
    expires_at: AwareDatetime


class AgentRecoveryPoll(WireModel):
    jobs: list[AgentRecoveryJob] = Field(default_factory=list)
    cancelled_job_ids: list[Id] = Field(default_factory=list)


class AgentJobAck(WireModel):
    agent_version: Label
    observed_at: AwareDatetime

    @field_validator("observed_at")
    @classmethod
    def ack_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class AgentJobAckReceipt(WireModel):
    accepted: bool
    job_id: Id
    status: str
    reason: str


class AgentJobResult(WireModel):
    status: Literal["SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "REJECTED"]
    observed_at: AwareDatetime
    duration_seconds: Positive
    exit_code: int | None = None
    pid: Count | None = None
    error_code: str | None = Field(default=None, max_length=64)
    message: str = Field(min_length=1, max_length=512)
    details: dict[str, str | int | float | bool | None] = Field(default_factory=dict)

    @field_validator("observed_at")
    @classmethod
    def result_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)
