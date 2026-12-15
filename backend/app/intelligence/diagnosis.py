"""A bounded diagnosis worker over registered, application-scoped telemetry."""

import asyncio
import logging
from datetime import timedelta
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.app.authentication.security import utc_now
from backend.app.core.config import Settings
from backend.app.core.responses import event
from backend.app.intelligence.client import IntelligenceRejected, IntelligenceUnavailable
from backend.app.intelligence.telemetry import FRESH_SECONDS, MIN_CALIBRATION, read_evidence
from backend.app.operations.alerts import (
    AlertStore,
    clear_intelligence_unavailable_alert,
    record_intelligence_unavailable_alert,
)
from backend.app.recovery.workflow import RecoveryCoordinator
from backend.app.repositories.mongo import Repository
from backend.app.schemas.applications import MonitoringMode

FAILED_PROBES = 3
RESOLVE_PROBES = 3


def trusted_checks(evidence, now):
    row = evidence.latest.probe
    if not 0 <= (now - row["observed_at"]).total_seconds() <= FRESH_SECONDS:
        return []
    return [{
        "type": "HEALTH_CHECK",
        "state": "HEALTHY" if row["result"] == "HEALTHY" and 200 <= (row.get("status_code") or 0) < 300 else "FAILURE",
        "verified": True,
        "observed_at": row["observed_at"].timestamp(),
        "message": f"Assigned agent reported {row['category']} probe {row['result']}",
    }]


def service_nodes(evidence):
    # A registered managed HTTP application is the one backend-known service in Phase D.
    return [{"id": evidence.service_id, "type": "API", "name": evidence.application.name}]


def health_state(evidence):
    return "HEALTHY" if evidence.latest.healthy else "FAILED"


def build_request(evidence, incident, now, *, policy_context=None, recovery_history=None, emergency_stop=False):
    app_id, service_id = evidence.application.application_id, evidence.service_id
    checks = trusted_checks(evidence, now)
    logs = [
        item["message"] for item in evidence.logs
        if item.get("message") and item["message"] != "[message withheld]"
        and 0 <= (now - item["observed_at"]).total_seconds() <= FRESH_SECONDS
    ][-12:]
    return {
        "application_id": app_id, "incident_id": incident["incident_id"], "service_id": service_id,
        "services": service_nodes(evidence), "dependencies": [],
        "service_snapshots": {service_id: {
            "application_id": app_id, "incident_id": incident["incident_id"], "service_id": service_id,
            "observed_at": evidence.latest.at.timestamp(), "health": health_state(evidence),
            "metrics": evidence.latest.metrics, "history": evidence.history(), "logs": logs,
            "direct_checks": checks,
        }},
        "policies": {service_id: policy_context or {"registered_service": True}},
        "recovery_history": recovery_history or [],
        "emergency_stop": emergency_stop,
    }


async def analyze_partial(client, evidence, incident, now, *, policy_context=None, recovery_history=None, emergency_stop=False):
    """Use the supplied reasoning endpoints when unified inference requires absent metrics."""
    checks = trusted_checks(evidence, now)
    graph = [{
        "service_id": evidence.service_id, "type": check["type"], "state": check["state"],
        "confidence": 1.0, "message": check["message"],
    } for check in checks]

    logs = [
        item["message"] for item in evidence.logs
        if item.get("message") and item["message"] != "[message withheld]"
        and 0 <= (now - item["observed_at"]).total_seconds() <= FRESH_SECONDS
    ][-12:]
    log_results = []
    for line in logs:
        try:
            log_results.append(await client.model(2, {"message": line}))
        except (IntelligenceUnavailable, IntelligenceRejected):
            continue
    failure_logs = [
        item for item in log_results
        if item.get("status") == "CLASSIFIED" and item.get("category") != "NORMAL"
    ]
    categories = {item.get("category") for item in failure_logs}
    chosen_log = None
    if len(categories) == 1 and failure_logs:
        chosen_log = max(failure_logs, key=lambda item: item.get("category_probability") or 0)
        if chosen_log.get("category_probability") is not None:
            graph.append({
                "service_id": evidence.service_id, "type": "LOG_CLASSIFICATION", "state": "FAILURE",
                "confidence": chosen_log["category_probability"], "message": chosen_log["category"],
            })

    root = await client.model(4, {
        "services": service_nodes(evidence), "dependencies": [],
        "health_states": {evidence.service_id: health_state(evidence)}, "evidence": graph,
    })
    failure_category = chosen_log["category"] if chosen_log else "UNKNOWN"
    base = {
        "application_id": evidence.application.application_id,
        "service_id": evidence.service_id,
        "failure_category": failure_category,
        "emergency_stop": emergency_stop,
    }
    policy = policy_context or {}
    recovery = await client.model(5, {
        "context": base | {
            "registered_service": policy.get("registered_service", True),
            "allowed_actions": policy.get("allowed_actions", []),
            "available_actions": policy.get("available_actions", []),
            "approved_actions": policy.get("approved_actions", []),
            "verified_backup": policy.get("verified_backup", False),
            "attempts": policy.get("attempts", 0),
            "seconds_since_last_attempt": policy.get("seconds_since_last_attempt", 0),
            "diagnosis_status": root["status"],
        },
        "history": recovery_history or [],
    })

    evidence_age = max(0.0, (now - evidence.latest.at).total_seconds())
    normalized: dict[str, dict] = {}
    if chosen_log is not None and chosen_log.get("category_probability") is not None:
        normalized["log_classification"] = {
            "model_id": "healops_model_2",
            "state": "SUPPORTS_FAILURE",
            "score": float(chosen_log["category_probability"]),
            "age_seconds": evidence_age,
            "service_id": evidence.service_id,
            "incident_id": incident["incident_id"],
            "category": failure_category,
            "recovery_authorized": False,
        }
    root_score = 0.0
    if root["status"] == "ROOT_CAUSE_IDENTIFIED":
        matching = [item for item in root.get("root_causes", []) if item.get("service_id") == evidence.service_id]
        if len(matching) == 1:
            root_score = float(matching[0]["root_cause_score"])
            normalized["root_cause_analysis"] = {
                "model_id": "healops_model_4",
                "state": "SUPPORTS_FAILURE",
                "score": root_score,
                "age_seconds": 0.0,
                "service_id": evidence.service_id,
                "incident_id": incident["incident_id"],
                "recovery_authorized": False,
            }
    if recovery["status"] == "RECOVERY_RECOMMENDED":
        matching_rec = [
            item for item in recovery.get("ranked_actions", [])
            if item.get("action") == recovery.get("recommended_action")
        ]
        if len(matching_rec) == 1:
            normalized["recovery_recommendation"] = {
                "model_id": "healops_model_5",
                "state": "SUPPORTS_FAILURE",
                "score": float(matching_rec[0]["ranking_score"]),
                "age_seconds": 0.0,
                "service_id": evidence.service_id,
                "incident_id": incident["incident_id"],
                "recommended_action": recovery.get("recommended_action"),
                "recovery_authorized": False,
            }

    uncertainty = await client.model(6, {
        "context": base | {
            "incident_id": incident["incident_id"], "root_cause_status": root["status"],
            "recovery_status": recovery["status"], "recommended_action": recovery.get("recommended_action"),
            "direct_failure_verified": any(check["state"] == "FAILURE" for check in checks),
        },
        "evidence": normalized,
    })
    return {
        "status": uncertainty["status"], "mode": "PARTIAL_EVIDENCE",
        "failure_category": failure_category,
        "recommended_action": recovery.get("recommended_action") if uncertainty["status"] == "PROCEED_TO_POLICY_CHECK" else None,
        "recovery_authorized": False, "execution_performed": False,
        "root_cause_analysis": root, "recovery_recommendation": recovery, "uncertainty_assessment": uncertainty,
    }


class Diagnosis:
    def __init__(self, repo: Repository, client, settings: Settings | None = None):
        self.repo = repo
        self.db = repo.database
        self.client = client
        self.coordinator = RecoveryCoordinator(repo, settings or Settings(_env_file=None))
        self.alerts = AlertStore(self.db)

    async def current_assignment(self, evidence) -> bool:
        app = await self.repo.application(evidence.application.application_id)
        if not app or app.monitoring_mode != MonitoringMode.MANAGED or app.agent_id != evidence.application.agent_id:
            return False
        agent = await self.repo.agent(app.agent_id)
        return bool(agent and agent.enrolled_at and agent.revoked_at is None)

    async def calibrate(self, evidence, now):
        if not evidence.fresh(now) or not await self.current_assignment(evidence):
            return {"status": "INSUFFICIENT_DATA", "healthy_samples": 0}
        candidates = evidence.calibration_rows()
        minimum = MIN_CALIBRATION
        if len(candidates) < minimum:
            return {"status": "INSUFFICIENT_DATA", "healthy_samples": len(candidates), "required_samples": minimum}
        rows = candidates[-minimum:]
        output = await self.client.request("/v1/calibrate", {
            "application_id": evidence.application.application_id, "service_id": evidence.service_id,
            "healthy_samples": rows,
        })
        if (
            output.get("status") != "CALIBRATED" or output.get("application_id") != evidence.application.application_id
            or output.get("service_id") != evidence.service_id or not isinstance(output.get("profile"), dict)
            or output["profile"].get("calibration_samples") != minimum
        ):
            raise IntelligenceRejected("Unexpected calibration result")
        calibration = {
            "status": "CALIBRATED", "healthy_samples": minimum, "calibrated_at": utc_now(),
            "first_sample_at": rows[0]["timestamp"], "last_sample_at": rows[-1]["timestamp"],
        }
        await self.db.diagnosis_state.update_one(
            {"_id": evidence.service_id}, {"$set": {"calibration": calibration}}, upsert=True
        )
        return calibration

    async def claim(self, evidence, now):
        key = evidence.service_id
        lease = uuid4().hex
        try:
            await self.db.diagnosis_state.update_one(
                {"_id": key, "$and": [
                    {"$or": [{"observed_at": {"$lt": evidence.latest.at}}, {"observed_at": {"$exists": False}}]},
                    {"$or": [{"lease_until": {"$lt": now}}, {"lease_until": {"$exists": False}}]},
                ]},
                {"$set": {"lease": lease, "lease_until": now + timedelta(seconds=90)}},
                upsert=True,
            )
        except DuplicateKeyError:
            return None
        return lease

    async def assess(self, evidence, now):
        if not evidence.fresh(now) or not await self.current_assignment(evidence):
            return
        lease = await self.claim(evidence, now)
        if lease is None:
            return
        state_key = {"_id": evidence.service_id, "lease": lease}
        try:
            incident = await self.evaluate(evidence, now, state_key)
            await self.db.diagnosis_state.update_one(
                state_key, {"$set": {"observed_at": evidence.latest.at}, "$unset": {"lease": "", "lease_until": ""}}
            )
            return incident
        finally:
            await self.db.diagnosis_state.update_one(state_key, {"$unset": {"lease": "", "lease_until": ""}})

    async def evaluate(self, evidence, now, state_key):
        app = evidence.application
        streak = evidence.streak(healthy=False)
        reported = None
        anomaly_result = None
        if evidence.latest.metrics and len(streak) < FAILED_PROBES:
            try:
                anomaly_result = await self.client.model(1, {
                    "application_id": app.application_id, "service_id": evidence.service_id,
                    "metrics": evidence.latest.metrics,
                })
                reported = anomaly_result["status"]
            except IntelligenceUnavailable:
                reported = "UNAVAILABLE"
                await record_intelligence_unavailable_alert(
                    self.db, now, application_id=app.application_id, reason="Model 1 anomaly detection unavailable"
                )
            except IntelligenceRejected:
                reported = "ABSTAINED"
            else:
                await clear_intelligence_unavailable_alert(self.db, now)
        # Keep the actual model result tied to the frame it evaluated. The
        # observation cursor advances even when model evaluation is skipped.
        anomaly_evaluation = None
        if anomaly_result is not None:
            anomaly_evaluation = {
                "observed_at": evidence.latest.at,
                "probe_event_id": evidence.latest.probe["event_id"],
                "model_id": anomaly_result.get("model_id"),
                "status": reported,
                "is_anomaly": anomaly_result.get("is_anomaly"),
                "is_warning": anomaly_result.get("is_warning"),
            }
        fields = {"anomaly_evaluation": anomaly_evaluation}
        if reported is not None:
            fields["anomaly_status"] = reported
        await self.db.diagnosis_state.update_one(state_key, {"$set": fields})

        scope = {"application_id": app.application_id, "service_id": evidence.service_id, "status": "OPEN"}
        if len(streak) < FAILED_PROBES and reported != "ANOMALY":
            open_incident = await self.db.incidents.find_one(scope)
            if open_incident and len(evidence.streak(healthy=True)) >= RESOLVE_PROBES and (
                "MODEL_ANOMALY" not in open_incident.get("triggers", []) or reported == "HEALTHY"
            ):
                # Never auto-resolve without verification if a recovery job or verification exists for this incident.
                has_recovery = await self.db.recovery_attempts.find_one({"incident_id": open_incident["incident_id"]})
                if not has_recovery:
                    await self.db.incidents.update_one(
                        scope, {"$set": {"status": "RESOLVED", "resolved_at": now, "updated_at": now}}
                    )
            return

        trigger = "HEALTH_FAILURE" if len(streak) >= FAILED_PROBES else "MODEL_ANOMALY"
        severity = 3 if len(streak) >= 5 else 2 if trigger == "HEALTH_FAILURE" else 1
        ids = list(dict.fromkeys(
            identifier for sample in (streak[:5] if trigger == "HEALTH_FAILURE" else [evidence.latest])
            for identifier in sample.supporting_ids
        ))
        incident = await self.db.incidents.find_one_and_update(
            scope,
            {
                "$setOnInsert": {"incident_id": uuid4().hex, "created_at": now, "agent_id": app.agent_id},
                "$set": {"updated_at": now, "last_observed_at": evidence.latest.at,
                         "latest_evidence_ids": ids, "service_label": evidence.service_label},
                "$addToSet": {"triggers": trigger},
                "$max": {"severity_rank": severity},
            },
            upsert=True, return_document=ReturnDocument.AFTER,
        )
        await self.alerts.raise_application_failure(incident, now, application_name=app.name)
        claim = await self.db.incidents.update_one(
            {"_id": incident["_id"], "$or": [
                {"analysis_attempted_at": {"$exists": False}},
                {"analysis_status": "UNAVAILABLE", "analysis_attempted_at": {"$lt": now - timedelta(seconds=60)},
                 "analysis_event_id": {"$ne": evidence.latest.probe["event_id"]}},
                {"analysis_status": "PENDING", "analysis_attempted_at": {"$lt": now - timedelta(seconds=90)},
                 "analysis_event_id": {"$ne": evidence.latest.probe["event_id"]}},
            ]},
            {"$set": {"analysis_attempted_at": now, "analysis_event_id": evidence.latest.probe["event_id"],
                      "analysis_status": "PENDING"}},
        )
        if claim.modified_count:
            await self.diagnose(evidence, incident, anomaly_result)
        return incident["incident_id"]

    async def diagnose(self, evidence, incident, anomaly_result):
        now = utc_now()
        result = None
        policy_context, recovery_history, emergency_stop = await self.coordinator.build_intelligence_policy_context(
            evidence.application,
            evidence.service_id,
            now,
            incident_id=incident["incident_id"],
        )
        try:
            if not evidence.fresh(now) or not await self.current_assignment(evidence):
                status = "INSUFFICIENT_DATA"
            elif evidence.latest.metrics:
                result = await self.client.analyze(
                    build_request(
                        evidence,
                        incident,
                        now,
                        policy_context=policy_context,
                        recovery_history=recovery_history,
                        emergency_stop=emergency_stop,
                    )
                )
                status = result["status"]
            else:
                result = await analyze_partial(
                    self.client,
                    evidence,
                    incident,
                    now,
                    policy_context=policy_context,
                    recovery_history=recovery_history,
                    emergency_stop=emergency_stop,
                )
                status = result["status"]
        except IntelligenceUnavailable:
            status = "UNAVAILABLE"
            await record_intelligence_unavailable_alert(
                self.db,
                now,
                application_id=evidence.application.application_id,
                incident_id=incident["incident_id"],
                reason="Intelligence analysis service unavailable",
            )
        except IntelligenceRejected:
            status = "ABSTAINED"
        if result is not None:
            await clear_intelligence_unavailable_alert(self.db, now)
            forecast = ((result.get("service_intelligence") or {}).get(evidence.service_id) or {}).get("3")
            if isinstance(forecast, dict):
                prob = forecast.get("failure_probability")
                expected = forecast.get("predicted_failures") if forecast.get("predicted_failures") is not None else forecast.get("expected_failures")
                high_risk = (
                    forecast.get("risk_level") in {"HIGH", "CRITICAL"}
                    or (isinstance(prob, (int, float)) and prob >= 0.7)
                    or (isinstance(expected, (int, float)) and expected >= 1)
                )
                if high_risk:
                    await self.alerts.raise_high_risk_prediction(
                        incident_id=incident["incident_id"],
                        application_id=evidence.application.application_id,
                        agent_id=evidence.application.agent_id,
                        risk_summary=forecast,
                        now=now,
                    )
        updated = await self.db.incidents.find_one_and_update(
            {"_id": incident["_id"]},
            {"$set": {
                "analysis_status": status, "analysis": result, "anomaly_trigger_result": anomaly_result,
                "analysis_inputs": {
                    "metrics": evidence.latest.metrics, "observed_at": evidence.latest.at,
                    "telemetry_event_ids": list(evidence.latest.supporting_ids),
                    "forecast_history_samples": len(evidence.history()), "verified_checks": trusted_checks(evidence, now),
                },
                "analyzed_at": utc_now(), "recovery_authorized": False, "execution_performed": False,
            }},
            return_document=ReturnDocument.AFTER,
        )
        if updated is not None:
            await self.coordinator.evaluate_incident_recovery(updated, evidence, utc_now())


async def run_diagnosis(mongo, client, interval_seconds: float, settings: Settings | None = None):
    while True:
        try:
            if mongo.initialized or await mongo.ready():
                repo = Repository(mongo.healops)
                diagnosis = Diagnosis(repo, client, settings)
                async for raw in repo.database.applications.find({"monitoring_mode": MonitoringMode.MANAGED.value}):
                    try:
                        app = await repo.application(raw["application_id"])
                        now = utc_now()
                        evidence = await read_evidence(repo.database, app, now) if app else None
                        if evidence:
                            await diagnosis.assess(evidence, now)
                    except (ValueError, KeyError, PyMongoError) as exc:
                        event(logging.WARNING, "diagnosis_application_failed", error_type=type(exc).__name__)
                await diagnosis.coordinator.tick(utc_now())
        except PyMongoError as exc:
            event(logging.WARNING, "diagnosis_scan_failed", error_type=type(exc).__name__)
        await asyncio.sleep(interval_seconds)
