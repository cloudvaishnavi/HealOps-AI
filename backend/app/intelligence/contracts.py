from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Generic, Literal, Protocol, TypeVar

from networkx import DiGraph
from pydantic import AwareDatetime, BaseModel, Field, FiniteFloat, model_validator

from backend.app.safety.permissions import RecoveryAction, RecoveryPermissions
from backend.app.schemas.identity import Identifier

T = TypeVar("T")
ModelStatus = Literal["READY", "ABSTAINED", "MODEL_NOT_READY"]


class ModelResult(BaseModel, Generic[T]):
    status: ModelStatus
    prediction: T | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def validate_availability(self) -> "ModelResult[T]":
        if self.status == "READY" and self.prediction is None:
            raise ValueError("A ready result requires a prediction")
        if self.status != "READY" and (self.prediction is not None or self.confidence is not None):
            raise ValueError("An unavailable result requires null prediction and confidence")
        return self


class MetricObservation(BaseModel):
    observed_at: AwareDatetime
    values: dict[str, FiniteFloat]


class FailureForecast(BaseModel):
    horizon_seconds: int = Field(gt=0)
    expected_failures: FiniteFloat = Field(ge=0)


class RootCauseFinding(BaseModel):
    service_id: Identifier
    evidence_ids: list[Identifier]


class RecoveryRecommendation(BaseModel):
    action: RecoveryAction
    target_service_id: Identifier


class UncertaintyAssessment(BaseModel):
    should_abstain: bool
    reason: str


class ModelArtifactLoader(Protocol):
    def load(self, artifact: Path) -> object: ...


class Intelligence(Protocol):
    """Phase A contracts for model adapters and decision support."""

    def isolation_forest(self, features: Mapping[str, float]) -> ModelResult[bool]: ...

    def tfidf_logistic_regression(self, log_message: str) -> ModelResult[str]: ...

    def linear_regression(
        self, history: Sequence[MetricObservation], horizon_seconds: int
    ) -> ModelResult[FailureForecast]: ...

    def dependency_reasoning(self, graph: DiGraph, incident_id: Identifier) -> ModelResult[RootCauseFinding]: ...

    def adaptive_recovery(
        self, cause: RootCauseFinding, permissions: RecoveryPermissions
    ) -> ModelResult[RecoveryRecommendation]: ...

    def uncertainty(self, results: Sequence[ModelResult]) -> ModelResult[UncertaintyAssessment]: ...


class UnavailableIntelligence:
    def isolation_forest(self, features: Mapping[str, float]) -> ModelResult[bool]:
        return ModelResult[bool](status="MODEL_NOT_READY")

    def tfidf_logistic_regression(self, log_message: str) -> ModelResult[str]:
        return ModelResult[str](status="MODEL_NOT_READY")

    def linear_regression(
        self, history: Sequence[MetricObservation], horizon_seconds: int
    ) -> ModelResult[FailureForecast]:
        return ModelResult[FailureForecast](status="MODEL_NOT_READY")

    def dependency_reasoning(self, graph: DiGraph, incident_id: Identifier) -> ModelResult[RootCauseFinding]:
        return ModelResult[RootCauseFinding](status="MODEL_NOT_READY")

    def adaptive_recovery(
        self, cause: RootCauseFinding, permissions: RecoveryPermissions
    ) -> ModelResult[RecoveryRecommendation]:
        return ModelResult[RecoveryRecommendation](status="MODEL_NOT_READY")

    def uncertainty(self, results: Sequence[ModelResult]) -> ModelResult[UncertaintyAssessment]:
        return ModelResult[UncertaintyAssessment](status="MODEL_NOT_READY")
