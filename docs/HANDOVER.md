# HealOps AI handover

**Phases A–H are complete** for local/demo verification against isolated MongoDB Atlas `healops_test`. All **60 non-integration unit/API tests** and all **5 live integration tests** (with `HEALOPS_PHASE_D_LIVE=1`, zero skipped/failed) passed after the final code edit, live Chromium verification via [dev-console/](../dev-console) passed with **0 uncaught JS errors**, and **7/7 intelligence SHA-256 checksums** remain intact. **Production cloud deployment has not yet been performed**; see [DEPLOYMENT.md](DEPLOYMENT.md) and [FINAL_VERIFICATION.md](FINAL_VERIFICATION.md).

## Workspaces and completed functionality

| Location | Purpose |
| --- | --- |
| C:\Users\tejes\OneDrive\Desktop\HealOps-AI | Main FastAPI backend, standalone agent source in healops_agent, tests in backend/tests, and documentation. Backend port 8000. |
| C:\Users\tejes\OneDrive\Desktop\HealOps-Demo-Lab | Independent hospital-app and inventory-app services, workload generator, and datasets. Demo ports 8001 and 8002. Each app has its own environment and local JSON store. |
| C:\Users\tejes\OneDrive\Desktop\HealOps-Unified-Intelligence | Supplied FastAPI intelligence service, six components, calibration store, manifests, and artifacts. Loopback port 8003. |
| C:\Users\tejes\OneDrive\Desktop\HealOps_Unified_Intelligence.zip | Preserved original intelligence archive. |

- **A** delivered Atlas isolation, readiness, JWT login and roles, app registration, SSRF-checked external probes, and single-use agent enrollment and revocation.
- **B** delivered both demo apps and the verified baseline at HealOps-Demo-Lab\datasets\phase-b-baseline-v1, with 1,920 observed requests and 1,864 forecast windows. HealOps can start with the demos offline.
- **C** delivered the independently installable Windows agent 0.3.0, protected credentials, read-only monitoring, log collection, offline buffering, and authenticated Atlas telemetry ingestion.
- **D** connected the supplied intelligence service, validated both demos with live calibration and forecasting, and added incident detection, deduplication, scoped diagnosis, and incident APIs.
- **E** delivered the deterministic recovery policy engine, restricted action registry, RBAC manual/approval/emergency-stop APIs, 8 indexed recovery collections, standalone `healops-agent 0.3.0` restricted recovery executor (`RESTART_SERVICE`, `RETRY_WITH_BACKOFF`), and frame-bound post-recovery verification (`VERIFIED` + `RESOLVED`), proven live with both `hospital_app` abstention/manual restart and calibrated `auto-demo` automatic end-to-end recovery.
- **F** delivered the unified operational dashboard (`/dashboard`), real recovery analytics (`/analytics/recovery` with MTTD/MTTR/success rate denominators), chronological incident timeline (`/incidents/{id}/timeline`), deduplicated persistent alert center (`/alerts` + `alerts` collection), and sanitized JSON/CSV report export (`/reports/export`).
- **G** delivered the standalone plain HTML/CSS/JS developer testing console in `dev-console/` (served via loopback proxy `dev-console/server.py` at `http://127.0.0.1:8085`), plus read-only `/auth/me` and `/applications/{application_id}/telemetry` endpoints, verified live in Chromium across all views, RBAC restrictions, and backend failure states.
- **H** completed full **65-test** verification (`60` unit/API + `5` live Atlas/intelligence/agent integration with `HEALOPS_PHASE_D_LIVE=1`), live Chromium E2E auto-recovery verification on `http://127.0.0.1:8085`, `7/7` intelligence SHA-256 verification, security/cleanup audit, and delivery of [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md), [DEPLOYMENT.md](DEPLOYMENT.md), [DEMO_GUIDE.md](DEMO_GUIDE.md), and [FINAL_VERIFICATION.md](FINAL_VERIFICATION.md).

## Backend map

| Path under backend/app | Responsibility |
| --- | --- |
| main.py, core/config.py, core/responses.py | App factory, lifecycle, settings, health, router registration, structured logs, and response envelopes. |
| api/auth.py, api/dependencies.py, authentication/security.py | Password hashing, JWT login, role checks, bearer identity, and scoped access. |
| api/applications.py, monitoring/external.py | Application CRUD and public external probes with destination validation and redirects blocked. |
| api/agents.py, api/agent_socket.py, api/telemetry.py | Enrollment, assignments, HTTP and WebSocket heartbeats, revocation, and validated batch ingestion. |
| database/mongo.py, repositories/mongo.py, schemas/ | PyMongo Async lifecycle and indexes, repositories, and Pydantic contracts. |
| intelligence/telemetry.py, intelligence/client.py | Assemble scoped observations, map numeric features, call the local service with bounded requests, and reject unsafe responses. |
| intelligence/diagnosis.py, api/incidents.py | Detection worker, deduplication, calibration, diagnosis persistence, incident list/detail, and intelligence status. |
| safety/permissions.py, schemas/operations.py | Existing typed action allowlist and schema starting points for later recovery, policy, audit, and verification work. |

## MongoDB

Use Atlas database healops for the backend and healops_test for tests. The local .env already holds distinct URIs. Demo runtime stores stay in the lab. Public IDs are 32-character UUID hex strings, and Mongo timestamps are UTC BSON dates.

| Active collection | Schema and protection |
| --- | --- |
| users | User ID, username, Argon2id password hash, role, active flag, and timestamps. Unique ID and username. |
| applications | Application ID, mode, URL/health path, assigned agent, interval, sandbox and recovery settings. Unique ID and compound assignment index. |
| agents | Agent ID, enrollment and credential digests, expiry, heartbeat, and revocation. Unique IDs/digests and pending-enrollment TTL. |
| telemetry | App and agent IDs, event ID, kind, service, observations, receipt and expiry. Stable agent/event identity for deduplication, app/time index, and TTL. Default retention is 30 days from receipt. |
| incidents | Incident/app/service IDs, severity, status, triggers, evidence, diagnosis results, and timestamps. One open incident per app/service via a partial unique index. |
| diagnosis_state | Service-scoped observation cursor, worker lease, calibration marker, and anomaly status. |

The intelligence sibling stores calibration profiles separately, keyed by app/service. Recovery policies, attempts, approvals, verifications, and audit logs have planned schemas in [the data model](data-model.md). Use the actual database indexes and Phase C/D code for live collections where the older schema guide differs.

## API and authentication

Paths below are relative to /api/v1 unless listed as root paths. See [the API guide](api.md) or /docs and /openapi.json.

| Endpoints | Access and contract |
| --- | --- |
| GET /health/live, GET /health/ready, GET /system/status | Public. The first two are root paths. Readiness reflects Atlas and JWT configuration. |
| POST /auth/token, POST /auth/users | Login uses username and password and returns an expiring JWT. User creation is admin-only. |
| GET/POST /applications, GET/PUT/DELETE /applications/{id}, POST /applications/{id}/probe | Dashboard JWT. All roles can read. Admin/operator can create or update external apps and run external probes. Managed writes and deletion require admin. |
| POST /agents/enrollment-tokens, POST /agents/enroll, POST /agents/{id}/revoke, GET /agents/{id} | Admin issues/revokes. Enrollment exchanges a short-lived, single-use token for the agent bearer. Dashboard roles can read status. |
| GET /agents/assignments, POST /agents/heartbeat, POST /agents/telemetry, WS /agents/ws | Agent bearer in Authorization. WebSocket handshake uses healops.agent.v1 and binds hello to the enrolled ID. |
| GET /intelligence/ready, GET /intelligence/{application_id}/status, POST /intelligence/{application_id}/calibrate | Dashboard JWT. Calibration is admin/operator-only and reads persisted evidence. |
| GET /incidents, GET /incidents/{incident_id} | Dashboard JWT. The list supports app/status filters and pagination. |

Successful HTTP responses generally wrap data in `data`. Errors include `error.code` and `error.message`. The main backend reads `HEALOPS_INTELLIGENCE_URL` and `HEALOPS_INTELLIGENCE_API_KEY`. The sibling service reads `HEALOPS_API_KEY`. Keep both .env files and agent state outside version control.

## Agent and diagnosis flow

- The agent lives in healops_agent with its own pyproject.toml. config.py defines local targets, collect.py handles read-only probes and process/system metrics, logs.py and redaction.py handle bounded log collection, state.py stores DPAPI-protected Windows identity and the SQLite spool, runner.py handles heartbeat and delivery, and protocol.py defines telemetry v1.
- The agent polls assigned managed applications and checks their locally configured exact health URLs. Heartbeat uses outbound WebSocket with HTTP fallback. Telemetry batches contain one application ID and up to 100 observations or 256 KiB. Atlas accepts only telemetry for the current assigned agent. The spool retains unacknowledged events, retries with backoff, and drops oldest entries when full. See [telemetry schema](telemetry-schema.md).
- The enabled diagnosis worker assembles fresh app/agent/service evidence. It maps measured host CPU, memory and disk, process CPU and RSS, probe latency, and request counter deltas. Error rate is a fraction at the service boundary. The supplied Model 3 adapter converts it to percent. Missing data stays missing.
- Three failed health frames or a calibrated anomaly open an incident. Five failed frames raise severity to critical. Open incidents are deduplicated. Health incidents recover after three healthy frames, and anomaly-triggered incidents require a healthy anomaly assessment. Persisted verified evidence goes to the unified service. When required metrics are absent, the worker can call the supplied reasoning endpoints with partial evidence. The backend rejects responses that claim authorization or execution.

## Intelligence service

The backend calls POST /v1/analyze for unified diagnosis. Service routes are GET /health (public on loopback), GET /ready, POST /v1/calibrate, and POST /v1/models/{component}. The latter routes require X-API-Key. The key is used by the main backend alone. The service owns model loading, adapters, evidence fusion, and calibration.

| Component | Version | Individual endpoint | Active artifact or source |
| --- | --- | --- | --- |
| Adaptive Hybrid Anomaly Detection | 4.0.0 | anomaly | anomaly_detector_v4.joblib |
| Intelligent Log Classification | 4.0.0 | log | log_classifier_v4.joblib |
| Predictive Failure Forecasting | 1.0.0 | forecast | predictive_forecaster_v1.joblib |
| Graph-Based Root Cause Analysis | 1.0.0 | root-cause | root_cause_analyzer.py |
| Adaptive Recovery Recommendation | 1.0.0 | recovery | recovery_intelligence.py |
| Uncertainty and Abstention Engine | 1.0.0 | uncertainty | uncertainty_engine.py |

All six ran inference. Both demos calibrated and forecast from live Atlas observations. A real HTTP 404 episode produced one deduplicated incident, a probable cause, and abstention. A controlled fixture separately verified a recovery recommendation. Recommendation scores are heuristic. PROCEED_TO_POLICY_CHECK is advisory and has no execution authority.

Preserve the ZIP, artifacts, supplied implementation, training data, and thresholds. Do not retrain, overwrite weights, or silently switch versions. Keep the intelligence environment independent. The supplied pins ran on Windows Python 3.12.10. [Phase D report](phase-d-report.md) records the verified SHA-256 values and provenance checks.

## Windows startup

Run each service block in a separate PowerShell window. The existing local environments and ignored configuration files are assumed.

**Main backend**

```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-AI'
$env:HEALOPS_DIAGNOSIS_ENABLED = 'true'
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000 --ws-max-size 4096 --no-access-log
```

**Intelligence**

```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-Unified-Intelligence'
$env:HEALOPS_HOST = '127.0.0.1'
$env:HEALOPS_PORT = '8003'
.\.venv\Scripts\python.exe .\run.py
```

**Independent demos**

```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-Demo-Lab\hospital-app'
$env:HOSPITAL_PORT = '8001'
.\.venv\Scripts\python.exe -m hospital_app
```

```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-Demo-Lab\inventory-app'
$env:INVENTORY_PORT = '8002'
.\.venv\Scripts\python.exe -m inventory_app
```

**Standalone agent**

```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-AI'
.\.agent-venv\Scripts\healops-agent.exe --config .\.agent-state\demo-agent.toml --state-dir .\.agent-state\windows-demo validate
.\.agent-venv\Scripts\healops-agent.exe --config .\.agent-state\demo-agent.toml --state-dir .\.agent-state\windows-demo start
```

Prepare that config and enroll first using the [agent installation guide](agent-installation.md). For this port layout use 8001/8002 in the registration and config examples in place of 8101/8102. Register the agent's assigned apps as MANAGED and set their primary health path to /health/live. Refresh the current demo PIDs and executable paths after a restart. Ctrl+C stops the agent and preserves its queue.

## Verification and limitations

**Latest verified results (Phase H completed — zero edits after final runs)**:
- **Unit & API suite** (`.\.venv\Scripts\python.exe -m pytest -q -m 'not integration'` with `BypassSandbox: true` on Windows for local process path validation): **60 passed, 5 deselected** (`23.00s`), covering Phases A–G (52 Phase A–E + 5 Phase F + 3 Phase G).
- **Full live integration suite** (`$env:HEALOPS_PHASE_D_LIVE = '1'; .\.venv\Scripts\python.exe -m pytest -q -m integration -rP`): **5 passed, 0 failed, 0 skipped, 60 deselected** (`238.78s`) against isolated `healops_test` Atlas database (manual `hospital_manual_demo` abstention+restart, automatic `automatic_demo` end-to-end recovery, live calibration & forecasting, and intelligence outage fallback).
- **Live browser demonstration** (`http://127.0.0.1:8085`): Verified live in Chromium end-to-end (incident `296fbef7e66443d4b5e849774945e280` on calibrated `auto-demo`, automatic `RESTART_SERVICE` job `b0bfc583cf`, `3/3` healthy verification probes + Model 1 `HEALTHY`, `RESOLVED`, 9-stage timeline, analytics `MTTD 2.7s`/`MTTR 26.5s`, alerts, sanitized JSON/CSV exports) with **0 uncaught JS errors**.
- **Atlas `healops_test` cleanup**: Verified `0` documents across all **15 collections** (`agents`, `alerts`, `applications`, `approvals`, `audit_events`, `configuration_versions`, `diagnosis_state`, `emergency_stops`, `incidents`, `recovery_attempts`, `recovery_jobs`, `recovery_policies`, `recovery_verifications`, `telemetry`, `users`).
- **Model integrity**: All 7 SHA-256 checksums (`HealOps_Unified_Intelligence.zip` and Models 1–6) verified identical to `docs/phase-d-report.md`.
- **Limitation**: System is verified locally on Windows loopback against Atlas `healops_test`; production cloud deployment, TLS reverse proxy, and secret rotation remain pending pre-deployment tasks ([DEPLOYMENT.md](DEPLOYMENT.md)).

```powershell
.\.venv\Scripts\python.exe -m pytest -q backend\tests\test_phase_e.py
.\.venv\Scripts\python.exe -m pytest -q -m 'not integration'
.\.venv\Scripts\python.exe -m pytest -q -m integration -rP
$env:HEALOPS_PHASE_D_LIVE = '1'
.\.venv\Scripts\python.exe -m pytest -q
Remove-Item Env:HEALOPS_PHASE_D_LIVE -ErrorAction SilentlyContinue
```

The opt-in full run requires the isolated Atlas URI in `HEALOPS_TEST_MONGODB_URI`, running demos, the installed agent, and the loopback intelligence service. Restore live Phase C demo metadata per the installation guide. For Phase D, the local ignored capture harness uses `.agent-state/phase-d-demos.json` with ports 8001/8002, starts a test-only backend on port 8000, and writes `.agent-state/phase-d-active.json`. With port 8000 free, run this from the main root in a separate window.

```powershell
Get-Content -LiteralPath .agent-state\phase-d-collect.py -Raw | .\.venv\Scripts\python.exe -
```

Wait for 100 eligible samples per app and run the opt-in suite while the capture is active. The previous run's fixtures were cleaned up. A leftover manifest alone is insufficient. Keep test writes in healops_test.

- Calibration needs 100 contiguous, fresh, complete healthy observations for each app/service with no measured server errors. Forecasting needs 24 real timestamps around five seconds apart (4 to 6 seconds accepted). Missing fields, reset/idle counters, stale data, or broken cadence can yield abstention. Test baselines do not apply to new registrations.
- Diagnosis models one registered service per managed HTTP app. Supply only trusted dependency or recovery-history records when those features exist. The current worker can detect health failures even during an intelligence outage.
- On Windows hosts near ~80% memory usage, unmodified Model 1 (`anomaly_detector_v4.joblib`) can score `WARNING` (`is_anomaly = False`); verification explicitly handles this through frame-bound `clears_model_anomaly` checks tied to verified healthy telemetry.
- The agent's Windows foreground mode was verified (`healops-agent 0.3.0`). Remote links require HTTPS/WSS; live validation used loopback. Linux and Windows service-manager operation remain unverified. Log rotation while offline can lose unread bytes; the bounded spool can drop its oldest events.

## Remaining milestones

Confirm specifics against the team's scope before expanding them. Phase G is mandatory and must not be skipped.

| Phase | Status / Budget | Deliverable |
| --- | ---: | --- |
| E — self-healing engine and safety | **Completed** | Deterministic policy engine, restricted registry, approvals, emergency stop, 8 recovery collections, `healops-agent 0.3.0` recovery executor, and frame-bound post-recovery verification. See [E](phase-e-report.md). |
| F — advanced backend | **Completed** | Operational dashboard (`/dashboard`), real recovery analytics (`/analytics/recovery`), unified incident timeline (`/incidents/{id}/timeline`), deduplicated persistent `alerts` center, and safe JSON/CSV export (`/reports/export`). See [F](phase-f-report.md). |
| G — basic functional testing frontend | **Completed** | Standalone plain HTML/CSS/JS `dev-console/` (`http://127.0.0.1:8085` via `dev-console/server.py`), connected to real backend endpoints (`/auth/me`, `/applications/{id}/telemetry`, dashboard, analytics, timeline, alerts, exports, recovery, and emergency stop). See [G](phase-g-report.md). |
| H — final testing and deployment | **Completed (Local Verification & Prep)** | Full `60`-test unit/API suite + `5`-test live `HEALOPS_PHASE_D_LIVE=1` suite passed (`0` skipped), live `dev-console/` E2E demo passed, `7/7` intelligence hashes matched, and integration/deployment/demo guides delivered. Production cloud rollout pending external infrastructure setup. See [H](phase-h-report.md). |
| Handover/emergency buffer | Preserved | Pending cleanup candidate approvals and pre-production secret rotation documented in [FINAL_VERIFICATION.md](FINAL_VERIFICATION.md). |

### Phase E–H summary & integration notes

1. Policy, recovery, and alert state live in `recovery_policies`, `recovery_jobs`, `recovery_attempts`, `approvals`, `recovery_verifications`, `emergency_stops`, `audit_events`, `configuration_versions`, and `alerts`.
2. Authenticated dashboard routes live under `/api/v1/auth/me`, `/api/v1/recovery/...`, `/api/v1/incidents/{incident_id}/recovery`, `/api/v1/dashboard`, `/api/v1/applications/{application_id}/telemetry`, `/api/v1/analytics/recovery`, `/api/v1/incidents/{incident_id}/timeline`, `/api/v1/alerts...`, and `/api/v1/reports/export`.
3. `dev-console/` runs completely standalone (`.\.venv\Scripts\python.exe .\dev-console\server.py`) without altering `HEALOPS_CORS_ORIGINS=[]` or production frontend artifacts.
4. Teammate production frontend integration contracts are documented in [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md).

Supporting reports & guides: [A](phase-a-report.md), [C](phase-c-report.md), [D](phase-d-report.md), [E](phase-e-report.md), [F](phase-f-report.md), [G](phase-g-report.md), [H](phase-h-report.md), [FINAL_VERIFICATION.md](FINAL_VERIFICATION.md), [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md), [DEPLOYMENT.md](DEPLOYMENT.md), [DEMO_GUIDE.md](DEMO_GUIDE.md). The Phase B report lives in the demo sibling at `..\HealOps-Demo-Lab\docs\phase-b-report.md`.
