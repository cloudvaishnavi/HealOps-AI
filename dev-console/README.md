# HealOps AI — Developer Testing Console (`dev-console/`)

Plain HTML, CSS, and ES-module JavaScript operations console built exclusively for internal verification and demonstration of the HealOps AI backend. **Keep excluded from production deployment builds and separate from the team's production frontend.**

## Security & Architecture Notes

- Uses an isolated pure-Python loopback dev proxy (`dev-console/server.py`) by default so the FastAPI backend retains `HEALOPS_CORS_ORIGINS=[]` with zero permissive production CORS changes.
- Keeps JWT tokens strictly in JavaScript memory for the current tab session (no `localStorage`, no hardcoded passwords, no intelligence API keys or MongoDB URIs).
- Never fabricates metrics, telemetry charts, predictions, or recovery successes; missing fields explicitly show `Not Available`.

## Exact Startup Commands

Run each component in its own PowerShell terminal on Windows:

### 1. Unified Intelligence Service (`127.0.0.1:8003`)

```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-Unified-Intelligence'
$env:HEALOPS_HOST = '127.0.0.1'
$env:HEALOPS_PORT = '8003'
.\.venv\Scripts\python.exe .\run.py
```

### 2. Main HealOps FastAPI Backend (`127.0.0.1:8000`)

```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-AI'
$env:HEALOPS_DIAGNOSIS_ENABLED = 'true'
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000 --ws-max-size 4096 --no-access-log
```

### 3. Independent Demo Applications (`8001` Hospital, `8002` Inventory)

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

### 4. Standalone Monitoring & Recovery Agent

```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-AI'
.\.agent-venv\Scripts\healops-agent.exe --config .\.agent-state\demo-agent.toml --state-dir .\.agent-state\windows-demo start
```

### 5. Developer Testing Frontend (`http://127.0.0.1:8085`)

```powershell
Set-Location 'C:\Users\tejes\OneDrive\Desktop\HealOps-AI'
.\.venv\Scripts\python.exe .\dev-console\server.py --host 127.0.0.1 --port 8085 --backend http://127.0.0.1:8000
```

Open **http://127.0.0.1:8085** in your browser and sign in with an existing backend account (`admin`, `operator`, or `viewer`).
