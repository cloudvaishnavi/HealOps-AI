import asyncio
import json
import os
import socket
from collections import defaultdict
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi.responses import JSONResponse

from backend.app.authentication.security import new_user
from backend.app.main import create_app
from backend.app.repositories.mongo import Repository
from backend.app.schemas.identity import Role
from healops_agent.protocol import LogEvent
from test_atlas import atlas_settings, require_status, verify_database_scope

pytestmark = [pytest.mark.integration, pytest.mark.anyio]
ROOT = Path(__file__).resolve().parents[2]
TARGETS = ROOT / ".agent-state" / "phase-c-demos.json"
API = "/api/v1"


async def eventually(action, seconds=25):
    async with asyncio.timeout(seconds):
        while True:
            result = await action()
            if result:
                return result
            await asyncio.sleep(0.35)


async def run_cli(cli, folder, *arguments, stdin=None):
    process = await asyncio.create_subprocess_exec(
        *cli, *arguments, cwd=folder, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await asyncio.wait_for(process.communicate(stdin), timeout=20)
    if process.returncode != 0:
        # The standalone CLI emits sanitized, structured diagnostics.
        logs = [json.loads(line) for line in out.splitlines() if line.startswith(b"{")]
        pytest.fail(f"Standalone CLI failed ({process.returncode}): {logs}", pytrace=False)
    return json.loads(out.splitlines()[-1])


@pytest.mark.skipif(os.name != "nt", reason="Phase C independent CLI verification uses Windows DPAPI")
async def test_phase_c_windows_agent_with_two_demos_and_atlas(atlas_settings, tmp_path):
    primary, test = atlas_settings
    executable = ROOT / ".agent-venv" / "Scripts" / "healops-agent.exe"
    if not TARGETS.is_file() or not executable.is_file():
        pytest.skip("Start the independent demos and install the agent before running live Phase C verification")
    demos = json.loads(TARGETS.read_text(encoding="utf-8"))
    assert set(demos) == {"hospital", "inventory"}
    app = create_app(test)
    accept_telemetry = asyncio.Event()
    unavailable_seen = asyncio.Event()
    http_heartbeats = 0

    @app.middleware("http")
    async def scoped_delivery_pause(request, call_next):
        nonlocal http_heartbeats
        if request.url.path == API + "/agents/heartbeat":
            http_heartbeats += 1
        if request.url.path == API + "/agents/telemetry" and not accept_telemetry.is_set():
            unavailable_seen.set()
            return JSONResponse(status_code=503, content={"error": {"code": "TEST_PAUSE"}})
        return await call_next(request)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, ws_max_size=1024))
    server_task = asyncio.create_task(server.serve(sockets=[listener]))
    run_id = "phase-c-" + uuid4().hex
    user_id = uuid4().hex
    password = token_urlsafe(24)
    applications, agents = [], []
    started = None
    fixtures_allowed = False
    try:
        await eventually(lambda: asyncio.sleep(0, result=server.started))
        async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=8) as api:
            require_status(await api.get("/health/live"), 200, "Phase C test backend liveness")
            require_status(await api.get("/health/ready"), 200, "Phase C test backend readiness")
            schema = (await api.get("/openapi.json")).json()
            assert not {"/api/appointments", "/api/orders", "/api/availability", "/api/stock"} & schema["paths"].keys()
            mongo = app.state.mongo
            await verify_database_scope(mongo, test.mongodb_database, primary.mongodb_database)
            database = mongo.healops
            fixtures_allowed = True
            await Repository(database).add_user(await new_user(run_id, password, Role.ADMIN, user_id=user_id))
            login = await api.post(API + "/auth/token", json={"username": run_id, "password": password})
            require_status(login, 200, "Phase C administrator login")
            admin = {"Authorization": "Bearer " + login.json()["data"]["access_token"]}

            async def issue(suffix):
                issued = await api.post(API + "/agents/enrollment-tokens", headers=admin,
                                        json={"name": run_id + "-" + suffix})
                require_status(issued, 201, "Enrollment token issuance")
                identity = issued.json()["data"]
                agents.append(identity["agent_id"])
                return identity

            enrolled = await issue("monitor")
            second = await issue("scope")
            scoped = await api.post(API + "/agents/enroll", json={"enrollment_token": second["enrollment_token"]})
            require_status(scoped, 201, "Scoped agent enrollment")
            other = {"Authorization": "Bearer " + scoped.json()["data"]["access_token"]}

            async def register(service, target, agent_id):
                result = await api.post(API + "/applications", headers=admin, json={
                    "name": run_id + "-" + service, "base_url": target["base_url"],
                    "health_check_path": "/health/live", "monitoring_mode": "MANAGED",
                    "agent_id": agent_id, "monitoring_interval_seconds": 5,
                    "technology": "FastAPI", "sandbox": True,
                })
                require_status(result, 201, "Standard managed application registration")
                app_id = result.json()["data"]["application_id"]
                applications.append(app_id)
                return app_id

            config = [
                f'backend_url = "{origin}"', "allow_http_loopback = true", "heartbeat_seconds = 2",
                "assignment_refresh_seconds = 2", "queue_events = 200", "queue_bytes = 65536",
            ]
            config_file = tmp_path / "agent.toml"
            directory = tmp_path / "state"
            cli = [str(executable), "--config", str(config_file), "--state-dir", str(directory)]
            config_file.write_text("\n".join(config) + "\n", encoding="utf-8")
            enrollment_token = enrolled["enrollment_token"].encode() + b"\n"
            local = await run_cli(cli, tmp_path, "enroll", "--token-stdin", stdin=enrollment_token)
            assert local["agent_id"] == enrolled["agent_id"]
            assert b"hoa_" not in (directory / "identity.bin").read_bytes()
            reuse = await api.post(API + "/agents/enroll", json={"enrollment_token": enrolled["enrollment_token"]})
            require_status(reuse, 401, "Single-use enrollment")

            for service, target in demos.items():
                app_id = await register(service, target, enrolled["agent_id"])
                base = target["base_url"]
                peer = demos["inventory" if service == "hospital" else "hospital"]["base_url"]
                approved = "appointment booking completed" if service == "hospital" else "stock order completed"
                config.extend([
                    "[[applications]]", f'application_id = "{app_id}"', f'service = "{service}"',
                    f'health_url = "{base}/health/live"', "interval_seconds = 5",
                    "[applications.process]", f'pid = {target["pid"]}',
                    f'executable = {json.dumps(target["executable"])}',
                    f'required_arguments = {json.dumps(target["arguments"])}',
                    "[[applications.probes]]", 'name = "ready"', 'category = "readiness"',
                        f'url = "{base}/health/ready"',
                        "[[applications.probes]]", 'name = "store"', 'category = "database"',
                        f'url = "{base}/health/ready"',
                        "[[applications.probes]]", 'name = "peer"', 'category = "dependency"',
                        f'url = "{peer}/health/live"', "[applications.metrics]", f'url = "{base}/metrics"',
                    'keys = ["requests_total", "rss_bytes"]',
                    "[[applications.logs]]", 'name = "requests"', f'service = "{service}"',
                    f'path = {json.dumps(target["log_path"])}', "start_at_beginning = true",
                    f'approved_messages = [{json.dumps(approved)}]',
                ])
            with socket.socket() as offline:
                offline.bind(("127.0.0.1", 0))
                other_app = await register("scope", {"base_url": f"http://127.0.0.1:{offline.getsockname()[1]}"},
                                           second["agent_id"])
                require_status(await api.get("/health/ready"), 200, "Readiness with an offline managed application")
            config_file.write_text("\n".join(config) + "\n", encoding="utf-8")
            assert (await run_cli(cli, tmp_path, "validate"))["applications"] == 2
            assert (await run_cli(cli, tmp_path, "diagnostics"))["assigned"] == 2
            started = await asyncio.create_subprocess_exec(
                *cli, "start", cwd=tmp_path, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(unavailable_seen.wait(), timeout=20)
            assert (await run_cli(cli, tmp_path, "status"))["queued_events"] > 0
            assert await database.telemetry.count_documents({"agent_id": enrolled["agent_id"]}) == 0
            accept_telemetry.set()

            async def complete_observations():
                rows = [row async for row in database.telemetry.find({"agent_id": enrolled["agent_id"]})]
                grouped = defaultdict(list)
                for row in rows:
                    grouped[row["application_id"], row["kind"]].append(row)
                for app_id in applications[:2]:
                    if not all(grouped[app_id, kind] for kind in ("host", "process", "probe", "application", "log")):
                        return None
                    if not any(row["cpu_percent"] is not None for row in grouped[app_id, "host"]):
                        return None
                    if not any(row["cpu_percent"] is not None for row in grouped[app_id, "process"]):
                        return None
                return grouped

            observed = await eventually(complete_observations)
            assert http_heartbeats == 0
            agent = await database.agents.find_one({"agent_id": enrolled["agent_id"]})
            assert agent["last_heartbeat_at"] and agent["metadata"]["agent_version"] == "0.3.0"
            assert agent["metadata"]["host_id"] and "hostname" not in agent["metadata"]

            for app_id, service in zip(applications[:2], demos, strict=True):
                host = observed[app_id, "host"][-1]
                process = observed[app_id, "process"][-1]
                probes = observed[app_id, "probe"]
                logs = observed[app_id, "log"]
                assert host["memory_total_bytes"] > 0 and host["disk_free_bytes"] > 0
                assert host["network_received_bytes"] is not None and host["expires_at"] > host["received_at"]
                assert process["pid"] == demos[service]["pid"] and process["memory_rss_bytes"] > 0
                assert process["uptime_seconds"] > 0
                assert {item["category"] for item in probes} >= {
                    "health", "readiness", "metrics", "dependency", "database",
                }
                assert all(item["status_code"] == 200 and item["latency_ms"] > 0 for item in probes)
                assert logs[0]["service"] == service and logs[0]["severity"] == "INFO"
                assert logs[0]["message"] != "[message withheld]" and logs[0]["timestamp_source"] == "log"
                health = next(item for item in probes if item["category"] == "health")
                print(json.dumps({
                    "service": service, "host_cpu_percent": host["cpu_percent"],
                    "host_memory_percent": host["memory_percent"], "process_cpu_percent": process["cpu_percent"],
                    "process_rss_bytes": process["memory_rss_bytes"], "disk_free_bytes": host["disk_free_bytes"],
                    "network_received_bytes": host["network_received_bytes"], "health_http_status": health["status_code"],
                    "health_latency_ms": health["latency_ms"],
                }, sort_keys=True))

            existing_log = observed[applications[0], "log"][0]
            fields = LogEvent.model_fields.keys()
            example = LogEvent.model_validate({key: existing_log[key] for key in fields}).model_dump(mode="json")
            batch = {"application_id": applications[0], "events": [example]}
            require_status(await api.post(API + "/agents/telemetry", json=batch), 401, "Unauthenticated ingestion")
            require_status(await api.post(API + "/agents/telemetry", json=batch, headers=other),
                           403, "Cross-application ingestion")
            batch["application_id"] = other_app
            for expected in ({"inserted": 1, "duplicates": 0}, {"inserted": 0, "duplicates": 1}):
                posted = await api.post(API + "/agents/telemetry", json=batch, headers=other)
                require_status(posted, 200, "Idempotent Atlas ingestion")
                assert posted.json()["data"] == expected
            assert await database.telemetry.count_documents({"application_id": other_app}) == 1
            ttl = (await database.telemetry.index_information())["expires_at_1"]
            assert ttl["expireAfterSeconds"] == 0

            for agent_id in agents:
                revoked = await api.post(f"{API}/agents/{agent_id}/revoke", headers=admin)
                require_status(revoked, 200, "Agent revocation")
            require_status(await api.post(API + "/agents/telemetry", json=batch, headers=other),
                           401, "Revoked credential ingestion")
            output, _ = await asyncio.wait_for(started.communicate(), timeout=15)
            assert started.returncode == 1
            assert b'"event": "agent_credential_rejected"' in output
            assert b'"event": "agent_stopped"' in output
    finally:
        accept_telemetry.set()
        try:
            if fixtures_allowed:
                database = app.state.mongo.healops
                assert database.name == test.mongodb_database
                await database.agents.delete_many({"agent_id": {"$in": agents}})
                if started and started.returncode is None:
                    try:
                        await asyncio.wait_for(started.communicate(), timeout=12)
                    except TimeoutError:
                        # This is the test agent process, never either monitored application.
                        started.terminate()
                        await started.wait()
                await database.telemetry.delete_many({"agent_id": {"$in": agents}})
                await database.applications.delete_many({"application_id": {"$in": applications}})
                await database.users.delete_one({"user_id": user_id})
                assert await database.telemetry.count_documents({"agent_id": {"$in": agents}}) == 0
        finally:
            server.should_exit = True
            await asyncio.wait_for(server_task, timeout=15)
            listener.close()
