# HealOps AI — Hackathon Live Demonstration Guide

Follow these steps in order for a live end-to-end demonstration using isolated test fixtures (never modify production `healops` data).

## 1. Browser URLs & Ports

| Service | Browser URL / Address | Purpose |
| --- | --- | --- |
| Developer Testing Console | **http://127.0.0.1:8085** | Interactive dark-navy UI (`dev-console/`) |
| Main Backend API | `http://127.0.0.1:8000` | FastAPI backend (`/health/ready`, `/api/v1/...`) |
| Backend Swagger UI | **http://127.0.0.1:8000/docs** | OpenAPI contract explorer |
| Intelligence Service | `http://127.0.0.1:8003` | Loopback 6-model service (`GET /health` public; `/v1/*` backend-key protected) |
| Hospital Demo | **http://127.0.0.1:8001** | Independent demo (`HealOps-Demo-Lab/hospital-app`) |
| Inventory Demo | **http://127.0.0.1:8002** | Independent demo (`HealOps-Demo-Lab/inventory-app`) |

## 2. Exact PowerShell Startup Order

Open separate PowerShell terminals:

### Terminal 1 — Unified Intelligence Service (`8003`)
```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-Unified-Intelligence'
$env:HEALOPS_HOST = '127.0.0.1'
$env:HEALOPS_PORT = '8003'
.\.venv\Scripts\python.exe .\run.py
```

### Terminal 2 — Hospital & Inventory Demo Apps (`8001`, `8002`)
```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-Demo-Lab\hospital-app'
$env:HOSPITAL_PORT = '8001'
.\.venv\Scripts\python.exe -m hospital_app
```
(In another terminal for Inventory:)
```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-Demo-Lab\inventory-app'
$env:INVENTORY_PORT = '8002'
.\.venv\Scripts\python.exe -m inventory_app
```

### Terminal 3 — Main Backend (`8000`)
```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-AI'
$env:HEALOPS_DIAGNOSIS_ENABLED = 'true'
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000 --ws-max-size 4096 --no-access-log
```

### Terminal 4 — Monitoring & Recovery Agent
Ensure `.\.agent-state\demo-agent.toml` targets the active `hospital-app` and/or `inventory-app` PID/process definition (per [agent-installation.md](agent-installation.md)) and start:
```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-AI'
.\.agent-venv\Scripts\healops-agent.exe --config .\.agent-state\demo-agent.toml --state-dir .\.agent-state\windows-demo start
```

### Terminal 5 — Developer Testing Console (`8085`)
```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-AI'
.\.venv\Scripts\python.exe .\dev-console\server.py --host 127.0.0.1 --port 8085 --backend http://127.0.0.1:8000
```

## 3. Demonstration Walkthrough

1. **Login & Overview (`http://127.0.0.1:8085`)**:
   - Confirm `Backend: READY`, sign in with an enrolled `admin` or `operator` account, and view **Dashboard** counts (apps, connected agent, intelligence `READY (6/6)`).
2. **Applications & Telemetry**:
   - In **Applications**, inspect the registered `Hospital` / `Inventory` app, its connected `ONLINE` agent, and its recovery policy.
   - Open **Monitoring & Telemetry**, confirm `FRESH` status, real CPU/Memory/Latency charts, request/error rates, and redacted logs.
3. **Healthy Calibration (~8.5 minutes at 5s intervals)**:
   - Model 1 requires **100 contiguous healthy samples** with active requests (`POST /api/appointments` on `8001` or `POST /api/orders` on `8002` generating positive request deltas, e.g., every ~2.5–5s) and zero errors (~8–9 minutes live wait).
   - Model 3 forecasting additionally checks **24 consecutive 4–6 second metric timestamps**.
   - In **AI Intelligence**, click **Calibrate Selected App** once 100 samples accumulate (`Status: CALIBRATED`).
4. **Scenario A — Genuine ML Abstention + Safe Manual Recovery (Hospital Demo)**:
   - Trigger a clean stop of the demo app PID configured for restart, wait ~15–25s (3 failed `5s` probe intervals).
   - Observe **Incidents & Timeline**: `HEALTH_FAILURE` opens `OPEN`, and because unmodified `hospital_app` crash produces no matching failure log pattern, Model 6 preserves `ABSTAIN` (`policy_status: DENIED`, zero automatic jobs dispatched).
   - In **Recovery & Approvals**, use **Request Manual Recovery** -> select incident -> choose allowlisted `RESTART_SERVICE` -> enter reason -> confirm.
   - Wait ~15–20s: `healops-agent` restarts the verified process, **Recovery Verifications** tracks 3 consecutive fresh healthy checks -> transitions `PENDING` -> `VERIFIED` -> incident `RESOLVED`.
5. **Scenario B — Automated Live Recovery Demo (`test_phase_e_atlas.py`)**:
   - Faults yielding verified failure logs (`ERROR ... HTTP 500 ...`) classify under Model 2 -> Model 4 root cause -> Model 5 `RESTART_SERVICE` -> Model 6 `PROCEED_TO_POLICY_CHECK` -> deterministic Policy `AUTHORIZED` -> agent executes `RESTART_SERVICE` automatically -> 3 healthy probes + fresh Model 1 clearance -> `RESOLVED` (see `test_phase_e_atlas.py` for automated live execution).
6. **Analytics, Alerts & Report Export**:
   - Show **Alert Center** (`APPLICATION_FAILURE`, `RECOVERY_STARTED`, `RECOVERY_SUCCEEDED`), mark alerts read.
   - Show **Recovery Analytics** (calculated MTTR, success rate, abstention count, documented metric denominators).
   - In **Reports & Export**, download a sanitized CSV/JSON incident or analytics report.
7. **Safety Reset After Demo**:
   - Clear any active emergency stop (`admin` resume if activated), restart stopped demo terminals if needed, and verify only test fixtures are cleaned without touching production databases.
