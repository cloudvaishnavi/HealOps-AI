# Phase D verification report

The main backend now consumes persisted Phase C observations, detects consecutive probe failures and calibrated anomalies, deduplicates open incidents, and sends scoped evidence to the supplied intelligence service. Incident list and detail APIs expose the model outputs, evidence references, and abstention state. The intelligence service remains bound to loopback and authenticated by a private key.

## Verification results

- **44 tests passed** with live Phase D verification enabled, including the existing 38 Phase A and C cases.
- The supplied service returned HTTP 200 for health and authenticated readiness, reported six loaded components, and rejected unauthenticated readiness with HTTP 401.
- Hospital and Inventory each calibrated with **100 real healthy Atlas samples**. Both produced actual Model 1 scores and Model 3 forecasts from **24 measured frames** within the model's 4–6 second cadence tolerance.
- A registered health probe to an absent demo route returned three real HTTP 404 responses. The backend persisted one open incident. Reprocessing the same observation did not add another incident. The unified service identified a probable cause on the registered service and abstained from recovery. Forecasting and calibration correctly reported insufficient evidence for that failed registration.
- Separate fixture inference verified Model 2 classification and a Model 5 advisory recommendation of RETRY_WITH_BACKOFF. No action was executed. Model 6 produced the real incident's abstention decision. The main backend remained ready when the intelligence transport was made unavailable in the test harness.
- Phase D writes used the isolated Atlas test database. The isolated demo instances and Phase B baseline dataset remained separate from the main deployment.

| Component | Loaded version | Actual inference verification |
| --- | --- | --- |
| Model 1 anomaly detection | 4.0.0 | Calibrated and scored both live demos. |
| Model 2 log classification | 4.0.0 | Classified a controlled log fixture. |
| Model 3 failure forecasting | 1.0.0 | Generated forecasts for both live demos and abstained on insufficient incident history. |
| Model 4 root cause | 1.0.0 | Returned ROOT_CAUSE_IDENTIFIED for the live probe episode. |
| Model 5 recovery ranking | 1.0.0 | Returned RECOVERY_RECOMMENDED for a controlled fixture and abstained on the live incident. |
| Model 6 uncertainty | 1.0.0 | Returned ABSTAIN for the live incident. |

## Integrity and compatibility

The original ZIP SHA-256 was `fdb038926a9e9677919ef0147dc5840d18894c0d1229432d22fbdce6a0085723` before and after integration. Before loading, the active source and artifact bytes were compared with the supplied archive and artifact inventory, and active imports and the available serialized structure were inspected. The package provides hash-based provenance from the teammate's supplied copy. Joblib deserialization requires a trusted source. [scikit-learn model persistence](https://scikit-learn.org/stable/model_persistence.html)

The separate Windows environment passed `pip check` on Python 3.12.10 with all supplied dependency pins, including scikit-learn 1.6.1, NumPy 2.4.6, pandas 2.2.3, SciPy 1.16.3, and Joblib 1.6.0. The package report lists Python 3.13.18. Actual loading and inference passed on the installed 3.12 runtime. Main backend dependencies and model algorithms stayed in place.

| Model | Active artifact or reasoning module | Observed SHA-256 before and after |
| --- | --- | --- |
| 1 | anomaly_detector_v4.joblib | `0c9186a130e662d307c2f08b1ef794bb7665e147e95e9771d7e35528a81eb61a` |
| 2 | log_classifier_v4.joblib | `876baf9c0cc56d00dde3c180143108c7cabcd6061e9b9d39ff401905b9c9a2ff` |
| 3 | predictive_forecaster_v1.joblib | `19b5c10462ec9c26b3fc92ec000cf18c785234b3b4ce94dc6b7f561cf2c7d397` |
| 4 | root_cause_analyzer.py | `d2dd5c775db8467a3787829db7d09da19ba580367d5e88503c4f117a74de25ee` |
| 5 | recovery_intelligence.py | `18f590310d544aa399c89c47a58c858ce22d1700a524fa3d0b6706f09f6ee83f` |
| 6 | uncertainty_engine.py | `e7f5523f2d3f89ad1dfb4b2cbf4943591998d2959d2abbdd87e028e33502aa66` |

## Operational limits

- The adapter uses host CPU, memory and disk percentages, verified process CPU and RSS in MiB, primary health-probe latency, and deltas from actual request and server-error counters. It sends the error rate as a fraction and retains measured UTC timestamps. The supplied forecast adapter converts the fraction to percent.
- Missing fields, reset counters, intervals without requests, stale or mixed service observations, and irregular forecast cadence produce insufficient-data or abstention outcomes. Calibration requires a fresh contiguous span with healthy primary and readiness probes and zero observed errors.
- Diagnosis currently treats each managed HTTP registration as one service scoped to its assigned agent. The backend uses no invented dependency edges, recovery history, or approvals. When a full metric vector is absent, it can call the supplied reasoning endpoints with partial evidence. Model scores are heuristic evidence.
- The demonstrated baselines belong to temporary isolated test registrations. Newly registered applications need their own healthy calibration. No training or production validation was performed.
- A successful policy-check decision is advisory. Phase D contains no execution or recovery authorization path.

## Start locally

In one PowerShell window from the intelligence sibling workspace:

```powershell
Set-Location "$env:USERPROFILE\OneDrive\Desktop\HealOps-Unified-Intelligence"
$env:HEALOPS_HOST = '127.0.0.1'
$env:HEALOPS_PORT = '8003'
.\.venv\Scripts\python.exe .\run.py
```

In another window from the main HealOps workspace:

```powershell
Set-Location "$env:USERPROFILE\OneDrive\Desktop\HealOps-AI"
$env:HEALOPS_DIAGNOSIS_ENABLED = 'true'
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000 --ws-max-size 4096 --no-access-log
```

The ignored local configuration files contain the shared key. Start Hospital with `HOSPITAL_PORT=8001` and Inventory with `INVENTORY_PORT=8002` from their independent lab environments. Use the [agent installation guide](agent-installation.md) to register and monitor them. The test-only capture used these ports and the isolated Atlas database.

Phase E awaits approval.
