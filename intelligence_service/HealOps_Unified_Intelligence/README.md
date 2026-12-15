# HealOps Unified Intelligence Engine

Version: 1.0.0

A private six-component application failure intelligence service
for the HealOps AI Self-Healing Web Application Framework.

## Intelligence Components

1. Adaptive Hybrid Anomaly Detection V4
2. Intelligent Log Classification V4
3. Predictive Failure Forecasting V1
4. Graph-Based Root Cause Analysis V1
5. Adaptive Recovery Recommendation V1
6. Uncertainty and Abstention Engine V1

Models 1-3 contain trained machine-learning artifacts.
Models 4-6 use graph reasoning, statistical recovery history,
and heuristic evidence assessment.

## Installation

Tested Python version: 3.13.18

Create a virtual environment:

    python -m venv .venv

Activate on Windows PowerShell:

    .venv\Scripts\Activate.ps1

Install dependencies:

    python -m pip install -r requirements.txt

Generate a private API key:

    python generate_api_key.py

Start the intelligence service:

    python run.py

## Service URLs

Base URL: http://127.0.0.1:8001
Documentation: http://127.0.0.1:8001/docs

Authenticated endpoints require the X-API-Key header.

## Main Endpoints

GET /health
GET /ready
POST /v1/calibrate
POST /v1/analyze
POST /v1/models/anomaly
POST /v1/models/log
POST /v1/models/forecast
POST /v1/models/root-cause
POST /v1/models/recovery
POST /v1/models/uncertainty

## Integration Flow

Monitoring backend
-> Anomaly detection, log classification, forecasting
-> Graph root cause analysis
-> Recovery recommendation
-> Uncertainty assessment
-> Independent backend policy evaluation

## Telemetry

The unified input error_rate is a fraction between 0 and 1.
The forecasting adapter converts it to a percentage.

Anomaly detection requires application-specific healthy
calibration data.

Forecasting requires at least 24 observations sampled
at five-second intervals.

## Security Boundary

This service recommends actions. It never authorizes or
executes recovery.

PROCEED_TO_POLICY_CHECK is not recovery authorization.

The trusted main backend must independently verify:

- Application and service registration
- Authentic monitoring observations
- Observation timestamps
- Healthy calibration provenance
- Recovery allowlists
- Human approvals
- Verified backups
- Retry limits and cooldowns
- Emergency stop state
- Verified recovery outcomes

Never expose the API key in frontend code.

Do not expose this service directly to the public internet.
The default server binding is localhost.

## Evaluation Limitations

Integration tests use authored controlled fixtures.
They are not production reliability measurements.

The forecasting model was trained using simulated telemetry.
The anomaly and log models use controlled and authored data
as documented in their original model reports.

Heuristic evidence scores are not calibrated probabilities.

Low-confidence log classifications can result in abstention,
even when a technical signature identifies a failure.

Live recovery, rollback and post-recovery verification must
be implemented and tested in the main HealOps backend.

## Original Model Preservation

All original model ZIP packages, trained artifacts,
inference implementations, datasets and evaluation reports
are preserved.

No model was retrained during integration.
