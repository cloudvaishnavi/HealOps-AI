import asyncio
import json
import random
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

import httpx
from pydantic import ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from . import __version__
from .collect import ApplicationSampler, HostSampler
from .config import AgentConfig, endpoint
from .logs import LogReader, source_key
from .protocol import (
    AGENT_SOCKET_PATH, AGENT_SOCKET_SUBPROTOCOL, AgentHeartbeat, AgentHello, AgentMetadata,
    AgentRecoveryPoll, HeartbeatAccepted, Id, TelemetryReceipt, WireModel,
)
from .recovery import configured_capabilities, process_recovery_job
from .state import Identity, Spool


class AgentRejected(Exception):
    pass


class StopAgent(Exception):
    pass


class Assignment(WireModel):
    application_id: Id
    health_url: str
    monitoring_interval_seconds: int


def log(event: str, **fields) -> None:
    print(json.dumps({"event": event, "timestamp": datetime.now(UTC).isoformat(), **fields}), flush=True)


def delay(attempt: int, cap: float = 60) -> float:
    maximum = min(cap, 2 ** min(attempt, 10))
    return random.uniform(maximum / 2, maximum)


def backend_client(config: AgentConfig, token: str | None = None) -> httpx.AsyncClient:
    headers = {"User-Agent": f"HealOpsAgent/{__version__}"}
    if token:
        headers["Authorization"] = "Bearer " + token
    return httpx.AsyncClient(
        base_url=config.backend, headers=headers, timeout=8, follow_redirects=False, trust_env=False,
    )


async def data_request(client: httpx.AsyncClient, method: str, path: str, **kwargs):
    response = await client.request(method, path, **kwargs)
    if response.status_code in (401, 403):
        raise AgentRejected
    response.raise_for_status()
    return response.json()["data"]


async def fetch_assignments(client: httpx.AsyncClient, wanted: set[str]) -> dict[str, Assignment]:
    matched = {}
    after = None
    # Paginate through the Phase A endpoint with an explicit upper limit.
    for _ in range(100):
        params = {"limit": 100}
        if after:
            params["after"] = after
        page = await data_request(client, "GET", "/api/v1/agents/assignments", params=params)
        entries = [Assignment.model_validate(item) for item in page]
        matched.update({item.application_id: item for item in entries if item.application_id in wanted})
        if wanted <= matched.keys() or len(entries) < 100:
            return matched
        if entries[-1].application_id == after:
            break
        after = entries[-1].application_id
    raise ValueError("Incomplete assignment response")


async def send_queued(spool: Spool, client: httpx.AsyncClient) -> bool:
    batch = spool.next_batch()
    if batch is None:
        return False
    app, ids, payload = batch
    response = await client.post("/api/v1/agents/telemetry", content=payload,
                                 headers={"Content-Type": "application/json"})
    if response.status_code == 401:
        raise AgentRejected
    if response.status_code in (400, 403, 413, 415, 422):
        spool.acknowledge(ids, rejected=True)
        log("telemetry_batch_rejected", application_id=app, status=response.status_code, count=len(ids))
        return True
    response.raise_for_status()
    receipt = TelemetryReceipt.model_validate(response.json()["data"])
    if receipt.inserted < 0 or receipt.duplicates < 0 or receipt.inserted + receipt.duplicates != len(ids):
        raise ValueError("Incomplete telemetry acknowledgement")
    spool.acknowledge(ids)
    return True


async def deliver(spool: Spool, client: httpx.AsyncClient):
    attempts = 0
    while True:
        try:
            sent = await send_queued(spool, client)
            if sent and attempts:
                log("telemetry_delivery_recovered")
            attempts = 0
            if not sent:
                await asyncio.sleep(0.5)
        except (httpx.HTTPError, ValueError, KeyError):
            if attempts == 0:
                log("telemetry_delivery_paused", **spool.status())
            attempts += 1
            await asyncio.sleep(delay(attempts))


async def socket_heartbeats(config: AgentConfig, identity: Identity, metadata: AgentMetadata):
    address = config.backend.copy_with(scheme="wss" if config.backend.scheme == "https" else "ws",
                                       path=AGENT_SOCKET_PATH)
    async with connect(
        str(address), additional_headers={"Authorization": "Bearer " + identity.access_token.get_secret_value()},
        subprotocols=[AGENT_SOCKET_SUBPROTOCOL], max_size=1024, max_queue=4, proxy=None,
        compression=None, open_timeout=5, close_timeout=2,
    ) as socket:
        await socket.send(AgentHello(agent_id=identity.agent_id, metadata=metadata).model_dump_json())
        while True:
            await socket.send(AgentHeartbeat().model_dump_json())
            async with asyncio.timeout(8):
                HeartbeatAccepted.model_validate_json(await socket.recv())
            await asyncio.sleep(config.heartbeat_seconds)


async def heartbeat(config: AgentConfig, identity: Identity, client: httpx.AsyncClient):
    metadata = AgentMetadata(
        agent_version=__version__,
        host_id=identity.host_id,
        capabilities=configured_capabilities(config),
    )
    attempts = 0
    next_socket = 0.0
    while True:
        if config.websocket_heartbeat and monotonic() >= next_socket:
            try:
                await socket_heartbeats(config, identity, metadata)
            except (WebSocketException, OSError, TimeoutError, ValueError):
                next_socket = monotonic() + delay(5)
                # An authenticated HTTP heartbeat distinguishes revocation from a blocked upgrade.
        try:
            await data_request(client, "POST", "/api/v1/agents/heartbeat", json=metadata.model_dump())
            attempts = 0
            await asyncio.sleep(config.heartbeat_seconds)
        except (httpx.HTTPError, ValueError, KeyError):
            if attempts == 0:
                log("heartbeat_paused")
            attempts += 1
            await asyncio.sleep(delay(attempts))


async def monitor(
    config: AgentConfig,
    spool: Spool,
    backend: httpx.AsyncClient,
    active_assignments: set[str] | None = None,
):
    configured = {app.application_id: app for app in config.applications}
    readers = {app.application_id: [LogReader(app.application_id, source) for source in app.logs]
               for app in configured.values()}
    spool.retain_cursors({source_key(app.application_id, source) for app in configured.values() for source in app.logs})
    datums = {app_id: ApplicationSampler() for app_id in configured}
    host = HostSampler(config.disk_path or Path(Path.home().anchor))
    active: dict[str, Assignment] = {}
    schedule: dict[str, float] = {}
    refreshed = 0.0
    next_refresh = 0.0
    attempts = 0
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=8,
                                     limits=httpx.Limits(max_connections=12)) as local:
            while True:
                now = monotonic()
                if now >= next_refresh:
                    try:
                        assignments = await fetch_assignments(backend, set(configured))
                        active = {
                            app_id: assignment for app_id, assignment in assignments.items()
                            if endpoint(assignment.health_url, config.allow_http_loopback)
                            == endpoint(configured[app_id].health_url, config.allow_http_loopback)
                        }
                        if active_assignments is not None:
                            active_assignments.clear()
                            active_assignments.update(active.keys())
                        refreshed = monotonic()
                        next_refresh = refreshed + config.assignment_refresh_seconds
                        attempts = 0
                    except (httpx.HTTPError, KeyError, ValueError):
                        attempts += 1
                        next_refresh = monotonic() + delay(attempts)
                        if monotonic() - refreshed >= config.offline_assignment_seconds:
                            active = {}
                            if active_assignments is not None:
                                active_assignments.clear()
                    for app_id in readers.keys() - active.keys():
                        for reader in readers[app_id]:
                            reader.close()
                    schedule = {app_id: due for app_id, due in schedule.items() if app_id in active}
                if attempts and monotonic() - refreshed >= config.offline_assignment_seconds:
                    active = {}
                    for group in readers.values():
                        for reader in group:
                            reader.close()
                due = [app_id for app_id in active if now >= schedule.get(app_id, 0)]
                if due:
                    snapshot = await asyncio.to_thread(host.sample)

                    async def collect(app_id):
                        app = configured[app_id]
                        events = await datums[app_id].sample(app, snapshot, local, config.allow_http_loopback)
                        spool.enqueue(app_id, events)
                        for reader in readers[app_id]:
                            try:
                                reader.read(spool, config.log_bytes_per_poll)
                            except (OSError, ValueError) as error:
                                reader.close()
                                log("log_source_unavailable", application_id=app_id, source=reader.source.name,
                                    error_type=type(error).__name__)
                        interval = app.interval_seconds or active[app_id].monitoring_interval_seconds
                        schedule[app_id] = monotonic() + interval

                    async with asyncio.TaskGroup() as group:
                        for app_id in due:
                            group.create_task(collect(app_id))
                await asyncio.sleep(0.5)
    finally:
        for group in readers.values():
            for reader in group:
                reader.close()


async def recover(
    config: AgentConfig,
    spool: Spool,
    client: httpx.AsyncClient,
    active_assignments: set[str],
):
    cancel_events: dict[str, asyncio.Event] = {}
    attempts = 0
    while True:
        try:
            payload = await data_request(client, "GET", "/api/v1/agents/recovery/jobs")
            poll = AgentRecoveryPoll.model_validate(payload)
            attempts = 0
            for cancelled_id in poll.cancelled_job_ids:
                if cancelled_id in cancel_events:
                    cancel_events[cancelled_id].set()
            for job in poll.jobs:
                cancel_event = cancel_events.setdefault(job.job_id, asyncio.Event())
                if job.job_id in poll.cancelled_job_ids:
                    cancel_event.set()
                    continue
                result = await process_recovery_job(
                    job=job,
                    config=config,
                    active_assignments=active_assignments,
                    spool=spool,
                    client=client,
                    cancel_event=cancel_event,
                )
                if result is not None:
                    log("recovery_job_completed", job_id=job.job_id, action=job.action, status=result.status)
            await asyncio.sleep(config.recovery_poll_seconds)
        except (httpx.HTTPError, ValueError, KeyError, ValidationError):
            attempts += 1
            await asyncio.sleep(delay(attempts))


async def run(config: AgentConfig, identity: Identity, spool: Spool, stop: asyncio.Event | None = None) -> int:
    async def stop_when_requested():
        await stop.wait()
        raise StopAgent

    rejected = False
    active_assignments: set[str] = set()
    async with backend_client(config, identity.access_token.get_secret_value()) as client:
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(heartbeat(config, identity, client))
                group.create_task(deliver(spool, client))
                group.create_task(monitor(config, spool, client, active_assignments))
                group.create_task(recover(config, spool, client, active_assignments))
                if stop is not None:
                    group.create_task(stop_when_requested())
        except* AgentRejected:
            rejected = True
            log("agent_credential_rejected")
        except* StopAgent:
            pass
    return int(rejected)
