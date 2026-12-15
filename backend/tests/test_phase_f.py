"""Unit and API tests for Phase F operational dashboard, analytics, timeline, alert center, and report export."""

import csv
from datetime import timedelta
import io
import json
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
import pytest

from backend.app.authentication.security import utc_now
from backend.app.intelligence.client import IntelligenceClient
from backend.app.intelligence.diagnosis import Diagnosis
from backend.app.recovery.workflow import RecoveryCoordinator
from backend.app.repositories.mongo import Repository
from test_api import AGENTS, APPS, create_role, enroll, login

pytestmark = pytest.mark.anyio
PREFIX = "/api/v1"


def _telemetry_pair(*, app_id: str, agent_id: str, service: str, at, healthy: bool, proc_status: str = "running"):
    status_code = 200 if healthy else 503
    result = "HEALTHY" if healthy else "UNHEALTHY"
    probe_id = uuid4().hex
    proc_id = uuid4().hex
    return [
        {
            "_id": f"{agent_id}:{proc_id}",
            "event_id": proc_id,
            "kind": "process",
            "application_id": app_id,
            "agent_id": agent_id,
            "service": service,
            "observed_at": at - timedelta(milliseconds=50),
            "received_at": at,
            "expires_at": at + timedelta(days=30),
            "status": proc_status,
            "cpu_percent": 1.0,
            "memory_rss_bytes": 128 * 1024 * 1024,
        },
        {
            "_id": f"{agent_id}:{probe_id}",
            "event_id": probe_id,
            "kind": "probe",
            "application_id": app_id,
            "agent_id": agent_id,
            "service": service,
            "probe": "health",
            "category": "health",
            "result": result,
            "status_code": status_code,
            "latency_ms": 14.0,
            "observed_at": at,
            "received_at": at,
            "expires_at": at + timedelta(days=30),
        },
        {
            "_id": f"{agent_id}:{uuid4().hex}",
            "event_id": uuid4().hex,
            "kind": "probe",
            "application_id": app_id,
            "agent_id": agent_id,
            "service": service,
            "probe": "ready",
            "category": "readiness",
            "result": result,
            "status_code": status_code,
            "latency_ms": 10.0,
            "observed_at": at + timedelta(milliseconds=10),
            "received_at": at,
            "expires_at": at + timedelta(days=30),
        },
    ], probe_id


async def _register_managed(api, headers, agent_id: str, name: str, port: int):
    resp = await api.post(
        APPS,
        headers=headers,
        json={
            "name": name,
            "base_url": f"http://127.0.0.1:{port}",
            "health_check_path": "/health/live",
            "monitoring_mode": "MANAGED",
            "agent_id": agent_id,
            "monitoring_interval_seconds": 10,
            "technology": "FastAPI",
            "sandbox": True,
            "recovery_permissions": {"actions": ["RESTART_SERVICE", "RESTORE_CONFIGURATION"]},
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]["application_id"]


async def test_dashboard_aggregates_health_agents_calibration_predictions_and_intelligence(api, mongo_client, config):
    admin = await login(api)
    viewer = await create_role(api, admin, "viewer")

    online_agent, online_headers = await enroll(api, admin)
    offline_agent, _ = await enroll(api, admin)

    hb = await api.post(
        AGENTS + "/heartbeat",
        headers=online_headers,
        json={"agent_version": "0.3.0", "host_id": uuid4().hex, "capabilities": {}},
    )
    assert hb.status_code == 200

    app_healthy = await _register_managed(api, admin, online_agent, "Healthy App", 8201)
    app_degraded = await _register_managed(api, admin, online_agent, "Degraded App", 8202)
    app_unhealthy = await _register_managed(api, admin, online_agent, "Unhealthy App", 8203)
    app_offline = await _register_managed(api, admin, offline_agent, "Offline App", 8204)

    db = mongo_client[config.mongodb_database]
    now = utc_now()

    for idx, (aid, service, healthy) in enumerate(
        [(app_healthy, "svc-h", True), (app_degraded, "svc-d", True), (app_unhealthy, "svc-u", False)]
    ):
        rows, _ = _telemetry_pair(
            app_id=aid, agent_id=online_agent, service=service, at=now - timedelta(seconds=5), healthy=healthy
        )
        # Add minimal metrics probe + application frames so latest evidence exists cleanly
        for r in rows:
            await db.telemetry.insert_one(r)

    svc_healthy = uuid5(NAMESPACE_URL, f"healops:{app_healthy}:{online_agent}:svc-h").hex
    svc_unhealthy = uuid5(NAMESPACE_URL, f"healops:{app_unhealthy}:{online_agent}:svc-u").hex

    await db.diagnosis_state.insert_one(
        {
            "_id": svc_healthy,
            "calibration": {"status": "CALIBRATED", "healthy_samples": 100},
            "anomaly_status": "HEALTHY",
        }
    )
    await db.incidents.insert_one(
        {
            "incident_id": uuid4().hex,
            "application_id": app_degraded,
            "service_id": uuid5(NAMESPACE_URL, f"healops:{app_degraded}:{online_agent}:svc-d").hex,
            "agent_id": online_agent,
            "status": "OPEN",
            "severity_rank": 1,
            "triggers": ["MODEL_ANOMALY"],
            "analysis_status": "PROCEED_TO_POLICY_CHECK",
            "created_at": now - timedelta(minutes=2),
            "updated_at": now - timedelta(minutes=1),
        }
    )
    await db.incidents.insert_one(
        {
            "incident_id": uuid4().hex,
            "application_id": app_unhealthy,
            "service_id": svc_unhealthy,
            "agent_id": online_agent,
            "status": "OPEN",
            "severity_rank": 3,
            "triggers": ["HEALTH_FAILURE"],
            "analysis_status": "PROCEED_TO_POLICY_CHECK",
            "analysis": {
                "service_intelligence": {
                    svc_unhealthy: {
                        "3": {
                            "model_id": "healops_model_3",
                            "status": "FORECAST_GENERATED",
                            "risk_level": "HIGH",
                            "failure_probability": 0.86,
                            "expected_failures": 2.1,
                            "horizon_seconds": 300,
                            "version": "1.0.0",
                        }
                    }
                }
            },
            "analyzed_at": now - timedelta(seconds=20),
            "created_at": now - timedelta(minutes=3),
            "updated_at": now - timedelta(seconds=20),
        }
    )
    await db.incidents.insert_one(
        {
            "incident_id": uuid4().hex,
            "application_id": app_healthy,
            "service_id": svc_healthy,
            "agent_id": online_agent,
            "status": "RESOLVED",
            "severity_rank": 2,
            "triggers": ["HEALTH_FAILURE"],
            "created_at": now - timedelta(hours=1),
            "resolved_at": now - timedelta(minutes=55),
        }
    )
    await db.recovery_jobs.insert_one(
        {
            "job_id": uuid4().hex,
            "idempotency_key": f"job:{uuid4().hex}",
            "application_id": app_unhealthy,
            "service_id": svc_unhealthy,
            "incident_id": uuid4().hex,
            "agent_id": online_agent,
            "action": "RESTART_SERVICE",
            "executor": "AGENT",
            "trigger_mode": "AUTOMATIC",
            "risk_level": "LOW",
            "status": "QUEUED",
            "attempt_number": 1,
            "execution_timeout_seconds": 30,
            "requested_by": "system",
            "created_at": now,
            "updated_at": now,
            "expires_at": now + timedelta(minutes=2),
        }
    )
    await db.recovery_attempts.insert_one(
        {
            "attempt_id": uuid4().hex,
            "job_id": uuid4().hex,
            "incident_id": uuid4().hex,
            "application_id": app_healthy,
            "service_id": svc_healthy,
            "agent_id": online_agent,
            "action": "RESTART_SERVICE",
            "executor": "AGENT",
            "trigger_mode": "AUTOMATIC",
            "attempt_number": 1,
            "execution_status": "SUCCEEDED",
            "verification_status": "VERIFIED",
            "outcome": "RECOVERY_VERIFIED",
            "policy_decision": {},
            "created_at": now - timedelta(minutes=58),
            "updated_at": now - timedelta(minutes=55),
        }
    )
    await db.recovery_attempts.insert_one(
        {
            "attempt_id": uuid4().hex,
            "job_id": uuid4().hex,
            "incident_id": uuid4().hex,
            "application_id": app_unhealthy,
            "service_id": svc_unhealthy,
            "agent_id": online_agent,
            "action": "RESTART_SERVICE",
            "executor": "AGENT",
            "trigger_mode": "MANUAL",
            "attempt_number": 1,
            "execution_status": "FAILED",
            "verification_status": "MANUAL_INTERVENTION_REQUIRED",
            "outcome": "EXECUTION_FAILED",
            "policy_decision": {},
            "created_at": now - timedelta(minutes=1),
            "updated_at": now,
        }
    )

    resp = await api.get(f"{PREFIX}/dashboard", headers=viewer)
    assert resp.status_code == 200, resp.text
    dash = resp.json()["data"]

    assert dash["total_applications"] == 4
    assert dash["applications_by_health"] == {"healthy": 1, "degraded": 1, "unhealthy": 1, "offline": 1}
    assert dash["incidents"] == {"active": 2, "resolved": 1, "total": 3}
    assert dash["recovery_jobs"]["active"] == 1
    assert dash["recovery_jobs"]["queued"] == 1
    assert dash["recoveries"] == {"succeeded": 1, "failed": 1, "total": 2}
    assert dash["agents"] == {"connected": 1, "offline": 1, "total": 2}
    assert dash["intelligence"]["status"] == "UNCONFIGURED"
    assert dash["intelligence"]["loaded_components"] is None
    assert dash["calibration_readiness"]["calibrated"] == 1
    assert dash["calibration_readiness"]["required"] == 3

    preds = {item["application_id"]: item for item in dash["latest_risk_predictions"]}
    assert preds[app_unhealthy]["available"] is True
    assert preds[app_unhealthy]["prediction"]["risk_level"] == "HIGH"
    assert preds[app_unhealthy]["prediction"]["failure_probability"] == pytest.approx(0.86)
    assert preds[app_healthy]["status"] == "Not Available"
    assert preds[app_healthy]["prediction"] is None

    # Single-application filtering works and 404s when unknown
    scoped = await api.get(f"{PREFIX}/dashboard", headers=viewer, params={"application_id": app_unhealthy})
    assert scoped.status_code == 200
    assert scoped.json()["data"]["total_applications"] == 1
    assert (await api.get(f"{PREFIX}/dashboard", headers=viewer, params={"application_id": uuid4().hex})).status_code == 404


async def test_analytics_calculates_real_mttd_mttr_rates_trends_and_handles_empty(api, mongo_client, config):
    admin = await login(api)
    viewer = await create_role(api, admin, "viewer")

    empty = await api.get(f"{PREFIX}/analytics/recovery", headers=viewer)
    assert empty.status_code == 200
    empty_data = empty.json()["data"]
    assert empty_data["total_detected_incidents"] == 0
    assert empty_data["recovery_success_rate"] is None
    assert empty_data["mttd_seconds"] is None
    assert empty_data["mttr_seconds"] is None
    assert empty_data["average_recovery_duration_seconds"] is None

    agent_id, _ = await enroll(api, admin)
    app_id = await _register_managed(api, admin, agent_id, "Analytics App", 8205)
    db = mongo_client[config.mongodb_database]
    now = utc_now()
    svc_id = uuid5(NAMESPACE_URL, f"healops:{app_id}:{agent_id}:svc").hex

    onset_1 = now - timedelta(minutes=12, seconds=30)
    detect_1 = now - timedelta(minutes=12)  # 30s MTTD
    resolve_1 = now - timedelta(minutes=9)  # 180s MTTR

    onset_probe = uuid4().hex
    await db.telemetry.insert_one(
        {
            "_id": f"{agent_id}:{onset_probe}",
            "event_id": onset_probe,
            "kind": "probe",
            "application_id": app_id,
            "agent_id": agent_id,
            "service": "svc",
            "result": "UNHEALTHY",
            "status_code": 503,
            "observed_at": onset_1,
            "received_at": onset_1,
            "expires_at": now + timedelta(days=30),
        }
    )

    inc1 = uuid4().hex
    inc2 = uuid4().hex
    await db.incidents.insert_one(
        {
            "incident_id": inc1,
            "application_id": app_id,
            "service_id": svc_id,
            "agent_id": agent_id,
            "status": "RESOLVED",
            "severity_rank": 2,
            "triggers": ["HEALTH_FAILURE"],
            "latest_evidence_ids": [onset_probe],
            "analysis_status": "PROCEED_TO_POLICY_CHECK",
            "created_at": detect_1,
            "resolved_at": resolve_1,
        }
    )
    await db.incidents.insert_one(
        {
            "incident_id": inc2,
            "application_id": app_id,
            "service_id": svc_id,
            "agent_id": agent_id,
            "status": "OPEN",
            "severity_rank": 1,
            "triggers": ["HEALTH_FAILURE"],
            "analysis_status": "ABSTAIN",
            "created_at": now - timedelta(minutes=4),
        }
    )

    await db.recovery_attempts.insert_one(
        {
            "attempt_id": uuid4().hex,
            "job_id": uuid4().hex,
            "incident_id": inc1,
            "application_id": app_id,
            "service_id": svc_id,
            "agent_id": agent_id,
            "action": "RESTART_SERVICE",
            "executor": "AGENT",
            "trigger_mode": "AUTOMATIC",
            "attempt_number": 1,
            "execution_status": "SUCCEEDED",
            "verification_status": "VERIFIED",
            "outcome": "RECOVERY_VERIFIED",
            "duration_seconds": 4.0,
            "policy_decision": {},
            "created_at": detect_1 + timedelta(seconds=5),
            "updated_at": resolve_1,
        }
    )
    await db.recovery_attempts.insert_one(
        {
            "attempt_id": uuid4().hex,
            "job_id": uuid4().hex,
            "incident_id": inc2,
            "application_id": app_id,
            "service_id": svc_id,
            "agent_id": agent_id,
            "action": "RETRY_WITH_BACKOFF",
            "executor": "AGENT",
            "trigger_mode": "MANUAL",
            "attempt_number": 1,
            "execution_status": "FAILED",
            "verification_status": "MANUAL_INTERVENTION_REQUIRED",
            "outcome": "EXECUTION_FAILED",
            "duration_seconds": 8.0,
            "policy_decision": {},
            "created_at": now - timedelta(minutes=3),
            "updated_at": now - timedelta(minutes=2),
        }
    )

    res = await api.get(f"{PREFIX}/analytics/recovery", headers=viewer, params={"application_id": app_id, "days": 7})
    assert res.status_code == 200, res.text
    a = res.json()["data"]

    assert a["total_detected_incidents"] == 2
    assert a["open_incidents"] == 1
    assert a["resolved_incidents"] == 1
    assert a["automatic_recovery_count"] == 1
    assert a["manual_recovery_count"] == 1
    assert a["recovery_success_count"] == 1
    assert a["recovery_failure_count"] == 1
    assert a["recovery_success_rate"] == pytest.approx(0.5)
    assert a["mttd_seconds"] == pytest.approx(30.0)
    assert a["mttd_sample_count"] == 1
    assert a["mttr_seconds"] == pytest.approx(180.0)
    assert a["mttr_sample_count"] == 1
    assert a["average_recovery_duration_seconds"] == pytest.approx(6.0)
    assert a["duration_sample_count"] == 2
    assert a["abstention_count"] == 1
    assert len(a["incident_trends"]) >= 1
    assert {row["action"] for row in a["recovery_action_distribution"]} == {"RESTART_SERVICE", "RETRY_WITH_BACKOFF"}
    assert "downtime_saved" not in a and "cost_saved" not in a


async def test_incident_timeline_chronological_end_to_end_lifecycle(api, mongo_client, config):
    admin = await login(api)
    operator = await create_role(api, admin, "operator")
    viewer = await create_role(api, admin, "viewer")
    agent_id, _ = await enroll(api, admin)
    app_id = await _register_managed(api, admin, agent_id, "Timeline App", 8206)

    db = mongo_client[config.mongodb_database]
    now = utc_now()
    svc_id = uuid5(NAMESPACE_URL, f"healops:{app_id}:{agent_id}:svc").hex
    incident_id = uuid4().hex
    job_id = uuid4().hex
    attempt_id = uuid4().hex
    approval_id = uuid4().hex
    verif_id = uuid4().hex

    probe_rows, probe_id = _telemetry_pair(
        app_id=app_id, agent_id=agent_id, service="svc", at=now - timedelta(minutes=5), healthy=False
    )
    for row in probe_rows:
        await db.telemetry.insert_one(row)

    await db.incidents.insert_one(
        {
            "incident_id": incident_id,
            "application_id": app_id,
            "service_id": svc_id,
            "agent_id": agent_id,
            "status": "RESOLVED",
            "severity_rank": 2,
            "triggers": ["HEALTH_FAILURE"],
            "latest_evidence_ids": [probe_id],
            "analysis_status": "PROCEED_TO_POLICY_CHECK",
            "analysis": {
                "mode": "FULL",
                "failure_category": "API_FAILURE",
                "root_cause_analysis": {"model_id": "healops_model_4", "status": "ROOT_CAUSE_IDENTIFIED"},
                "recovery_recommendation": {"model_id": "healops_model_5", "status": "RECOVERY_RECOMMENDED", "recommended_action": "RESTART_SERVICE"},
                "uncertainty_assessment": {"model_id": "healops_model_6", "status": "PROCEED_TO_POLICY_CHECK"},
            },
            "analyzed_at": now - timedelta(minutes=4, seconds=50),
            "created_at": now - timedelta(minutes=4, seconds=55),
            "resolved_at": now - timedelta(minutes=1),
            "resolved_by_attempt_id": attempt_id,
            "resolved_by_verification_id": verif_id,
        }
    )

    from backend.app.repositories.recovery import RecoveryStore

    store = RecoveryStore(db)
    await store.record_audit(
        occurred_at=now - timedelta(minutes=4, seconds=40),
        event_type="POLICY_APPROVAL_REQUIRED",
        actor_type="SYSTEM",
        actor_id="recovery-policy",
        application_id=app_id,
        incident_id=incident_id,
        job_id=job_id,
        attempt_id=attempt_id,
        action="RESTART_SERVICE",
        outcome="APPROVAL_REQUIRED",
        reason="Sensitive recovery requires operator sign-off",
    )
    await store.record_audit(
        occurred_at=now - timedelta(minutes=4, seconds=20),
        event_type="APPROVAL_GRANTED",
        actor_type="USER",
        actor_id="operator-id",
        application_id=app_id,
        incident_id=incident_id,
        job_id=job_id,
        attempt_id=attempt_id,
        approval_id=approval_id,
        action="RESTART_SERVICE",
        outcome="APPROVED",
        reason="Approved by on-call operator",
    )
    await store.record_audit(
        occurred_at=now - timedelta(minutes=3, seconds=50),
        event_type="JOB_COMPLETED",
        actor_type="AGENT",
        actor_id=agent_id,
        application_id=app_id,
        incident_id=incident_id,
        job_id=job_id,
        attempt_id=attempt_id,
        action="RESTART_SERVICE",
        outcome="ACTION_EXECUTION_SUCCEEDED",
        reason="Process restarted successfully",
    )
    await db.recovery_verifications.insert_one(
        {
            "verification_id": verif_id,
            "attempt_id": attempt_id,
            "job_id": job_id,
            "incident_id": incident_id,
            "application_id": app_id,
            "service_id": svc_id,
            "status": "VERIFIED",
            "required_consecutive_healthy": 3,
            "observed_consecutive_healthy": 3,
            "observed_after": now - timedelta(minutes=3, seconds=45),
            "timeout_at": now - timedelta(minutes=2),
            "started_at": now - timedelta(minutes=3, seconds=45),
            "updated_at": now - timedelta(minutes=1, seconds=5),
            "verified_at": now - timedelta(minutes=1, seconds=5),
        }
    )

    resp = await api.get(f"{PREFIX}/incidents/{incident_id}/timeline", headers=viewer)
    assert resp.status_code == 200, resp.text
    tl = resp.json()["data"]
    stages = [item["stage"] for item in tl["events"]]
    timestamps = [item["timestamp"] for item in tl["events"]]

    assert timestamps == sorted(timestamps)
    for expected in (
        "MONITORING_EVIDENCE",
        "INCIDENT_DETECTED",
        "INTELLIGENCE_ANALYSIS",
        "ROOT_CAUSE_DIAGNOSIS",
        "RECOVERY_RECOMMENDATION",
        "POLICY_DECISION",
        "HUMAN_APPROVAL",
        "AGENT_EXECUTION",
        "RECOVERY_VERIFICATION",
        "INCIDENT_RESOLVED",
    ):
        assert expected in stages

    assert (await api.get(f"{PREFIX}/incidents/{uuid4().hex}/timeline", headers=operator)).status_code == 404


async def test_alert_center_emits_deduplicates_marks_read_and_enforces_rbac(api, mongo_client, config):
    admin = await login(api)
    operator = await create_role(api, admin, "operator")
    viewer = await create_role(api, admin, "viewer")

    agent_id, agent_headers = await enroll(api, admin)
    # Force an old heartbeat -> offline agent alert
    db = mongo_client[config.mongodb_database]
    app_id = await _register_managed(api, admin, agent_id, "Alert App", 8207)
    now = utc_now()
    await db.agents.update_one(
        {"agent_id": agent_id},
        {
            "$set": {
                "last_heartbeat_at": now - timedelta(minutes=5),
                "metadata": {"agent_version": "0.3.0", "host_id": uuid4().hex, "capabilities": {app_id: ["RESTART_SERVICE"]}},
            }
        },
    )

    # Enable policy with approval required for RESTART_SERVICE
    await api.put(
        f"{PREFIX}/recovery/policies/{app_id}",
        headers=admin,
        json={
            "enabled": True,
            "auto_recovery_enabled": True,
            "allowed_actions": ["RESTART_SERVICE"],
            "approval_required_actions": ["RESTART_SERVICE"],
            "require_approval_for_risk_levels": [],
            "max_attempts_per_incident": 3,
            "max_attempts_per_hour": 5,
            "cooldown_seconds": 10,
            "job_ttl_seconds": 120,
            "execution_timeout_seconds": 30,
            "verification_timeout_seconds": 60,
            "verification_consecutive_healthy": 2,
        },
    )

    # Run Diagnosis with an IntelligenceUnavailable stub -> triggers APPLICATION_FAILURE + INTELLIGENCE_UNAVAILABLE
    repo = Repository(db)
    svc = "alert-svc"
    from backend.app.intelligence.telemetry import assemble

    fail_rows = []
    for idx in range(3):
        rows, _ = _telemetry_pair(
            app_id=app_id, agent_id=agent_id, service=svc, at=now - timedelta(seconds=15 - idx * 5), healthy=False
        )
        for row in rows:
            await db.telemetry.insert_one(row)
        fail_rows.extend(rows)

    def offline_stub(_):
        raise httpx.ConnectError("down")

    down_client = IntelligenceClient("http://127.0.0.1:8003", "key", transport=httpx.MockTransport(offline_stub))
    app_doc = await repo.application(app_id)
    evidence = assemble(app_doc, fail_rows)
    await Diagnosis(repo, down_client, config).assess(evidence, now)
    # Second assess with same outage must NOT duplicate INTELLIGENCE_UNAVAILABLE or APPLICATION_FAILURE
    await Diagnosis(repo, down_client, config).assess(evidence, now)

    # Trigger offline sync + high risk forecast + approval required + recovery started/failed/succeeded alerts
    coord = RecoveryCoordinator(repo, config)
    await coord.tick(now)
    await coord.tick(now + timedelta(seconds=1))

    # Bring agent online & simulate incident recovery lifecycle alerts
    await api.post(
        AGENTS + "/heartbeat",
        headers=agent_headers,
        json={"agent_version": "0.3.0", "host_id": uuid4().hex, "capabilities": {app_id: ["RESTART_SERVICE"]}},
    )
    inc = await db.incidents.find_one({"application_id": app_id})
    await db.incidents.update_one(
        {"incident_id": inc["incident_id"]},
        {
            "$set": {
                "analysis_status": "PROCEED_TO_POLICY_CHECK",
                "analysis": {
                    "failure_category": "API_FAILURE",
                    "recommended_action": "RESTART_SERVICE",
                    "recovery_authorized": False,
                    "execution_performed": False,
                    "service_intelligence": {inc["service_id"]: {"3": {"risk_level": "HIGH", "failure_probability": 0.91}}},
                },
            }
        },
    )
    await coord.alerts.raise_high_risk_prediction(
        incident_id=inc["incident_id"], application_id=app_id, agent_id=agent_id,
        risk_summary={"risk_level": "HIGH", "failure_probability": 0.91}, now=now,
    )
    await coord.evaluate_incident_recovery(await db.incidents.find_one({"incident_id": inc["incident_id"]}), evidence, utc_now())
    approval = await db.approvals.find_one({"incident_id": inc["incident_id"]})
    await api.post(
        f"{PREFIX}/recovery/approvals/{approval['approval_id']}/approve",
        headers=operator,
        json={"reason": "Approved for alert verification"},
    )
    # Dispatch + agent fail + another attempt verified
    poll = await api.get(f"{PREFIX}/agents/recovery/jobs", headers=agent_headers)
    job_id = poll.json()["data"]["jobs"][0]["job_id"]
    ack_1 = await api.post(
        f"{PREFIX}/agents/recovery/jobs/{job_id}/ack",
        headers=agent_headers,
        json={"agent_version": "0.3.0", "observed_at": utc_now().isoformat()},
    )
    assert ack_1.status_code == 200
    res_1 = await api.post(
        f"{PREFIX}/agents/recovery/jobs/{job_id}/result",
        headers=agent_headers,
        json={
            "status": "FAILED",
            "observed_at": utc_now().isoformat(),
            "message": "Simulated failure",
            "error_code": "SIMULATED",
            "duration_seconds": 1.2,
        },
    )
    assert res_1.status_code == 200

    # Clear intelligence outage and verify summary + deduped list
    alerts_resp = await api.get(f"{PREFIX}/alerts", headers=viewer)
    assert alerts_resp.status_code == 200
    alert_items = alerts_resp.json()["data"]
    types = [item["alert_type"] for item in alert_items]
    for required_type in (
        "AGENT_OFFLINE",
        "APPLICATION_FAILURE",
        "INTELLIGENCE_UNAVAILABLE",
        "HIGH_RISK_PREDICTION",
        "HUMAN_APPROVAL_REQUIRED",
        "RECOVERY_STARTED",
        "RECOVERY_FAILED",
    ):
        assert types.count(required_type) == 1, f"Expected exactly 1 {required_type}, got {types}"

    # Viewer cannot mutate alert read state; operator can
    first_id = alert_items[0]["alert_id"]
    assert (await api.post(f"{PREFIX}/alerts/{first_id}/read", headers=viewer)).status_code == 403
    mark_one = await api.post(f"{PREFIX}/alerts/{first_id}/read", headers=operator)
    assert mark_one.status_code == 200 and mark_one.json()["data"]["read"] is True

    summary_before = (await api.get(f"{PREFIX}/alerts/summary", headers=viewer)).json()["data"]
    assert summary_before["unread"] == summary_before["total"] - 1

    assert (await api.post(f"{PREFIX}/alerts/read-all", headers=viewer)).status_code == 403
    mark_all = await api.post(f"{PREFIX}/alerts/read-all", headers=operator)
    assert mark_all.status_code == 200
    summary_after = (await api.get(f"{PREFIX}/alerts/summary", headers=viewer)).json()["data"]
    assert summary_after["unread"] == 0

    # Complete a second attempt via manual recovery + fresh healthy verification -> RECOVERY_SUCCEEDED alert
    await db.recovery_attempts.update_one(
        {"job_id": job_id},
        {"$set": {"finished_at": utc_now() - timedelta(seconds=30), "created_at": utc_now() - timedelta(seconds=30)}},
    )
    await db.incidents.update_one({"incident_id": inc["incident_id"]}, {"$set": {"status": "OPEN"}})
    manual = await api.post(
        f"{PREFIX}/recovery/manual",
        headers=operator,
        json={"incident_id": inc["incident_id"], "action": "RESTART_SERVICE", "reason": "Retry after transient failure"},
    )
    assert manual.status_code == 201, manual.text
    manual_data = manual.json()["data"]
    if "approval" in manual_data:
        approval_2 = manual_data["approval"]["approval_id"]
        assert (await api.post(f"{PREFIX}/recovery/approvals/{approval_2}/approve", headers=operator, json={"reason": "Approved retry"})).status_code == 200
    poll_2 = await api.get(f"{PREFIX}/agents/recovery/jobs", headers=agent_headers)
    job_2 = poll_2.json()["data"]["jobs"][0]["job_id"]
    ack_2 = await api.post(
        f"{PREFIX}/agents/recovery/jobs/{job_2}/ack",
        headers=agent_headers,
        json={"agent_version": "0.3.0", "observed_at": utc_now().isoformat()},
    )
    assert ack_2.status_code == 200
    res_2 = await api.post(
        f"{PREFIX}/agents/recovery/jobs/{job_2}/result",
        headers=agent_headers,
        json={
            "status": "SUCCEEDED",
            "observed_at": utc_now().isoformat(),
            "message": "Restarted successfully",
            "duration_seconds": 1.0,
        },
    )
    assert res_2.status_code == 200
    after_ok = utc_now()
    for idx in range(2):
        h_rows, _ = _telemetry_pair(
            app_id=app_id, agent_id=agent_id, service=svc, at=after_ok + timedelta(seconds=2 + idx * 2), healthy=True
        )
        for row in h_rows:
            await db.telemetry.insert_one(row)
    await coord.tick(after_ok + timedelta(seconds=6))
    final_types = [item["alert_type"] for item in (await api.get(f"{PREFIX}/alerts", headers=viewer)).json()["data"]]
    assert final_types.count("RECOVERY_SUCCEEDED") == 1


async def test_export_reports_json_csv_sanitizes_formula_and_strips_secrets(api, mongo_client, config):
    admin = await login(api)
    viewer = await create_role(api, admin, "viewer")
    agent_id, _ = await enroll(api, admin)
    app_id = await _register_managed(api, admin, agent_id, "=cmd|'/C calc'!A0", 8208)

    db = mongo_client[config.mongodb_database]
    now = utc_now()
    await db.incidents.insert_one(
        {
            "incident_id": uuid4().hex,
            "application_id": app_id,
            "service_id": uuid4().hex,
            "agent_id": agent_id,
            "status": "OPEN",
            "severity_rank": 2,
            "triggers": ["HEALTH_FAILURE"],
            "analysis_status": "ABSTAIN",
            "created_at": now,
        }
    )

    for report_type in ("application_health", "incidents", "recovery_history", "recovery_analytics"):
        j_resp = await api.get(
            f"{PREFIX}/reports/export", headers=viewer, params={"report_type": report_type, "format": "json"}
        )
        assert j_resp.status_code == 200
        raw_text = json.dumps(j_resp.json())
        for secret_marker in ("credential_digest", "enrollment_digest", "password_hash", "jwt_secret", "mongodb_uri", "test-signing-key"):
            assert secret_marker not in raw_text

        c_resp = await api.get(
            f"{PREFIX}/reports/export", headers=viewer, params={"report_type": report_type, "format": "csv"}
        )
        assert c_resp.status_code == 200
        assert "text/csv" in c_resp.headers["content-type"]
        assert f'filename="healops-{report_type}.csv"' in c_resp.headers["content-disposition"]
        parsed_rows = list(csv.DictReader(io.StringIO(c_resp.text)))
        if report_type == "application_health":
            assert parsed_rows[0]["name"].startswith("'=")
