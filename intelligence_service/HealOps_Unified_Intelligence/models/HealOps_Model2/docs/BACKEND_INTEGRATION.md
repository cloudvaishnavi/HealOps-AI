# HealOps AI - Model 2 Backend Integration

## Model Identity

- Model: Intelligent Log Classification
- Model ID: healops_model_2
- Version: 4.0.0
- Status: Approved for export

## Installation

Install the required dependencies:

    pip install -r requirements.txt

Use a Python environment compatible with the
recorded training environment.

## Required Files

- models/log_classifier_v4.joblib
- inference/log_classifier.py
- inference/__init__.py
- requirements.txt

Preserve the relative directory structure.

## Python Usage

    from inference.log_classifier import LogClassifier

    classifier = LogClassifier()

    result = classifier.predict(
        "HTTP 500 internal server error"
    )

    print(result)

## Multiple Log Predictions

    messages = [
        "HTTP 500 internal server error",
        "HTTP 504 gateway timeout",
        "Connection refused"
    ]

    results = [
        classifier.predict(message)
        for message in messages
    ]

## Backend Decision Flow

1. Receive application log.
2. Run Model 2 classification.
3. Inspect classification status and category.
4. Forward classified failures to root-cause analysis.
5. Collect additional evidence for UNKNOWN results.
6. Continue monitoring for NORMAL results.

## Final Validation

- Independent validation accuracy: 97.92%
- Accepted prediction accuracy: 100%
- Unknown rejection: 100%
- Acceptance checks: 9/9
- Safety tests: 16/16
- Exported inference parity: 144/144
- Independent Python execution: PASS

## Recovery Safety

Model 2 never authorizes recovery.

Do not directly restart services, modify configuration,
delete files or execute recovery commands based only
on Model 2 predictions.

Recovery requires independent evidence, policy
validation and authorization from the recovery engine.

## Integrity Protection

Preserve the validated model artifact and inference code.

Load only trusted Joblib artifacts.

Verify model integrity before deployment.

## Version Protection

Do not retrain, replace or modify the validated V4
model without creating a new version and performing
fresh independent validation.

## Limitations

Validation results were obtained using a finite
controlled dataset.

Production performance may differ.

Model 2 provides failure classification and supporting
evidence, not definitive root-cause confirmation.
