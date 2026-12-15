# HealOps AI — Production Frontend Integration Guide

This guide documents the live FastAPI contracts for the teammate's production frontend. Keep [dev-console/](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/dev-console) separate and excluded from production frontend builds and deployments.

## 1. Base URL, CORS & Interactive Specs

- **Local Development Backend Origin**: `http://127.0.0.1:8000`
- **Versioned API Prefix**: `/api/v1` (root liveness/readiness live at `/health/live` and `/health/ready`)
- **OpenAPI / Swagger UI**: `/docs` and `/openapi.json`
- **CORS**: Restricted by `HEALOPS_CORS_ORIGINS` (defaults to `[]`). In production, configure the exact allowed frontend origin(s), e.g., `["https://app.healops.example.com"]`, never `*`.

## 2. Authentication Flow & Headers

HealOps uses JWT Bearer authentication (`HS256`, issuer `healops`, audience `healops-dashboard`, default TTL `900` seconds via `HEALOPS_JWT_TTL_SECONDS`).

1. **Login** (`POST /api/v1/auth/token`, public):
   ```json
   // Request
   { "username": "operator1", "password": "<secret>" }

   // Response 200
   {
     "data": {
       "access_token": "<jwt>",
       "token_type": "bearer",
       "expires_in": 900
     }
   }
   ```
2. **Verify Session & Role** (`GET /api/v1/auth/me`, Bearer required):
   ```http
   Authorization: Bearer <access_token>
   ```
   ```json
   {
     "data": {
       "user_id": "0123456789abcdef0123456789abcdef",
       "username": "operator1",
       "role": "operator",
       "created_at": "2026-12-15T00:00:00Z"
     }
   }
   ```
3. **Create Users** (`POST /api/v1/auth/users`, `admin` only): `{ "username": "...", "password": "<12-128 chars>", "role": "admin|operator|viewer" }`.

> [!IMPORTANT]
> Never embed MongoDB URIs, JWT secrets, agent bearer credentials (`hoa_...`), or the internal intelligence `X-API-Key` in frontend code or browser requests. Keep access tokens in memory or secure short-lived session storage and handle HTTP `401` by clearing session state and re-authenticating.

## 3. Standard Envelopes & Error Format

- **Success Envelope**: `{ "data": <object | array> }` (`DELETE /api/v1/applications/{id}` returns HTTP `204` empty body; `GET /api/v1/reports/export?format=csv` returns `text/csv`).
- **Error Envelope**:
  ```json
  {
    "error": {
      "code": "INVALID_INPUT",
      "message": "Request validation failed",
      "issues": [{ "location": ["body"], "type": "missing" }]
    }
  }
  ```
  Common status codes: `400`, `401` (`INVALID_CREDENTIALS`), `403` (`FORBIDDEN`), `404` (`*_NOT_FOUND`), `409` (`*_EXISTS` / conflict), `422` (`INVALID_INPUT`), `503` (`DATABASE_UNAVAILABLE` / `AUTH_UNAVAILABLE`).

## 4. Role Permissions Matrix

| Role | Capabilities |
| --- | --- |
| `viewer` | Read-only access to `/dashboard`, `/applications`, `/applications/{id}/telemetry`, `/agents/{id}`, `/intelligence/ready`, `/intelligence/{id}/status`, `/incidents*`, `/recovery/*` GET endpoints, `/analytics/recovery`, `/alerts`, `/alerts/summary`, `/reports/export`. Receives `403` on mutations. |
| `operator` | All `viewer` reads plus create/update `EXTERNAL` applications, external `/probe`, `/intelligence/{id}/calibrate`, `/recovery/manual`, `/recovery/approvals/{id}/approve|reject`, `/recovery/jobs/{id}/cancel`, `POST /recovery/emergency-stop`, `POST /alerts/{id}/read`, `POST /alerts/read-all`. |
| `admin` | All `operator` actions plus create/update/delete `MANAGED` applications, `/auth/users`, `/agents/enrollment-tokens`, `/agents/{id}/revoke`, `PUT /recovery/policies/{id}`, `POST /recovery/applications/{id}/configurations`, and `POST /recovery/emergency-stop/resume`. |

## 5. Endpoint Contracts & Examples

### System & Unified Dashboard
- `GET /health/live` -> `{ "data": { "status": "LIVE" } }`
- `GET /health/ready` -> `200` when Atlas, index init, and JWT signing are ready (`503` otherwise)
- `GET /api/v1/system/status` -> `{ "data": { "status": "READY|DEGRADED", "database": "...", "dashboard_auth_configured": true } }`
- `GET /api/v1/dashboard?application_id=<optional>` -> Aggregated overview:
  ```json
  {
    "data": {
      "generated_at": "2026-12-15T02:00:00Z",
      "total_applications": 2,
      "applications_by_health": { "healthy": 2, "degraded": 0, "unhealthy": 0, "offline": 0 },
      "incidents": { "active": 0, "resolved": 1, "total": 1 },
      "recovery_jobs": { "active": 0, "queued": 0, "dispatched": 0, "running": 0, "pending_approval": 0 },
      "recoveries": { "succeeded": 1, "failed": 0, "total": 1 },
      "agents": { "connected": 1, "offline": 0, "total": 1 },
      "intelligence": { "status": "READY", "configured": true, "loaded_components": 6 },
      "calibration_readiness": { "calibrated": 1, "required": 1, "not_applicable": 0, "total": 2, "applications": [] },
      "latest_risk_predictions": [],
      "alerts": { "total": 1, "unread": 0 },
      "emergency_stop": { "active": false, "reasons": [] },
      "applications": []
    }
  }
  ```

### Applications & Agent Assignments
- `GET /api/v1/applications?after=<id>&limit=50`
- `POST /api/v1/applications` (`EXTERNAL`: operator/admin; `MANAGED`: admin):
  ```json
  {
    "name": "Hospital App",
    "base_url": "http://127.0.0.1:8001",
    "health_check_path": "/health/live",
    "monitoring_mode": "MANAGED",
    "agent_id": "<enrolled agent_id>",
    "monitoring_interval_seconds": 10,
    "technology": "FastAPI",
    "sandbox": true,
    "recovery_permissions": { "actions": ["RESTART_SERVICE", "RETRY_WITH_BACKOFF"] }
  }
  ```
- `GET /api/v1/applications/{application_id}`, `PUT /api/v1/applications/{application_id}`, `DELETE /api/v1/applications/{application_id}` (`admin`, `204`)
- `POST /api/v1/applications/{application_id}/probe` (`EXTERNAL` only, returns `HEALTHY|UNHEALTHY|UNREACHABLE|REDIRECT_BLOCKED`)
- `GET /api/v1/agents/{agent_id}` (`status`: `ONLINE|OFFLINE`, `last_heartbeat_at`, `metadata`)

### Monitoring & Live Telemetry
- `GET /api/v1/applications/{application_id}/telemetry?limit=40`:
  Returns `fresh` (`bool`), `stale` (`bool`), `fresh_window_seconds`, `latest_observed_at`, `agent`, `latest` gauges, `samples` array (`cpu_percent`, `memory_percent`, `disk_percent`, `process_cpu_percent`, `process_memory_mb`, `process_status`, `health_result`, `http_status`, `latency_ms`, `requests_per_second`, `error_rate`), redacted `logs`, and `intelligence` calibration/anomaly markers. Null metrics stay `null` — never interpolate or synthesize.

### Intelligence Outputs (6 Components)
- `GET /api/v1/intelligence/ready` -> `{ "data": { "status": "READY|UNAVAILABLE|ABSTAINED", "loaded_components": 6 } }`
- `GET /api/v1/intelligence/{application_id}/status` -> calibration readiness (`CALIBRATED|CALIBRATION_REQUIRED`), `healthy_samples_available`, `healthy_samples_required` (`100`), `forecast` (`HISTORY_READY|INSUFFICIENT_DATA`), `latest_anomaly_status`
- `POST /api/v1/intelligence/{application_id}/calibrate` (`operator`/`admin`, calibrates from persisted healthy telemetry)
- **Incident Model Breakdown** (`GET /api/v1/incidents/{incident_id}`):
  - `analysis.service_intelligence[service_id]["1"]` — Model 1 Anomaly Detection (trained ML + statistical/health gate)
  - `analysis.service_intelligence[service_id]["2"]` — Model 2 Log Classification (trained TF-IDF/logistic)
  - `analysis.service_intelligence[service_id]["3"]` — Model 3 Failure Forecasting (trained linear forecaster; render `"Not Available"` when null)
  - `analysis.root_cause_analysis` — Model 4 Graph Root Cause (**heuristic score, not calibrated probability**)
  - `analysis.recovery_recommendation` — Model 5 Adaptive Recovery (**heuristic advisory, `recovery_authorized: false`**)
  - `analysis.uncertainty_assessment` / `analysis_status` — Model 6 Uncertainty Gate (`PROCEED_TO_POLICY_CHECK` vs `ABSTAIN|ABSTAINED`)

### Incidents & Chronological Timeline
- `GET /api/v1/incidents?application_id=<id>&status=OPEN|RESOLVED&limit=30&offset=0`
- `GET /api/v1/incidents/{incident_id}`
- `GET /api/v1/incidents/{incident_id}/timeline`: Returns chronologically sorted `events` across `MONITORING_EVIDENCE`, `INCIDENT_DETECTED`, `INTELLIGENCE_ANALYSIS`, `ROOT_CAUSE_DIAGNOSIS`, `RECOVERY_RECOMMENDATION`, `POLICY_DECISION`, `HUMAN_APPROVAL`, `AGENT_EXECUTION`, `RECOVERY_VERIFICATION`, `INCIDENT_RESOLVED`.

### Recovery Jobs, Policy, Approvals & Emergency Stop
- `GET /api/v1/recovery/actions` (allowlisted action metadata)
- `GET / PUT /api/v1/recovery/policies/{application_id}` (`PUT` requires `admin`)
- `GET /api/v1/recovery/jobs?application_id=&incident_id=&status=`, `GET /api/v1/recovery/jobs/{job_id}`, `POST /api/v1/recovery/jobs/{job_id}/cancel` (`{ "reason": "..." }`)
- `GET /api/v1/recovery/attempts`, `GET /api/v1/incidents/{incident_id}/recovery`, `GET /api/v1/recovery/verifications`, `GET /api/v1/recovery/audit`
- `GET /api/v1/recovery/approvals`
- `POST /api/v1/recovery/approvals/{approval_id}/approve` and `/reject` (`operator`/`admin`, body `{ "reason": "..." }`)
- `POST /api/v1/recovery/manual` (`operator`/`admin`, body `{ "incident_id": "...", "action": "RESTART_SERVICE", "parameters": {}, "reason": "..." }`, returns `201`)
- `GET /api/v1/recovery/emergency-stop?application_id=`
- `POST /api/v1/recovery/emergency-stop` (`operator`/`admin`, `{ "application_id": null, "reason": "..." }`)
- `POST /api/v1/recovery/emergency-stop/resume` (`admin` only, `{ "application_id": null, "reason": "..." }`)

### Analytics, Notifications & Exports
- `GET /api/v1/analytics/recovery?application_id=&days=` -> Includes `total_detected_incidents`, `automatic_recovery_count`, `manual_recovery_count`, `recovery_success_count`, `recovery_failure_count`, `recovery_success_rate`, `mttd_seconds`, `mttr_seconds`, `average_recovery_duration_seconds`, `abstention_count`, `incident_trends`, `recovery_action_distribution`, and `definitions` (`null` means insufficient evidence).
- `GET /api/v1/alerts?application_id=&alert_type=&severity=&unread_only=false&limit=50&offset=0`
- `GET /api/v1/alerts/summary?application_id=`
- `POST /api/v1/alerts/{alert_id}/read`, `POST /api/v1/alerts/read-all?application_id=` (`operator`/`admin`)
- `GET /api/v1/reports/export?report_type=application_health|incidents|recovery_history|recovery_analytics&format=json|csv&application_id=&days=` (Fetch with `Authorization: Bearer` header and save via `Blob` URL rather than passing JWT in URL queries.)

## 6. Recommended Polling Intervals

- **Dashboard / Active Recovery Jobs / Alerts Summary**: `10000 ms` (`10s`) normal, `5000 ms` (`5s`) while actively inspecting telemetry or an open recovery job.
- **Incident Analytics / Reports**: On view open or manual refresh (`>= 30s`).
- Prevent overlapping requests with an in-flight guard and `<= 8s` request timeout.
