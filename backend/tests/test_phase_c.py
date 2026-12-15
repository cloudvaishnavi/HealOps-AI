import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import psutil
import pytest

from healops_agent import logs, runner, state
from healops_agent.collect import HostSampler, ProcessSampler, probe
from healops_agent.config import AgentConfig, LogSource, ProcessTarget, endpoint
from healops_agent.protocol import LogEvent, MAX_BATCH_BYTES
from healops_agent.runner import AgentRejected, send_queued
from test_api import AGENTS, APPS, enroll, login


def observed(message="example"):
    return LogEvent(event_id=uuid4().hex, observed_at=datetime.now(UTC), service="example",
                    severity="INFO", source="service", message=message, timestamp_source="agent")


@pytest.fixture
def queue_path(tmp_path, monkeypatch):
    # ACL and DPAPI operations are exercised by the independent Windows integration run.
    monkeypatch.setattr(state, "private_permissions", lambda *args, **kwargs: None)
    return tmp_path


def test_phase_c_endpoint_transport_policy():
    assert endpoint("https://example.org/health", False).scheme == "https"
    assert endpoint("http://127.0.0.1:8000", True, origin=True).scheme == "http"
    for candidate in ("http://127.0.0.1", "http://example.org", "https://example.org/health?secret=x",
                      "https://user:credential@example.org", "ftp://127.0.0.1"):
        with pytest.raises(ValueError):
            endpoint(candidate, False)
    with pytest.raises(ValueError):
        endpoint("http://localhost:8000", True)


def test_phase_c_host_and_explicit_process_observations(tmp_path):
    host = HostSampler(tmp_path)
    first = host.sample()
    assert first["cpu_percent"] is None
    assert first["memory_total_bytes"] > 0
    assert first["disk_free_bytes"] > 0
    assert first["network_received_bytes"] is None or first["network_received_bytes"] >= 0
    current = psutil.Process()
    target = ProcessTarget(pid=current.pid, executable=Path(current.exe()))
    sampler = ProcessSampler()
    start, next_sample = (sampler.sample("demo", target) for _ in range(2))
    assert start.cpu_percent is None
    assert next_sample.cpu_percent >= 0 and next_sample.memory_rss_bytes > 0 and next_sample.uptime_seconds > 0
    mismatched = target.model_copy(update={"executable": tmp_path / "other.exe"})
    assert sampler.sample("demo", mismatched).status == "unverified"


@pytest.mark.anyio
@pytest.mark.parametrize(("outcome", "expected"), [(200, "HEALTHY"), (302, "REDIRECT_BLOCKED"),
                                                   (503, "UNHEALTHY"), ("timeout", "TIMEOUT")])
async def test_phase_c_probe_outcomes(outcome, expected):
    requests = []

    def reply(request):
        requests.append(request)
        assert request.method == "GET" and "Authorization" not in request.headers
        if outcome == "timeout":
            raise httpx.ReadTimeout("test timeout")
        return httpx.Response(outcome, headers={"Location": "https://example.org/other"},
                              stream=httpx.ByteStream(b'{"samples":5,"secret":"withheld"}'))

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply), follow_redirects=False) as client:
        reading = await probe(client, httpx.URL("http://127.0.0.1/health"), 1, ["samples"])
    assert reading.result == expected and reading.latency >= 0
    assert reading.values == ({"samples": 5} if outcome == 200 else {})
    assert len(requests) == 1


def test_phase_c_log_redaction_and_timestamps(tmp_path):
    source = LogSource(name="events", service="demo", path=tmp_path / "events.log",
                       approved_messages=["operation [REDACTED]"])
    line = b'{"timestamp":"2025-01-01T12:00:00+05:30","severity":"WARN","message":"operation token=sensitive"}'
    timestamp, severity, message, origin = logs.parse_line(line, source)
    assert timestamp.isoformat() == "2025-01-01T06:30:00+00:00"
    assert (severity, message, origin) == ("WARNING", "operation [REDACTED]", "log")
    _, severity, message, origin = logs.parse_line(b"ERROR private unapproved information", source)
    assert (severity, message, origin) == ("ERROR", "[message withheld]", "agent")


def test_phase_c_cursor_resume_rotation_and_truncate(queue_path, monkeypatch):
    logfile = queue_path / "events.log"
    app = uuid4().hex
    source = LogSource(name="example", service="demo", path=logfile, start_at_beginning=True,
                       approved_messages=["first", "second", "third", "fourth"])
    monkeypatch.setattr(logs, "open_log", lambda path: path.open("rb"))
    logfile.write_bytes(b"INFO first\nINFO second")
    spool = state.Spool(queue_path, 100, 32768)
    reader = logs.LogReader(app, source)
    try:
        reader.read(spool, 8192)
        assert spool.status()["queued_events"] == 1
        reader.close()
        with logfile.open("ab") as stream:
            stream.write(b"\n")
        reader.read(spool, 8192)
        reader.read(spool, 8192)
        assert spool.status()["queued_events"] == 2
        reader.close()
        logfile.rename(queue_path / "events.previous")
        logfile.write_bytes(b"INFO third\n")
        reader.read(spool, 8192)
        reader.close()
        logfile.write_bytes(b"INFO fourth\n")
        reader.read(spool, 8192)
        assert spool.status()["queued_events"] == 4
        batch = json.loads(spool.next_batch()[2])
        assert [event["message"] for event in batch["events"]] == ["first", "second", "third", "fourth"]
        assert len({event["event_id"] for event in batch["events"]}) == 4
    finally:
        reader.close()
        spool.close()


def test_phase_c_spool_bound_and_duplicate_prevention(queue_path):
    app = uuid4().hex
    items = [observed() for _ in range(16)]
    spool = state.Spool(queue_path, 10, 16384)
    try:
        spool.enqueue(app, items)
        spool.enqueue(app, items[-1:])
        assert spool.status()["queued_events"] == 10 and spool.status()["dropped_events"] == 6
        assert spool.next_batch()[1] == [item.event_id for item in items[6:]]
    finally:
        spool.close()


@pytest.mark.anyio
async def test_phase_c_offline_reopen_reconnect_and_auth_failure(queue_path):
    app = uuid4().hex
    item = observed()
    spool = state.Spool(queue_path, 20, 16384)
    spool.enqueue(app, [item])

    def disconnected(_):
        raise httpx.ConnectError("test transport unavailable")

    async with httpx.AsyncClient(base_url="https://example.org", transport=httpx.MockTransport(disconnected)) as client:
        with pytest.raises(httpx.ConnectError):
            await send_queued(spool, client)
    spool.close()
    spool = state.Spool(queue_path, 20, 16384)
    try:
        async with httpx.AsyncClient(base_url="https://example.org",
                                     transport=httpx.MockTransport(lambda _: httpx.Response(401))) as client:
            with pytest.raises(AgentRejected):
                await send_queued(spool, client)
        assert spool.status()["queued_events"] == 1

        def recovered(request):
            assert json.loads(request.content)["events"][0]["event_id"] == item.event_id
            return httpx.Response(200, json={"data": {"inserted": 0, "duplicates": 1}})

        async with httpx.AsyncClient(base_url="https://example.org", transport=httpx.MockTransport(recovered)) as client:
            assert await send_queued(spool, client)
        assert spool.status()["queued_events"] == 0
    finally:
        spool.close()


@pytest.mark.anyio
async def test_phase_c_graceful_stop_preserves_unacknowledged_events(queue_path, monkeypatch):
    entered = asyncio.Event()
    closed = asyncio.Event()
    stop = asyncio.Event()

    async def idle(*_):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            closed.set()

    monkeypatch.setattr(runner, "heartbeat", idle)
    monkeypatch.setattr(runner, "deliver", idle)
    monkeypatch.setattr(runner, "monitor", idle)
    config = AgentConfig(backend_url="https://example.org")
    identity = state.Identity(agent_id=uuid4().hex, host_id=uuid4().hex, backend=str(config.backend),
                              access_token="temporary-test-credential")
    spool = state.Spool(queue_path, 20, 16384)
    try:
        spool.enqueue(uuid4().hex, [observed()])
        task = asyncio.create_task(runner.run(config, identity, spool, stop))
        await asyncio.wait_for(entered.wait(), timeout=2)
        stop.set()
        assert await asyncio.wait_for(task, timeout=2) == 0
        assert closed.is_set() and spool.status()["queued_events"] == 1
    finally:
        spool.close()


@pytest.mark.anyio
async def test_phase_c_telemetry_auth_scope_size_validation_and_idempotency(api, config, mongo_client):
    admin = await login(api)
    agent_id, headers = await enroll(api, admin)
    _, other = await enroll(api, admin)
    response = await api.post(APPS, headers=admin, json={
        "name": "demo test", "base_url": "http://127.0.0.1:8080",
        "monitoring_mode": "MANAGED", "agent_id": agent_id, "technology": "demo",
    })
    app_id = response.json()["data"]["application_id"]
    event = observed("token=private").model_dump(mode="json")
    body = {"application_id": app_id, "events": [event]}
    path = AGENTS + "/telemetry"
    assert (await api.post(path, json=body)).status_code == 401
    assert (await api.post(path, headers=other, json=body)).status_code == 403
    assert (await api.post(path, headers=headers | {"Content-Type": "application/json"},
                           content=b" " * (MAX_BATCH_BYTES + 1))).status_code == 413
    assert (await api.post(path, headers=headers, json=body | {"events": [event, event]})).status_code == 422
    stored = {}

    async def bulk_write(operations, *, ordered):
        assert not ordered
        inserted = 0
        for operation in operations:
            key = operation._filter["_id"]
            if key not in stored:
                stored[key] = operation._doc["$setOnInsert"]
                inserted += 1
        return SimpleNamespace(upserted_count=inserted)

    mongo_client[config.mongodb_database].telemetry.bulk_write = bulk_write
    assert (await api.post(path, headers=headers, json=body)).json()["data"] == {"inserted": 1, "duplicates": 0}
    assert (await api.post(path, headers=headers, json=body)).json()["data"] == {"inserted": 0, "duplicates": 1}
    assert next(iter(stored.values()))["message"] == "[REDACTED]"
    assert (await api.post(f"{AGENTS}/{agent_id}/revoke", headers=admin)).status_code == 200
    assert (await api.post(path, headers=headers, json=body)).status_code == 401
