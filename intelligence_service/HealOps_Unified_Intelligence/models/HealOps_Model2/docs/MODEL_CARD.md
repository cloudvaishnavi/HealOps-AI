# HealOps AI - Model 2

## Model Identity

- Name: Intelligent Log Classification
- Model ID: healops_model_2
- Version: 4.0.0
- Status: Approved for export

## Purpose

Classifies application logs into 12 supported categories
and rejects ambiguous, conflicting or unfamiliar inputs
when sufficient evidence is unavailable.

## Architecture

- Logistic Regression
- Word-level TF-IDF
- Character-level TF-IDF
- Contextual evidence extraction
- Technical signature detection
- Confidence and margin thresholds
- Unknown failure abstention

## Training Dataset

- Original collected records: 1800
- Original unique normalized records: 380
- Final training records: 487
- Supported classes: 12

Data sources include controlled experiments, observed
exceptions, bounded workloads, simulated exceptions
and authored technical log examples.

## Independent Validation

- Total cases: 144
- Known-category cases: 116
- Unknown cases: 28
- Correct overall decisions: 141
- Correct known classifications: 113
- Known cases safely abstained: 3
- Incorrect accepted classifications: 0

## Final Performance

| Metric | Result |
|---|---:|
| Overall accuracy | 97.92% |
| Known-category accuracy | 97.41% |
| Known macro F1 | 98.68% |
| Known coverage | 97.41% |
| Accepted accuracy | 100.00% |
| Unknown rejection | 100.00% |
| Ambiguous rejection | 100.00% |
| Conflicting rejection | 100.00% |
| Unauthorized recovery | 0 |

## Verification

- Acceptance checks: 9/9
- Backend safety tests: 16/16
- Exported prediction parity: 144/144
- Independent Python execution: PASS

## Thresholds

- Confidence threshold: 0.55
- Margin threshold: 0.15
- Evidence confidence floor: 0.20

## Limitations

Performance is measured on a finite controlled validation
dataset and does not guarantee equivalent production
performance across all applications.

Exact text independence does not guarantee complete
semantic independence.

Three known validation cases were safely rejected.

Classifier probabilities are not guaranteed to be
calibrated probabilities of correctness.

The model does not independently establish root cause.

## Safety

This model never authorizes recovery.

Classified failures must be forwarded to the root-cause
analysis engine and recovery policy engine.

Unknown or conflicting inputs require additional evidence.

## Intended Use

Application monitoring, log analysis, incident triage
and evidence-supported root-cause investigation.

## Integration

Load the validated standalone inference engine from:

inference/log_classifier.py
