import asyncio
import ipaddress
import socket
from functools import partial

import httpx
import pytest
from networkx import DiGraph
from pydantic import ValidationError

from backend.app.core.responses import ApiError
from backend.app.intelligence.contracts import ModelResult, RootCauseFinding, UnavailableIntelligence
from backend.app.monitoring import external
from backend.app.safety.permissions import RecoveryPermissions
from backend.app.schemas.applications import ManagedTarget
from healops_agent.__main__ import check, dashboard_url


@pytest.mark.anyio
async def test_external_dns_rejects_mixed_public_and_private_results(monkeypatch):
    async def mixed_dns(host, port, *, type):
        assert host == "example.com."
        return [
            (socket.AF_INET, type, 0, "", ("93.184.215.14", port)),
            (socket.AF_INET, type, 0, "", ("10.0.0.5", port)),
        ]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", mixed_dns)
    with pytest.raises(ApiError, match="public HTTP"):
        await external.resolve_external(httpx.URL("https://example.com/health"))


@pytest.mark.anyio
async def test_external_probe_pins_address_and_blocks_redirect(monkeypatch):
    requests = []

    async def resolve(_):
        return [ipaddress.ip_address("93.184.215.14")]

    def redirect(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/health"})

    monkeypatch.setattr(external, "resolve_external", resolve)
    monkeypatch.setattr(external.httpx, "AsyncClient",
                        partial(httpx.AsyncClient, transport=httpx.MockTransport(redirect)))
    result = await external.probe_external("https://example.com/health")
    assert result.status == "REDIRECT_BLOCKED"
    assert result.http_status == 302
    assert len(requests) == 1
    assert requests[0].url.host == "93.184.215.14"
    assert requests[0].headers["Host"] == "example.com"
    assert requests[0].extensions["sni_hostname"] == "example.com"


@pytest.mark.anyio
async def test_agent_checks_local_allowed_origin_without_dashboard_credentials(capsys):
    requests = []

    def reply(request):
        requests.append(request)
        return httpx.Response(200)

    target = ManagedTarget(
        application_id="1" * 32,
        health_url="http://127.0.0.1:8080/health",
        monitoring_interval_seconds=20,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply), follow_redirects=False) as client:
        await check(client, target, set(), asyncio.Semaphore(1))
        assert requests == []
        await check(client, target, {("http", "127.0.0.1", 8080)}, asyncio.Semaphore(1))
    assert len(requests) == 1 and "Authorization" not in requests[0].headers
    assert '"status": "HEALTHY"' in capsys.readouterr().out


def test_agent_rejects_insecure_remote_dashboard():
    with pytest.raises(ValueError, match="HTTPS"):
        dashboard_url("http://dashboard.example")
    assert dashboard_url("http://127.0.0.1:8000").port == 8000


def test_all_models_report_unavailable():
    intelligence = UnavailableIntelligence()
    cause = RootCauseFinding(service_id="a" * 32, evidence_ids=[])
    results = [
        intelligence.isolation_forest({}),
        intelligence.tfidf_logistic_regression("unit test"),
        intelligence.linear_regression([], 60),
        intelligence.dependency_reasoning(DiGraph(), "b" * 32),
        intelligence.adaptive_recovery(cause, RecoveryPermissions()),
        intelligence.uncertainty([]),
    ]
    for result in results:
        assert result.model_dump() == {"status": "MODEL_NOT_READY", "prediction": None, "confidence": None}
    with pytest.raises(ValidationError):
        ModelResult[bool](status="MODEL_NOT_READY", prediction=False)
