# HealOps AI - Model 4

Graph-based Root Cause Analysis V1.0.0

## Integration

from inference.root_cause_analyzer import RootCauseAnalyzer

model = RootCauseAnalyzer()

result = model.predict(
    services,
    dependencies,
    health_states,
    evidence
)

## Capabilities

- Dependency graph reasoning
- Root-cause candidate ranking
- Failure propagation analysis
- Potential and observed blast radius
- Independent simultaneous failure identification
- Evidence deduplication
- Ambiguity handling
- Abstention

## Safety

This engine never executes or authorizes recovery.

Evidence scores are heuristic rankings, not
calibrated confidence probabilities.

## Validation

Validation is based on authored controlled
incident scenarios and unfamiliar graph topologies.

No production accuracy is claimed.