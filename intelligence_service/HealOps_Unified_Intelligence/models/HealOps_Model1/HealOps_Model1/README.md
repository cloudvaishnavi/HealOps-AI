
# HealOps Model 1 - Backend Integration

Install requirements using:

pip install -r requirements.txt

Import:

from inference.anomaly_detector import HealOpsAnomalyDetector

detector = HealOpsAnomalyDetector()

Collect at least 100 independently verified healthy telemetry
observations for each application.

profile = detector.calibrate(healthy_samples)

Store the profile against the registered application ID.

result = detector.predict(metrics, profile)

## Status handling

HEALTHY:
Continue monitoring.

WARNING:
Investigate unusual ML behavior.

ANOMALY:
Send evidence to root-cause analysis and recovery policy.

CALIBRATION_REQUIRED:
Collect trusted healthy telemetry.

## Safety

Do not restart applications directly from this model.
Use independent health checks, root-cause analysis,
persistent failure verification and approved recovery policies.

Only load trusted model artifacts.
Joblib files must not be accepted from untrusted users.

## Telemetry

error_rate is a fraction between 0 and 1.
Use three HTTP probes per observation for initial integration.
process_memory_mb is RSS in MiB.
Process CPU may exceed 100% on multicore systems.

Use the same dependency versions as training where possible.
Revalidate on the actual deployment environment.
