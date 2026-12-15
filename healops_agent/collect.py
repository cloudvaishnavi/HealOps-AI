import asyncio
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx
import psutil

from .config import Application, ProcessTarget, endpoint
from .protocol import ApplicationMetric, HostMetric, ProbeMetric, ProcessMetric


def stamp(service: str) -> dict:
    return {"event_id": uuid4().hex, "observed_at": datetime.now(UTC), "service": service}


class HostSampler:
    def __init__(self, disk: Path):
        self.disk = disk
        self.previous_cpu: tuple[float, float] | None = None

    def sample(self) -> dict:
        ticks = psutil.cpu_times()
        idle = ticks.idle + getattr(ticks, "iowait", 0)
        total = sum(ticks) - getattr(ticks, "guest", 0) - getattr(ticks, "guest_nice", 0)
        actual_cpu = None
        if self.previous_cpu:
            elapsed = total - self.previous_cpu[0]
            busy = elapsed - (idle - self.previous_cpu[1])
            if elapsed > 0 and 0 <= busy <= elapsed:
                actual_cpu = round(100 * busy / elapsed, 2)
        self.previous_cpu = (total, idle)
        memory = psutil.virtual_memory()
        network = psutil.net_io_counters()
        try:
            disk = psutil.disk_usage(str(self.disk))
        except (OSError, psutil.Error):
            disk = None
        return {
            "cpu_percent": actual_cpu, "memory_percent": memory.percent,
            "memory_available_bytes": memory.available, "memory_total_bytes": memory.total,
            "disk_percent": disk.percent if disk else None, "disk_free_bytes": disk.free if disk else None,
            "disk_total_bytes": disk.total if disk else None,
            "network_sent_bytes": network.bytes_sent if network else None,
            "network_received_bytes": network.bytes_recv if network else None,
        }


class ProcessSampler:
    def __init__(self):
        self.process = None
        self.identity = None
        self.restarts = 0

    def sample(self, service: str, target: ProcessTarget) -> ProcessMetric:
        metric = stamp(service)
        # Only a locally configured PID or PID file is considered.
        try:
            pid = target.pid
            if target.pid_file is not None:
                if target.pid_file.resolve() != target.pid_file:
                    return ProcessMetric(**metric, status="unverified", observed_restarts=self.restarts)
                with target.pid_file.open("r", encoding="ascii") as stream:
                    raw = stream.read(32).strip()
                if not raw.isascii() or not raw.isdecimal() or len(raw) > 10:
                    return ProcessMetric(**metric, status="unverified", observed_restarts=self.restarts)
                pid = int(raw)
            if not pid:
                return ProcessMetric(**metric, status="unavailable", observed_restarts=self.restarts)
            process = psutil.Process(pid)
            created = process.create_time()
            if Path(process.exe()).resolve() != target.executable.resolve():
                return ProcessMetric(**metric, status="unverified", observed_restarts=self.restarts)
            if target.required_arguments:
                command = process.cmdline()
                if not all(argument in command for argument in target.required_arguments):
                    return ProcessMetric(**metric, status="unverified", observed_restarts=self.restarts)
            identity = (pid, created)
            warmed = identity == self.identity
            sampled = self.process if warmed else process
            with sampled.oneshot():
                status = sampled.status()
                rss = sampled.memory_info().rss
                cpu = sampled.cpu_percent(interval=None)
            if not sampled.is_running():
                return ProcessMetric(**metric, status="unavailable", observed_restarts=self.restarts)
            if not warmed and self.identity is not None:
                self.restarts += 1
            self.process = sampled
            self.identity = identity
            return ProcessMetric(
                **metric, pid=pid, status=status, cpu_percent=cpu if warmed else None,
                memory_rss_bytes=rss, uptime_seconds=max(0, datetime.now(UTC).timestamp() - created),
                observed_restarts=self.restarts,
            )
        except psutil.AccessDenied:
            return ProcessMetric(**metric, status="access-denied", observed_restarts=self.restarts)
        except (OSError, ValueError, psutil.Error):
            return ProcessMetric(**metric, status="unavailable", observed_restarts=self.restarts)


@dataclass
class ProbeReading:
    result: str
    status: int | None
    latency: float
    values: dict


async def numeric_metrics(response, keys: list[str]) -> dict:
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        return {}
    payload = bytearray()
    async for chunk in response.aiter_raw(chunk_size=4096):
        if len(payload) + len(chunk) > 16384:
            return {}
        payload.extend(chunk)
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    values = {}
    for key in keys:
        value = data.get(key)
        if type(value) in (int, float):
            try:
                if math.isfinite(value):
                    values[key] = value
            except OverflowError:
                continue
    return values


async def probe(client: httpx.AsyncClient, url: httpx.URL, timeout: float, keys: list[str]) -> ProbeReading:
    started = perf_counter()
    status = None
    try:
        async with asyncio.timeout(timeout), client.stream("GET", url) as response:
            status = response.status_code
            if 300 <= status < 400:
                result, values = "REDIRECT_BLOCKED", {}
            elif 200 <= status < 300:
                result = "HEALTHY"
                values = await numeric_metrics(response, keys) if keys else {}
            else:
                result, values = "UNHEALTHY", {}
    except (TimeoutError, httpx.TimeoutException):
        result, values = "TIMEOUT", {}
    except httpx.HTTPError:
        result, values = "UNREACHABLE", {}
    return ProbeReading(result, status, round((perf_counter() - started) * 1000, 3), values)


class ApplicationSampler:
    def __init__(self):
        self.process = ProcessSampler()
        self.failures: dict[str, int] = {}

    async def sample(self, app: Application, host: dict, client: httpx.AsyncClient, allow_local: bool):
        configured = [("health", "health", app.health_url, [])]
        configured.extend((value.name, value.category, value.url, []) for value in app.probes)
        if app.metrics:
            configured.append(("metrics", "metrics", app.metrics.url, app.metrics.keys))
        events = [HostMetric(**stamp(app.service), **host)]
        if app.process:
            events.append(await asyncio.to_thread(self.process.sample, app.service, app.process))
        # Bound each individual request and only call explicitly configured endpoints.
        for name, category, raw_url, keys in configured:
            reading = await probe(client, endpoint(raw_url, allow_local), app.timeout_seconds, keys)
            self.failures[name] = 0 if reading.result == "HEALTHY" else self.failures.get(name, 0) + 1
            events.append(ProbeMetric(
                **stamp(app.service), probe=name, category=category,
                result=reading.result, status_code=reading.status, latency_ms=reading.latency,
                consecutive_failures=self.failures[name],
            ))
            if reading.values:
                events.append(ApplicationMetric(**stamp(app.service), values=reading.values))
        return events
