# HealOps AI — Deployment & Operations Guide

> [!NOTE]
> HealOps AI has been verified locally (with MongoDB Atlas integration tests running against the isolated `healops_test` database). **No cloud deployment has been performed**; production deployment items below define the required target topology and hardening before go-live.

## 1. Component Architecture & Manifests

| Component | Path | Python / Runtime Dependencies | Exposure |
| --- | --- | --- | --- |
| Main FastAPI Backend | `C:\Users\tejes\OneDrive\Desktop\HealOps-AI\backend` | Python 3.12, `requirements.txt` (`fastapi`, `uvicorn`, `pymongo`, `pydantic`, `PyJWT`, `pwdlib[argon2]`, `httpx`) | Behind HTTPS reverse proxy (`127.0.0.1:8000` internally) |
| Unified Intelligence Service | `C:\Users\tejes\OneDrive\Desktop\HealOps-Unified-Intelligence` | Separate Python 3.12 venv + pinned scikit-learn 1.6.1, NumPy, pandas, SciPy, Joblib 1.6.0 (`pip check` verified) | **Loopback only** (`127.0.0.1:8003`, private `X-API-Key`) |
| Standalone Monitoring Agent | `C:\Users\tejes\OneDrive\Desktop\HealOps-AI\healops_agent` | `healops_agent/pyproject.toml` (`healops-agent 0.3.0`: `pydantic`, `httpx`, `psutil`, `websockets`, `pywin32` on Win32) | Outbound HTTPS/WSS to backend only |
| Demo Applications (`Hospital` / `Inventory`) | `C:\Users\tejes\OneDrive\Desktop\HealOps-Demo-Lab` | Independent `.venv` and local JSON stores (ports `8001`, `8002`) | **Keep out of production builds** |
| Developer Testing Console | `C:\Users\tejes\OneDrive\Desktop\HealOps-AI\dev-console` | Static HTML/CSS/JS + stdlib `server.py` loopback proxy (`127.0.0.1:8085`) | **Keep excluded from production builds** |

## 2. MongoDB Atlas & Isolation Requirements

- Create dedicated database users with **least-privilege read/write roles scoped strictly to a single database**:
  - Production main backend: `HEALOPS_MONGODB_DATABASE=healops`
  - Integration testing only: separate user/URI scoped strictly to `healops_test` (`HEALOPS_TEST_MONGODB_URI`, never shared with production credentials)
  - Demo applications (`HealOps-Demo-Lab`): local isolated JSON stores (or separate isolated DBs if adapted)
- Configure Atlas IP Access List to allow **only** the backend host egress IPs (never `0.0.0.0/0` in production).
- Always connect using `mongodb+srv://` with TLS enabled (enforced automatically by `backend/app/database/mongo.py` which rejects `tlsInsecure` / invalid cert overrides).

## 3. Environment Configuration (Local Dev vs Production)

| Variable | Local Development | Production Requirement |
| --- | --- | --- |
| `HEALOPS_MONGODB_URI` | Isolated dev/test Atlas SRV URI | Dedicated production principal scoped strictly to `healops` |
| `HEALOPS_JWT_SECRET` | Random `>= 32` byte secret | Fresh cryptographically random `>= 64` byte secret stored in secret manager; rotated periodically |
| `HEALOPS_BOOTSTRAP_USERNAME` / `PASSWORD` | Initial setup only (`12–128` char password) | Set for initial bootstrap only, then **remove both variables and restart** after creating admin account |
| `HEALOPS_CORS_ORIGINS` | `[]` (when using `dev-console/server.py`) | Explicit exact HTTPS origin list, e.g. `["https://ops.example.com"]` |
| `HEALOPS_INTELLIGENCE_URL` | `http://127.0.0.1:8003` | Loopback origin (`127.0.0.1` or `::1` enforced by config validation) |
| `HEALOPS_INTELLIGENCE_API_KEY` | `>= 32` char ASCII key | Fresh high-entropy key shared privately with local intelligence sidecar |
| `HEALOPS_DIAGNOSIS_ENABLED` | `true` when worker active | `true` on single designated worker or with distributed `diagnosis_state` lease active |
| `HEALOPS_JWT_TTL_SECONDS` | `900` (`60..3600`) | Keep short-lived (`<= 900s`) |

## 4. Credential Rotation Checklist Before Production Deployment

1. Generate new `HEALOPS_JWT_SECRET` and remove bootstrap credentials (`HEALOPS_BOOTSTRAP_USERNAME` / `HEALOPS_BOOTSTRAP_PASSWORD`).
2. Rotate all Atlas database user passwords and ensure test credentials (`HEALOPS_TEST_MONGODB_URI`) are omitted from production `.env`.
3. Rotate `HEALOPS_INTELLIGENCE_API_KEY` / `HEALOPS_API_KEY` cleanly on backend and intelligence `.env` files.
4. Enroll production monitoring agents cleanly via single-use `POST /api/v1/agents/enrollment-tokens` and revoke any development agent credentials via `POST /api/v1/agents/{agent_id}/revoke`.

## 5. HTTPS, Agent & Sidecar Deployment Topology

1. **TLS Termination**: Bind Uvicorn backend (`uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000 --ws-max-size 4096 --no-access-log`) strictly to loopback behind Nginx / Caddy / cloud ALB providing HTTPS (`443`) + WSS.
2. **Intelligence Sidecar Isolation**: Run Unified Intelligence (`run.py`) on `127.0.0.1:8003` on the same host with `HEALOPS_API_KEY`. Never expose port `8003` to public or VPC-wide ingress.
3. **Standalone Monitoring Agent**:
   - Install `healops_agent` cleanly in its own `.agent-venv` (`pip install --no-deps ...` or `pip install .\healops_agent`).
   - Run `healops-agent enroll --token-stdin` (`DPAPI` encrypts credentials at rest on Windows via `.agent-state`).
   - In production `agent.toml`, use `backend_url = "https://<backend-domain>"` and omit `allow_http_loopback = true`. Configure strict local `allowed_actions` and `required_arguments` / `executable` allowlists only for processes owned by the monitored app.
4. **Exclusions**: Exclude `dev-console/`, `HealOps-Demo-Lab/`, `.agent-state/`, `.env`, `pytest`, and temporary demo scripts from production artifacts.

## 6. Deployment & Rollback Verification

- **Health Checks**: Probe `GET /health/live` (`200 LIVE`) and `GET /health/ready` (`200 READY`, `503 DEGRADED` if Atlas or JWT config fails).
- **Safe Recovery Rollback**: Store approved application configuration snapshots (`POST /api/v1/recovery/applications/{id}/configurations`); `ROLLBACK_CONFIGURATION` reverts only to verified approved snapshots after re-checking policy and approval.
- **Process Rollback**: Keep previous application wheel/venv and systemd/service unit intact; if emergency occurs post-deploy, activate Global Emergency Stop (`POST /api/v1/recovery/emergency-stop`) immediately to suspend automatic dispatches while keeping monitoring active.
