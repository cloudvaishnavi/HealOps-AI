import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from backend.app.intelligence.client import IntelligenceClient, IntelligenceRejected, IntelligenceUnavailable
from backend.app.intelligence.diagnosis import build_request, trusted_checks
from backend.app.intelligence.telemetry import assemble, interval_counters
from backend.app.schemas.applications import ApplicationDocument


def application():
    return ApplicationDocument(application_id=uuid4().hex, name="registered", base_url="http://127.0.0.1:8080",
                               monitoring_mode="MANAGED", agent_id=uuid4().hex, technology="API",
                               monitoring_interval_seconds=5, registered_at=datetime.now(UTC))


def fixture_rows(start, count, *, step=5.2, failed_at=None):
    rows = []
    for index in range(count):
        time = start + timedelta(seconds=index * step)
        def row(kind, offset, **values):
            return {"kind": kind, "service": "service-a", "event_id": uuid4().hex,
                    "observed_at": time + timedelta(seconds=offset)} | values
        rows.extend([
            row("host", 0, cpu_percent=15, memory_percent=45, disk_percent=21),
            row("process", 0.05, cpu_percent=2, memory_rss_bytes=64 * 1024**2),
            row("probe", 0.1, probe="health", category="health", latency_ms=25,
                result="UNHEALTHY" if index == failed_at else "HEALTHY", status_code=503 if index == failed_at else 200),
            row("probe", 0.12, probe="ready", category="readiness", result="HEALTHY", status_code=200),
            row("probe", 0.15, probe="metrics", category="metrics", result="HEALTHY", status_code=200),
            row("application", 0.17, values={"requests_total": index * 5, "server_errors_total": 0}),
        ])
    return rows


def test_phase_d_preserves_telemetry_units_and_measured_timestamps():
    now = datetime.now(UTC)
    rows = fixture_rows(now - timedelta(seconds=700), 102)
    evidence = assemble(application(), rows)
    sample = evidence.latest.metrics
    assert sample["process_memory_mb"] == 64
    assert sample["cpu_percent"] != sample["process_cpu_percent"]
    assert sample["requests_per_second"] == pytest.approx(5 / 5.2)
    assert sample["error_rate"] == 0
    assert len(evidence.calibration_rows()) == 101
    assert len(evidence.history()) == 24
    assert evidence.history()[-1]["timestamp"] == evidence.latest.at.isoformat()


def test_phase_d_rejects_missing_values_unmeasured_rates_and_irregular_history():
    start = datetime.now(UTC) - timedelta(seconds=400)
    rows = fixture_rows(start, 30, step=7, failed_at=26)
    rows[-5]["cpu_percent"] = None
    evidence = assemble(application(), rows)
    assert evidence.latest.metrics is None
    assert evidence.calibration_rows() == []
    assert evidence.history() == []
    previous = {"observed_at": start, "values": {"requests_total": 12, "server_errors_total": 7}}
    after = previous | {"observed_at": start + timedelta(seconds=5)}
    assert interval_counters(previous, after) is None
    after["values"] = {"requests_total": 20, "server_errors_total": 9}
    assert interval_counters(previous, after) == (1.6, 0.25)
    after["values"] = {"requests_total": 20, "server_errors_total": 18}
    assert interval_counters(previous, after) is None


def test_phase_d_verified_evidence_uses_only_fresh_registered_primary_probes():
    now = datetime.now(UTC)
    evidence = assemble(application(), fixture_rows(now - timedelta(seconds=15), 3, failed_at=2))
    key = uuid4().hex
    outbound = build_request(evidence, {"incident_id": key}, now)
    assert outbound["application_id"] == evidence.application.application_id
    assert outbound["service_id"] == evidence.service_id
    assert outbound["dependencies"] == outbound["recovery_history"] == []
    checks = outbound["service_snapshots"][evidence.service_id]["direct_checks"]
    assert len(checks) == 1 and checks[0]["verified"] is True and checks[0]["state"] == "FAILURE"
    assert trusted_checks(evidence, now + timedelta(seconds=65)) == []
    other = assemble(application(), fixture_rows(now - timedelta(seconds=13), 3))
    assert other.service_id != evidence.service_id


def response(data):
    return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))


@pytest.mark.anyio
async def test_phase_d_adapter_uses_key_and_rejects_nested_authorization_claims():
    captured = []

    def stub(request):
        captured.append(request)
        return response({
            "model_id": "healops_model_4", "status": "ROOT_CAUSE_IDENTIFIED",
            "recovery_authorized": False, "nested": {"execution_performed": True},
        })

    client = IntelligenceClient("http://127.0.0.1:8003", "test-service-key", transport=httpx.MockTransport(stub))
    try:
        with pytest.raises(IntelligenceRejected):
            await client.model(4, {})
        assert captured[0].headers["X-API-Key"] == "test-service-key"
        assert captured[0].url.path == "/v1/models/root-cause"
    finally:
        await client.close()


@pytest.mark.anyio
async def test_phase_d_outage_returns_legacy_model_not_ready_without_prediction():
    def failed(request):
        raise httpx.ConnectError("fixture unavailable")

    client = IntelligenceClient("http://127.0.0.1:8003", "test-key", transport=httpx.MockTransport(failed))
    try:
        with pytest.raises(IntelligenceUnavailable):
            await client.request("/ready")
        result = await client.result(1, {})
        assert result.model_dump() == {"status": "MODEL_NOT_READY", "prediction": None, "confidence": None}
    finally:
        await client.close()
