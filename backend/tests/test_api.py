import asyncio
from datetime import timedelta
from ipaddress import ip_address

import httpx
import jwt
import pytest

from backend.app.authentication.security import AUDIENCE, ISSUER, utc_now
from backend.app.core.config import Settings
from backend.app.main import create_app

from conftest import ADMIN_PASSWORD, SIGNING_SECRET

pytestmark = pytest.mark.anyio
PREFIX = "/api/v1"
APPS = PREFIX + "/applications"
AGENTS = PREFIX + "/agents"
TOKEN = PREFIX + "/auth/token"
USERS = PREFIX + "/auth/users"


def bearer(secret):
    return {"Authorization": f"Bearer {secret}"}


async def login(api, username="admin", password=ADMIN_PASSWORD):
    response = await api.post(TOKEN, json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    result = response.json()["data"]
    assert result["expires_in"] > 0 and result["token_type"] == "bearer"
    return bearer(result["access_token"])


async def create_role(api, admin, role):
    response = await api.post(USERS, headers=admin, json={
        "username": role, "role": role, "password": ADMIN_PASSWORD
    })
    assert response.status_code == 201
    assert "password_hash" not in response.json()["data"]
    return await login(api, username=role)


async def enrollment(api, admin):
    response = await api.post(AGENTS + "/enrollment-tokens", headers=admin, json={"name": "Test agent"})
    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()["data"]


async def enroll(api, admin):
    issued = await enrollment(api, admin)
    response = await api.post(AGENTS + "/enroll", json={"enrollment_token": issued["enrollment_token"]})
    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
    data = response.json()["data"]
    assert data["agent_id"] == issued["agent_id"]
    return data["agent_id"], bearer(data["access_token"])


async def test_startup_live_without_atlas_or_jwt():
    config = Settings(_env_file=None, mongodb_uri=None, jwt_secret=None,
                      bootstrap_username=None, bootstrap_password=None, cors_origins=["https://dashboard.example"])
    app = create_app(config)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as api:
            live = await api.get("/health/live")
            assert live.json() == {"data": {"status": "LIVE"}}
            ready = await api.get("/health/ready")
            assert ready.status_code == 503
            assert ready.json()["data"]["database"] == "UNCONFIGURED"
            system = (await api.get(PREFIX + "/system/status")).json()["data"]
            assert system["fault_injection_enabled"] is False
            assert system["dashboard_auth_configured"] is False
            assert (await api.get("/docs")).status_code == 200
            assert TOKEN in (await api.get("/openapi.json")).json()["paths"]
            cors = await api.options("/health/live", headers={
                "Origin": "https://dashboard.example", "Access-Control-Request-Method": "GET"
            })
            assert cors.headers["access-control-allow-origin"] == "https://dashboard.example"


async def test_database_failure_recovers_and_client_closes(config, mongo_client, caplog):
    mongo_client.fail_ping = True
    app = create_app(config)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as api:
            state = await api.get("/health/ready")
            assert state.status_code == 503
            assert state.json()["data"]["database"] == "UNAVAILABLE"
            assert (await api.get("/health/live")).status_code == 200
            mongo_client.fail_ping = False
            assert (await api.get("/health/ready")).json()["data"]["status"] == "READY"
            mongo = app.state.mongo
            assert mongo.healops is not mongo.hospital and mongo.hospital is not mongo.inventory
            assert any(index.get("expireAfterSeconds") == 0 for index in mongo.healops.agents.indexes)
            assert await mongo.healops.users.find_one({"username": "admin"})
    assert mongo_client.closed
    assert "sensitive test connection failure" not in caplog.text


async def test_authentication_and_token_expiry(api, mongo_client, config):
    headers = await login(api)
    assert (await api.get(APPS, headers=headers)).status_code == 200
    record = await mongo_client[config.mongodb_database].users.find_one({"username": "admin"})
    assert record["password_hash"].startswith("$argon2id$")
    assert ADMIN_PASSWORD not in record["password_hash"]
    bad = await api.post(TOKEN, json={"username": "admin", "password": "wrong-password"})
    assert bad.status_code == 401
    assert bad.headers["WWW-Authenticate"] == "Bearer"
    now = utc_now()
    expired = jwt.encode({
        "sub": record["user_id"], "iss": ISSUER, "aud": AUDIENCE,
        "iat": now - timedelta(minutes=2), "exp": now - timedelta(minutes=1),
    }, SIGNING_SECRET, algorithm="HS256")
    assert (await api.get(APPS, headers=bearer(expired))).status_code == 401
    assert (await api.get(APPS)).status_code == 401


def external_app(**overrides):
    return {"name": "Test app", "base_url": "https://example.com/api",
            "technology": "FastAPI", "monitoring_mode": "EXTERNAL", **overrides}


async def test_application_crud_and_roles(api, monkeypatch):
    async def public_dns(url):
        assert url.host == "example.com"
        return [ip_address("93.184.215.14")]

    monkeypatch.setattr("backend.app.monitoring.external.resolve_external", public_dns)
    admin = await login(api)
    viewer = await create_role(api, admin, "viewer")
    operator = await create_role(api, admin, "operator")
    assert (await api.post(APPS, headers=viewer, json=external_app())).status_code == 403
    assert (await api.post(USERS, headers=operator, json={
        "username": "other", "role": "admin", "password": ADMIN_PASSWORD
    })).status_code == 403
    response = await api.post(APPS, headers=operator, json=external_app())
    assert response.status_code == 201, response.text
    created = response.json()["data"]
    assert created["recovery_permissions"] == {"actions": []}
    assert created["agent_id"] is None
    path = APPS + "/" + created["application_id"]
    assert (await api.get(path, headers=viewer)).json()["data"] == created
    listing = await api.get(APPS, headers=viewer, params={"limit": 1})
    assert listing.json()["data"] == [created]
    assert (await api.get(APPS, headers=viewer, params={"after": created["application_id"]})).json()["data"] == []
    updated = await api.put(path, headers=operator, json=external_app(name="Renamed"))
    assert updated.json()["data"]["name"] == "Renamed"
    assert updated.json()["data"]["registered_at"] == created["registered_at"]
    assert (await api.delete(path, headers=operator)).status_code == 403
    assert (await api.delete(path, headers=admin)).status_code == 204
    assert (await api.get(path, headers=viewer)).status_code == 404


@pytest.mark.parametrize("changes", [
    {"base_url": "file:///etc/passwd"},
    {"base_url": "https://name:private-secret@example.com/"},
    {"base_url": "http://127.0.0.1"},
    {"base_url": "http://[::1]"},
    {"base_url": "https://example.com:8443"},
    {"health_check_path": "//example.com"},
    {"monitoring_interval_seconds": 0},
    {"recovery_permissions": {"actions": ["RESTART_SERVICE"]}},
    {"monitoring_mode": "MANAGED"},
    {"arbitrary-command": "private-secret"},
])
async def test_invalid_input_is_rejected(api, changes):
    response = await api.post(APPS, headers=await login(api), json=external_app(**changes))
    assert response.status_code == 422
    assert "private-secret" not in response.text
    assert response.json()["error"]["code"] in {"INVALID_INPUT", "UNSAFE_EXTERNAL_TARGET"}


async def test_agent_enrollment_is_single_use(api, mongo_client, config):
    issued = await enrollment(api, await login(api))
    body = {"enrollment_token": issued["enrollment_token"]}
    results = await asyncio.gather(*(api.post(AGENTS + "/enroll", json=body) for _ in range(2)))
    assert sorted(response.status_code for response in results) == [201, 401]
    credential = next(response.json()["data"]["access_token"] for response in results if response.status_code == 201)
    db = mongo_client[config.mongodb_database]
    record = await db.agents.find_one({"agent_id": issued["agent_id"]})
    assert "enrollment_digest" not in record and "enrollment_expires_at" not in record
    assert len(record["credential_digest"]) == 64 and credential not in repr(record)


async def test_expired_enrollment_rejected_before_ttl_cleanup(api, mongo_client, config):
    issued = await enrollment(api, await login(api))
    record = mongo_client[config.mongodb_database].agents.records[0]
    record["enrollment_expires_at"] = utc_now() - timedelta(seconds=1)
    response = await api.post(AGENTS + "/enroll", json={"enrollment_token": issued["enrollment_token"]})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_ENROLLMENT"
    assert "credential_digest" not in record


async def test_agent_heartbeat_and_revocation(api, mongo_client, config):
    admin = await login(api)
    agent_id, agent = await enroll(api, admin)
    path = AGENTS + "/" + agent_id
    assert (await api.get(path, headers=admin)).json()["data"]["status"] == "OFFLINE"
    assert (await api.post(AGENTS + "/heartbeat", headers=admin)).status_code == 401
    result = await api.post(AGENTS + "/heartbeat", headers=agent)
    data = result.json()["data"]
    assert data["status"] == "ONLINE" and data["last_heartbeat_at"]
    assert "credential_digest" not in data
    mongo_client[config.mongodb_database].agents.records[0]["last_heartbeat_at"] = utc_now() - timedelta(minutes=3)
    assert (await api.get(path, headers=admin)).json()["data"]["status"] == "OFFLINE"
    assert (await api.post(path + "/revoke", headers=admin)).json()["data"]["revoked_at"]
    assert (await api.post(AGENTS + "/heartbeat", headers=agent)).status_code == 401
    assert (await api.get(AGENTS + "/assignments", headers=agent)).status_code == 401


async def test_managed_localhost_routes_to_its_agent(api, monkeypatch):
    async def unexpected_dns(*args):
        pytest.fail("The backend resolved a managed URL")

    monkeypatch.setattr("backend.app.monitoring.external.resolve_external", unexpected_dns)
    admin = await login(api)
    operator = await create_role(api, admin, "operator")
    agent_id, agent = await enroll(api, admin)
    _, other = await enroll(api, admin)
    body = external_app(base_url="http://127.0.0.1:8080", monitoring_mode="MANAGED", agent_id=agent_id)
    assert (await api.post(APPS, headers=operator, json=body)).status_code == 403
    result = await api.post(APPS, headers=admin, json=body)
    assert result.status_code == 201, result.text
    app_id = result.json()["data"]["application_id"]
    assigned = await api.get(AGENTS + "/assignments", headers=agent)
    assert assigned.json()["data"] == [{
        "application_id": app_id, "health_url": "http://127.0.0.1:8080/health",
        "monitoring_interval_seconds": 30,
    }]
    assert (await api.get(AGENTS + "/assignments", headers=other)).json()["data"] == []
    assert (await api.put(f"{APPS}/{app_id}", headers=operator, json=external_app())).status_code == 403
    assert (await api.post(f"{APPS}/{app_id}/probe", headers=admin)).status_code == 409
