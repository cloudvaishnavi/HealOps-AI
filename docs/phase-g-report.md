# Phase G report — Mandatory Functional Testing Frontend (`dev-console/`)

## 1. Summary

Phase G is complete. A standalone plain HTML, CSS, and ES-module JavaScript developer operations console has been built inside [dev-console/](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/dev-console) with zero React/Angular/Vue or npm build dependencies, completely isolated from the team's production frontend and excluded from production deployment.

Two minimal, read-only backend endpoints (`GET /api/v1/auth/me` and `GET /api/v1/applications/{application_id}/telemetry`) were added so the browser can verify logged-in user identity/role and render measured historical telemetry without fabricating points. All six intelligence components remain untouched (`7/7` SHA-256 checksums verified).

## 2. Console Features & File Map

- [index.html](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/dev-console/index.html) & [styles.css](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/dev-console/styles.css): Dark navy developer operations dashboard with responsive sidebar navigation, sticky top connection/scope/auto-refresh/user bar, status badges, SVG telemetry charts, modal confirmations, loading/empty states, and error banners.
- [api.js](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/dev-console/api.js): Bounded `AbortController` fetch client (`8s` default, `15s` for probe/calibration/export), in-memory JWT handling (no `localStorage`), `401` session expiration reset, configurable backend address (`http://127.0.0.1:8000` default), and automatic detection of local proxy mode.
- [app.js](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/dev-console/app.js):
  1. **Authentication**: Login gate via `POST /api/v1/auth/token` + `GET /api/v1/auth/me`; displays user & role badge; clears session cleanly on logout or `401`.
  2. **Dashboard**: Connects `GET /api/v1/dashboard` (counts by health, active/resolved incidents, connected/offline agents, recovery jobs & outcomes, intelligence readiness, calibration readiness, emergency stop status, and real persisted failure-risk predictions or `"Not Available"`).
  3. **Applications**: List, register (`EXTERNAL` for operator/admin; `MANAGED` for admin), inspect details/agent/policy, probe (`EXTERNAL`), update config, and delete with confirmation modal (`admin`). Supports Hospital and Inventory demo targets.
  4. **Monitoring & Live Telemetry**: Connects `GET /api/v1/applications/{application_id}/telemetry`; renders host/process CPU, memory, process state, HTTP health/latency, request/error rate, agent heartbeat, latest timestamp, `FRESH` vs `STALE DATA` badge, SVG time-series charts strictly from measured points, and recent redacted logs.
  5. **AI Intelligence (6 Models)**: Connects `/intelligence/ready`, `/intelligence/{id}/status`, `/intelligence/{id}/calibrate`, telemetry anomaly evaluations, and analyzed incident records; explicitly distinguishes trained ML outputs (Models 1–3) from heuristic graph/advisory reasoning (Models 4–5) and safety abstention gate (Model 6). Never exposes intelligence API keys.
  6. **Incidents & Timeline**: Filterable incident list, detail/evidence inspector, and chronological timeline (`GET /api/v1/incidents/{incident_id}/timeline`).
  7. **Recovery & Approvals**: Jobs (distinguishing `AUTOMATIC` vs `MANUAL` vs `ROLLBACK`), attempts, verifications, audit events, pending approvals (`Approve` / `Reject` with confirmation), allowlisted `POST /api/v1/recovery/manual` (`operator`/`admin`), job cancellation, and Emergency Stop activation (`operator`/`admin`) + resumption (`admin`).
  8. **Recovery Analytics**: Connects `GET /api/v1/analytics/recovery` with `Not Available` shown cleanly for null denominators (e.g., `mttd_seconds` when pre-detection onset is absent), daily UTC trends, action distribution, and documented definitions.
  9. **Alert Center**: Connects `/alerts`, `/alerts/summary`, `/alerts/{id}/read`, `/alerts/read-all` with type/unread filters.
  10. **Reports & Export**: Authenticated `Blob` downloads for `JSON` (with inline preview) and `CSV` (`application_health`, `incidents`, `recovery_history`, `recovery_analytics`) via `GET /api/v1/reports/export`.
- [server.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/dev-console/server.py): Pure-stdlib HTTP server & loopback proxy (`/_proxy/*`) restricted to loopback targets (`127.0.0.1`, `localhost`, `::1`) so local testing works out of the box while keeping `HEALOPS_CORS_ORIGINS=[]` on the backend.
- [README.md](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/dev-console/README.md): Startup instructions and role behavior guide.

## 3. Connected Endpoints & Role Permissions

- **Public**: `GET /health/ready`, `POST /api/v1/auth/token`
- **All Dashboard Roles (`admin`, `operator`, `viewer`)**: `GET /api/v1/auth/me`, `GET /api/v1/dashboard`, `GET /api/v1/applications`, `GET /api/v1/applications/{id}/telemetry`, `GET /api/v1/agents/{id}`, `GET /api/v1/intelligence/ready`, `GET /api/v1/intelligence/{id}/status`, `GET /api/v1/incidents`, `GET /api/v1/incidents/{id}`, `GET /api/v1/incidents/{id}/timeline`, `GET /api/v1/incidents/{id}/recovery`, `GET /api/v1/recovery/actions`, `GET /api/v1/recovery/policies/{id}`, `GET /api/v1/recovery/jobs`, `GET /api/v1/recovery/attempts`, `GET /api/v1/recovery/approvals`, `GET /api/v1/recovery/verifications`, `GET /api/v1/recovery/emergency-stop`, `GET /api/v1/recovery/audit`, `GET /api/v1/analytics/recovery`, `GET /api/v1/alerts`, `GET /api/v1/alerts/summary`, `GET /api/v1/reports/export`.
- **Operator & Admin (`Writer`)**: Register/update `EXTERNAL` apps, external `/probe`, `/intelligence/{id}/calibrate`, `/recovery/manual`, `/recovery/approvals/{id}/approve|reject`, `/recovery/jobs/{id}/cancel`, `POST /recovery/emergency-stop`, `POST /alerts/{id}/read`, `POST /alerts/read-all`.
- **Administrator Only (`Administrator`)**: Register/update/delete `MANAGED` apps, `PUT /recovery/policies/{id}`, `POST /recovery/emergency-stop/resume`.

## 4. Test Results

Ran after the final code edit:

| Check | Outcome | Notes |
| --- | --- | --- |
| Phase G backend tests (`.\.venv\Scripts\python.exe -m pytest -q backend\tests\test_phase_g.py`) | **3 passed** | Covered `GET /api/v1/auth/me` across all 3 roles + 401 checks, `GET /api/v1/applications/{id}/telemetry` empty/fresh/stale/redacted log behavior, and `dev-console/server.py` SSRF validation. |
| Full non-integration regression (`.\.venv\Scripts\python.exe -m pytest -q -m 'not integration'`) | **60 passed, 5 deselected** (`19.38s`) | Executed with `BypassSandbox: true` for `test_phase_c.py` local executable path check; all Phase A–G unit/API tests passed. |
| JavaScript syntax verification (`node --check dev-console\api.js`, `dev-console\app.js`) | **0 errors** | Executed after final UI edits. |
| Live Chromium browser verification (`browser` subagent against `http://127.0.0.1:18085` -> isolated test backend on `127.0.0.1:18000`) | **All 13 functional flows passed; 0 uncaught JS errors** | Verified admin & viewer logins, dashboard KPIs & real predictions, `Hospital Demo` app inspection & policy view, real SVG charts & redacted logs + natural `STALE DATA`/`AGENT_OFFLINE` updates, all 6 intelligence cards & heuristic disclaimers, 7-stage chronological incident timeline, all 4 recovery tabs, analytics (`MTTD: Not Available`), marking alerts read, sanitized JSON preview & CSV file download (`healops-incidents.csv`), logout, viewer RBAC disabled buttons, and offline backend `#error-banner` + `Backend: Offline` recovery flow. |
| Intelligence artifact integrity (`check_hashes.py`) | **7/7 SHA-256 exact match** | Verified `HealOps_Unified_Intelligence.zip` and Models 1–6 unchanged. |

## 5. Missing API Capabilities & Known Limitations

- **Added during Phase G**: `GET /api/v1/auth/me` and `GET /api/v1/applications/{application_id}/telemetry` were missing in Phase A–F and added with minimal scope and unit tests.
- **Standalone intelligence component limitation**: Model 2 (`log_classifier_v4`) and Model 3 (`predictive_forecaster_v1`) probabilities/forecasts only persist on analyzed incidents; when an incident has not produced classified failure logs or continuous 24-sample history, the UI explicitly displays `Not Available` rather than invoking standalone `/v1/models/*` inference endpoints on `GET` renders.
- **CORS / Proxy design**: By running `dev-console/server.py`, the console stays same-origin (`http://127.0.0.1:8085`) and forwards `/_proxy/*` to `http://127.0.0.1:8000` so `HEALOPS_CORS_ORIGINS` remains locked (`[]`). Serving static HTML directly on another port requires explicit local `HEALOPS_CORS_ORIGINS`.
- **Deferred to Phase H**: Full live end-to-end verification across `healops_test` Atlas database, live demos, standalone agent, intelligence service, and security/deployment hardening.

## 6. Exact Startup Commands & Console URL

Run each service in a separate PowerShell window:

1. **Unified Intelligence** (`C:\Users\tejes\OneDrive\Desktop\HealOps-Unified-Intelligence`):
   ```powershell
   $env:HEALOPS_HOST = '127.0.0.1'
   $env:HEALOPS_PORT = '8003'
   .\.venv\Scripts\python.exe .\run.py
   ```
2. **Main Backend** (`C:\Users\tejes\OneDrive\Desktop\HealOps-AI`):
   ```powershell
   $env:HEALOPS_DIAGNOSIS_ENABLED = 'true'
   .\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000 --ws-max-size 4096 --no-access-log
   ```
3. **Demo Applications** (`C:\Users\tejes\OneDrive\Desktop\HealOps-Demo-Lab\hospital-app` and `inventory-app`):
   ```powershell
   $env:HOSPITAL_PORT = '8001'
   .\.venv\Scripts\python.exe -m hospital_app
   ```
   ```powershell
   $env:INVENTORY_PORT = '8002'
   .\.venv\Scripts\python.exe -m inventory_app
   ```
4. **Standalone Agent** (`C:\Users\tejes\OneDrive\Desktop\HealOps-AI`):
   ```powershell
   .\.agent-venv\Scripts\healops-agent.exe --config .\.agent-state\demo-agent.toml --state-dir .\.agent-state\windows-demo start
   ```
5. **Developer Testing Console** (`C:\Users\tejes\OneDrive\Desktop\HealOps-AI`):
   ```powershell
   .\.venv\Scripts\python.exe .\dev-console\server.py --host 127.0.0.1 --port 8085 --backend http://127.0.0.1:8000
   ```

Open **http://127.0.0.1:8085** in your browser once started.
