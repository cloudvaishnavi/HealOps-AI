# Phase E report — Safe Automatic Self-Healing Engine

## 1. Summary

Phase E is complete and verified. HealOps AI now connects Phase D incident detection and six-component intelligence diagnosis to a deterministic recovery policy engine, restricted recovery action registry, human approval and emergency stop controls, MongoDB recovery persistence, standalone agent recovery executor (`healops-agent 0.3.0`), and fresh post-recovery verification before marking any incident `RESOLVED`.

All six supplied intelligence components and trained artifacts remain completely unmodified (`7/7` SHA-256 checksums verified).

## 2. Implemented Functionality

- **Safety Permissions & Restricted Action Registry** ([permissions.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/safety/permissions.py), [registry.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/recovery/registry.py)): Added typed actions (`RESTART_SERVICE`, `RETRY_WITH_BACKOFF`, `RESTORE_CONFIGURATION`, `ROLLBACK_CONFIGURATION`, `RESTORE_BACKUP`, `ESCALATE_INCIDENT`), `RiskLevel` classifications (`NONE`, `LOW`, `MEDIUM`, `HIGH`), strict parameter validation, and explicit rejection of unsupported or `PROHIBITED_ACTIONS`.
- **Independent Deterministic Policy Engine** ([policy.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/recovery/policy.py)): Evaluates application identity, agent assignment and status, incident state, telemetry freshness, intelligence `PROCEED_TO_POLICY_CHECK` eligibility and abstention flags, capability intersection, policy allowlists, human approval rules, global/app emergency stops, concurrent job locks, retry limits, and cooldown timers, recording explicit reasons for every decision.
- **Recovery Workflow & Incident Integration** ([workflow.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/recovery/workflow.py), [diagnosis.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/intelligence/diagnosis.py)): `RecoveryCoordinator` orchestrates policy evaluation, approval creation/execution with pre-dispatch safety rechecks, manual recovery authorization, agent polling/ack/result recording, backend configuration restore/rollback/escalation, job cancellation, and background verification sweeps (`tick`). `Diagnosis.evaluate` preserves open incidents that have `recovery_attempts` until verification clears.
- **Post-Recovery Verification** ([verifier.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/verification/verifier.py)): Distinguishes action execution from actual application recovery (`PENDING`, `VERIFIED`, `FAILED`, `TIMED_OUT`, `MANUAL_INTERVENTION_REQUIRED`), requiring consecutive fresh post-action healthy health/readiness probes, running process state, zero error rate, and frame-bound Model 1 anomaly clearance (`clears_model_anomaly`) before incident resolution.
- **MongoDB Persistence** ([mongo.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/database/mongo.py), [recovery.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/repositories/recovery.py)): Added `RecoveryStore` and indexed collections: `recovery_policies`, `recovery_jobs` (partial unique `one_active_job_per_application` and unique `idempotency_key`), `recovery_attempts`, `approvals`, `recovery_verifications`, `emergency_stops`, `audit_events`, and `configuration_versions`.
- **Standalone Agent Recovery Executor** ([recovery.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/healops_agent/recovery.py), [runner.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/healops_agent/runner.py), [state.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/healops_agent/state.py)): Extended `healops-agent 0.3.0` with capability advertisement, recovery job polling, ack/result reporting, SQLite `executed_jobs` deduplication across agent restarts, local allowlist/config validation, bounded timeouts, restricted `RETRY_WITH_BACKOFF`, and verified process restart without shell execution (`_stop_verified_process` stops verified parent and Windows `venvlauncher` child processes).

## 3. Root Causes Resolved & Retained Fixes

### Root Causes Identified

1. **Legitimate Intelligence Abstention on Unmodified Hospital Demo**: Unmodified `HealOps-Demo-Lab` `hospital_app` failures without matching classified failure logs cause unmodified intelligence components 1–6 to return `ABSTAIN`. Phase E preserves abstention (`auto_policy_status = "DENIED"`, zero auto jobs dispatched) and verifies `RESTART_SERVICE` separately via explicit manual recovery (`/api/v1/recovery/manual`).
2. **`PENDING` Verification Stall After `RESTART_SERVICE` on `auto-demo`**: Following recovery on this host, RAM/disk utilization caused unmodified Model 1 (`anomaly_detector_v4.joblib`) to report `status = "WARNING"` with `is_anomaly = False` (`is_warning = True`) rather than `status = "HEALTHY"`. The initial verifier required `status == "HEALTHY"`, keeping `recovery_verifications` in `PENDING` even with `>= 3` consecutive healthy probes.
3. **Windows Process-Tree & Timing Races**: Python 3.12 `venvlauncher` on Windows spawns a child `python.exe` that outlived parent termination without recursive verified cleanup, and reading `now` before DB fetches could trigger false `AGENT_OFFLINE` evaluations.

### Retained Changes & Additional Verification Work

- **Gemini changes retained**: Initial root-cause fix allowing safe `WARNING` (`is_anomaly = False`) Model 1 clearance alongside strict healthy frame checks, verified child-process stopping, and the calibrated `auto-demo` automatic end-to-end scenario in [test_phase_e_atlas.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/tests/test_phase_e_atlas.py).
- **Codex improvements retained**: Hardened `clears_model_anomaly` in [verifier.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/verification/verifier.py) (`is_anomaly is False`, `is_warning is (status == "WARNING")`, `model_id == "healops_model_1"`, `observed_at > verification.observed_after`, `0 <= now - observed_at <= 55s`, matching `probe_event_id` tied to a verified healthy frame with running process state, zero `error_rate`, and readiness probe present), frame-bound `anomaly_evaluation` recording in [diagnosis.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/intelligence/diagnosis.py), future-heartbeat rejection (`0 <= now - last_heartbeat_at`), reading `now = utc_now()` after agent state fetch in [workflow.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/recovery/workflow.py), `_stop_verified_process` identity validation in [recovery.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/healops_agent/recovery.py), and `HEALOPS_PHASE_E_TEST_RUN` cleanup isolation in `test_phase_e_atlas.py`.
- **Resumed verification**: Recovered Codex's final `pytest-24` artifact confirming both `RESTART_SERVICE` jobs succeeded cleanly, confirmed `0` leftover documents in `healops_test`, and re-ran and verified focused, regression, integration, and SHA-256 integrity checks against the saved codebase with no further code changes required.

## 4. Test Results

All checks below ran after the final code edit against the current workspace (`BypassSandbox: true` used on Windows where local process executable paths or Atlas/loopback networking are required):

| Suite | Command | Outcome | Notes |
| --- | --- | --- | --- |
| Phase E focused unit/API | `.\.venv\Scripts\python.exe -m pytest -q backend\tests\test_phase_e.py` | **12 passed** (`7.38s`) | Covers policy, registry, RBAC, approvals, stop, cooldown/limits, verification, config restore/rollback, and local agent restart/retry. |
| Full non-integration regression | `.\.venv\Scripts\python.exe -m pytest -q -m 'not integration'` | **52 passed, 5 deselected** (`17.15s`) | Preserves all 40 prior Phase A–D unit tests + all 12 Phase E tests. |
| Live Atlas + Agent + Intelligence integration | `.\.venv\Scripts\python.exe -m pytest -q -m integration -rP` | **4 passed, 1 skipped, 52 deselected** (`194.08s`) | Passed: `test_atlas_main_readiness_and_isolation`, `test_atlas_test_database_api_and_enrollment`, `test_phase_c_windows_agent_with_two_demos_and_atlas`, `test_phase_e_live_hospital_abstention_manual_recovery_and_automatic_end_to_end`. Skipped: `test_phase_d_atlas.py` (`HEALOPS_PHASE_D_LIVE` unset). |
| Atlas `healops_test` post-run cleanup | `MongoClient(HEALOPS_TEST_MONGODB_URI)['healops_test']` collection counts | **0 documents across all 14 collections** | Confirmed empty: `agents`, `applications`, `approvals`, `audit_events`, `configuration_versions`, `diagnosis_state`, `emergency_stops`, `incidents`, `recovery_attempts`, `recovery_jobs`, `recovery_policies`, `recovery_verifications`, `telemetry`, `users`. |

## 5. Live End-to-End Recovery Demonstration Results

Executed via `test_phase_e_live_hospital_abstention_manual_recovery_and_automatic_end_to_end` ([test_phase_e_atlas.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/tests/test_phase_e_atlas.py)) with the FastAPI backend connected to `healops_test`, loopback Unified Intelligence (`127.0.0.1:8003`), installed `.agent-venv\Scripts\healops-agent.exe` (`0.3.0`), unmodified `HealOps-Demo-Lab` `hospital_app`, and a calibrated restartable FastAPI demo target (`auto-demo`).

| Metric | Scenario 1: Hospital Demo (Manual Recovery) | Scenario 2: Calibrated Demo (Automatic Recovery) |
| --- | --- | --- |
| Application target | Unmodified `hospital_app` (`HealOps-Demo-Lab`) | Calibrated `auto-demo` (100 live samples + `HTTP 500` error log on `/_trigger_fault`) |
| Fault triggered | Verified process stop (`initial_pid`: `7248`) | Fault injection (`initial_pid`: `15108`, `/health/live` & `/health/ready` 503 + HTTP 500 error log) |
| Incident ID | `1f2e81a2aa794a44880236cf3108b748` | `0f6a0a97de37481387fc76d410aaab3f` |
| Intelligence `analysis_status` | `ABSTAIN` (`recovery_authorized`: `False`, `execution_performed`: `False`) | `PROCEED_TO_POLICY_CHECK` (`recommended_action`: `RESTART_SERVICE`) |
| Policy decision | `auto_policy_status`: `DENIED` (zero auto jobs dispatched) | `policy_status`: `AUTHORIZED` |
| Recovery trigger & Job ID | Explicit `POST /api/v1/recovery/manual` (`2a4656f5925740f4bf6bdfc217f2f9b6`) | Automatic dispatch (`ddf9ab565ad84c4c903cc7f6417aede8`) |
| Restarted PID (Agent executed) | `28112` | `32844` |
| Post-recovery verification | `VERIFIED` (fresh probes & Model 1 clearance) | `VERIFIED` (3 fresh healthy probes & Model 1 clearance) |
| Final incident status | `RESOLVED` | `RESOLVED` |

## 6. Safety Controls Verification Matrix

| Control / Behavior | Verified Scope | Evidence Source |
| --- | --- | --- |
| Incident detection, diagnosis & policy authorization | **Live E2E + Unit/API** | `test_phase_e_atlas.py` (`automatic_demo`); `test_policy_authorizes_valid_and_blocks_abstention_or_stale_telemetry` |
| Genuine ML abstention blocks automatic recovery | **Live E2E + Unit/API** | `test_phase_e_atlas.py` (`hospital_manual_demo` -> `ABSTAIN`/`DENIED`, zero auto jobs); `test_phase_e.py` |
| Explicit manual recovery vs automatic recovery distinction | **Live E2E + Unit/API** | `test_phase_e_atlas.py` (`hospital_manual_demo` vs `automatic_demo`); `test_phase_e.py` |
| Agent process recovery execution (`RESTART_SERVICE`) & fresh health + Model 1 verification gating `RESOLVED` | **Live E2E + Unit/API** | `test_phase_e_atlas.py` (PID restarts `7248->28112`, `15108->32844`); `test_verification_gates_incident_resolution_and_handles_failure`, `test_model_anomaly_verification_requires_fresh_non_anomaly_status` |
| Unsupported/prohibited actions & RBAC / agent assignment isolation | **Unit/API** | `test_registry_rejects_unsupported_and_prohibited_actions`, `test_unauthorized_actions_rbac_and_agent_isolation` |
| Human approval enforcement, rejection, expiry & pre-execution safety recheck | **Unit/API** | `test_human_approval_enforcement_expiry_and_safety_recheck`, `test_approval_rejection_expiry_and_verification_timeout_with_rollback` |
| Global emergency stop, queued job cancellation, continued monitoring & admin resume | **Unit/API** | `test_global_emergency_stop_continues_monitoring_and_cancels_queued_jobs` |
| Job expiry, cooldowns, attempt limits & duplicate job prevention (`executed_jobs` SQLite) | **Unit/Local Agent** | `test_job_expiry_and_attempt_limits_and_cooldown`, `test_agent_executes_real_process_restart_and_prevents_duplicates` |
| Failed verification handling, verification timeout & configuration restore/rollback + audit history | **Unit/API** | `test_verification_gates_incident_resolution_and_handles_failure`, `test_configuration_restore_and_rollback_and_history_endpoints`, `test_approval_rejection_expiry_and_verification_timeout_with_rollback` |
| `RETRY_WITH_BACKOFF` local agent execution | **Unit/Local Agent** | `test_agent_executes_retry_with_backoff_on_local_probe` |
| Intelligence service unavailability safe handling | **Unit (Phase D preserved)** | `backend/tests/test_phase_d.py::test_phase_d_outage_returns_legacy_model_not_ready_without_prediction` |

## 7. New Phase E Backend APIs

Mounted under `/api/v1` in [main.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/main.py) ([recovery.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/api/recovery.py), [agent_recovery.py](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/backend/app/api/agent_recovery.py)):

- **Dashboard & Operator Recovery APIs**:
  - `GET /api/v1/recovery/actions` (`SignedIn`)
  - `GET /api/v1/recovery/policies/{application_id}` (`SignedIn`)
  - `PUT /api/v1/recovery/policies/{application_id}` (`Administrator`)
  - `GET /api/v1/recovery/jobs` (`SignedIn`)
  - `GET /api/v1/recovery/jobs/{job_id}` (`SignedIn`)
  - `POST /api/v1/recovery/jobs/{job_id}/cancel` (`Writer`)
  - `GET /api/v1/recovery/attempts` (`SignedIn`)
  - `GET /api/v1/incidents/{incident_id}/recovery` (`SignedIn`)
  - `GET /api/v1/recovery/approvals` (`SignedIn`)
  - `POST /api/v1/recovery/approvals/{approval_id}/approve` (`Writer`)
  - `POST /api/v1/recovery/approvals/{approval_id}/reject` (`Writer`)
  - `POST /api/v1/recovery/manual` (`Writer`, `201`)
  - `GET /api/v1/recovery/verifications` (`SignedIn`)
  - `GET /api/v1/recovery/verifications/{attempt_id}` (`SignedIn`)
  - `POST /api/v1/recovery/verifications/{attempt_id}/evaluate` (`Writer`)
  - `GET /api/v1/recovery/emergency-stop` (`SignedIn`)
  - `POST /api/v1/recovery/emergency-stop` (`Writer`)
  - `POST /api/v1/recovery/emergency-stop/resume` (`Administrator`)
  - `GET /api/v1/recovery/audit` (`SignedIn`)
  - `GET /api/v1/recovery/applications/{application_id}/configurations` (`SignedIn`)
  - `POST /api/v1/recovery/applications/{application_id}/configurations` (`Administrator`, `201`)
- **Authenticated Agent Recovery APIs** (`AgentToken`):
  - `GET /api/v1/agents/recovery/jobs`
  - `POST /api/v1/agents/recovery/jobs/{job_id}/ack`
  - `POST /api/v1/agents/recovery/jobs/{job_id}/result`

## 8. Model Integrity Verification

Verified against the original checksums recorded in [phase-d-report.md](file:///C:/Users/tejes/OneDrive/Desktop/HealOps-AI/docs/phase-d-report.md):

| Artifact | Verified SHA-256 | Match |
| --- | --- | --- |
| `HealOps_Unified_Intelligence.zip` | `fdb038926a9e9677919ef0147dc5840d18894c0d1229432d22fbdce6a0085723` | Exact match |
| Model 1 (`anomaly_detector_v4.joblib`) | `0c9186a130e662d307c2f08b1ef794bb7665e147e95e9771d7e35528a81eb61a` | Exact match |
| Model 2 (`log_classifier_v4.joblib`) | `876baf9c0cc56d00dde3c180143108c7cabcd6061e9b9d39ff401905b9c9a2ff` | Exact match |
| Model 3 (`predictive_forecaster_v1.joblib`) | `19b5c10462ec9c26b3fc92ec000cf18c785234b3b4ce94dc6b7f561cf2c7d397` | Exact match |
| Model 4 (`root_cause_analyzer.py`) | `d2dd5c775db8467a3787829db7d09da19ba580367d5e88503c4f117a74de25ee` | Exact match |
| Model 5 (`recovery_intelligence.py`) | `18f590310d544aa399c89c47a58c858ce22d1700a524fa3d0b6706f09f6ee83f` | Exact match |
| Model 6 (`uncertainty_engine.py`) | `e7f5523f2d3f89ad1dfb4b2cbf4943591998d2959d2abbdd87e028e33502aa66` | Exact match |

## 9. Known Limitations & Remaining Scope

- **Unit-tested vs live-injected safety paths**: Human approval workflows, global emergency stop + queued cancellation, attempt limits/cooldowns, job expiry, SQLite duplicate job prevention, configuration restore/rollback, and `RETRY_WITH_BACKOFF` were validated in focused unit/local tests (`test_phase_e.py`) rather than separate live Atlas integration cases.
- **Phase D opt-in live test skipped by default**: `test_phase_d_atlas.py` skips unless `HEALOPS_PHASE_D_LIVE=1` is set with the `.agent-state/phase-d-collect.py` live sample capture running.
- **Host memory baseline**: On Windows hosts near ~80% memory usage, unmodified Model 1 frequently classifies healthy post-recovery telemetry as `WARNING` (`is_anomaly = False`); verification explicitly handles this safely via frame-bound `clears_model_anomaly` checks.
- **Agent execution environment**: Windows foreground execution is verified (`healops-agent 0.3.0`); Linux and Windows service-manager installation remain unverified.
- **Next milestones**: Phase F (advanced backend features), Phase G (mandatory HTML/CSS/JS functional testing frontend in `dev-console/`), and Phase H (final testing and deployment preparation) remain to be implemented.

## 10. Reproduction & Startup Commands

From `C:\Users\tejes\OneDrive\Desktop\HealOps-AI` (ensure `.env` defines isolated `HEALOPS_TEST_MONGODB_URI` and intelligence URL `127.0.0.1:8003`):

```powershell
# 1. Focused Phase E unit & API suite
.\.venv\Scripts\python.exe -m pytest -q backend\tests\test_phase_e.py

# 2. Full non-integration regression suite
.\.venv\Scripts\python.exe -m pytest -q -m 'not integration'

# 3. Live Atlas + Intelligence + Agent + Demo integration suite (writes to healops_test only)
.\.venv\Scripts\python.exe -m pytest -q -m integration -rP
```

Standalone service commands when launching components manually:

```powershell
# Unified Intelligence (from C:\Users\tejes\OneDrive\Desktop\HealOps-Unified-Intelligence)
$env:HEALOPS_HOST = '127.0.0.1'
$env:HEALOPS_PORT = '8003'
.\.venv\Scripts\python.exe .\run.py

# Main Backend (from C:\Users\tejes\OneDrive\Desktop\HealOps-AI)
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000 --ws-max-size 4096 --no-access-log

# Hospital Demo (from C:\Users\tejes\OneDrive\Desktop\HealOps-Demo-Lab\hospital-app)
.\.venv\Scripts\python.exe -m hospital_app

# Monitoring & Recovery Agent (from C:\Users\tejes\OneDrive\Desktop\HealOps-AI)
.\.agent-venv\Scripts\healops-agent.exe --config .\.agent-state\demo-agent.toml --state-dir .\.agent-state\windows-demo start
```
