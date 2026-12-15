
from typing import Any

from pydantic import (
    BaseModel,
    Field,
    ConfigDict
)


class StrictSchema(BaseModel):

    model_config = ConfigDict(
        extra="forbid"
    )


class CalibrationRequest(StrictSchema):

    application_id: str = Field(
        min_length=1,
        max_length=128
    )

    service_id: str = Field(
        min_length=1,
        max_length=128
    )

    healthy_samples: list[dict[str, Any]] = Field(
        min_length=100,
        max_length=10000
    )


class AnalysisRequest(StrictSchema):

    application_id: str = Field(
        min_length=1,
        max_length=128
    )

    incident_id: str = Field(
        min_length=1,
        max_length=128
    )

    service_id: str = Field(
        min_length=1,
        max_length=128
    )

    services: list[dict[str, Any]] = Field(
        min_length=1,
        max_length=50
    )

    dependencies: list[dict[str, Any]] = Field(
        max_length=500
    )

    service_snapshots: dict[str, dict[str, Any]] = Field(
        max_length=50
    )

    policies: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        max_length=50
    )

    recovery_history: list[dict[str, Any]] = Field(
        default_factory=list,
        max_length=10000
    )

    emergency_stop: bool


class LogRequest(StrictSchema):

    message: str = Field(
        min_length=1,
        max_length=20000
    )


class AnomalyRequest(StrictSchema):

    application_id: str
    service_id: str
    metrics: dict[str, Any]


class ForecastRequest(StrictSchema):

    history: list[dict[str, Any]] = Field(
        max_length=1000
    )

    thresholds: dict[str, float] | None = None


class RootCauseRequest(StrictSchema):

    services: list[dict[str, Any]] = Field(
        max_length=50
    )

    dependencies: list[dict[str, Any]] = Field(
        max_length=500
    )

    health_states: dict[str, str]

    evidence: list[dict[str, Any]] = Field(
        max_length=1000
    )


class RecoveryRequest(StrictSchema):

    context: dict[str, Any]

    history: list[dict[str, Any]] = Field(
        default_factory=list,
        max_length=10000
    )


class UncertaintyRequest(StrictSchema):

    context: dict[str, Any]

    evidence: dict[str, Any]
