
import time
import math
from concurrent.futures import ThreadPoolExecutor

from adapters.model_adapters import IntelligenceAdapters
from engine.evidence_fusion import normalize_evidence
from engine.calibration_store import CalibrationStore


COMPONENT_NAMES = {
    1: "anomaly_detection",
    2: "log_classification",
    3: "failure_forecasting",
    4: "root_cause_analysis",
    5: "recovery_recommendation",
    6: "uncertainty_assessment"
}


class HealOpsIntelligenceEngine:

    def __init__(self, adapters=None, calibration_store=None):

        self.adapters = adapters or IntelligenceAdapters()

        self.calibrations = (
            calibration_store or CalibrationStore()
        )

        self.pool = ThreadPoolExecutor(max_workers=3)

    def calibrate(
        self,
        application_id,
        service_id,
        healthy_samples
    ):

        profile = self.adapters.calibrate_anomaly(
            healthy_samples
        )

        self.calibrations.save(
            application_id,
            service_id,
            profile
        )

        return profile

    def analyze(self, request):

        started = time.perf_counter()

        application_id = request["application_id"]
        incident_id = request["incident_id"]
        symptom_service = request["service_id"]

        for identifier in [
            application_id,
            incident_id,
            symptom_service
        ]:
            if not isinstance(identifier, str) or not identifier.strip():
                raise ValueError("Invalid request identifier")

        services = request["services"]
        dependencies = request["dependencies"]
        snapshots = request["service_snapshots"]

        service_ids = {
            service["id"] for service in services
        }

        if len(service_ids) != len(services):
            raise ValueError("Duplicate service identity")

        if symptom_service not in service_ids:
            raise ValueError("Unknown symptom service")

        if not set(snapshots).issubset(service_ids):
            raise ValueError("Unknown snapshot service")

        emergency_stop = request["emergency_stop"]

        if type(emergency_stop) is not bool:
            raise ValueError("Invalid emergency stop flag")

        stage_results = {}
        graph_evidence = []
        health_states = {}
        direct_verified = {}

        # -----------------------------------------
        # MODELS 1, 2, 3: Parallel intelligence
        # -----------------------------------------

        for service_id, snapshot in snapshots.items():

            if (
                snapshot["application_id"] != application_id
                or snapshot["service_id"] != service_id
                or snapshot["incident_id"] != incident_id
            ):
                raise ValueError("Snapshot identity mismatch")

            observed_at = float(snapshot["observed_at"])

            age = time.time() - observed_at

            if not math.isfinite(age) or age < 0:
                raise ValueError("Invalid observation timestamp")

            if age > 60:
                health_states[service_id] = "UNKNOWN"
                continue

            health = snapshot["health"]

            if health not in {
                "HEALTHY", "FAILED", "DEGRADED", "UNKNOWN"
            }:
                raise ValueError("Invalid health state")

            health_states[service_id] = health

            profile = self.calibrations.load(
                application_id,
                service_id
            )

            anomaly_future = self.pool.submit(
                self.adapters.anomaly,
                snapshot["metrics"],
                profile
            )

            log_future = self.pool.submit(
                self.adapters.classify_logs,
                snapshot.get("logs", [])
            )

            forecast_future = self.pool.submit(
                self.adapters.forecast,
                snapshot.get("history", [])
            )

            m1 = anomaly_future.result()
            logs = log_future.result()
            m3 = forecast_future.result()

            # Prefer classified failure logs.
            failure_logs = [
                result for result in logs
                if result["status"] == "CLASSIFIED"
                and result["category"] != "NORMAL"
            ]

            categories = {
                result["category"]
                for result in failure_logs
            }

            # Conflicting failure categories remain unresolved.
            if len(categories) > 1:

                m2 = self.adapters.classify_log("")

            elif failure_logs:

                m2 = max(
                    failure_logs,
                    key=lambda result:
                    result.get("category_probability") or 0
                )

            elif logs:

                m2 = logs[-1]

            else:

                m2 = self.adapters.classify_log("")

            stage_results[service_id] = {
                1: m1,
                2: m2,
                3: m3,
                "all_log_results": logs,
                "observed_at": observed_at
            }

            # -------------------------------------
            # Prepare genuine graph evidence
            # -------------------------------------

            if m1["status"] == "ANOMALY":

                graph_evidence.append({
                    "service_id": service_id,
                    "type": "ANOMALY_DETECTION",
                    "state": "FAILURE",
                    "confidence": 1.0,
                    "message": "Binary anomaly detector signal"
                })

            elif m1["status"] == "WARNING":

                graph_evidence.append({
                    "service_id": service_id,
                    "type": "ANOMALY_DETECTION",
                    "state": "WARNING",
                    "confidence": 1.0,
                    "message": "Detector warning"
                })

            if (
                m2["status"] == "CLASSIFIED"
                and m2["category"] != "NORMAL"
                and m2["category_probability"] is not None
            ):

                graph_evidence.append({
                    "service_id": service_id,
                    "type": "LOG_CLASSIFICATION",
                    "state": "FAILURE",
                    "confidence": m2["category_probability"],
                    "message": m2["category"]
                })

            # Forecast warnings never become direct failures.
            if (
                m3["status"] == "FORECAST_GENERATED"
                and m3["risk_level"] in {
                    "POSSIBLE", "ELEVATED", "HIGH"
                }
            ):

                graph_evidence.append({
                    "service_id": service_id,
                    "type": "FORECAST_WARNING",
                    "state": "WARNING",
                    "confidence": 1.0,
                    "message": m3["risk_level"]
                })

            # Direct observations must originate from
            # the trusted monitoring backend.
            verified_failure = False

            allowed_check_types = {
                "HEALTH_CHECK",
                "RESOURCE_CHECK",
                "CONFIGURATION_CHECK",
                "DATABASE_CHECK",
                "PROCESS_CHECK",
                "NETWORK_CHECK"
            }

            for check in snapshot.get("direct_checks", []):

                if check["type"] not in allowed_check_types:
                    raise ValueError("Unsupported direct check")

                if check["state"] not in {"FAILURE", "HEALTHY"}:
                    raise ValueError("Invalid direct check state")

                if check.get("verified") is not True:
                    continue

                check_age = time.time() - float(
                    check["observed_at"]
                )

                if not math.isfinite(check_age):
                    raise ValueError("Invalid check timestamp")

                if not 0 <= check_age <= 60:
                    continue

                graph_evidence.append({
                    "service_id": service_id,
                    "type": check["type"],
                    "state": check["state"],
                    "confidence": 1.0,
                    "message": check.get("message", "")
                })

                if check["state"] == "FAILURE":
                    verified_failure = True

            direct_verified[service_id] = verified_failure

        # -----------------------------------------
        # MODEL 4: Root cause analysis
        # -----------------------------------------

        m4 = self.adapters.diagnose(
            services,
            dependencies,
            health_states,
            graph_evidence
        )

        root_service = symptom_service

        if (
            m4["status"] == "ROOT_CAUSE_IDENTIFIED"
            and len(m4["root_causes"]) == 1
        ):

            root_service = m4["root_causes"][0]["service_id"]

        root_results = stage_results.get(root_service, {})

        root_log = root_results.get(2, {})

        category = (
            root_log.get("category", "UNKNOWN")
            if root_log.get("status") == "CLASSIFIED"
            else "UNKNOWN"
        )

        # -----------------------------------------
        # MODEL 5: Recovery recommendation
        # -----------------------------------------

        policy = request.get(
            "policies", {}
        ).get(root_service, {})

        recovery_context = {
            "application_id": application_id,
            "service_id": root_service,
            "failure_category": category,
            "registered_service": policy.get(
                "registered_service", False
            ),
            "allowed_actions": policy.get(
                "allowed_actions", []
            ),
            "available_actions": policy.get(
                "available_actions", []
            ),
            "approved_actions": policy.get(
                "approved_actions", []
            ),
            "verified_backup": policy.get(
                "verified_backup", False
            ),
            "attempts": policy.get("attempts", 0),
            "seconds_since_last_attempt": policy.get(
                "seconds_since_last_attempt", 0
            ),
            "emergency_stop": emergency_stop,
            "diagnosis_status": m4["status"]
        }

        history = [
            record
            for record in request.get("recovery_history", [])
            if record.get("application_id") == application_id
            and record.get("service_id") == root_service
        ]

        m5 = self.adapters.recommend(
            recovery_context,
            history
        )

        # -----------------------------------------
        # MODEL 6: Uncertainty and abstention
        # -----------------------------------------

        normalized = {}

        for number in [1, 2, 3]:

            if number not in root_results:
                continue

            normalized[COMPONENT_NAMES[number]] = (
                normalize_evidence(
                    number,
                    root_results[number],
                    root_service,
                    incident_id,
                    time.time() - root_results["observed_at"]
                )
            )

        for number, result in [(4, m4), (5, m5)]:

            normalized[COMPONENT_NAMES[number]] = (
                normalize_evidence(
                    number,
                    result,
                    root_service,
                    incident_id,
                    time.perf_counter() - started
                )
            )

        decision_context = {
            "application_id": application_id,
            "service_id": root_service,
            "incident_id": incident_id,
            "failure_category": category,
            "root_cause_status": m4["status"],
            "recovery_status": m5["status"],
            "recommended_action": m5["recommended_action"],
            "direct_failure_verified": direct_verified.get(
                root_service, False
            ),
            "emergency_stop": emergency_stop
        }

        m6 = self.adapters.assess(
            decision_context,
            normalized
        )

        # Never pass stale observations to policy evaluation.
        final_status = m6["status"]
        guard_reasons = []

        if final_status == "PROCEED_TO_POLICY_CHECK":

            root_age = time.time() - root_results.get(
                "observed_at", 0
            )

            if root_age > 60:
                guard_reasons.append("Root observations expired")

            fresh_failure_checks = [
                check
                for check in snapshots.get(
                    root_service, {}
                ).get("direct_checks", [])
                if check.get("verified") is True
                and check.get("state") == "FAILURE"
                and 0 <= time.time() - float(
                    check["observed_at"]
                ) <= 60
            ]

            if (
                not direct_verified.get(root_service, False)
                or not fresh_failure_checks
            ):
                guard_reasons.append(
                    "Fresh direct failure not verified"
                )

            if emergency_stop:
                guard_reasons.append("Emergency stop active")

            if guard_reasons:
                final_status = "ABSTAIN"

        return {
            "application_id": application_id,
            "incident_id": incident_id,
            "symptom_service": symptom_service,
            "root_service": root_service,
            "failure_category": category,
            "status": final_status,
            "recommended_action": (
                m5["recommended_action"]
                if final_status == "PROCEED_TO_POLICY_CHECK"
                else None
            ),
            "service_intelligence": stage_results,
            "root_cause_analysis": m4,
            "recovery_recommendation": m5,
            "uncertainty_assessment": m6,
            "normalized_evidence": normalized,
            "graph_evidence": graph_evidence,
            "guard_reasons": guard_reasons,
            "recovery_authorized": False,
            "execution_performed": False,
            "processing_time_ms": round(
                (time.perf_counter() - started) * 1000, 3
            )
        }

    def close(self):
        self.pool.shutdown(wait=True)
