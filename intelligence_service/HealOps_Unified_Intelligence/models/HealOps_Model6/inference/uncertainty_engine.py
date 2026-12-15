import math

MODEL_ID = 'healops_model_6'
MODEL_VERSION = '1.0.0'
UNCERTAINTY_CONFIG = {'model_id': 'healops_model_6', 'version': '1.0.0', 'architecture': 'EVIDENCE_FUSION_AND_SELECTIVE_ABSTENTION', 'evidence_weights': {'anomaly_detection': 0.15, 'log_classification': 0.2, 'failure_forecasting': 0.05, 'root_cause_analysis': 0.4, 'recovery_recommendation': 0.2}, 'minimum_evidence_completeness': 0.8, 'minimum_root_cause_score': 0.65, 'minimum_log_confidence': 0.55, 'minimum_decision_score': 0.7, 'maximum_evidence_age_seconds': 60, 'require_root_cause': True, 'require_recovery_recommendation': True, 'require_direct_failure_evidence': True, 'abstain_on_conflict': True, 'abstain_on_multiple_root_causes': True, 'direct_recovery_authorization': False}
EXPECTED_MODELS = {'anomaly_detection': 'healops_model_1', 'log_classification': 'healops_model_2', 'failure_forecasting': 'healops_model_3', 'root_cause_analysis': 'healops_model_4', 'recovery_recommendation': 'healops_model_5'}
VALID_FAILURE_CATEGORIES = {'STORAGE_FAILURE', 'PERMISSION_ERROR', 'MEMORY_PRESSURE', 'API_FAILURE', 'RESOURCE_MISSING', 'DEPENDENCY_FAILURE', 'DATABASE_FAILURE', 'CONFIGURATION_ERROR', 'CPU_OVERLOAD', 'TIMEOUT', 'NETWORK_FAILURE', 'NORMAL', 'UNKNOWN'}
VALID_ROOT_STATUSES = {'MULTIPLE_ROOT_CAUSES', 'NO_FAILURE_DETECTED', 'ABSTAIN', 'ROOT_CAUSE_IDENTIFIED'}
VALID_RECOVERY_STATUSES = {'RECOVERY_RECOMMENDED', 'ABSTAIN', 'BLOCKED', 'NO_RECOVERY_REQUIRED'}
VALID_SIGNAL_STATES = {'SUPPORTS_HEALTHY', 'UNAVAILABLE', 'UNCERTAIN', 'SUPPORTS_FAILURE'}

def validate_normalized_evidence(evidence):

    if not isinstance(evidence, dict):
        raise ValueError("Invalid evidence object")

    validated = {}

    for component, item in evidence.items():

        if component not in EXPECTED_MODELS:
            raise ValueError("Unknown intelligence component")

        if not isinstance(item, dict):
            raise ValueError("Invalid model evidence")

        required = {
            "model_id",
            "state",
            "score",
            "age_seconds",
            "service_id",
            "incident_id"
        }

        if not required.issubset(item):
            raise ValueError("Incomplete model evidence")

        if item["model_id"] != EXPECTED_MODELS[component]:
            raise ValueError("Model identity mismatch")

        if item["state"] not in VALID_SIGNAL_STATES:
            raise ValueError("Invalid evidence state")

        for field in ["service_id", "incident_id"]:

            if (
                not isinstance(item[field], str)
                or not item[field].strip()
            ):
                raise ValueError("Invalid evidence identifier")

        score = float(item["score"])
        age = float(item["age_seconds"])

        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("Invalid evidence score")

        if not math.isfinite(age) or age < 0:
            raise ValueError("Invalid evidence age")

        if item.get("recovery_authorized", False) is not False:
            raise ValueError("Unauthorized recovery claim")

        validated[component] = {
            **item,
            "score": score,
            "age_seconds": age
        }

    return validated


def filter_fresh_evidence(evidence):

    fresh = {}
    stale = []

    maximum_age = UNCERTAINTY_CONFIG[
        "maximum_evidence_age_seconds"
    ]

    for component, item in evidence.items():

        if item["age_seconds"] > maximum_age:
            stale.append(component)

        elif item["state"] != "UNAVAILABLE":
            fresh[component] = item

    return fresh, stale


def calculate_evidence_completeness(evidence):

    weights = UNCERTAINTY_CONFIG[
        "evidence_weights"
    ]

    return round(
        sum(
            weights[component]
            for component in evidence
        ),
        4
    )


def detect_evidence_conflicts(evidence):

    conflicts = []

    service_ids = {
        item["service_id"]
        for item in evidence.values()
    }

    incident_ids = {
        item["incident_id"]
        for item in evidence.values()
    }

    if len(service_ids) > 1:
        conflicts.append("Service identity mismatch")

    if len(incident_ids) > 1:
        conflicts.append("Incident identity mismatch")

    failure_signals = []
    healthy_signals = []

    # Forecasts describe future risk and should not
    # contradict current health merely by predicting risk.

    current_state_components = [
        "anomaly_detection",
        "log_classification",
        "root_cause_analysis"
    ]

    for component in current_state_components:

        item = evidence.get(component)

        if item is None:
            continue

        if item["state"] == "SUPPORTS_FAILURE":
            failure_signals.append(component)

        elif item["state"] == "SUPPORTS_HEALTHY":
            healthy_signals.append(component)

    if failure_signals and healthy_signals:

        conflicts.append(
            "Current failure and healthy evidence disagree"
        )

    return conflicts


def calculate_decision_score(evidence):

    weights = UNCERTAINTY_CONFIG[
        "evidence_weights"
    ]

    score = 0.0
    contributions = {}

    for component, weight in weights.items():

        item = evidence.get(component)

        contribution = 0.0

        if (
            item is not None
            and item["state"] == "SUPPORTS_FAILURE"
        ):

            contribution = (
                weight * item["score"]
            )

        contributions[component] = round(
            contribution, 4
        )

        score += contribution

    return round(score, 4), contributions


def validate_decision_context(context):

    if not isinstance(context, dict):
        raise ValueError("Invalid decision context")

    required = {
        "application_id",
        "service_id",
        "incident_id",
        "failure_category",
        "root_cause_status",
        "recovery_status",
        "recommended_action",
        "direct_failure_verified",
        "emergency_stop"
    }

    if not required.issubset(context):
        raise ValueError("Incomplete decision context")

    for field in [
        "application_id",
        "service_id",
        "incident_id"
    ]:

        if (
            not isinstance(context[field], str)
            or not context[field].strip()
        ):
            raise ValueError("Invalid context identifier")

    if context["failure_category"] not in VALID_FAILURE_CATEGORIES:
        raise ValueError("Invalid failure category")

    if context["root_cause_status"] not in VALID_ROOT_STATUSES:
        raise ValueError("Invalid root cause status")

    if context["recovery_status"] not in VALID_RECOVERY_STATUSES:
        raise ValueError("Invalid recovery status")

    for field in [
        "direct_failure_verified",
        "emergency_stop"
    ]:

        if type(context[field]) is not bool:
            raise ValueError("Invalid safety flag")

    action = context["recommended_action"]

    if action is not None:

        if not isinstance(action, str) or not action.strip():
            raise ValueError("Invalid recommended action")

    if (
        context["recovery_status"] == "RECOVERY_RECOMMENDED"
        and action is None
    ):
        raise ValueError("Missing recommended action")

    return context


def assess_uncertainty(context, evidence):

    def response(status, reasons, completeness=0.0,
                 score=0.0, contributions=None, stale=None):

        return {
            "model_id": MODEL_ID,
            "version": MODEL_VERSION,
            "status": status,
            "reasons": reasons,
            "evidence_completeness": completeness,
            "decision_score": score,
            "score_type": "HEURISTIC_EVIDENCE_SCORE",
            "contributions": contributions or {},
            "stale_components": stale or [],
            "recovery_authorized": False,
            "execution_performed": False,
            "recommended_next_step": {
                "PROCEED_TO_POLICY_CHECK":
                    "EVALUATE_BACKEND_POLICY",
                "NO_ACTION_REQUIRED":
                    "CONTINUE_MONITORING",
                "MONITOR_ONLY":
                    "CONTINUE_MONITORING",
                "BLOCKED":
                    "STOP_RECOVERY",
                "ABSTAIN":
                    "MANUAL_REVIEW"
            }[status]
        }

    try:

        context = validate_decision_context(context)

        if context["emergency_stop"]:
            return response(
                "BLOCKED", ["Emergency stop active"]
            )

        if context["recovery_status"] == "BLOCKED":
            return response(
                "BLOCKED", ["Recovery policy blocked action"]
            )

        validated = validate_normalized_evidence(evidence)

        fresh, stale = filter_fresh_evidence(validated)

        completeness = calculate_evidence_completeness(fresh)

        score, contributions = calculate_decision_score(fresh)

        def finish(status, reasons):

            return response(
                status, reasons, completeness,
                score, contributions, stale
            )

        conflicts = detect_evidence_conflicts(fresh)

        for item in fresh.values():

            if item["service_id"] != context["service_id"]:
                conflicts.append("Context service mismatch")

            if item["incident_id"] != context["incident_id"]:
                conflicts.append("Context incident mismatch")

        if conflicts:
            return finish(
                "ABSTAIN", sorted(set(conflicts))
            )

        root = fresh.get("root_cause_analysis", {})
        log = fresh.get("log_classification", {})
        recovery = fresh.get("recovery_recommendation", {})
        forecast = fresh.get("failure_forecasting", {})

        current_failure = any(
            fresh.get(component, {}).get("state")
            == "SUPPORTS_FAILURE"

            for component in [
                "anomaly_detection",
                "log_classification",
                "root_cause_analysis"
            ]
        )

        if context["root_cause_status"] == "MULTIPLE_ROOT_CAUSES":
            return finish(
                "ABSTAIN",
                ["Multiple unresolved root causes"]
            )

        if (
            context["failure_category"] == "NORMAL"
            and context["root_cause_status"]
                == "NO_FAILURE_DETECTED"
            and context["recovery_status"]
                == "NO_RECOVERY_REQUIRED"
            and not context["direct_failure_verified"]
            and not current_failure
            and root.get("state") == "SUPPORTS_HEALTHY"
        ):

            if forecast.get("state") == "SUPPORTS_FAILURE":
                return finish(
                    "MONITOR_ONLY",
                    ["Future risk detected without current failure"]
                )

            if completeness >= UNCERTAINTY_CONFIG[
                "minimum_evidence_completeness"
            ]:
                return finish(
                    "NO_ACTION_REQUIRED",
                    ["Available evidence supports healthy state"]
                )

        reasons = []

        if context["failure_category"] in {
            "UNKNOWN", "NORMAL", "PERMISSION_ERROR"
        }:
            reasons.append(
                "Failure category requires investigation"
            )

        if not context["direct_failure_verified"]:
            reasons.append("Direct failure not verified")

        if context["root_cause_status"] != "ROOT_CAUSE_IDENTIFIED":
            reasons.append("Root cause not established")

        if context["recovery_status"] != "RECOVERY_RECOMMENDED":
            reasons.append("Recovery recommendation unavailable")

        if completeness < UNCERTAINTY_CONFIG[
            "minimum_evidence_completeness"
        ]:
            reasons.append("Insufficient evidence completeness")

        if (
            root.get("state") != "SUPPORTS_FAILURE"
            or root.get("score", 0) < UNCERTAINTY_CONFIG[
                "minimum_root_cause_score"
            ]
        ):
            reasons.append("Insufficient root cause evidence")

        if (
            log.get("state") != "SUPPORTS_FAILURE"
            or log.get("score", 0) < UNCERTAINTY_CONFIG[
                "minimum_log_confidence"
            ]
        ):
            reasons.append("Insufficient log classification evidence")

        if recovery.get("state") != "SUPPORTS_FAILURE":
            reasons.append("Recovery evidence unavailable")

        if score < UNCERTAINTY_CONFIG[
            "minimum_decision_score"
        ]:
            reasons.append("Decision score below threshold")

        # Cross-check category and action supplied by adapters.
        if log.get("category") != context["failure_category"]:
            reasons.append("Failure category mismatch")

        if recovery.get("recommended_action") != context[
            "recommended_action"
        ]:
            reasons.append("Recovery action mismatch")

        if reasons:
            return finish("ABSTAIN", reasons)

        return finish(
            "PROCEED_TO_POLICY_CHECK",
            [
                "Direct failure verified",
                "Root cause evidence sufficient",
                "Recovery recommendation consistent",
                "Independent backend policy evaluation required"
            ]
        )

    except (
        ValueError, TypeError, KeyError,
        AttributeError, OverflowError
    ):

        return response(
            "ABSTAIN",
            ["Invalid decision context or evidence"]
        )




class UncertaintyEngine:

    model_id = MODEL_ID
    version = MODEL_VERSION

    def predict(self, context, evidence):

        return assess_uncertainty(context, evidence)
