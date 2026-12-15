# HealOps AI

HealOps AI provides an autonomous monitoring, diagnosis, and policy-gated self-healing backend built with FastAPI and MongoDB Atlas, a standalone Python monitoring & recovery agent (`healops-agent 0.3.0`), integration with the external 6-component `HealOps-Unified-Intelligence` service, and a standalone developer testing frontend under `dev-console/`. Swagger UI is available at `/docs` and the OpenAPI schema at `/openapi.json`.

## Windows PowerShell setup

Run these commands from the workspace root with Python 3.12 installed.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
notepad.exe .env
```

In Atlas, add the backend host's egress address to the project IP access list. Create a database user with read/write access scoped to the HealOps database. Use independent credentials for the Hospital and Inventory apps when those apps are implemented. The backend stores Phase A data only in the HealOps database and does not create demo collections.

Set the following values in the local .env file.

| Setting | Value |
| --- | --- |
| HEALOPS_MONGODB_URI | Atlas driver URI beginning with mongodb+srv://. URL-encode special characters in the database password. |
| HEALOPS_MONGODB_DNS_SERVER | Optional active system DNS server address for PyMongo SRV lookups. Use it if resolver selection causes Atlas lookup timeouts. |
| HEALOPS_JWT_SECRET | A cryptographically random signing key of at least 32 bytes. Store a stable value for all workers of this deployment. |
| HEALOPS_BOOTSTRAP_USERNAME | First administrator's lowercase username. |
| HEALOPS_BOOTSTRAP_PASSWORD | A unique administrator password containing 12–128 characters. |
| HEALOPS_CORS_ORIGINS | Optional JSON array of dashboard origins, for example ["https://dashboard.example.com"]. |

Launch the backend.

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Run the following from a second PowerShell window.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-RestMethod http://127.0.0.1:8000/health/ready
Invoke-RestMethod http://127.0.0.1:8000/api/v1/system/status
```

Readiness returns 503 until Atlas responds, index creation and configured bootstrap succeed, and JWT signing is configured. After signing in with the initial administrator, remove both bootstrap settings from .env and restart. The stored administrator remains available. Startup bootstrap never updates the password of an existing administrator. Use TLS when exposing the backend to a remote dashboard or agent.

## Run the local agent

For batched Atlas telemetry, protected credentials, configurable probes, and log collection, use the [standalone monitoring agent](docs/agent-installation.md). The commands below retain the Phase A console-only health checker.

Use Swagger or the [API guide](docs/api.md) to create an enrollment token, then exchange it for an agent credential. Store that credential securely on the agent host. Register a managed application using the enrolled agent ID.

```powershell
$healopsAgentCredential = Read-Host 'Agent credential' -AsSecureString
$env:HEALOPS_AGENT_TOKEN = ([pscredential]::new('healops-agent', $healopsAgentCredential)).GetNetworkCredential().Password
Remove-Variable healopsAgentCredential
try {
    .\.venv\Scripts\python.exe -m healops_agent --dashboard http://127.0.0.1:8000 --allow-origin http://127.0.0.1:8080
} finally {
    Remove-Item Env:HEALOPS_AGENT_TOKEN -ErrorAction SilentlyContinue
}
```

Pass an --allow-origin for each approved application origin. On a remote deployment, use the dashboard's HTTPS origin. Run the agent on the machine that can reach the managed app. The agent fetches its assignments, checks local targets at their configured intervals, and logs observed results to its own console. The backend records receipt of heartbeats. External checks can be triggered through the application probe endpoint.

## Test

```powershell
.\.venv\Scripts\python.exe -m pytest -q -m 'not integration'
$env:HEALOPS_PHASE_D_LIVE = '1'
.\.venv\Scripts\python.exe -m pytest -q -m integration -rP
Remove-Item Env:HEALOPS_PHASE_D_LIVE -ErrorAction SilentlyContinue
```

For Atlas integration tests, set `HEALOPS_TEST_MONGODB_URI` in `.env` with a separate principal scoped to the database named in its URI. Use `healops_test`, `healops_phase_a_test`, or a `healops_phase_a_test_` prefixed database. If set, `HEALOPS_TEST_MONGODB_DATABASE` must match the URI. The suite checks readiness, indexes, and cross-database read access. It creates authentication, application, and enrollment fixtures only in the test database and removes them using IDs or a unique run name. It skips when the dedicated URI is unavailable; setting `HEALOPS_PHASE_D_LIVE=1` enables the live calibration/forecasting/outage test (`60` unit/API + `5` live integration tests passing in Phase H).

## Developer Testing Console & Browser URLs

- Developer Testing Console: `http://127.0.0.1:8085` ([dev-console/README.md](dev-console/README.md))
- Main Backend & Swagger UI: `http://127.0.0.1:8000` / `http://127.0.0.1:8000/docs`
- Unified Intelligence Service: `http://127.0.0.1:8003` (`GET /health`)
- Demo Applications (`HealOps-Demo-Lab`): `http://127.0.0.1:8001` (Hospital), `http://127.0.0.1:8002` (Inventory)

See the [API guide](docs/api.md), [MongoDB schema design](docs/data-model.md), [Handover](docs/HANDOVER.md), [Live Demo Guide](docs/DEMO_GUIDE.md), [Frontend Integration Guide](docs/FRONTEND_INTEGRATION.md), [Deployment Guide](docs/DEPLOYMENT.md), [Final Verification](docs/FINAL_VERIFICATION.md), and phase reports ([A](docs/phase-a-report.md), [C](docs/phase-c-report.md), [D](docs/phase-d-report.md), [E](docs/phase-e-report.md), [F](docs/phase-f-report.md), [G](docs/phase-g-report.md), [H](docs/phase-h-report.md)).
