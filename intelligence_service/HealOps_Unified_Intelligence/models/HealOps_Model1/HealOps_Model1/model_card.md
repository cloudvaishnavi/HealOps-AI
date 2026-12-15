
# HealOps AI - Model 1 V4

## Model
Adaptive Hybrid Anomaly Detection

## Architecture
- Trained Isolation Forest with 300 trees
- Application-specific healthy calibration
- Robust median and MAD statistical detection
- Direct request health checks
- Evidence fusion and warning mechanism

## Dataset
1200 original measured observations
420 development validation observations
600 final validation observations

## Final evaluation
Accuracy: 99.50%
Precision: 100%
Recall: 99.17%
F1: 99.58%
False positive rate: 0%
Healthy warning rate: 0%

Acceptance checks: 12/12

## Limitations
- Controlled Colab experiments only.
- Final evaluation uses the calibrated validation application.
- Generalization to arbitrary production applications is unverified.
- Disk pressure was not independently tested.
- Confirmed anomalies rely on statistics and health checks.
- Isolation Forest provides ML warnings.
- Three CPU anomaly observations were classified as warnings.
- New applications require trusted healthy calibration.
- Anomaly detection alone cannot authorize recovery.
