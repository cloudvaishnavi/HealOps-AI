"""Focused tests for Phase G backend helper endpoints and dev-console proxy safety."""

from datetime import timedelta
import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest

from backend.app.authentication.security import utc_now
from test_api import AGENTS, APPS, PREFIX, create_role, enroll, login

pytestmark = pytest.mark.anyio
ROOT = Path(__file__).resolve().parents[2]


async def test_auth_me_returns_verified_user_and_role_without_secrets(api):
    admin = await login(api)
    operator = await create_role(api, admin, "operator")
    viewer = await create_role(api, admin, "viewer")

    for headers, expected_role in ((admin, "admin"), (operator, "operator"), (viewer, "viewer")):
        resp = await api.get(f"{PREFIX}/auth/me", headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["role"] == expected_role
        assert "password_hash" not in data

    assert (await api.get(f"{PREFIX}/auth/me")).status_code == 401
    assert (await api.get(f"{PREFIX}/auth/me", headers={"Authorization": "Bearer bad.token.value"})).status_code == 401


async def test_application_telemetry_endpoint_distinguishes_fresh_stale_and_empty(api, mongo_client, config):
    admin = await login(api)
    viewer = await create_role(api, admin, "viewer")
    agent_id, agent_headers = await enroll(api, admin)
    await api.post(
        AGENTS + "/heartbeat",
        headers=agent_headers,
        json={"agent_version": "0.3.0", "host_id": uuid4().hex, "capabilities": {}},
    )

    app_resp = await api.post(
        APPS,
        headers=admin,
        json={
            "name": "Telemetry View App",
            "base_url": "http://127.0.0.1:8210",
            "health_check_path": "/health/live",
            "monitoring_mode": "MANAGED",
            "agent_id": agent_id,
            "monitoring_interval_seconds": 10,
            "technology": "FastAPI",
            "sandbox": True,
            "recovery_permissions": {"actions": []},
        },
    )
    assert app_resp.status_code == 201
    app_id = app_resp.json()["data"]["application_id"]

    # Empty state when no telemetry exists yet
    empty_res = await api.get(f"{PREFIX}/applications/{app_id}/telemetry", headers=viewer)
    assert empty_res.status_code == 200
    empty_data = empty_res.json()["data"]
    assert empty_data["latest"] is None
    assert empty_data["samples"] == []
    assert empty_data["fresh"] is False

    # Seed two real fresh points + redacted log
    db = mongo_client[config.mongodb_database]
    now = utc_now()
    for idx in range(2):
        at = now - timedelta(seconds=10 - idx * 5)
        await db.telemetry.insert_one(
            {
                "_id": f"{agent_id}:{uuid4().hex}",
                "event_id": uuid4().hex,
                "kind": "host",
                "application_id": app_id,
                "agent_id": agent_id,
                "service": "tel-svc",
                "cpu_percent": 18.5 + idx,
                "memory_percent": 52.0,
                "disk_percent": 40.0,
                "observed_at": at - timedelta(milliseconds=100),
                "received_at": at,
                "expires_at": now + timedelta(days=30),
            }
        )
        await db.telemetry.insert_one(
            {
                "_id": f"{agent_id}:{uuid4().hex}",
                "event_id": uuid4().hex,
                "kind": "process",
                "application_id": app_id,
                "agent_id": agent_id,
                "service": "tel-svc",
                "status": "running",
                "cpu_percent": 2.4,
                "memory_rss_bytes": 64 * 1024 * 1024,
                "observed_at": at - timedelta(milliseconds=50),
                "received_at": at,
                "expires_at": now + timedelta(days=30),
            }
        )
        await db.telemetry.insert_one(
            {
                "_id": f"{agent_id}:{uuid4().hex}",
                "event_id": uuid4().hex,
                "kind": "probe",
                "application_id": app_id,
                "agent_id": agent_id,
                "service": "tel-svc",
                "probe": "health",
                "category": "health",
                "result": "HEALTHY",
                "status_code": 200,
                "latency_ms": 11.2,
                "observed_at": at,
                "received_at": at,
                "expires_at": now + timedelta(days=30),
            }
        )
    await db.telemetry.insert_one(
        {
            "_id": f"{agent_id}:{uuid4().hex}",
            "event_id": uuid4().hex,
            "kind": "log",
            "application_id": app_id,
            "agent_id": agent_id,
            "service": "tel-svc",
            "severity": "ERROR",
            "source": "app",
            "message": "Simulated error log entry",
            "observed_at": now - timedelta(seconds=2),
            "received_at": now - timedelta(seconds=2),
            "expires_at": now + timedelta(days=30),
        }
    )

    fresh_res = await api.get(f"{PREFIX}/applications/{app_id}/telemetry", headers=viewer)
    assert fresh_res.status_code == 200
    fresh_data = fresh_res.json()["data"]
    assert fresh_data["fresh"] is True
    assert fresh_data["stale"] is False
    assert len(fresh_data["samples"]) == 2
    assert fresh_data["latest"]["cpu_percent"] == pytest.approx(19.5)
    assert fresh_data["latest"]["process_status"] == "running"
    assert fresh_data["logs"][0]["message"] == "Simulated error log entry"
    assert "_id" not in fresh_data["logs"][0]

    # Shift timestamps 5 minutes into the past -> stale=True, fresh=False
    await db.telemetry.update_many(
        {"application_id": app_id},
        {"$set": {"observed_at": now - timedelta(minutes=5)}},
    )
    stale_res = await api.get(f"{PREFIX}/applications/{app_id}/telemetry", headers=viewer)
    assert stale_res.status_code == 200
    stale_data = stale_res.json()["data"]
    assert stale_data["fresh"] is False
    assert stale_data["stale"] is True

    assert (await api.get(f"{PREFIX}/applications/{uuid4().hex}/telemetry", headers=viewer)).status_code == 404


def test_dev_console_assets_and_proxy_target_validation():
    console_dir = ROOT / "dev-console"
    for fname in ("index.html", "styles.css", "api.js", "app.js", "server.py", "README.md"):
        assert (console_dir / fname).is_file(), f"Missing dev-console/{fname}"

    spec = importlib.util.spec_from_file_location("dev_console_server", console_dir / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert mod._allowed_target("http://127.0.0.1:8000", "http://127.0.0.1:8000") == "http://127.0.0.1:8000"
    assert mod._allowed_target("http://localhost:8010/", "http://127.0.0.1:8000") == "http://localhost:8010"
    assert mod._allowed_target("https://169.254.169.254", "http://127.0.0.1:8000") is None
    assert mod._allowed_target("http://user:pass@127.0.0.1:8000", "http://127.0.0.1:8000") is None
