"""Run outbound heartbeats and local application health checks."""

import argparse
import asyncio
import ipaddress
import json
import os
import time
from datetime import UTC, datetime

import httpx

from pydantic import AnyHttpUrl, BaseModel


class ManagedTarget(BaseModel):
    application_id: str
    health_url: AnyHttpUrl
    monitoring_interval_seconds: int


class AgentView(BaseModel):
    agent_id: str


def classify_probe(status: int, checked_at: datetime):
    class LegacyResult(BaseModel):
        checked_at: datetime
        http_status: int
        status: str

    result = "REDIRECT_BLOCKED" if 300 <= status < 400 else "HEALTHY" if 200 <= status < 300 else "UNHEALTHY"
    return LegacyResult(checked_at=checked_at, http_status=status, status=result)


class AgentRejected(Exception):
    pass


def origin(url: httpx.URL) -> tuple[str, str, int]:
    if url.scheme not in ("http", "https") or not url.host or url.userinfo or url.port == 0:
        raise ValueError("An HTTP(S) origin without credentials is required")
    return url.scheme, url.host, url.port or (443 if url.scheme == "https" else 80)


def dashboard_url(raw: str) -> httpx.URL:
    url = httpx.URL(raw)
    scheme, host, _ = origin(url)
    if scheme == "http":
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback:
            raise ValueError("Dashboard HTTPS is required outside loopback")
    if url.path != "/" or url.query or url.fragment:
        raise ValueError("Dashboard URL must be an origin")
    return url


def log(event: str, **fields) -> None:
    print(json.dumps({"event": event, "timestamp": datetime.now(UTC).isoformat(), **fields}), flush=True)


async def backend_request(client: httpx.AsyncClient, method: str, path: str, **kwargs):
    response = await client.request(method, path, **kwargs)
    if response.status_code in (401, 403):
        raise AgentRejected
    response.raise_for_status()
    return response.json()["data"]


async def heartbeat(client: httpx.AsyncClient, interval: int) -> None:
    while True:
        try:
            status = AgentView.model_validate(await backend_request(client, "POST", "/api/v1/agents/heartbeat"))
            log("heartbeat_accepted", agent_id=status.agent_id)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log("heartbeat_failed", error_type=type(exc).__name__)
        await asyncio.sleep(interval)


async def assignments(client: httpx.AsyncClient):
    after = None
    while True:
        data = await backend_request(
            client, "GET", "/api/v1/agents/assignments",
            params={"after": after} if after else {},
        )
        targets = [ManagedTarget.model_validate(item) for item in data]
        yield targets
        if len(targets) < 100:
            return
        after = targets[-1].application_id


async def check(
    client: httpx.AsyncClient, target: ManagedTarget, allowed_origins: set[tuple[str, str, int]],
    concurrency: asyncio.Semaphore,
) -> None:
    url = httpx.URL(str(target.health_url))
    if origin(url) not in allowed_origins:
        log("local_target_denied", application_id=target.application_id)
        return
    try:
        async with concurrency, asyncio.timeout(5), client.stream("GET", url) as response:
            result = classify_probe(response.status_code, datetime.now(UTC))
        log("local_health_check", application_id=target.application_id, **result.model_dump(mode="json"))
    except (httpx.HTTPError, TimeoutError) as exc:
        log("local_health_check", application_id=target.application_id,
            status="UNREACHABLE", error_type=type(exc).__name__)


async def monitor(backend: httpx.AsyncClient, allowed_origins: set[tuple[str, str, int]]) -> None:
    schedules: dict[str, tuple[ManagedTarget, float]] = {}
    concurrency = asyncio.Semaphore(8)
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=4) as local_client:
        while True:
            try:
                now = time.monotonic()
                current = {}
                due = []
                async for targets in assignments(backend):
                    for target in targets:
                        previous, next_check = schedules.get(target.application_id, (target, 0))
                        if previous != target or now >= next_check:
                            due.append(target)
                            next_check = now + target.monitoring_interval_seconds
                        current[target.application_id] = (target, next_check)
                schedules = current
                await asyncio.gather(*(check(local_client, target, allowed_origins, concurrency) for target in due))
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                log("assignment_refresh_failed", error_type=type(exc).__name__)
            await asyncio.sleep(2)


async def run(url: httpx.URL, token: str, allow: set[tuple[str, str, int]], interval: int) -> int:
    async with httpx.AsyncClient(
        base_url=url, headers={"Authorization": f"Bearer {token}"},
        follow_redirects=False, trust_env=False, timeout=5,
    ) as backend:
        rejected = False
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(heartbeat(backend, interval))
                group.create_task(monitor(backend, allow))
        except* AgentRejected:
            log("agent_credential_rejected")
            rejected = True
        return int(rejected)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dashboard", required=True)
    parser.add_argument("--allow-origin", action="append", default=[], help="Permit a specific local application origin")
    parser.add_argument("--heartbeat-seconds", type=int, default=15, choices=range(2, 61), metavar="2-60")
    options = parser.parse_args()
    token = os.environ.get("HEALOPS_AGENT_TOKEN")
    if not token:
        parser.error("Set HEALOPS_AGENT_TOKEN to the securely obtained agent credential")
    try:
        url = dashboard_url(options.dashboard)
        allowed = set()
        for raw in options.allow_origin:
            target = httpx.URL(raw)
            if target.path != "/" or target.query or target.fragment:
                raise ValueError("Allow entries must be origins")
            allowed.add(origin(target))
    except (ValueError, httpx.InvalidURL):
        parser.error("Supply valid origins and use HTTPS for a non-loopback dashboard")
    try:
        return asyncio.run(run(url, token, allowed, options.heartbeat_seconds))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
