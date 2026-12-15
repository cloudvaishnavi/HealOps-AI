"""Live Phase E integration and end-to-end recovery demonstration on isolated Atlas healops_test."""

import asyncio
import json
import os
import socket
import sys
from datetime import timedelta
from pathlib import Path
from secrets import token_urlsafe
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
import psutil
import pytest
import uvicorn

from backend.app.authentication.security import new_user, utc_now
from backend.app.main import create_app
from backend.app.repositories.mongo import Repository
from backend.app.schemas.identity import Role
from healops_agent.collect import ApplicationSampler, HostSampler
from healops_agent.config import Application, ProcessTarget, TargetProbe
from healops_agent.protocol import TelemetryBatch
from test_atlas import atlas_settings, require_status, verify_database_scope

pytestmark = [
    pytest.mark.integration,
    pytest.mark.anyio,
    pytest.mark.skipif(os.name != "nt", reason="Live Phase E Windows agent demonstration requires Windows"),
]

ROOT = Path(__file__).resolve().parents[2]
DEMO_HOSPITAL_DIR = ROOT.parent / "HealOps-Demo-Lab" / "hospital-app"
DEMO_HOSPITAL_PYTHON = DEMO_HOSPITAL_DIR / ".venv" / "Scripts" / "python.exe"
AGENT_PYTHON = ROOT / ".agent-venv" / "Scripts" / "python.exe"
AGENT_EXE = ROOT / ".agent-venv" / "Scripts" / "healops-agent.exe"
API = "/api/v1"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def eventually(predicate, timeout_seconds=45.0, interval=0.5):
    async with asyncio.timeout(timeout_seconds):
        while True:
            value = await predicate()
            if value:
                return value
            await asyncio.sleep(interval)


def stop_process_tree(pid: int | None, run_id: str) -> None:
    if not pid:
        return
    try:
        proc = psutil.Process(pid)
        if proc.environ().get("HEALOPS_PHASE_E_TEST_RUN") != run_id:
            return
    except psutil.Error:
        return
    children = []
    try:
        for child in proc.children(recursive=True):
            try:
                if child.environ().get("HEALOPS_PHASE_E_TEST_RUN") == run_id:
                    children.append(child)
            except psutil.Error:
                pass
    except psutil.Error:
        pass
    for child in children:
        try:
            child.terminate()
        except psutil.Error:
            pass
    try:
        proc.terminate()
    except psutil.Error:
        pass
    _, alive = psutil.wait_procs([*children, proc], timeout=5.0)
    for target in alive:
        try:
            target.kill()
        except psutil.Error:
            pass


async def _wait_http_ok(url: str, timeout_seconds=20.0) -> None:
    async with httpx.AsyncClient(trust_env=False, timeout=3.0) as client:
        async def check():
            try:
                resp = await client.get(url)
                return resp.status_code == 200
            except httpx.HTTPError:
                return False

        await eventually(check, timeout_seconds=timeout_seconds, interval=0.3)


async def test_phase_e_live_hospital_abstention_manual_recovery_and_automatic_end_to_end(atlas_settings, tmp_path):
    primary, test = atlas_settings
    if not AGENT_EXE.is_file() or not DEMO_HOSPITAL_PYTHON.is_file():
        pytest.skip("Requires installed .agent-venv healops-agent.exe and HealOps-Demo-Lab hospital-app venv")
    if not primary.intelligence_url or not primary.intelligence_api_key:
        pytest.skip("Requires configured HEALOPS_INTELLIGENCE_URL and HEALOPS_INTELLIGENCE_API_KEY")

    # Verify intelligence service is reachable before starting the live demonstration.
    async with httpx.AsyncClient(base_url=primary.intelligence_url, trust_env=False, timeout=4.0) as intel:
        try:
            health = await intel.get("/health")
            if health.status_code != 200:
                pytest.skip("Intelligence service is not healthy on loopback")
        except httpx.HTTPError:
            pytest.skip("Intelligence service is not running on loopback")

    config = test.model_copy(update={
        "intelligence_url": primary.intelligence_url,
        "intelligence_api_key": primary.intelligence_api_key,
        "diagnosis_enabled": True,
        "diagnosis_interval_seconds": 2.0,
    })

    app = create_app(config)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, ws_max_size=4096))
    server_task = asyncio.create_task(server.serve(sockets=[listener]))

    run_id = "phase-e-" + uuid4().hex[:12]
    fixture_env = os.environ.copy() | {"HEALOPS_PHASE_E_TEST_RUN": run_id}
    user_id = uuid4().hex
    password = token_urlsafe(24)
    app_ids: list[str] = []
    agent_ids: list[str] = []
    agent_proc = None
    hospital_pid_file = tmp_path / "hospital.pid"
    auto_pid_file = tmp_path / "auto_demo.pid"
    hospital_initial_pid = None
    auto_initial_pid = None
    fixtures_allowed = False

    try:
        await eventually(lambda: asyncio.sleep(0, result=server.started), timeout_seconds=20.0)
        async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=8.0) as api:
            require_status(await api.get("/health/live"), 200, "Phase E test backend liveness")
            require_status(await api.get("/health/ready"), 200, "Phase E test backend readiness")

            mongo = app.state.mongo
            await verify_database_scope(mongo, test.mongodb_database, primary.mongodb_database)
            db = mongo.healops
            fixtures_allowed = True

            await Repository(db).add_user(await new_user(run_id, password, Role.ADMIN, user_id=user_id))
            login = await api.post(f"{API}/auth/token", json={"username": run_id, "password": password})
            require_status(login, 200, "Phase E admin login")
            admin = {"Authorization": "Bearer " + login.json()["data"]["access_token"]}

            ready = await api.get(f"{API}/intelligence/ready", headers=admin)
            assert ready.json()["data"] == {"status": "READY", "loaded_components": 6}

            # Enroll real Windows DPAPI agent
            issued = await api.post(f"{API}/agents/enrollment-tokens", headers=admin, json={"name": run_id})
            require_status(issued, 201, "Enrollment issuance")
            agent_id = issued.json()["data"]["agent_id"]
            agent_ids.append(agent_id)
            config_file = tmp_path / "agent.toml"
            state_dir = tmp_path / "agent-state"
            config_file.write_text(f'backend_url = "{origin}"\nallow_http_loopback = true\n', encoding="utf-8")

            cli = [str(AGENT_EXE), "--config", str(config_file), "--state-dir", str(state_dir)]
            enroll_proc = await asyncio.create_subprocess_exec(
                *cli, "enroll", "--token-stdin", cwd=tmp_path,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(
                enroll_proc.communicate(issued.json()["data"]["enrollment_token"].encode() + b"\n"),
                timeout=20.0,
            )
            assert enroll_proc.returncode == 0, stderr.decode(errors="replace")

            # --- Target 1: Real unmodified HealOps-Demo-Lab hospital-app ---
            hosp_port = free_port()
            hosp_data = tmp_path / "hospital-data"
            hosp_data.mkdir()
            hosp_env = fixture_env | {
                "HOSPITAL_PORT": str(hosp_port),
                "HOSPITAL_DATA_DIR": str(hosp_data),
            }
            hosp_proc = await asyncio.create_subprocess_exec(
                str(DEMO_HOSPITAL_PYTHON), "-m", "hospital_app",
                cwd=DEMO_HOSPITAL_DIR, env=hosp_env,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            hospital_initial_pid = hosp_proc.pid
            hospital_pid_file.write_text(str(hospital_initial_pid), encoding="ascii")
            await _wait_http_ok(f"http://127.0.0.1:{hosp_port}/health/live")

            hosp_reg = await api.post(f"{API}/applications", headers=admin, json={
                "name": run_id + "-hospital",
                "base_url": f"http://127.0.0.1:{hosp_port}",
                "health_check_path": "/health/live",
                "monitoring_mode": "MANAGED",
                "agent_id": agent_id,
                "monitoring_interval_seconds": 10,
                "technology": "FastAPI",
                "sandbox": True,
                "recovery_permissions": {"actions": ["RESTART_SERVICE", "RETRY_WITH_BACKOFF"]},
            })
            require_status(hosp_reg, 201, "Hospital registration")
            hosp_app_id = hosp_reg.json()["data"]["application_id"]
            app_ids.append(hosp_app_id)
            require_status(
                await api.put(f"{API}/recovery/policies/{hosp_app_id}", headers=admin, json={
                    "enabled": True,
                    "auto_recovery_enabled": True,
                    "allowed_actions": ["RESTART_SERVICE", "RETRY_WITH_BACKOFF"],
                    "approval_required_actions": [],
                    "require_approval_for_risk_levels": [],
                    "max_attempts_per_incident": 3,
                    "max_attempts_per_hour": 5,
                    "cooldown_seconds": 5,
                    "job_ttl_seconds": 90,
                    "execution_timeout_seconds": 25,
                    "verification_timeout_seconds": 45,
                    "verification_consecutive_healthy": 3,
                }),
                200, "Hospital recovery policy",
            )

            # --- Target 2: Real restartable HTTP service with genuine API_FAILURE log on fault ---
            auto_port = free_port()
            auto_log = tmp_path / "auto_requests.jsonl"
            auto_log.write_text("", encoding="utf-8")
            auto_script = tmp_path / "auto_demo.py"
            auto_script.write_text(
                "\n".join([
                    "import json, os, sys",
                    "from datetime import datetime, timezone",
                    "from pathlib import Path",
                    "from fastapi import FastAPI",
                    "from fastapi.responses import JSONResponse",
                    "import uvicorn",
                    "app = FastAPI()",
                    "state = {'faulted': False, 'requests': 0, 'errors': 0}",
                    "log_path = Path(os.environ['AUTO_LOG_PATH'])",
                    "def emit(sev, msg):",
                    "    row = {'observed_at': datetime.now(timezone.utc).isoformat(), 'service': 'auto-demo', 'severity': sev, 'message': msg}",
                    "    with log_path.open('a', encoding='utf-8') as f: f.write(json.dumps(row) + '\\n')",
                    "@app.get('/health/live')",
                    "def live():",
                    "    state['requests'] += 1",
                    "    if state['faulted']:",
                    "        state['errors'] += 1",
                    "        emit('ERROR', 'ERROR endpoint handler failed with HTTP 500 internal server error')",
                    "        return JSONResponse(status_code=503, content={'status': 'failed'})",
                    "    return {'status': 'live'}",
                    "@app.get('/health/ready')",
                    "def ready():",
                    "    if state['faulted']: return JSONResponse(status_code=503, content={'status': 'unready'})",
                    "    return {'status': 'ready'}",
                    "@app.get('/metrics')",
                    "def metrics():",
                    "    return {'requests_total': state['requests'], 'server_errors_total': state['errors']}",
                    "@app.post('/_trigger_fault')",
                    "def trigger():",
                    "    state['faulted'] = True",
                    "    emit('ERROR', 'ERROR endpoint handler failed with HTTP 500 internal server error')",
                    "    return {'faulted': True}",
                    "uvicorn.run(app, host='127.0.0.1', port=int(os.environ['AUTO_PORT']), access_log=False, log_level='warning')",
                ]),
                encoding="utf-8",
            )
            auto_env = fixture_env | {"AUTO_PORT": str(auto_port), "AUTO_LOG_PATH": str(auto_log)}
            auto_proc = await asyncio.create_subprocess_exec(
                sys.executable, str(auto_script),
                cwd=tmp_path, env=auto_env,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            auto_initial_pid = auto_proc.pid
            auto_pid_file.write_text(str(auto_initial_pid), encoding="ascii")
            await _wait_http_ok(f"http://127.0.0.1:{auto_port}/health/live")

            auto_reg = await api.post(f"{API}/applications", headers=admin, json={
                "name": run_id + "-auto",
                "base_url": f"http://127.0.0.1:{auto_port}",
                "health_check_path": "/health/live",
                "monitoring_mode": "MANAGED",
                "agent_id": agent_id,
                "monitoring_interval_seconds": 10,
                "technology": "FastAPI",
                "sandbox": True,
                "recovery_permissions": {"actions": ["RESTART_SERVICE", "RETRY_WITH_BACKOFF"]},
            })
            require_status(auto_reg, 201, "Auto demo registration")
            auto_app_id = auto_reg.json()["data"]["application_id"]
            app_ids.append(auto_app_id)
            require_status(
                await api.put(f"{API}/recovery/policies/{auto_app_id}", headers=admin, json={
                    "enabled": True,
                    "auto_recovery_enabled": True,
                    "allowed_actions": ["RESTART_SERVICE", "RETRY_WITH_BACKOFF"],
                    "approval_required_actions": [],
                    "require_approval_for_risk_levels": [],
                    "max_attempts_per_incident": 3,
                    "max_attempts_per_hour": 5,
                    "cooldown_seconds": 5,
                    "job_ttl_seconds": 90,
                    "execution_timeout_seconds": 25,
                    "verification_timeout_seconds": 45,
                    "verification_consecutive_healthy": 3,
                }),
                200, "Auto demo recovery policy",
            )

            # Collect 103 real live healthy samples via the installed agent runtime and calibrate Model 1
            cal_script = tmp_path / "calibrate_agent_collect.py"
            cal_script.write_text(
                "\n".join([
                    "import asyncio, json, sys",
                    "from pathlib import Path",
                    "import httpx",
                    "from healops_agent.collect import ApplicationSampler, HostSampler",
                    "from healops_agent.config import Application, ProcessTarget, TargetProbe, endpoint",
                    "from healops_agent.protocol import TelemetryBatch",
                    "from healops_agent.runner import backend_client",
                    "from healops_agent.config import AgentConfig",
                    "from healops_agent.state import read_identity",
                    "async def main():",
                    f"    origin = {json.dumps(origin)}",
                    f"    state_dir = Path({json.dumps(str(state_dir))})",
                    f"    app_id = {json.dumps(auto_app_id)}",
                    f"    auto_port = {auto_port}",
                    f"    pid_file = Path({json.dumps(str(auto_pid_file))})",
                    f"    auto_exe = Path({json.dumps(sys.executable)})",
                    f"    auto_script = {json.dumps(str(auto_script))}",
                    "    cfg = AgentConfig(backend_url=origin, allow_http_loopback=True)",
                    "    identity = read_identity(state_dir, str(endpoint(origin, True, origin=True)))",
                    "    target = Application.model_validate({",
                    "        'application_id': app_id, 'service': 'auto-demo',",
                    "        'health_url': f'http://127.0.0.1:{auto_port}/health/live',",
                    "        'process': ProcessTarget(pid_file=pid_file, executable=auto_exe, required_arguments=[auto_script]),",
                    "        'probes': [TargetProbe(name='ready', category='readiness', url=f'http://127.0.0.1:{auto_port}/health/ready')],",
                    "        'metrics': {'url': f'http://127.0.0.1:{auto_port}/metrics', 'keys': ['requests_total', 'server_errors_total']},",
                    "    })",
                    "    host = HostSampler(Path(Path.home().anchor))",
                    "    sampler = ApplicationSampler()",
                    "    events = []",
                    "    async with backend_client(cfg, identity.access_token.get_secret_value()) as api_client, httpx.AsyncClient(trust_env=False, follow_redirects=False) as local:",
                    "        for _ in range(103):",
                    "            events.extend(await sampler.sample(target, host.sample(), local, True))",
                    "            if len(events) >= 90:",
                    "                r = await api_client.post('/api/v1/agents/telemetry', json=TelemetryBatch(application_id=app_id, events=events).model_dump(mode='json'))",
                    "                r.raise_for_status()",
                    "                events.clear()",
                    "            await asyncio.sleep(0.5)",
                    "        if events:",
                    "            r = await api_client.post('/api/v1/agents/telemetry', json=TelemetryBatch(application_id=app_id, events=events).model_dump(mode='json'))",
                    "            r.raise_for_status()",
                    "asyncio.run(main())",
                ]),
                encoding="utf-8",
            )
            cal_proc = await asyncio.create_subprocess_exec(
                str(AGENT_PYTHON), str(cal_script),
                cwd=tmp_path, env=fixture_env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, cal_err = await asyncio.wait_for(cal_proc.communicate(), timeout=90.0)
            finally:
                if cal_proc.returncode is None:
                    stop_process_tree(cal_proc.pid, run_id)
            assert cal_proc.returncode == 0, cal_err.decode(errors="replace")
            cal_res = await api.post(f"{API}/intelligence/{auto_app_id}/calibrate", headers=admin)
            require_status(cal_res, 200, "Live calibration")
            assert cal_res.json()["data"]["status"] == "CALIBRATED"
            assert cal_res.json()["data"]["healthy_samples"] == 100

            # Write full agent.toml with both targets and restricted recovery definitions
            agent_toml = "\n".join([
                f'backend_url = "{origin}"',
                "allow_http_loopback = true",
                "heartbeat_seconds = 3",
                "assignment_refresh_seconds = 3",
                "recovery_poll_seconds = 1.5",
                "[[applications]]",
                f'application_id = "{hosp_app_id}"',
                'service = "hospital"',
                f'health_url = "http://127.0.0.1:{hosp_port}/health/live"',
                "interval_seconds = 5",
                "timeout_seconds = 1.5",
                "[applications.process]",
                f'pid_file = {json.dumps(str(hospital_pid_file))}',
                f'executable = {json.dumps(str(DEMO_HOSPITAL_PYTHON))}',
                'required_arguments = ["-m", "hospital_app"]',
                "[[applications.probes]]",
                'name = "ready"',
                'category = "readiness"',
                f'url = "http://127.0.0.1:{hosp_port}/health/ready"',
                "[applications.metrics]",
                f'url = "http://127.0.0.1:{hosp_port}/metrics"',
                'keys = ["requests_total", "server_errors_total"]',
                "[applications.recovery]",
                "enabled = true",
                'allowed_actions = ["RESTART_SERVICE", "RETRY_WITH_BACKOFF"]',
                "[applications.recovery.restart]",
                f'executable = {json.dumps(str(DEMO_HOSPITAL_PYTHON))}',
                'arguments = ["-m", "hospital_app"]',
                f'working_directory = {json.dumps(str(DEMO_HOSPITAL_DIR))}',
                f'pid_file = {json.dumps(str(hospital_pid_file))}',
                "startup_wait_seconds = 2.0",
                f'environment = {{ HOSPITAL_PORT = "{hosp_port}", HOSPITAL_DATA_DIR = {json.dumps(str(hosp_data))} }}',
                "[[applications]]",
                f'application_id = "{auto_app_id}"',
                'service = "auto-demo"',
                f'health_url = "http://127.0.0.1:{auto_port}/health/live"',
                "interval_seconds = 5",
                "timeout_seconds = 1.5",
                "[applications.process]",
                f'pid_file = {json.dumps(str(auto_pid_file))}',
                f'executable = {json.dumps(sys.executable)}',
                f'required_arguments = [{json.dumps(str(auto_script))}]',
                "[[applications.probes]]",
                'name = "ready"',
                'category = "readiness"',
                f'url = "http://127.0.0.1:{auto_port}/health/ready"',
                "[applications.metrics]",
                f'url = "http://127.0.0.1:{auto_port}/metrics"',
                'keys = ["requests_total", "server_errors_total"]',
                "[[applications.logs]]",
                'name = "requests"',
                'service = "auto-demo"',
                f'path = {json.dumps(str(auto_log))}',
                "start_at_beginning = true",
                'approved_messages = ["ERROR endpoint handler failed with HTTP 500 internal server error"]',
                "[applications.recovery]",
                "enabled = true",
                'allowed_actions = ["RESTART_SERVICE", "RETRY_WITH_BACKOFF"]',
                "[applications.recovery.restart]",
                f'executable = {json.dumps(sys.executable)}',
                f'arguments = [{json.dumps(str(auto_script))}]',
                f'working_directory = {json.dumps(str(tmp_path))}',
                f'pid_file = {json.dumps(str(auto_pid_file))}',
                "startup_wait_seconds = 2.0",
                f'environment = {{ AUTO_PORT = "{auto_port}", AUTO_LOG_PATH = {json.dumps(str(auto_log))} }}',
            ])
            config_file.write_text(agent_toml + "\n", encoding="utf-8")

            agent_log = (tmp_path / "agent.jsonl").open("wb")
            try:
                agent_proc = await asyncio.create_subprocess_exec(
                    *cli, "start", cwd=tmp_path, env=fixture_env, stdout=agent_log, stderr=asyncio.subprocess.STDOUT,
                )

                # Wait until agent is ONLINE with capabilities and healthy telemetry exists for both apps
                async def both_healthy():
                    agent_view = (await api.get(f"{API}/agents/{agent_id}", headers=admin)).json()["data"]
                    if agent_view["status"] != "ONLINE" or not (agent_view.get("metadata") or {}).get("capabilities"):
                        return False
                    h_cnt = await db.telemetry.count_documents({"application_id": hosp_app_id, "kind": "probe", "result": "HEALTHY"})
                    a_cnt = await db.telemetry.count_documents({"application_id": auto_app_id, "kind": "probe", "result": "HEALTHY"})
                    return h_cnt >= 2 and a_cnt >= 2

                await eventually(both_healthy, timeout_seconds=35.0)

                # ============================================================
                # SCENARIO 1: Unmodified Hospital Demo -> Real Process Failure
                # -> Real Intelligence Abstention Preserved -> Auto Denied
                # -> Explicit Manual Recovery -> Agent Restarts -> Verified!
                # ============================================================
                stop_process_tree(hospital_initial_pid, run_id)

                async def hospital_abstained_and_denied():
                    rows = (await api.get(f"{API}/incidents", headers=admin, params={"application_id": hosp_app_id})).json()["data"]
                    if not rows:
                        return None
                    inc = rows[0]
                    if inc.get("analysis_status") == "ABSTAIN" and inc.get("policy_status") == "DENIED":
                        return inc
                    return None

                hosp_inc = await eventually(hospital_abstained_and_denied, timeout_seconds=70.0)
                assert hosp_inc["status"] == "OPEN"
                assert hosp_inc["analysis"]["recovery_authorized"] is False
                assert hosp_inc["analysis"]["execution_performed"] is False
                # Confirm ZERO automatic jobs were dispatched for hospital abstention
                assert (await api.get(f"{API}/recovery/jobs", headers=admin, params={"incident_id": hosp_inc["incident_id"]})).json()["data"] == []

                # Authorize explicit MANUAL recovery
                manual_resp = await api.post(f"{API}/recovery/manual", headers=admin, json={
                    "incident_id": hosp_inc["incident_id"],
                    "action": "RESTART_SERVICE",
                    "reason": "Manual restart authorized after process crash & intelligence abstention",
                })
                require_status(manual_resp, 201, "Manual recovery authorization")
                manual_job_id = manual_resp.json()["data"]["job"]["job_id"]
                assert manual_resp.json()["data"]["job"]["trigger_mode"] == "MANUAL"

                # Wait until verification passes and incident resolves
                async def hospital_resolved():
                    inc = (await api.get(f"{API}/incidents/{hosp_inc['incident_id']}", headers=admin)).json()["data"]
                    if inc["status"] == "RESOLVED":
                        return inc
                    return None

                hosp_resolved = await eventually(hospital_resolved, timeout_seconds=60.0)
                assert hosp_resolved["resolution_reason"] == "VERIFIED_RECOVERY"
                hosp_history = (await api.get(f"{API}/incidents/{hosp_inc['incident_id']}/recovery", headers=admin)).json()["data"]
                assert hosp_history["attempts"][0]["outcome"] == "RECOVERY_VERIFIED"
                assert hosp_history["verifications"][0]["status"] == "VERIFIED"
                hosp_restarted_pid = int(hospital_pid_file.read_text(encoding="ascii").strip())
                assert hosp_restarted_pid != hospital_initial_pid

                # Confirm restarted Hospital demo genuinely processes bookings again
                async with httpx.AsyncClient(trust_env=False, timeout=5.0) as demo_client:
                    booking = await demo_client.post(
                        f"http://127.0.0.1:{hosp_port}/api/appointments",
                        json={"clinic": "general", "slot": 10},
                    )
                    assert booking.status_code == 201

                # ============================================================
                # SCENARIO 2: Real Automatic End-to-End Recovery
                # Healthy -> Actual HTTP 503 + Error Log Failure -> Detection
                # -> Intelligence PROCEED_TO_POLICY_CHECK -> Policy Authorizes
                # -> Agent Restarts -> 3 Fresh Checks -> Auto Incident Resolved!
                # ============================================================
                async with httpx.AsyncClient(trust_env=False, timeout=5.0) as demo_client:
                    fault_res = await demo_client.post(f"http://127.0.0.1:{auto_port}/_trigger_fault")
                    assert fault_res.status_code == 200

                async def auto_recovered_and_resolved():
                    rows = (await api.get(f"{API}/incidents", headers=admin, params={"application_id": auto_app_id})).json()["data"]
                    if not rows:
                        return None
                    inc = rows[0]
                    if inc["status"] == "RESOLVED":
                        return inc
                    return None

                auto_resolved = await eventually(auto_recovered_and_resolved, timeout_seconds=90.0)
                assert auto_resolved["analysis_status"] == "PROCEED_TO_POLICY_CHECK"
                assert auto_resolved["analysis"]["recommended_action"] == "RESTART_SERVICE"
                assert auto_resolved["policy_status"] == "AUTHORIZED"
                assert auto_resolved["resolution_reason"] == "VERIFIED_RECOVERY"
                auto_history = (await api.get(f"{API}/incidents/{auto_resolved['incident_id']}/recovery", headers=admin)).json()["data"]
                assert auto_history["jobs"][0]["trigger_mode"] == "AUTOMATIC"
                assert auto_history["attempts"][0]["outcome"] == "RECOVERY_VERIFIED"
                assert auto_history["verifications"][0]["status"] == "VERIFIED"
                auto_restarted_pid = int(auto_pid_file.read_text(encoding="ascii").strip())
                assert auto_restarted_pid != auto_initial_pid

                print(json.dumps({
                    "hospital_manual_demo": {
                        "incident_id": hosp_inc["incident_id"],
                        "analysis_status": hosp_inc["analysis_status"],
                        "auto_policy_status": hosp_inc["policy_status"],
                        "manual_job_id": manual_job_id,
                        "initial_pid": hospital_initial_pid,
                        "restarted_pid": hosp_restarted_pid,
                        "final_incident_status": hosp_resolved["status"],
                        "verification_status": hosp_history["verifications"][0]["status"],
                    },
                    "automatic_demo": {
                        "incident_id": auto_resolved["incident_id"],
                        "analysis_status": auto_resolved["analysis_status"],
                        "recommended_action": auto_resolved["analysis"]["recommended_action"],
                        "policy_status": auto_resolved["policy_status"],
                        "job_id": auto_history["jobs"][0]["job_id"],
                        "initial_pid": auto_initial_pid,
                        "restarted_pid": auto_restarted_pid,
                        "final_incident_status": auto_resolved["status"],
                        "verification_status": auto_history["verifications"][0]["status"],
                    },
                }))
            finally:
                agent_log.close()
    finally:
        # Stop child processes before cleaning Atlas fixtures
        if hospital_pid_file.exists():
            try:
                stop_process_tree(int(hospital_pid_file.read_text(encoding="ascii").strip()), run_id)
            except ValueError:
                pass
        stop_process_tree(hospital_initial_pid, run_id)
        if auto_pid_file.exists():
            try:
                stop_process_tree(int(auto_pid_file.read_text(encoding="ascii").strip()), run_id)
            except ValueError:
                pass
        stop_process_tree(auto_initial_pid, run_id)
        if agent_proc and agent_proc.returncode is None:
            stop_process_tree(agent_proc.pid, run_id)

        try:
            if fixtures_allowed:
                db = app.state.mongo.healops
                assert db.name == test.mongodb_database
                for col in (
                    db.audit_events,
                    db.recovery_verifications,
                    db.approvals,
                    db.recovery_attempts,
                    db.recovery_jobs,
                    db.recovery_policies,
                    db.configuration_versions,
                    db.incidents,
                    db.telemetry,
                    db.applications,
                ):
                    await col.delete_many({"application_id": {"$in": app_ids}})
                service_ids = [
                    uuid5(NAMESPACE_URL, f"healops:{app_id}:{agent_id}:{svc}").hex
                    for app_id in app_ids
                    for agent_id in agent_ids
                    for svc in ("hospital", "auto-demo")
                ]
                await db.diagnosis_state.delete_many({"_id": {"$in": service_ids}})
                await db.audit_events.delete_many({"actor_id": {"$in": [user_id, *agent_ids]}})
                await db.agents.delete_many({"agent_id": {"$in": agent_ids}})
                await db.users.delete_one({"user_id": user_id})
        finally:
            server.should_exit = True
            await asyncio.wait_for(server_task, timeout=15.0)
            listener.close()
