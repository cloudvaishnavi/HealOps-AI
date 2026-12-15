import asyncio
import os
from datetime import timedelta
from secrets import token_urlsafe
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import httpx
import pytest
from dotenv import dotenv_values
from pydantic import SecretStr
from pymongo.errors import OperationFailure, PyMongoError

from backend.app.authentication.security import digest, new_user, utc_now
from backend.app.core.config import Settings
from backend.app.database.mongo import atlas_uri
from backend.app.main import create_app
from backend.app.repositories.mongo import Repository
from backend.app.schemas.identity import AgentDocument, Role

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


def uri_parts(uri):
    try:
        return urlsplit(atlas_uri(uri))
    except ValueError:
        pytest.fail("Invalid Atlas connection URI", pytrace=False)


def database_from_uri(parts):
    return unquote(parts.path.removeprefix("/"))


@pytest.fixture
def atlas_settings():
    local = dotenv_values(".env")
    test_uri = os.environ.get("HEALOPS_TEST_MONGODB_URI") or local.get("HEALOPS_TEST_MONGODB_URI")
    if not test_uri:
        pytest.skip("HEALOPS_TEST_MONGODB_URI is not configured")
    primary = Settings(bootstrap_username=None, bootstrap_password=None)
    test_parts = uri_parts(test_uri)
    test_database = database_from_uri(test_parts)
    explicit_database = (
        os.environ.get("HEALOPS_TEST_MONGODB_DATABASE") or local.get("HEALOPS_TEST_MONGODB_DATABASE")
    )
    reserved = {primary.mongodb_database, primary.hospital_database, primary.inventory_database}
    if (
        test_database not in {"healops_test", "healops_phase_a_test"}
        and not test_database.startswith("healops_phase_a_test_")
    ) or test_database in reserved or (explicit_database and explicit_database != test_database):
        pytest.fail("The test URI must name an approved dedicated database", pytrace=False)

    if primary.mongodb_uri:
        main_parts = uri_parts(primary.mongodb_uri.get_secret_value())
        main_database = database_from_uri(main_parts)
        if (main_database and main_database != primary.mongodb_database) or (
            main_parts.hostname == test_parts.hostname
            and unquote(main_parts.username or "") == unquote(test_parts.username or "")
        ):
            pytest.fail("Atlas application and test configuration overlap or disagree", pytrace=False)

    test = Settings(
        _env_file=None,
        mongodb_uri=SecretStr(test_uri),
        mongodb_database=test_database,
        mongodb_dns_server=primary.mongodb_dns_server,
        hospital_database=primary.hospital_database,
        inventory_database=primary.inventory_database,
        mongodb_timeout_ms=primary.mongodb_timeout_ms,
        bootstrap_username=None,
        bootstrap_password=None,
        jwt_secret=SecretStr(token_urlsafe(48)),
    )
    return primary, test


def require_status(response, status, operation):
    if response.status_code != status:
        pytest.fail(f"{operation}: expected HTTP {status}, received HTTP {response.status_code}", pytrace=False)


async def verify_database_scope(mongo, own_name, other_name):
    assert mongo.healops.name == own_name
    connection = await mongo.client.admin.command("connectionStatus")
    roles = connection["authInfo"]["authenticatedUserRoles"]
    assert roles and all(role["db"] == own_name for role in roles), "Atlas principal has roles outside its database"
    # Read-only check of the other explicitly designated database. No foreign writes.
    try:
        await mongo.client[other_name].users.find_one({"_id": None}, projection={"_id": 1})
    except OperationFailure as error:
        message = str(error).lower()
        if error.code == 13 or (
            error.code == 8000 and ("not authorized" in message or "not allowed" in message)
        ):
            return
        pytest.fail(f"Cross-database access check failed with code {error.code}", pytrace=False)
    pytest.fail("Atlas principal could read the other database", pytrace=False)


async def verify_indexes(database):
    assert {"users", "applications", "agents"} <= set(await database.list_collection_names())
    users, apps, agents = await asyncio.gather(
        database.users.index_information(), database.applications.index_information(),
        database.agents.index_information(),
    )
    assert users["user_id_1"]["unique"] and users["username_1"]["unique"]
    assert apps["application_id_1"]["unique"]
    assert "agent_id_1_monitoring_mode_1_application_id_1" in apps
    assert agents["agent_id_1"]["unique"]
    assert agents["enrollment_expires_at_1"]["expireAfterSeconds"] == 0
    for index in ("enrollment_digest_1", "credential_digest_1"):
        assert agents[index]["unique"] and agents[index]["sparse"]


async def test_atlas_main_readiness_and_isolation(atlas_settings, monkeypatch):
    primary, test = atlas_settings
    if primary.mongodb_uri is None:
        pytest.skip("HEALOPS_MONGODB_URI is not configured")
    # The main database was initialized previously. Check indexes without writing to it.
    monkeypatch.setattr("backend.app.database.mongo.ensure_indexes", verify_indexes)
    app = create_app(primary)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as api:
            require_status(await api.get("/health/live"), 200, "Main liveness")
            require_status(await api.get("/health/ready"), 200, "Main readiness")
        try:
            await verify_database_scope(app.state.mongo, primary.mongodb_database, test.mongodb_database)
        except PyMongoError as error:
            pytest.fail(f"Main Atlas verification failed ({type(error).__name__})", pytrace=False)


async def test_atlas_test_database_api_and_enrollment(atlas_settings):
    primary, test = atlas_settings
    app = create_app(test)
    marker = "phase-a-" + uuid4().hex
    password = token_urlsafe(24)
    user_id, expired_id = uuid4().hex, uuid4().hex
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as api:
            require_status(await api.get("/health/live"), 200, "Test liveness")
            require_status(await api.get("/health/ready"), 200, "Test readiness")
            mongo = app.state.mongo
            database = mongo.healops
            fixtures_started = False
            try:
                await verify_database_scope(mongo, test.mongodb_database, primary.mongodb_database)
                await verify_indexes(database)
                repo = Repository(database)
                fixtures_started = True
                await repo.add_user(await new_user(marker, password, Role.ADMIN, user_id=user_id))

                login = await api.post("/api/v1/auth/token", json={"username": marker, "password": password})
                require_status(login, 200, "Dashboard JWT authentication")
                dashboard = {"Authorization": "Bearer " + login.json()["data"]["access_token"]}
                agents = "/api/v1/agents"
                issued = await api.post(agents + "/enrollment-tokens", headers=dashboard, json={"name": marker})
                require_status(issued, 201, "Agent enrollment token creation")
                enrollment = issued.json()["data"]
                enroll = {"enrollment_token": enrollment["enrollment_token"]}
                outcomes = await asyncio.gather(*(api.post(agents + "/enroll", json=enroll) for _ in range(2)))
                assert sorted(response.status_code for response in outcomes) == [201, 401]
                accepted = next(response.json()["data"] for response in outcomes if response.status_code == 201)
                assert accepted["agent_id"] == enrollment["agent_id"]
                agent = {"Authorization": "Bearer " + accepted["access_token"]}

                registration = await api.post("/api/v1/applications", headers=dashboard, json={
                    "name": marker, "base_url": "http://127.0.0.1:8080", "technology": "FastAPI",
                    "monitoring_mode": "MANAGED", "agent_id": accepted["agent_id"],
                })
                require_status(registration, 201, "Managed application registration")
                assignments = await api.get(agents + "/assignments", headers=agent)
                require_status(assignments, 200, "Agent assignments")
                assert [item["application_id"] for item in assignments.json()["data"]] == [
                    registration.json()["data"]["application_id"],
                ]
                heartbeat = await api.post(agents + "/heartbeat", headers=agent)
                require_status(heartbeat, 200, "Agent heartbeat")
                assert heartbeat.json()["data"]["status"] == "ONLINE"

                expired_token = token_urlsafe(32)
                now = utc_now()
                await repo.add_agent(AgentDocument(
                    agent_id=expired_id, name=marker, created_at=now,
                    enrollment_digest=digest(expired_token), enrollment_expires_at=now - timedelta(seconds=1),
                ))
                require_status(await api.post(agents + "/enroll", json={"enrollment_token": expired_token}),
                               401, "Expired enrollment rejection")
                revoked = await api.post(f"{agents}/{accepted['agent_id']}/revoke", headers=dashboard)
                require_status(revoked, 200, "Agent revocation")
                require_status(await api.post(agents + "/heartbeat", headers=agent), 401, "Revoked heartbeat")
            except PyMongoError as error:
                pytest.fail(f"Test Atlas verification failed ({type(error).__name__})", pytrace=False)
            finally:
                if database.name != test.mongodb_database:
                    pytest.fail("Refusing to clean fixtures outside the test database", pytrace=False)
                if fixtures_started:
                    selectors = (
                        (database.applications, {"name": marker}),
                        (database.agents, {"name": marker, "agent_id": {"$ne": expired_id}}),
                        (database.agents, {"agent_id": expired_id}),
                        (database.users, {"user_id": user_id}),
                    )
                    try:
                        for collection, selector in selectors:
                            await collection.delete_one(selector)
                        for collection, selector in selectors:
                            assert await collection.find_one(selector, projection={"_id": 1}) is None, (
                                f"A Phase A fixture remains in {collection.name}"
                            )
                    except PyMongoError as error:
                        pytest.fail(f"Test fixture cleanup failed ({type(error).__name__})", pytrace=False)
