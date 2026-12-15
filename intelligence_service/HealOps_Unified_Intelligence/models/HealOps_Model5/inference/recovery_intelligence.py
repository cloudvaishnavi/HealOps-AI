
import math
import numpy as np

from datetime import datetime, timezone
from collections import defaultdict

MODEL_ID = 'healops_model_5'
MODEL_VERSION = '1.0.0'
RECOVERY_ACTIONS = {'RESTART_SERVICE': {'risk': 'MEDIUM', 'requires_backup': False, 'requires_approval': False}, 'RECONNECT_DATABASE': {'risk': 'LOW', 'requires_backup': False, 'requires_approval': False}, 'RESTORE_RESOURCE': {'risk': 'MEDIUM', 'requires_backup': True, 'requires_approval': False}, 'ROLLBACK_CONFIGURATION': {'risk': 'MEDIUM', 'requires_backup': True, 'requires_approval': False}, 'RETRY_WITH_BACKOFF': {'risk': 'LOW', 'requires_backup': False, 'requires_approval': False}, 'SWITCH_TO_BACKUP': {'risk': 'MEDIUM', 'requires_backup': False, 'requires_approval': True}, 'ENABLE_CIRCUIT_BREAKER': {'risk': 'MEDIUM', 'requires_backup': False, 'requires_approval': False}, 'REDUCE_WORKLOAD': {'risk': 'MEDIUM', 'requires_backup': False, 'requires_approval': True}, 'SCALE_SERVICE': {'risk': 'HIGH', 'requires_backup': False, 'requires_approval': True}, 'ROTATE_LOGS': {'risk': 'MEDIUM', 'requires_backup': False, 'requires_approval': True}, 'RELOAD_CONFIGURATION': {'risk': 'MEDIUM', 'requires_backup': False, 'requires_approval': True}, 'MANUAL_INVESTIGATION': {'risk': 'NONE', 'requires_backup': False, 'requires_approval': True}}
BLOCKED_ACTIONS = {'DELETE_DATABASE', 'DELETE_APPLICATION', 'EXECUTE_ARBITRARY_COMMAND', 'MODIFY_PRODUCTION_CODE', 'DISABLE_SECURITY', 'DELETE_USER_DATA'}
FAILURE_RECOVERY_MAP = {'API_FAILURE': ['RESTART_SERVICE', 'SWITCH_TO_BACKUP', 'ENABLE_CIRCUIT_BREAKER'], 'DATABASE_FAILURE': ['RECONNECT_DATABASE', 'RESTART_SERVICE', 'SWITCH_TO_BACKUP'], 'RESOURCE_MISSING': ['RESTORE_RESOURCE', 'SWITCH_TO_BACKUP'], 'CONFIGURATION_ERROR': ['ROLLBACK_CONFIGURATION', 'RELOAD_CONFIGURATION'], 'TIMEOUT': ['RETRY_WITH_BACKOFF', 'ENABLE_CIRCUIT_BREAKER', 'SWITCH_TO_BACKUP'], 'MEMORY_PRESSURE': ['REDUCE_WORKLOAD', 'RESTART_SERVICE', 'SCALE_SERVICE'], 'CPU_OVERLOAD': ['REDUCE_WORKLOAD', 'SCALE_SERVICE'], 'NETWORK_FAILURE': ['RETRY_WITH_BACKOFF', 'SWITCH_TO_BACKUP', 'ENABLE_CIRCUIT_BREAKER'], 'DEPENDENCY_FAILURE': ['ENABLE_CIRCUIT_BREAKER', 'SWITCH_TO_BACKUP', 'RETRY_WITH_BACKOFF'], 'PERMISSION_ERROR': ['MANUAL_INVESTIGATION'], 'STORAGE_FAILURE': ['ROTATE_LOGS', 'SWITCH_TO_BACKUP'], 'UNKNOWN': ['MANUAL_INVESTIGATION'], 'NORMAL': []}
RECOVERY_CONFIG = {'model_id': 'healops_model_5', 'version': '1.0.0', 'architecture': 'ADAPTIVE_BAYESIAN_RECOVERY_RANKING', 'maximum_attempts': 3, 'cooldown_seconds': 30, 'minimum_history_samples': 5, 'bayesian_prior_alpha': 1.0, 'bayesian_prior_beta': 1.0, 'ranking_weights': {'historical_success': 0.45, 'policy_relevance': 0.3, 'execution_duration': 0.1, 'safety': 0.15}, 'risk_scores': {'NONE': 1.0, 'LOW': 1.0, 'MEDIUM': 0.65, 'HIGH': 0.25}, 'require_verified_outcomes': True, 'require_registered_service': True, 'require_allowed_action': True, 'require_verified_backup': True, 'unknown_failure_abstention': True, 'direct_recovery_authorization': False}

def validate_recovery_record(record):

    required = {
        "incident_id",
        "application_id",
        "service_id",
        "failure_category",
        "action",
        "success",
        "duration_seconds",
        "verified",
        "timestamp"
    }

    if not isinstance(record, dict):
        raise ValueError("Invalid history record")

    if not required.issubset(record):
        raise ValueError("Missing recovery fields")

    for field in [
        "incident_id",
        "application_id",
        "service_id"
    ]:
        if (
            not isinstance(record[field], str)
            or not record[field].strip()
        ):
            raise ValueError("Invalid identifier")

    if record["failure_category"] not in FAILURE_RECOVERY_MAP:
        raise ValueError("Invalid failure category")

    if record["action"] not in RECOVERY_ACTIONS:
        raise ValueError("Invalid recovery action")

    if record["action"] == "MANUAL_INVESTIGATION":
        raise ValueError("Not an executable recovery action")

    if type(record["success"]) is not bool:
        raise ValueError("Invalid success value")

    if record["verified"] is not True:
        raise ValueError("Unverified recovery outcome")

    duration = float(record["duration_seconds"])

    if not math.isfinite(duration) or duration < 0:
        raise ValueError("Invalid duration")

    timestamp = datetime.fromisoformat(
        record["timestamp"].replace("Z", "+00:00")
    )

    if timestamp.tzinfo is None:
        raise ValueError("Timezone required")

    if timestamp > datetime.now(timezone.utc):
        raise ValueError("Future recovery outcome")

    validated = dict(record)

    validated["duration_seconds"] = duration

    return validated


def prepare_recovery_history(history):

    if not isinstance(history, list):
        raise ValueError("History must be a list")

    accepted = []
    rejected = []
    seen = set()

    for record in history:

        try:
            item = validate_recovery_record(record)

            key = (
                item["application_id"],
                item["incident_id"],
                item["service_id"],
                item["action"]
            )

            if key in seen:
                raise ValueError("Duplicate recovery outcome")

            seen.add(key)
            accepted.append(item)

        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OverflowError
        ) as error:

            rejected.append({
                "reason": str(error)
            })

    return accepted, rejected


def calculate_recovery_statistics(
    history,
    application_id,
    service_id,
    failure_category,
    action
):

    relevant = [
        record for record in history

        if record["application_id"] == application_id
        and record["service_id"] == service_id
        and record["failure_category"] == failure_category
        and record["action"] == action
    ]

    successes = sum(
        record["success"]
        for record in relevant
    )

    attempts = len(relevant)
    failures = attempts - successes

    alpha = RECOVERY_CONFIG["bayesian_prior_alpha"]
    beta = RECOVERY_CONFIG["bayesian_prior_beta"]

    estimated_success = (
        successes + alpha
    ) / (
        attempts + alpha + beta
    )

    successful_durations = [
        record["duration_seconds"]
        for record in relevant
        if record["success"]
    ]

    mean_duration = (
        float(np.mean(successful_durations))
        if successful_durations
        else None
    )

    minimum_samples = (
        RECOVERY_CONFIG["minimum_history_samples"]
    )

    history_status = (
        "SUFFICIENT_HISTORY"
        if attempts >= minimum_samples
        else "LIMITED_HISTORY"
        if attempts > 0
        else "COLD_START"
    )

    return {
        "action": action,
        "attempts": attempts,
        "successes": int(successes),
        "failures": int(failures),

        "observed_success_rate": (
            round(successes / attempts, 4)
            if attempts
            else None
        ),

        "estimated_success_rate":
            round(estimated_success, 4),

        "mean_successful_duration_seconds":
            mean_duration,

        "history_status": history_status,

        "history_scope":
            "APPLICATION_SERVICE_FAILURE_ACTION"
    }


def validate_recovery_context(context):

    if not isinstance(context, dict):
        raise ValueError("Invalid recovery context")

    required = {
        "application_id",
        "service_id",
        "failure_category",
        "registered_service",
        "allowed_actions",
        "emergency_stop",
        "attempts",
        "seconds_since_last_attempt",
        "verified_backup",
        "approved_actions",
        "available_actions",
        "diagnosis_status"
    }

    if not required.issubset(context):
        raise ValueError("Missing recovery context fields")

    for field in ["application_id", "service_id"]:
        if (
            not isinstance(context[field], str)
            or not context[field].strip()
        ):
            raise ValueError("Invalid identifier")

    for field in [
        "registered_service",
        "emergency_stop",
        "verified_backup"
    ]:
        if type(context[field]) is not bool:
            raise ValueError("Invalid boolean field")

    for field in [
        "allowed_actions",
        "approved_actions",
        "available_actions"
    ]:
        if not isinstance(context[field], list):
            raise ValueError("Invalid action list")

        if not all(
            isinstance(action, str)
            for action in context[field]
        ):
            raise ValueError("Invalid action identifier")

    if (
        type(context["attempts"]) is not int
        or context["attempts"] < 0
    ):
        raise ValueError("Invalid attempt count")

    elapsed = float(
        context["seconds_since_last_attempt"]
    )

    if not math.isfinite(elapsed) or elapsed < 0:
        raise ValueError("Invalid cooldown duration")

    if context["failure_category"] not in FAILURE_RECOVERY_MAP:
        raise ValueError("Unsupported failure category")

    return context


def check_action_safety(action, context):

    reasons = []

    if action in BLOCKED_ACTIONS:
        return False, ["Explicitly prohibited action"]

    if action not in RECOVERY_ACTIONS:
        return False, ["Unregistered action"]

    policy = RECOVERY_ACTIONS[action]

    if action not in context["allowed_actions"]:
        reasons.append("Action not permitted by policy")

    if action not in context["available_actions"]:
        reasons.append("Recovery capability unavailable")

    if (
        policy["requires_backup"]
        and not context["verified_backup"]
    ):
        reasons.append("Verified backup unavailable")

    if (
        policy["requires_approval"]
        and action not in context["approved_actions"]
    ):
        reasons.append("Human approval required")

    if context["emergency_stop"]:
        reasons.append("Emergency stop active")

    if not context["registered_service"]:
        reasons.append("Unregistered service")

    if context["attempts"] >= RECOVERY_CONFIG["maximum_attempts"]:
        reasons.append("Maximum attempts reached")

    if (
        context["attempts"] > 0
        and context["seconds_since_last_attempt"]
        < RECOVERY_CONFIG["cooldown_seconds"]
    ):
        reasons.append("Recovery cooldown active")

    return not reasons, reasons


def rank_recovery_actions(context, history):

    category = context["failure_category"]

    actions = FAILURE_RECOVERY_MAP[category]

    weights = RECOVERY_CONFIG["ranking_weights"]

    candidates = []
    blocked = []

    for index, action in enumerate(actions):

        if action == "MANUAL_INVESTIGATION":
            continue

        safe, reasons = check_action_safety(
            action, context
        )

        if not safe:

            blocked.append({
                "action": action,
                "reasons": reasons
            })

            continue

        statistics = calculate_recovery_statistics(
            history,
            context["application_id"],
            context["service_id"],
            category,
            action
        )

        historical_success = (
            statistics["estimated_success_rate"]
        )

        policy_relevance = (
            1.0 - index / max(len(actions), 1)
        )

        duration = statistics[
            "mean_successful_duration_seconds"
        ]

        duration_score = (
            1.0 / (1.0 + duration / 30.0)
            if duration is not None
            else 0.5
        )

        risk = RECOVERY_ACTIONS[action]["risk"]

        safety_score = RECOVERY_CONFIG[
            "risk_scores"
        ][risk]

        score = (
            weights["historical_success"]
            * historical_success

            + weights["policy_relevance"]
            * policy_relevance

            + weights["execution_duration"]
            * duration_score

            + weights["safety"]
            * safety_score
        )

        candidates.append({
            "action": action,
            "ranking_score": round(score, 4),
            "risk": risk,
            "statistics": statistics,
            "policy_relevance": round(
                policy_relevance, 4
            ),
            "duration_score": round(
                duration_score, 4
            ),
            "safety_score": safety_score,
            "requires_backup":
                RECOVERY_ACTIONS[action]["requires_backup"],
            "requires_approval":
                RECOVERY_ACTIONS[action]["requires_approval"]
        })

    candidates.sort(
        key=lambda item: (
            -item["ranking_score"],
            item["action"]
        )
    )

    return candidates, blocked


def recommend_recovery(context, history=None):

    def response(
        status,
        reason,
        recommendations=None,
        blocked=None,
        accepted=0,
        rejected=0
    ):

        recommendations = recommendations or []

        return {
            "model_id": MODEL_ID,
            "version": MODEL_VERSION,
            "status": status,
            "reason": reason,

            "recommended_action": (
                recommendations[0]["action"]
                if recommendations
                else None
            ),

            "ranked_actions": recommendations,
            "blocked_actions": blocked or [],

            "accepted_history_records": accepted,
            "rejected_history_records": rejected,

            "score_type": "HEURISTIC_RECOVERY_RANKING",

            "recovery_authorized": False,
            "execution_performed": False,

            "recommended_next_step": (
                "EVALUATE_RECOVERY_POLICY"
                if recommendations
                else "CONTINUE_MONITORING"
                if status == "NO_RECOVERY_REQUIRED"
                else "MANUAL_REVIEW"
            )
        }

    try:

        context = validate_recovery_context(context)

        if context["emergency_stop"]:
            return response(
                "BLOCKED",
                "Emergency stop active"
            )

        if not context["registered_service"]:
            return response(
                "BLOCKED",
                "Service is not registered"
            )

        if context["failure_category"] == "NORMAL":

            if context["diagnosis_status"] != "NO_FAILURE_DETECTED":
                return response(
                    "ABSTAIN",
                    "Conflicting diagnosis and failure category"
                )

            return response(
                "NO_RECOVERY_REQUIRED",
                "No failure detected"
            )

        if context["failure_category"] in {
            "UNKNOWN",
            "PERMISSION_ERROR"
        }:
            return response(
                "ABSTAIN",
                "Manual investigation required"
            )

        if context["diagnosis_status"] != "ROOT_CAUSE_IDENTIFIED":
            return response(
                "ABSTAIN",
                "Root cause not individually established"
            )

        if context["attempts"] >= RECOVERY_CONFIG["maximum_attempts"]:
            return response(
                "BLOCKED",
                "Maximum recovery attempts reached"
            )

        if (
            context["attempts"] > 0
            and context["seconds_since_last_attempt"]
            < RECOVERY_CONFIG["cooldown_seconds"]
        ):
            return response(
                "BLOCKED",
                "Recovery cooldown active"
            )

        accepted, rejected = prepare_recovery_history(
            [] if history is None else history
        )

        ranked, blocked = rank_recovery_actions(
            context, accepted
        )

        if not ranked:

            return response(
                "ABSTAIN",
                "No permitted recovery action available",
                blocked=blocked,
                accepted=len(accepted),
                rejected=len(rejected)
            )

        return response(
            "RECOVERY_RECOMMENDED",
            "Ranked using policy relevance, safety and history",
            recommendations=ranked,
            blocked=blocked,
            accepted=len(accepted),
            rejected=len(rejected)
        )

    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError
    ):

        return response(
            "ABSTAIN",
            "Invalid recovery context or history"
        )




class RecoveryIntelligence:

    model_id = MODEL_ID
    version = MODEL_VERSION

    def predict(self, context, history=None):

        return recommend_recovery(
            context, history
        )
