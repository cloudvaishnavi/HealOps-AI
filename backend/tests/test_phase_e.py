"""Unit and API tests for Phase E safe automatic self-healing engine."""

import asyncio
from datetime import timedelta
from pathlib import Path
import sys
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
import pytest

from backend.app.authentication.security import utc_now
from backend.app.core.config import Settings
from backend.app.intelligence.diagnosis import Diagnosis
from backend.app.main import create_app
from backend.app.recovery.policy import evaluate_recovery_policy
from backend.app.recovery.registry import validate_action
from backend.app.recovery.workflow import RecoveryCoordinator
from backend.app.repositories.mongo import Repository
from backend.app.repositories.recovery import RecoveryStore
from backend.app.safety.permissions import RecoveryAction
from backend.app.schemas.recovery import RecoveryPolicyConfig
from healops_agent.config import AgentConfig, Application, ProcessTarget, RecoveryConfig, RestartDefinition, RetryDefinition
from healops_agent.protocol import AgentMetadata, AgentRecoveryJob
from healops_agent.recovery import process_recovery_job
from healops_agent.state import Spool
from test_api import AGENTS, APPS, create_role, enroll, login

pytestmark = pytest.mark.anyio
PREFIX = "/api/v1"
RECOVERY = PREFIX + "/recovery"


def _proceed_analysis(action="RESTART_SERVICE"):
    return {
        "application_id": "a" * 32,
        "incident_id": "b" * 32,
        "symptom_service": "c" * 32,
        "root_service": "c" * 32,
        "failure_category": "API_FAILURE",
        "status": "PROCEED_TO_POLICY_CHECK",
        "recommended_action": action,
        "recovery_authorized": False,
        "execution_performed": False,
    }


async def _setup_managed_incident(api, mongo_client, config, *, analysis_status="PROCEED_TO_POLICY_CHECK",
                                  analysis=None, actions=("RESTART_SERVICE",), agent_caps=None,
                                  policy_overrides=None, roles=None):
    if roles is None:
        admin = await login(api)
        operator = await create_role(api, admin, "operator")
        viewer = await create_role(api, admin, "viewer")
    else:
        admin, operator, viewer = roles
    agent_id, agent_headers = await enroll(api, admin)
    meta = AgentMetadata(
        agent_version="0.3.0",
        host_id=uuid4().hex,
        capabilities={},
    )
    app_resp = await api.post(APPS, headers=admin, json={
        "name": "Managed Demo",
        "base_url": "http://127.0.0.1:8101",
        "health_check_path": "/health/live",
        "monitoring_mode": "MANAGED",
        "agent_id": agent_id,
        "monitoring_interval_seconds": 5,
        "technology": "FastAPI",
        "sandbox": True,
        "recovery_permissions": {"actions": list(actions)},
    })
    assert app_resp.status_code == 201, app_resp.text
    app_id = app_resp.json()["data"]["application_id"]
    caps = {app_id: list(actions)} if agent_caps is None else agent_caps
    hb = await api.post(
        AGENTS + "/heartbeat",
        headers=agent_headers,
        json=AgentMetadata(agent_version="0.3.0", host_id=meta.host_id, capabilities=caps).model_dump(),
    )
    assert hb.status_code == 200

    policy_body = {
        "enabled": True,
        "auto_recovery_enabled": True,
        "allowed_actions": list(actions),
        "approval_required_actions": [],
        "require_approval_for_risk_levels": [],
        "max_attempts_per_incident": 3,
        "max_attempts_per_hour": 5,
        "cooldown_seconds": 30,
        "job_ttl_seconds": 120,
        "execution_timeout_seconds": 30,
        "verification_timeout_seconds": 60,
        "verification_consecutive_healthy": 3,
    }
    if policy_overrides:
        policy_body.update(policy_overrides)
    pol_resp = await api.put(f"{RECOVERY}/policies/{app_id}", headers=admin, json=policy_body)
    assert pol_resp.status_code == 200, pol_resp.text

    db = mongo_client[config.mongodb_database]
    now = utc_now()
    incident_id = uuid4().hex
    service_id = uuid5(NAMESPACE_URL, f"healops:{app_id}:{agent_id}:demo").hex
    await db.incidents.insert_one({
        "incident_id": incident_id,
        "application_id": app_id,
        "service_id": service_id,
        "agent_id": agent_id,
        "status": "OPEN",
        "severity_rank": 2,
        "triggers": ["HEALTH_FAILURE"],
        "analysis_status": analysis_status,
        "analysis": analysis if analysis is not None else (_proceed_analysis() if analysis_status == "PROCEED_TO_POLICY_CHECK" else {}),
        "analysis_event_id": uuid4().hex,
        "created_at": now,
        "updated_at": now,
        "last_observed_at": now,
        "recovery_authorized": False,
        "execution_performed": False,
    })
    return {
        "admin": admin,
        "operator": operator,
        "viewer": viewer,
        "agent_id": agent_id,
        "agent_headers": agent_headers,
        "app_id": app_id,
        "service_id": service_id,
        "incident_id": incident_id,
        "db": db,
    }


def _seed_telemetry_frame(db, *, app_id: str, agent_id: str, service: str, at, healthy: bool, proc_status: str = "running"):
    status_code = 200 if healthy else 503
    result = "HEALTHY" if healthy else "UNHEALTHY"
    return [
        {
            "_id": f"{agent_id}:{uuid4().hex}",
            "event_id": uuid4().hex,
            "kind": "process",
            "application_id": app_id,
            "agent_id": agent_id,
            "service": service,
            "status": proc_status,
            "pid": 4321,
            "observed_at": at - timedelta(milliseconds=50),
            "received_at": at,
            "expires_at": at + timedelta(days=1),
            "observed_restarts": 0,
        },
        {
            "_id": f"{agent_id}:{uuid4().hex}",
            "event_id": uuid4().hex,
            "kind": "probe",
            "probe": "health",
            "category": "health",
            "application_id": app_id,
            "agent_id": agent_id,
            "service": service,
            "result": result,
            "status_code": status_code,
            "latency_ms": 12.0,
            "consecutive_failures": 0 if healthy else 1,
            "observed_at": at,
            "received_at": at,
            "expires_at": at + timedelta(days=1),
        },
    ]


def test_registry_rejects_unsupported_and_prohibited_actions():
    prohibited = validate_action("EXECUTE_ARBITRARY_COMMAND", {"cmd": "rm -rf /"})
    assert prohibited.status == "PROHIBITED"
    unsupported = validate_action("DROP_TABLE", {})
    assert unsupported.status == "UNSUPPORTED"
    bad_params = validate_action("RESTART_SERVICE", {"shell_cmd": "whoami"})
    assert bad_params.status == "INVALID_PARAMETERS"
    valid = validate_action("RESTART_SERVICE", {"grace_seconds": 5})
    assert valid.status == "SUPPORTED" and valid.action == RecoveryAction.RESTART_SERVICE


async def test_policy_authorizes_valid_and_blocks_abstention_or_stale_telemetry(api, mongo_client, config, monkeypatch):
    ctx = await _setup_managed_incident(api, mongo_client, config)
    db = ctx["db"]
    repo = Repository(db)
    coordinator = RecoveryCoordinator(repo, config)
    now = utc_now()
    for row in _seed_telemetry_frame(db, app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo", at=now - timedelta(seconds=2), healthy=False):
        await db.telemetry.insert_one(row)

    incident = await db.incidents.find_one({"incident_id": ctx["incident_id"]})
    # Abstention blocks automatic recovery
    abstained = incident | {"analysis_status": "ABSTAIN", "analysis": {"status": "ABSTAIN", "recovery_authorized": False, "execution_performed": False}}
    eval_abstain, _ = await coordinator._evaluate(
        application_id=ctx["app_id"], incident=abstained, evidence_observed_at=now - timedelta(seconds=2),
        requested_action="RESTART_SERVICE", parameters={}, trigger_mode="AUTOMATIC", now=now,
    )
    assert eval_abstain.decision == "DENIED"
    assert any(r.code == "INTELLIGENCE_ABSTAINED_OR_INELIGIBLE" for r in eval_abstain.reasons)

    # Stale telemetry blocks automatic recovery
    eval_stale, _ = await coordinator._evaluate(
        application_id=ctx["app_id"], incident=incident, evidence_observed_at=now - timedelta(seconds=120),
        requested_action="RESTART_SERVICE", parameters={}, trigger_mode="AUTOMATIC", now=now,
    )
    assert eval_stale.decision == "DENIED"
    assert any(r.code == "TELEMETRY_STALE" for r in eval_stale.reasons)

    async def evaluate_heartbeat(stamp, evaluated_at):
        await db.agents.update_one({"agent_id": ctx["agent_id"]}, {"$set": {"last_heartbeat_at": stamp}})
        with monkeypatch.context() as patch:
            patch.setattr("backend.app.recovery.workflow.utc_now", lambda: evaluated_at)
            return (await coordinator._evaluate(
                application_id=ctx["app_id"], incident=incident, evidence_observed_at=now,
                requested_action="RESTART_SERVICE", parameters={}, trigger_mode="AUTOMATIC", now=now,
            ))[0]

    # An awaited agent read can see a heartbeat that arrived after the caller's snapshot.
    evaluated_at = now + timedelta(milliseconds=10)
    assert (await evaluate_heartbeat(now + timedelta(milliseconds=5), evaluated_at)).decision == "AUTHORIZED"
    for invalid in (
        now + timedelta(milliseconds=11),
        evaluated_at - timedelta(seconds=config.heartbeat_timeout_seconds, milliseconds=1),
    ):
        rejected = await evaluate_heartbeat(invalid, evaluated_at)
        assert rejected.decision == "DENIED"
        assert any(reason.code == "AGENT_OFFLINE" for reason in rejected.reasons)
    await db.agents.update_one({"agent_id": ctx["agent_id"]}, {"$set": {"last_heartbeat_at": now}})

    # Valid case authorizes and queues one job
    await coordinator.tick(now)
    jobs = (await api.get(f"{RECOVERY}/jobs", headers=ctx["viewer"], params={"incident_id": ctx["incident_id"]})).json()["data"]
    assert len(jobs) == 1
    assert jobs[0]["status"] == "QUEUED" and jobs[0]["action"] == "RESTART_SERVICE"
    # Running tick again does not create duplicate concurrent job
    await coordinator.tick(now + timedelta(seconds=1))
    jobs_after = (await api.get(f"{RECOVERY}/jobs", headers=ctx["viewer"], params={"incident_id": ctx["incident_id"]})).json()["data"]
    assert len(jobs_after) == 1


async def test_unauthorized_actions_rbac_and_agent_isolation(api, mongo_client, config):
    ctx = await _setup_managed_incident(api, mongo_client, config)
    _, other_agent_headers = await enroll(api, ctx["admin"])
    now = utc_now()
    for row in _seed_telemetry_frame(ctx["db"], app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo", at=now, healthy=False):
        await ctx["db"].telemetry.insert_one(row)

    # RBAC checks
    assert (await api.put(f"{RECOVERY}/policies/{ctx['app_id']}", headers=ctx["operator"], json={"enabled": True})).status_code == 403
    assert (await api.post(f"{RECOVERY}/manual", headers=ctx["viewer"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "viewer cannot trigger",
    })).status_code == 403
    assert (await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "EXECUTE_ARBITRARY_COMMAND", "reason": "prohibited check",
    })).status_code == 422
    # Non-allowlisted action rejected
    assert (await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RETRY_WITH_BACKOFF", "reason": "not allowlisted",
    })).status_code == 409

    # Dispatch valid manual job
    manual = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "authorized manual restart",
    })
    assert manual.status_code == 201
    job_id = manual.json()["data"]["job"]["job_id"]

    # Other agent receives no jobs and cannot ack or report
    other_poll = await api.get(AGENTS + "/recovery/jobs", headers=other_agent_headers)
    assert other_poll.status_code == 200 and other_poll.json()["data"]["jobs"] == []
    assert (await api.post(
        f"{AGENTS}/recovery/jobs/{job_id}/ack", headers=other_agent_headers,
        json={"agent_version": "0.3.0", "observed_at": now.isoformat()},
    )).status_code == 403
    assert (await api.post(
        f"{AGENTS}/recovery/jobs/{job_id}/result", headers=other_agent_headers,
        json={"status": "SUCCEEDED", "observed_at": now.isoformat(), "duration_seconds": 0.1, "message": "spoof"},
    )).status_code == 403


async def test_human_approval_enforcement_expiry_and_safety_recheck(api, mongo_client, config):
    ctx = await _setup_managed_incident(
        api, mongo_client, config,
        policy_overrides={"approval_required_actions": ["RESTART_SERVICE"], "approval_ttl_seconds": 60},
    )
    now = utc_now()
    for row in _seed_telemetry_frame(ctx["db"], app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo", at=now, healthy=False):
        await ctx["db"].telemetry.insert_one(row)
    coordinator = RecoveryCoordinator(Repository(ctx["db"]), config)
    await coordinator.tick(now)

    approvals = (await api.get(f"{RECOVERY}/approvals", headers=ctx["viewer"], params={"incident_id": ctx["incident_id"]})).json()["data"]
    assert len(approvals) == 1 and approvals[0]["status"] == "PENDING"
    approval_id = approvals[0]["approval_id"]
    # Job must not be dispatched while PENDING_APPROVAL
    assert (await api.get(AGENTS + "/recovery/jobs", headers=ctx["agent_headers"])).json()["data"]["jobs"] == []
    # Viewer cannot approve
    assert (await api.post(f"{RECOVERY}/approvals/{approval_id}/approve", headers=ctx["viewer"], json={"reason": "no"})).status_code == 403

    # Approve as operator -> queues job after safety re-check
    approved = await api.post(
        f"{RECOVERY}/approvals/{approval_id}/approve",
        headers=ctx["operator"],
        json={"reason": "Operator approved restart", "ttl_seconds": 90},
    )
    assert approved.status_code == 200
    assert approved.json()["data"]["approval"]["status"] == "APPROVED"
    assert approved.json()["data"]["job"]["status"] == "QUEUED"
    job_id = approved.json()["data"]["job"]["job_id"]

    # If emergency stop activates before agent acks, ack is rejected & job cancelled
    assert (await api.post(f"{RECOVERY}/emergency-stop", headers=ctx["operator"], json={
        "application_id": ctx["app_id"], "reason": "Halt before execution",
    })).status_code == 200
    ack = await api.post(
        f"{AGENTS}/recovery/jobs/{job_id}/ack",
        headers=ctx["agent_headers"],
        json={"agent_version": "0.3.0", "observed_at": now.isoformat()},
    )
    assert ack.status_code == 200 and ack.json()["data"]["accepted"] is False
    # Operator cannot resume emergency stop (admin only)
    assert (await api.post(f"{RECOVERY}/emergency-stop/resume", headers=ctx["operator"], json={
        "application_id": ctx["app_id"], "reason": "resume attempt",
    })).status_code == 403
    assert (await api.post(f"{RECOVERY}/emergency-stop/resume", headers=ctx["admin"], json={
        "application_id": ctx["app_id"], "reason": "verified safe to resume",
    })).status_code == 200


async def test_job_expiry_and_attempt_limits_and_cooldown(api, mongo_client, config):
    ctx = await _setup_managed_incident(
        api, mongo_client, config,
        policy_overrides={"max_attempts_per_incident": 2, "cooldown_seconds": 60, "job_ttl_seconds": 15},
    )
    now = utc_now()
    for row in _seed_telemetry_frame(ctx["db"], app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo", at=now, healthy=False):
        await ctx["db"].telemetry.insert_one(row)

    manual = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "expiry test",
    })
    assert manual.status_code == 201
    job_id = manual.json()["data"]["job"]["job_id"]
    # Force job expiry in DB
    await ctx["db"].recovery_jobs.update_one({"job_id": job_id}, {"$set": {"expires_at": now - timedelta(seconds=1)}})
    ack = await api.post(
        f"{AGENTS}/recovery/jobs/{job_id}/ack",
        headers=ctx["agent_headers"],
        json={"agent_version": "0.3.0", "observed_at": now.isoformat()},
    )
    assert ack.json()["data"]["accepted"] is False and ack.json()["data"]["status"] == "EXPIRED"

    # Now execute attempt 1 -> cooldown blocks attempt 2 immediately
    m1 = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "attempt 1",
    })
    assert m1.status_code == 201
    j1 = m1.json()["data"]["job"]["job_id"]
    assert (await api.post(f"{AGENTS}/recovery/jobs/{j1}/ack", headers=ctx["agent_headers"],
                           json={"agent_version": "0.3.0", "observed_at": now.isoformat()})).json()["data"]["accepted"] is True
    await api.post(f"{AGENTS}/recovery/jobs/{j1}/result", headers=ctx["agent_headers"], json={
        "status": "FAILED", "observed_at": now.isoformat(), "duration_seconds": 0.5, "message": "failed",
    })
    blocked_cooldown = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "during cooldown",
    })
    assert blocked_cooldown.status_code == 409 and blocked_cooldown.json()["error"]["code"] == "RECOVERY_COOLDOWN_ACTIVE"

    # Backdate attempt 1 beyond cooldown -> attempt 2 succeeds, then attempt 3 hits max_attempts_per_incident=2
    await ctx["db"].recovery_attempts.update_one(
        {"job_id": j1}, {"$set": {"finished_at": now - timedelta(seconds=120), "created_at": now - timedelta(seconds=120)}}
    )
    m2 = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "attempt 2",
    })
    assert m2.status_code == 201
    j2 = m2.json()["data"]["job"]["job_id"]
    await api.post(f"{AGENTS}/recovery/jobs/{j2}/ack", headers=ctx["agent_headers"],
                   json={"agent_version": "0.3.0", "observed_at": now.isoformat()})
    await api.post(f"{AGENTS}/recovery/jobs/{j2}/result", headers=ctx["agent_headers"], json={
        "status": "FAILED", "observed_at": now.isoformat(), "duration_seconds": 0.5, "message": "failed again",
    })
    await ctx["db"].recovery_attempts.update_one(
        {"job_id": j2}, {"$set": {"finished_at": now - timedelta(seconds=90), "created_at": now - timedelta(seconds=90)}}
    )
    blocked_limit = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "attempt 3",
    })
    assert blocked_limit.status_code == 409 and blocked_limit.json()["error"]["code"] == "INCIDENT_ATTEMPT_LIMIT_REACHED"


async def test_verification_gates_incident_resolution_and_handles_failure(api, mongo_client, config):
    ctx = await _setup_managed_incident(api, mongo_client, config)
    db = ctx["db"]
    coordinator = RecoveryCoordinator(Repository(db), config)
    t0 = utc_now() - timedelta(seconds=20)
    for idx in range(3):
        for row in _seed_telemetry_frame(db, app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo",
                                         at=t0 + timedelta(seconds=idx * 2), healthy=False):
            await db.telemetry.insert_one(row)

    manual = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "recover",
    })
    job_id = manual.json()["data"]["job"]["job_id"]
    attempt_id = manual.json()["data"]["attempt"]["attempt_id"]
    await api.post(f"{AGENTS}/recovery/jobs/{job_id}/ack", headers=ctx["agent_headers"],
                   json={"agent_version": "0.3.0", "observed_at": utc_now().isoformat()})
    await api.post(f"{AGENTS}/recovery/jobs/{job_id}/result", headers=ctx["agent_headers"], json={
        "status": "SUCCEEDED", "observed_at": utc_now().isoformat(), "duration_seconds": 1.0, "message": "restarted",
    })

    # Action succeeded, but incident MUST still be OPEN until 3 consecutive fresh healthy checks pass!
    inc = await api.get(f"{PREFIX}/incidents/{ctx['incident_id']}", headers=ctx["viewer"])
    assert inc.json()["data"]["status"] == "OPEN"
    ver = await api.get(f"{RECOVERY}/verifications/{attempt_id}", headers=ctx["viewer"])
    assert ver.json()["data"]["status"] == "PENDING"

    # Feed 2 healthy frames -> still PENDING and incident still OPEN
    after_ts = utc_now() + timedelta(seconds=1)
    for idx in range(2):
        for row in _seed_telemetry_frame(db, app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo",
                                         at=after_ts + timedelta(seconds=idx * 2), healthy=True):
            await db.telemetry.insert_one(row)
    await coordinator.tick(after_ts + timedelta(seconds=5))
    assert (await api.get(f"{RECOVERY}/verifications/{attempt_id}", headers=ctx["viewer"])).json()["data"]["status"] == "PENDING"
    assert (await api.get(f"{PREFIX}/incidents/{ctx['incident_id']}", headers=ctx["viewer"])).json()["data"]["status"] == "OPEN"

    # Feed 3rd healthy frame -> VERIFIED -> incident RESOLVED!
    for row in _seed_telemetry_frame(db, app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo",
                                     at=after_ts + timedelta(seconds=6), healthy=True):
        await db.telemetry.insert_one(row)
    await coordinator.tick(after_ts + timedelta(seconds=7))
    assert (await api.get(f"{RECOVERY}/verifications/{attempt_id}", headers=ctx["viewer"])).json()["data"]["status"] == "VERIFIED"
    inc_resolved = (await api.get(f"{PREFIX}/incidents/{ctx['incident_id']}", headers=ctx["viewer"])).json()["data"]
    assert inc_resolved["status"] == "RESOLVED"
    assert inc_resolved["resolution_reason"] == "VERIFIED_RECOVERY"

    # Verify failed post-action verification keeps incident OPEN and marks manual intervention required
    ctx2 = await _setup_managed_incident(
        api, mongo_client, config, roles=(ctx["admin"], ctx["operator"], ctx["viewer"])
    )
    db2 = ctx2["db"]
    coord2 = RecoveryCoordinator(Repository(db2), config)
    m2 = await api.post(f"{RECOVERY}/manual", headers=ctx2["operator"], json={
        "incident_id": ctx2["incident_id"], "action": "RESTART_SERVICE", "reason": "fail verify check",
    })
    j2 = m2.json()["data"]["job"]["job_id"]
    a2 = m2.json()["data"]["attempt"]["attempt_id"]
    await api.post(f"{AGENTS}/recovery/jobs/{j2}/ack", headers=ctx2["agent_headers"],
                   json={"agent_version": "0.3.0", "observed_at": utc_now().isoformat()})
    await api.post(f"{AGENTS}/recovery/jobs/{j2}/result", headers=ctx2["agent_headers"], json={
        "status": "SUCCEEDED", "observed_at": utc_now().isoformat(), "duration_seconds": 1.0, "message": "restarted",
    })
    fail_ts = utc_now() + timedelta(seconds=1)
    for idx in range(2):
        for row in _seed_telemetry_frame(db2, app_id=ctx2["app_id"], agent_id=ctx2["agent_id"], service="demo",
                                         at=fail_ts + timedelta(seconds=idx * 2), healthy=False, proc_status="unavailable"):
            await db2.telemetry.insert_one(row)
    await coord2.tick(fail_ts + timedelta(seconds=5))
    assert (await api.get(f"{RECOVERY}/verifications/{a2}", headers=ctx2["viewer"])).json()["data"]["status"] == "FAILED"
    inc2 = (await api.get(f"{PREFIX}/incidents/{ctx2['incident_id']}", headers=ctx2["viewer"])).json()["data"]
    assert inc2["status"] == "OPEN" and inc2["manual_intervention_required"] is True


async def test_configuration_restore_and_rollback_and_history_endpoints(api, mongo_client, config):
    ctx = await _setup_managed_incident(
        api, mongo_client, config,
        actions=("RESTART_SERVICE", "RESTORE_CONFIGURATION", "ROLLBACK_CONFIGURATION"),
    )
    # Save v1 and v2 config versions
    v1 = await api.post(f"{RECOVERY}/applications/{ctx['app_id']}/configurations", headers=ctx["admin"], json={
        "monitoring_interval_seconds": 15, "health_check_path": "/health/live",
        "recovery_actions": ["RESTART_SERVICE", "RESTORE_CONFIGURATION", "ROLLBACK_CONFIGURATION"],
        "approved": True, "notes": "Known good baseline",
    })
    assert v1.status_code == 201
    v2 = await api.post(f"{RECOVERY}/applications/{ctx['app_id']}/configurations", headers=ctx["admin"], json={
        "monitoring_interval_seconds": 60, "health_check_path": "/broken",
        "recovery_actions": ["RESTART_SERVICE", "RESTORE_CONFIGURATION", "ROLLBACK_CONFIGURATION"],
        "approved": True, "notes": "Bad interval update",
    })
    assert v2.status_code == 201

    rolled = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "ROLLBACK_CONFIGURATION", "reason": "Roll back to v1",
    })
    assert rolled.status_code == 201, rolled.text
    assert rolled.json()["data"]["job"]["status"] == "SUCCEEDED"
    app_after = (await api.get(f"{APPS}/{ctx['app_id']}", headers=ctx["viewer"])).json()["data"]
    assert app_after["monitoring_interval_seconds"] == 15 and app_after["health_check_path"] == "/health/live"

    history = (await api.get(f"{PREFIX}/incidents/{ctx['incident_id']}/recovery", headers=ctx["viewer"])).json()["data"]
    assert len(history["jobs"]) == 1 and len(history["attempts"]) == 1
    assert len(history["audit_events"]) >= 2


async def test_agent_executes_real_process_restart_and_prevents_duplicates(tmp_path, monkeypatch):
    from healops_agent import state as agent_state
    monkeypatch.setattr(agent_state, "private_permissions", lambda *args, **kwargs: None)

    exe = Path(sys.executable)
    if not exe.is_absolute():
        pytest.skip("Sandboxed executable path lacks drive letter")

    pid_file = tmp_path / "demo.pid"
    spool = Spool(tmp_path, 50, 32768)
    app_id = uuid4().hex
    incident_id = uuid4().hex
    job_id = uuid4().hex
    try:
        cfg = AgentConfig(
            backend_url="http://127.0.0.1:8000",
            allow_http_loopback=True,
            applications=[
                Application(
                    application_id=app_id,
                    service="sleep-demo",
                    health_url="http://127.0.0.1:8999/health/live",
                    process=ProcessTarget(pid_file=pid_file, executable=exe, required_arguments=["-c"]),
                    recovery=RecoveryConfig(
                        enabled=True,
                        allowed_actions=["RESTART_SERVICE", "RETRY_WITH_BACKOFF"],
                        restart=RestartDefinition(
                            executable=exe,
                            arguments=["-c", "import time; time.sleep(30)"],
                            working_directory=tmp_path,
                            pid_file=pid_file,
                            startup_wait_seconds=0.4,
                        ),
                        retry=RetryDefinition(target_probe="health", max_retries=2, backoff_seconds=0.2),
                    ),
                )
            ],
        )

        # Launch initial process
        proc = await asyncio.create_subprocess_exec(str(exe), "-c", "import time; time.sleep(30)")
        pid_file.write_text(str(proc.pid), encoding="ascii")
        acks, results = [], []

        def handler(request):
            if request.url.path.endswith("/ack"):
                acks.append(request.url.path)
                return httpx.Response(200, json={"data": {"accepted": True, "job_id": job_id, "status": "RUNNING", "reason": "ok"}})
            if request.url.path.endswith("/result"):
                import json
                results.append(json.loads(request.content))
                return httpx.Response(200, json={"data": {"status": "SUCCEEDED"}})
            raise AssertionError(f"Unexpected path {request.url.path}")

        job = AgentRecoveryJob(
            job_id=job_id,
            application_id=app_id,
            incident_id=incident_id,
            action="RESTART_SERVICE",
            parameters={},
            execution_timeout_seconds=15,
            created_at=utc_now(),
            expires_at=utc_now() + timedelta(seconds=60),
        )
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(handler)) as client:
            res1 = await process_recovery_job(
                job=job, config=cfg, active_assignments={app_id}, spool=spool, client=client, cancel_event=asyncio.Event()
            )
            # Duplicate job must be ignored!
            res2 = await process_recovery_job(
                job=job, config=cfg, active_assignments={app_id}, spool=spool, client=client, cancel_event=asyncio.Event()
            )
        assert res1 is not None and res1.status == "SUCCEEDED" and res1.pid and res1.pid != proc.pid
        assert res2 is None and len(acks) == 1 and len(results) == 1
        new_pid = int(pid_file.read_text(encoding="ascii").strip())
        assert new_pid == res1.pid
        # Cleanup spawned process
        import psutil
        parent = psutil.Process(new_pid)
        for child in parent.children(recursive=True):
            child.kill()
        parent.kill()
    finally:
        spool.close()


async def test_global_emergency_stop_continues_monitoring_and_cancels_queued_jobs(api, mongo_client, config):
    ctx = await _setup_managed_incident(api, mongo_client, config)
    db = ctx["db"]
    coordinator = RecoveryCoordinator(Repository(db), config)
    now = utc_now()
    for row in _seed_telemetry_frame(db, app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo", at=now, healthy=False):
        await db.telemetry.insert_one(row)
    await coordinator.tick(now)
    jobs = (await api.get(f"{RECOVERY}/jobs", headers=ctx["viewer"], params={"incident_id": ctx["incident_id"]})).json()["data"]
    assert len(jobs) == 1 and jobs[0]["status"] == "QUEUED"

    # Activate global emergency stop -> cancels queued job, audits, and blocks new manual recovery
    stopped = await api.post(f"{RECOVERY}/emergency-stop", headers=ctx["operator"], json={"reason": "Global maintenance halt"})
    assert stopped.status_code == 200
    assert jobs[0]["job_id"] in stopped.json()["data"]["cancelled_job_ids"]
    status = (await api.get(f"{RECOVERY}/emergency-stop", headers=ctx["viewer"])).json()["data"]
    assert status["global_active"] is True and status["active"] is True

    # Monitoring / telemetry ingestion continues even while emergency stop is active
    from types import SimpleNamespace
    stored = {}

    async def bulk_write(operations, *, ordered):
        inserted = 0
        for operation in operations:
            key = operation._filter["_id"]
            if key not in stored:
                stored[key] = operation._doc["$setOnInsert"]
                inserted += 1
        return SimpleNamespace(upserted_count=inserted)

    db.telemetry.bulk_write = bulk_write
    telemetry = await api.post(AGENTS + "/telemetry", headers=ctx["agent_headers"], json={
        "schema_version": 1,
        "application_id": ctx["app_id"],
        "events": [{
            "kind": "probe", "event_id": uuid4().hex, "observed_at": utc_now().isoformat(),
            "service": "demo", "probe": "health", "category": "health",
            "result": "UNHEALTHY", "status_code": 503, "latency_ms": 10.0, "consecutive_failures": 4,
        }],
    })
    assert telemetry.status_code == 200 and telemetry.json()["data"]["inserted"] == 1
    assert (await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "blocked by stop",
    })).status_code == 409

    # Resume global stop as admin
    assert (await api.post(f"{RECOVERY}/emergency-stop/resume", headers=ctx["admin"], json={"reason": "Clear"})).status_code == 200
    audit = (await api.get(f"{RECOVERY}/audit", headers=ctx["viewer"], params={"event_type": "EMERGENCY_STOP_ENABLED"})).json()["data"]
    assert len(audit) >= 1


async def test_approval_rejection_expiry_and_verification_timeout_with_rollback(api, mongo_client, config):
    ctx = await _setup_managed_incident(
        api, mongo_client, config,
        actions=("RESTART_SERVICE", "ROLLBACK_CONFIGURATION"),
        policy_overrides={
            "approval_required_actions": ["RESTART_SERVICE"],
            "rollback_on_verification_failure": True,
            "verification_timeout_seconds": 10,
            "cooldown_seconds": 5,
        },
    )
    # Seed 2 approved config versions so rollback on verification timeout is supported
    for ver, interval in ((1, 15), (2, 45)):
        res = await api.post(f"{RECOVERY}/applications/{ctx['app_id']}/configurations", headers=ctx["admin"], json={
            "monitoring_interval_seconds": interval, "health_check_path": "/health/live",
            "recovery_actions": ["RESTART_SERVICE", "ROLLBACK_CONFIGURATION"], "approved": True, "notes": f"v{ver}",
        })
        assert res.status_code == 201

    db = ctx["db"]
    coordinator = RecoveryCoordinator(Repository(db), config)
    now = utc_now()
    for row in _seed_telemetry_frame(db, app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo", at=now, healthy=False):
        await db.telemetry.insert_one(row)
    await coordinator.tick(now)
    approvals = (await api.get(f"{RECOVERY}/approvals", headers=ctx["viewer"], params={"incident_id": ctx["incident_id"]})).json()["data"]
    rejected = await api.post(f"{RECOVERY}/approvals/{approvals[0]['approval_id']}/reject", headers=ctx["operator"], json={"reason": "Too risky now"})
    assert rejected.status_code == 200 and rejected.json()["data"]["approval"]["status"] == "REJECTED"

    # Trigger manual restart, ack + succeed, then let verification time out -> triggers automatic rollback!
    await db.recovery_attempts.update_many({"incident_id": ctx["incident_id"]}, {"$set": {"execution_status": "CANCELLED"}})
    manual = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "manual restart",
    })
    assert manual.status_code == 201
    job_id = manual.json()["data"]["job"]["job_id"]
    attempt_id = manual.json()["data"]["attempt"]["attempt_id"]
    await api.post(f"{AGENTS}/recovery/jobs/{job_id}/ack", headers=ctx["agent_headers"], json={"agent_version": "0.3.0", "observed_at": now.isoformat()})
    await api.post(f"{AGENTS}/recovery/jobs/{job_id}/result", headers=ctx["agent_headers"], json={
        "status": "SUCCEEDED", "observed_at": now.isoformat(), "duration_seconds": 0.5, "message": "done",
    })

    # Advance past verification timeout and past cooldown
    future = now + timedelta(seconds=20)
    await db.recovery_attempts.update_one({"attempt_id": attempt_id}, {"$set": {"finished_at": now - timedelta(seconds=10)}})
    await coordinator.tick(future)
    ver = (await api.get(f"{RECOVERY}/verifications/{attempt_id}", headers=ctx["viewer"])).json()["data"]
    assert ver["status"] == "TIMED_OUT"
    attempts = (await api.get(f"{RECOVERY}/attempts", headers=ctx["viewer"], params={"incident_id": ctx["incident_id"]})).json()["data"]
    assert any(item["action"] == "ROLLBACK_CONFIGURATION" and item["trigger_mode"] == "ROLLBACK" for item in attempts)


async def test_agent_executes_retry_with_backoff_on_local_probe(tmp_path, monkeypatch):
    from healops_agent import state as agent_state
    from healops_agent.collect import ProbeReading
    monkeypatch.setattr(agent_state, "private_permissions", lambda *args, **kwargs: None)

    async def healthy_probe(client, url, timeout, keys):
        return ProbeReading("HEALTHY", 200, 5.0, {})

    monkeypatch.setattr("healops_agent.recovery.probe", healthy_probe)
    spool = Spool(tmp_path, 50, 32768)
    app_id, job_id = uuid4().hex, uuid4().hex
    try:
        cfg = AgentConfig(
            backend_url="http://127.0.0.1:8000",
            allow_http_loopback=True,
            applications=[
                Application(
                    application_id=app_id,
                    service="retry-demo",
                    health_url="http://127.0.0.1:8998/health/live",
                    recovery=RecoveryConfig(
                        enabled=True,
                        allowed_actions=["RETRY_WITH_BACKOFF"],
                        retry=RetryDefinition(target_probe="health", max_retries=2, backoff_seconds=0.2),
                    ),
                )
            ],
        )

        def backend(request):
            if request.url.path.endswith("/ack"):
                return httpx.Response(200, json={"data": {"accepted": True, "job_id": job_id, "status": "RUNNING", "reason": "ok"}})
            return httpx.Response(200, json={"data": {"status": "SUCCEEDED"}})

        job = AgentRecoveryJob(
            job_id=job_id, application_id=app_id, incident_id=uuid4().hex, action="RETRY_WITH_BACKOFF",
            parameters={}, execution_timeout_seconds=10, created_at=utc_now(), expires_at=utc_now() + timedelta(seconds=60),
        )
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(backend)) as client:
            res = await process_recovery_job(
                job=job, config=cfg, active_assignments={app_id}, spool=spool, client=client, cancel_event=asyncio.Event()
            )
        assert res is not None and res.status == "SUCCEEDED"
    finally:
        spool.close()


async def test_model_anomaly_verification_requires_fresh_non_anomaly_status(api, mongo_client, config):
    ctx = await _setup_managed_incident(api, mongo_client, config)
    db = ctx["db"]
    coordinator = RecoveryCoordinator(Repository(db), config)
    now = utc_now()
    await db.incidents.update_one(
        {"incident_id": ctx["incident_id"]},
        {"$set": {"triggers": ["MODEL_ANOMALY"]}},
    )
    # Stale ANOMALY before recovery must keep verification PENDING
    await db.diagnosis_state.insert_one({
        "_id": ctx["service_id"],
        "anomaly_status": "ANOMALY",
        "observed_at": now - timedelta(seconds=10),
    })

    manual = await api.post(f"{RECOVERY}/manual", headers=ctx["operator"], json={
        "incident_id": ctx["incident_id"], "action": "RESTART_SERVICE", "reason": "recover anomaly",
    })
    job_id = manual.json()["data"]["job"]["job_id"]
    attempt_id = manual.json()["data"]["attempt"]["attempt_id"]
    await api.post(f"{AGENTS}/recovery/jobs/{job_id}/ack", headers=ctx["agent_headers"],
                   json={"agent_version": "0.3.0", "observed_at": now.isoformat()})
    await api.post(f"{AGENTS}/recovery/jobs/{job_id}/result", headers=ctx["agent_headers"], json={
        "status": "SUCCEEDED", "observed_at": now.isoformat(), "duration_seconds": 0.5, "message": "restarted",
    })

    after_ts = utc_now() + timedelta(seconds=1)
    primary = None
    for idx in range(4):
        at = after_ts + timedelta(seconds=(idx - 1) * 2)
        process, primary = _seed_telemetry_frame(
            db, app_id=ctx["app_id"], agent_id=ctx["agent_id"], service="demo", at=at, healthy=True,
        )
        process |= {"cpu_percent": 3.1, "memory_rss_bytes": 12_000_000}
        identity = {key: primary[key] for key in ("application_id", "agent_id", "service")}
        await db.telemetry.insert_one(process)
        await db.telemetry.insert_one(primary)
        for kind, offset, payload in (
            ("host", -100, {"cpu_percent": 11.1, "disk_percent": 19.0, "memory_percent": 36.4}),
            ("probe", 10, {"category": "readiness", "result": "HEALTHY", "status_code": 200}),
            ("probe", 20, {"category": "metrics", "result": "HEALTHY", "status_code": 200}),
            ("application", 30, {"values": {"requests_total": idx + 1, "server_errors_total": 0}}),
        ):
            await db.telemetry.insert_one(identity | payload | {
                "kind": kind, "event_id": uuid4().hex, "observed_at": at + timedelta(milliseconds=offset),
            })

    # Even with 3 healthy probe frames, stale anomaly_status=ANOMALY keeps verification PENDING
    await coordinator.tick(after_ts + timedelta(seconds=5))
    assert (await api.get(f"{RECOVERY}/verifications/{attempt_id}", headers=ctx["viewer"])).json()["data"]["status"] == "PENDING"

    # Fresh post-recovery ANOMALY also keeps verification PENDING
    await db.diagnosis_state.update_one(
        {"_id": ctx["service_id"]},
        {"$set": {"anomaly_status": "ANOMALY", "observed_at": after_ts + timedelta(seconds=4)}},
    )
    await coordinator.tick(after_ts + timedelta(seconds=6))
    assert (await api.get(f"{RECOVERY}/verifications/{attempt_id}", headers=ctx["viewer"])).json()["data"]["status"] == "PENDING"

    valid = {
        "status": "WARNING", "is_anomaly": False, "is_warning": True, "model_id": "healops_model_1",
        "observed_at": primary["observed_at"], "probe_event_id": primary["event_id"],
    }
    for invalid in (
        None,
        valid | {"is_anomaly": True},
        valid | {"is_anomaly": None},
        valid | {"is_anomaly": 0},
        valid | {"is_warning": False},
        valid | {"status": "UNKNOWN"},
        valid | {"observed_at": now - timedelta(seconds=10)},
        valid | {"observed_at": after_ts + timedelta(seconds=30)},
        valid | {"probe_event_id": uuid4().hex},
    ):
        await db.diagnosis_state.update_one(
            {"_id": ctx["service_id"]},
            {"$set": {"anomaly_status": "WARNING", "observed_at": after_ts + timedelta(seconds=5),
                      "anomaly_evaluation": invalid}},
        )
        await coordinator.tick(after_ts + timedelta(seconds=6))
        assert (await api.get(f"{RECOVERY}/verifications/{attempt_id}", headers=ctx["viewer"])).json()["data"]["status"] == "PENDING"

    # A WARNING tied to a healthy post-recovery frame must explicitly rule out an anomaly.
    await db.diagnosis_state.update_one(
        {"_id": ctx["service_id"]},
        {"$set": {"anomaly_status": "WARNING", "observed_at": primary["observed_at"], "anomaly_evaluation": valid}},
    )
    await coordinator.tick(after_ts + timedelta(seconds=7))
    assert (await api.get(f"{RECOVERY}/verifications/{attempt_id}", headers=ctx["viewer"])).json()["data"]["status"] == "VERIFIED"
    assert (await api.get(f"{PREFIX}/incidents/{ctx['incident_id']}", headers=ctx["viewer"])).json()["data"]["status"] == "RESOLVED"
