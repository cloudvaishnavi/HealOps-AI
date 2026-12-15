"""Join authentic Phase C observations without interpolating missing values."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import takewhile
from math import isfinite
from uuid import NAMESPACE_URL, uuid5

from backend.app.schemas.applications import ApplicationDocument

MIN_CALIBRATION = 100
FORECAST_WINDOW = 24
FRESH_SECONDS = 55


def bounded(value, maximum=None):
    if (
        type(value) not in (int, float) or not isfinite(value)
        or value < 0 or (maximum is not None and value > maximum)
    ):
        return None
    return value


def interval_counters(before, current):
    elapsed = (current["observed_at"] - before["observed_at"]).total_seconds()
    if not 0 < elapsed <= 15:
        return None
    old, new = before.get("values", {}), current.get("values", {})
    fields = ("requests_total", "server_errors_total")
    if any(bounded(values.get(field)) is None for values in (old, new) for field in fields):
        return None
    if any(values["server_errors_total"] > values["requests_total"] for values in (old, new)):
        return None
    requests = new["requests_total"] - old["requests_total"]
    errors = new["server_errors_total"] - old["server_errors_total"]
    if not requests > 0 or not 0 <= errors <= requests:
        return None
    return requests / elapsed, errors / requests


def observed_health(probes):
    if any(probe["result"] != "HEALTHY" for probe in probes):
        return False
    return all(200 <= (probe.get("status_code") or 0) < 300 for probe in probes)


@dataclass(frozen=True)
class Sample:
    probe: dict
    checks: list[dict]
    metrics: dict | None = None
    healthy_calibration: bool = False
    supporting_ids: tuple[str, ...] = ()

    @property
    def at(self) -> datetime:
        return self.probe["observed_at"]

    @property
    def healthy(self) -> bool:
        return observed_health(self.checks)


@dataclass(frozen=True)
class Evidence:
    application: ApplicationDocument
    service_label: str
    samples: list[Sample]
    logs: list[dict]

    @property
    def service_id(self) -> str:
        # Derive a service scoped to the registered application and assigned identity.
        return uuid5(NAMESPACE_URL, f"healops:{self.application.application_id}:{self.application.agent_id}:{self.service_label}").hex

    @property
    def latest(self) -> Sample:
        return self.samples[-1]

    def fresh(self, now: datetime) -> bool:
        return 0 <= (now - self.latest.at).total_seconds() <= FRESH_SECONDS

    def history(self) -> list[dict]:
        window = self.samples[-FORECAST_WINDOW:]
        if len(window) != FORECAST_WINDOW or any(sample.metrics is None for sample in window):
            return []
        if any(not 4 <= (right.at - left.at).total_seconds() <= 6 for left, right in zip(window, window[1:])):
            return []
        return [sample.metrics for sample in window]

    def calibration_rows(self) -> list[dict]:
        # Keep a contiguous healthy span. An unhealthy or unmeasurable interval breaks it.
        return [sample.metrics for sample in takewhile(lambda item: item.healthy_calibration, reversed(self.samples))][::-1]

    def streak(self, *, healthy: bool) -> list[Sample]:
        results = []
        previous = None
        maximum_gap = max(self.application.monitoring_interval_seconds * 2, 12)
        for sample in reversed(self.samples):
            if sample.healthy != healthy or (previous is not None and (previous - sample.at).total_seconds() > maximum_gap):
                break
            results.append(sample)
            previous = sample.at
        return results


def gauge(row, key, maximum=None):
    return bounded(row.get(key), maximum) if row else None


def assemble(application, rows: list[dict]) -> Evidence | None:
    primary = [row for row in rows if row["kind"] == "probe" and row.get("category") == "health"
               and row.get("probe") == "health"]
    if not primary:
        return None
    label = primary[-1]["service"]
    # A label change creates a new trusted enrollment/registration-derived service scope.
    primary = list(reversed(list(takewhile(lambda row: row["service"] == label, reversed(primary)))))
    scoped = [row for row in rows if row["service"] == label]
    times = [row["observed_at"] for row in scoped]
    result = []
    previous_counter = None
    for index, probe in enumerate(primary):
        at = probe["observed_at"]
        lower = at - timedelta(seconds=2.5)
        if index:
            lower = max(lower, primary[index - 1]["observed_at"] + timedelta(microseconds=1))
        upper = at + timedelta(seconds=2.5)
        if index + 1 < len(primary):
            upper = min(upper, primary[index + 1]["observed_at"] - timedelta(microseconds=1))
        preceding = scoped[bisect_left(times, lower):bisect_right(times, at)]
        following = scoped[bisect_left(times, at):bisect_right(times, upper)]
        host = next((row for row in reversed(preceding) if row["kind"] == "host"), None)
        process = next((row for row in reversed(preceding) if row["kind"] == "process"), None)
        counter = next((row for row in following if row["kind"] == "application"), None)
        checks = [probe] + [row for row in following if row["kind"] == "probe"
                            and row.get("category") in {"readiness", "dependency", "database"}]
        metrics_probe = next((row for row in following if row["kind"] == "probe" and row.get("category") == "metrics"), None)
        values = None
        prior = previous_counter
        rates = interval_counters(prior, counter) if prior and counter else None
        if counter is not None:
            previous_counter = counter
        if rates is not None and metrics_probe and observed_health([metrics_probe]):
            rss = gauge(process, "memory_rss_bytes")
            candidate = {
                "cpu_percent": gauge(host, "cpu_percent", 100),
                "memory_percent": gauge(host, "memory_percent", 100),
                "disk_percent": gauge(host, "disk_percent", 100),
                "latency_ms": gauge(probe, "latency_ms"),
                "process_cpu_percent": gauge(process, "cpu_percent"),
                "process_memory_mb": rss / (1024 * 1024) if rss is not None else None,
                "requests_per_second": rates[0], "error_rate": rates[1],
            }
            if all(value is not None for value in candidate.values()):
                values = candidate | {"timestamp": at.isoformat()}
        healthy = bool(values and values["error_rate"] == 0 and observed_health(checks)
                       and any(row.get("category") == "readiness" for row in checks))
        supporting = [*checks, host, process, prior, counter, metrics_probe] if values else checks
        result.append(Sample(
            probe=probe, checks=checks, metrics=values, healthy_calibration=healthy,
            supporting_ids=tuple(dict.fromkeys(row["event_id"] for row in supporting if row)),
        ))
    logs = [row for row in scoped if row["kind"] == "log"]
    return Evidence(application, label, result, logs)


async def read_evidence(database, application: ApplicationDocument, now: datetime) -> Evidence | None:
    if not application.agent_id:
        return None
    rows = await database.telemetry.find({
        "application_id": application.application_id, "agent_id": application.agent_id,
        "observed_at": {"$gte": now - timedelta(minutes=25), "$lte": now},
    }).sort("observed_at", -1).limit(3000).to_list(length=3000)
    return assemble(application, list(reversed(rows)))
