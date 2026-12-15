"""Live Phase D evaluation using the capture run and a real failing demo probe."""

import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import httpx
import pytest

from backend.app.authentication.security import new_user, utc_now
from backend.app.intelligence.client import IntelligenceClient
from backend.app.intelligence.diagnosis import Diagnosis
from backend.app.intelligence.telemetry import read_evidence
from backend.app.main import create_app
from backend.app.repositories.mongo import Repository
from backend.app.schemas.identity import Role
from healops_agent.collect import ApplicationSampler, HostSampler
from healops_agent.config import Application, ProcessTarget, TargetProbe, endpoint
from healops_agent.protocol import TelemetryBatch
from test_atlas import atlas_settings, require_status, verify_database_scope

pytestmark = [
    pytest.mark.integration,
    pytest.mark.anyio,
    pytest.mark.skipif(os.getenv("HEALOPS_PHASE_D_LIVE") != "1", reason="Requires the running Phase D capture and service"),
]
ACTIVE = Path(".agent-state/phase-d-active.json")
DEMOS = Path(".agent-state/phase-d-demos.json")


async def test_live_calibration_forecasting_diagnosis_and_service_outage(atlas_settings):
    primary, isolated = atlas_settings
    assert isolated.mongodb_database == "healops_test"
    assert primary.intelligence_url and primary.intelligence_api_key
    config = isolated.model_copy(update={
        "intelligence_url": primary.intelligence_url, "intelligence_api_key": primary.intelligence_api_key,
        "diagnosis_enabled": False,
    })
    active = json.loads(ACTIVE.read_text(encoding="utf-8"))
    demos = json.loads(DEMOS.read_text(encoding="utf-8"))
    app = create_app(config)
    password = token_urlsafe(32)
    marker = "phase-d-check-" + uuid4().hex
    user_id = uuid4().hex
    failed_id = agent_id = None
    healthy_service_ids = []
    async with app.router.lifespan_context(app):
        mongo = app.state.mongo
        assert mongo.initialized
        await verify_database_scope(mongo, isolated.mongodb_database, primary.mongodb_database)
        db = mongo.healops
        repo = Repository(db)
        configured_client = app.state.intelligence
        try:
            await repo.add_user(await new_user(marker, password, Role.ADMIN, user_id=user_id))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as api:
                login = await api.post("/api/v1/auth/token", json={"username": marker, "password": password})
                require_status(login, 200, "Diagnosis test login")
                admin = {"Authorization": "Bearer " + login.json()["data"]["access_token"]}
                ready = await api.get("/api/v1/intelligence/ready", headers=admin)
                assert ready.json()["data"] == {"status": "READY", "loaded_components": 6}
                evidence_by_app = {}
                for service, app_id in active["applications"].items():
                    application = await repo.application(app_id)
                    evidence = await read_evidence(db, application, utc_now())
                    assert evidence and evidence.fresh(utc_now()) and len(evidence.calibration_rows()) >= 100
                    evidence_by_app[service] = evidence
                assert len({row.service_id for row in evidence_by_app.values()}) == 2
                for service, evidence in evidence_by_app.items():
                    path = f"/api/v1/intelligence/{evidence.application.application_id}"
                    prior = (await api.get(path + "/status", headers=admin)).json()["data"]
                    assert prior["service_id"] == evidence.service_id
                    if prior["calibration"]["status"] == "CALIBRATED":
                        assert prior["calibration"]["healthy_samples"] == 100
                    else:
                        assert prior["calibration"]["status"] == "CALIBRATION_REQUIRED"
                        result = await api.post(path + "/calibrate", headers=admin)
                        require_status(result, 200, "Calibration request")
                        assert result.json()["data"]["status"] == "CALIBRATED"
                        assert result.json()["data"]["healthy_samples"] == 100
                    healthy_service_ids.append(evidence.service_id)
                    current = await read_evidence(db, evidence.application, utc_now())
                    assert current and current.latest.metrics
                    anomaly = await configured_client.model(1, {
                        "application_id": evidence.application.application_id,
                        "service_id": evidence.service_id, "metrics": current.latest.metrics,
                    })
                    assert anomaly["status"] in {"HEALTHY", "WARNING", "ANOMALY"}
                    assert anomaly["version"] == "4.0.0" and "ml_score" in anomaly
                    rows = current.history()
                    if not rows:
                        # Real clock jitter can invalidate the latest sequence. Wait for a fresh usable window.
                        async with asyncio.timeout(45):
                            while not rows:
                                await asyncio.sleep(3)
                                current = await read_evidence(db, evidence.application, utc_now())
                                rows = current.history()
                    forecast = await configured_client.model(3, {"history": rows})
                    assert forecast["status"] == "FORECAST_GENERATED"
                    print(json.dumps({"service": service, "healthy_calibration_samples": 100,
                                      "forecast_samples": len(rows), "anomaly": anomaly["status"],
                                      "forecast": forecast["status"], "forecast_version": forecast["version"]}))

                # Fixture probes the existing classifiers/recommendation contracts, not the calibration endpoint.
                classified = await configured_client.model(2, {"message": "ERROR database connection refused"})
                assert classified["version"] == "4.0.0"
                print(json.dumps({"fixture": "log", "model_status": classified["status"], "version": classified["version"]}))
                service_id = uuid4().hex
                recommendation = await configured_client.model(5, {"context": {
                    "application_id": active["applications"]["hospital"], "service_id": service_id,
                    "failure_category": "TIMEOUT", "registered_service": True, "emergency_stop": False,
                    "allowed_actions": ["RETRY_WITH_BACKOFF"], "available_actions": ["RETRY_WITH_BACKOFF"],
                    "approved_actions": [], "verified_backup": False,
                    "attempts": 0, "seconds_since_last_attempt": 0, "diagnosis_status": "ROOT_CAUSE_IDENTIFIED",
                }, "history": []})
                assert recommendation["status"] == "RECOVERY_RECOMMENDED"
                assert recommendation["recommended_action"] == "RETRY_WITH_BACKOFF"
                assert recommendation["recovery_authorized"] is False
                print(json.dumps({"fixture": "recovery", "status": recommendation["status"],
                                  "recommendation": recommendation["recommended_action"]}))

                issued = await api.post("/api/v1/agents/enrollment-tokens", headers=admin, json={"name": marker})
                require_status(issued, 201, "Fixture enrollment issuance")
                agent_id = issued.json()["data"]["agent_id"]
                token = await api.post("/api/v1/agents/enroll",
                                       json={"enrollment_token": issued.json()["data"]["enrollment_token"]})
                require_status(token, 201, "Fixture agent enrollment")
                agent_headers = {"Authorization": "Bearer " + token.json()["data"]["access_token"]}
                target = demos["hospital"]
                base = target["base_url"]
                # A real HTTP probe to a missing route provides controlled failure without changing any app.
                missing = "/phase-d-absent-health"
                registered = await api.post("/api/v1/applications", headers=admin, json={
                    "name": marker, "base_url": base, "health_check_path": missing, "technology": "FastAPI",
                    "monitoring_mode": "MANAGED", "agent_id": agent_id, "monitoring_interval_seconds": 5,
                    "sandbox": True,
                })
                require_status(registered, 201, "Failure probe registration")
                failed_id = registered.json()["data"]["application_id"]
                application = await repo.application(failed_id)
                target_config = Application.model_validate({
                    "application_id": failed_id, "service": "hospital", "health_url": base + missing,
                    "process": ProcessTarget(pid=target["pid"], executable=target["executable"],
                                             required_arguments=target["arguments"]),
                    "probes": [TargetProbe(name="ready", category="readiness", url=base + "/health/ready")],
                    "metrics": {"url": base + "/metrics", "keys": ["requests_total", "server_errors_total"]},
                })
                host = HostSampler(Path(Path.home().anchor))
                sampler = ApplicationSampler()
                async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as local:
                    for index in range(3):
                        observed = await sampler.sample(target_config, host.sample(), local, True)
                        assert any(item.kind == "probe" and item.category == "health" and item.status_code == 404
                                   for item in observed)
                        batch = TelemetryBatch(application_id=failed_id, events=observed)
                        sent = await api.post("/api/v1/agents/telemetry", headers=agent_headers,
                                              json=batch.model_dump(mode="json"))
                        require_status(sent, 200, "Live failed-probe persistence")
                        if index != 2:
                            await asyncio.sleep(5)

                current = utc_now()
                evidence = await read_evidence(db, application, current)
                assert evidence and evidence.latest.metrics and len(evidence.streak(healthy=False)) == 3
                assert evidence.calibration_rows() == []
                assert not evidence.history()
                blocked = await api.post(f"/api/v1/intelligence/{failed_id}/calibrate", headers=admin)
                assert blocked.json()["data"]["status"] == "INSUFFICIENT_DATA"
                failed_status = (await api.get(f"/api/v1/intelligence/{failed_id}/status", headers=admin)).json()["data"]
                assert failed_status["forecast"] == "INSUFFICIENT_DATA"
                assert failed_status["calibration"]["status"] == "CALIBRATION_REQUIRED"
                engine = Diagnosis(repo, configured_client)
                incident_id = await engine.assess(evidence, current)
                assert incident_id and await engine.assess(evidence, current) is None
                assert await db.incidents.count_documents({"application_id": failed_id}) == 1
                detail = await api.get(f"/api/v1/incidents/{incident_id}", headers=admin)
                require_status(detail, 200, "Incident detail")
                record = detail.json()["data"]
                assert record["status"] == "OPEN" and record["severity"] == "HIGH"
                assert record["analysis"] and record["analysis"]["execution_performed"] is False
                assert record["analysis"]["root_cause_analysis"]["model_id"] == "healops_model_4"
                assert record["analysis"]["recovery_recommendation"]["model_id"] == "healops_model_5"
                assert record["analysis"]["uncertainty_assessment"]["model_id"] == "healops_model_6"
                assert record["analysis_status"] == "ABSTAIN"
                listed = await api.get("/api/v1/incidents", headers=admin, params={"application_id": failed_id})
                assert [item["incident_id"] for item in listed.json()["data"]] == [incident_id]
                assert (await api.get("/api/v1/incidents")).status_code == 401
                print(json.dumps({"fixture": "real 404 probe episode", "status": record["analysis_status"],
                                  "root_cause": record["analysis"]["root_cause_analysis"]["status"],
                                  "recovery": record["analysis"]["recovery_recommendation"]["status"],
                                  "forecast": record["analysis"]["service_intelligence"][evidence.service_id]["3"]["status"]}))

                def disconnected(_):
                    raise httpx.ConnectError("controlled transport failure")

                outage = IntelligenceClient(primary.intelligence_url, "fixture-key", transport=httpx.MockTransport(disconnected))
                app.state.intelligence = outage
                try:
                    unavailable = await api.get("/api/v1/intelligence/ready", headers=admin)
                    assert unavailable.json()["data"]["status"] == "UNAVAILABLE"
                    assert (await api.get("/health/ready")).status_code == 200
                finally:
                    app.state.intelligence = configured_client
                    await outage.close()
        finally:
            if failed_id:
                evidence = await read_evidence(db, await repo.application(failed_id), utc_now())
                if evidence:
                    await db.diagnosis_state.delete_one({"_id": evidence.service_id})
                await db.incidents.delete_many({"application_id": failed_id})
                await db.telemetry.delete_many({"application_id": failed_id, "agent_id": agent_id})
                await db.applications.delete_one({"application_id": failed_id})
            if agent_id:
                await db.agents.delete_one({"agent_id": agent_id})
            await db.users.delete_one({"user_id": user_id})
