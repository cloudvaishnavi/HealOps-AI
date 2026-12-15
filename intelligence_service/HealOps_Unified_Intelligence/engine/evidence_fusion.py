
import math


def bounded_score(value):

    value = float(value)

    if not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("Invalid normalized evidence score")

    return value


def normalize_evidence(
    model_number,
    result,
    service_id,
    incident_id,
    age_seconds
):

    if result.get("model_id") != f"healops_model_{model_number}":
        raise ValueError("Model identity mismatch")

    if result.get("recovery_authorized") is not False:
        raise ValueError("Unauthorized recovery claim")

    age_seconds = float(age_seconds)

    if not math.isfinite(age_seconds) or age_seconds < 0:
        raise ValueError("Invalid evidence age")

    state = "UNAVAILABLE"
    score = 0.0
    score_source = "NO_USABLE_SCORE"

    extra = {}
    status = result.get("status")

    # MODEL 1: Anomaly detection
    if model_number == 1:

        if status == "ANOMALY":

            state = "SUPPORTS_FAILURE"

            # Binary detector evidence, NOT a probability.
            score = float(
                result.get("statistical_alert") is True
                or result.get("health_alert") is True
            )

            score_source = "BINARY_DETECTOR_SIGNAL"

        elif status == "HEALTHY":

            state = "SUPPORTS_HEALTHY"
            score_source = "DETECTOR_STATUS"

        elif status == "WARNING":

            state = "UNCERTAIN"
            score_source = "DETECTOR_WARNING"

    # MODEL 2: Log classification
    elif model_number == 2:

        category = result.get("category", "UNKNOWN")
        extra["category"] = category

        if status == "CLASSIFIED":

            probability = result.get("category_probability")

            if probability is not None:

                score = bounded_score(probability)
                score_source = "RETURNED_CATEGORY_ML_PROBABILITY"

                state = (
                    "SUPPORTS_HEALTHY"
                    if category == "NORMAL"
                    else "SUPPORTS_FAILURE"
                )

            else:
                state = "UNCERTAIN"

        elif status == "ABSTAIN":
            state = "UNCERTAIN"

    # MODEL 3: Forecasting
    elif model_number == 3:

        risk = result.get("risk_level", "UNKNOWN")
        extra["risk_level"] = risk

        if status == "FORECAST_GENERATED":

            if risk == "LOW":

                state = "SUPPORTS_HEALTHY"

            elif risk in {"HIGH", "ELEVATED", "POSSIBLE", "CURRENT_CRITICAL"}:

                state = "SUPPORTS_FAILURE"

            else:
                state = "UNCERTAIN"

            # Forecast risk is not a calibrated probability.
            # Do not increase current-failure decision score.
            score = 0.0
            score_source = "FORECAST_RISK_STATUS_ONLY"

    # MODEL 4: Root cause analysis
    elif model_number == 4:

        if status == "ROOT_CAUSE_IDENTIFIED":

            roots = result.get("root_causes", [])

            matching = [
                root for root in roots
                if root.get("service_id") == service_id
            ]

            if len(matching) == 1:

                state = "SUPPORTS_FAILURE"

                score = bounded_score(
                    matching[0]["root_cause_score"]
                )

                score_source = "ROOT_CAUSE_HEURISTIC_SCORE"

            else:
                state = "UNCERTAIN"

        elif status == "NO_FAILURE_DETECTED":

            state = "SUPPORTS_HEALTHY"

        elif status in {"MULTIPLE_ROOT_CAUSES", "ABSTAIN"}:

            state = "UNCERTAIN"

    # MODEL 5: Recovery recommendation
    elif model_number == 5:

        action = result.get("recommended_action")
        extra["recommended_action"] = action

        if status == "RECOVERY_RECOMMENDED":

            matching = [
                item
                for item in result.get("ranked_actions", [])
                if item.get("action") == action
            ]

            if len(matching) == 1:

                state = "SUPPORTS_FAILURE"

                score = bounded_score(
                    matching[0]["ranking_score"]
                )

                score_source = "RECOVERY_HEURISTIC_RANKING"

            else:
                state = "UNCERTAIN"

        elif status == "NO_RECOVERY_REQUIRED":

            state = "SUPPORTS_HEALTHY"

        elif status in {"BLOCKED", "ABSTAIN"}:

            state = "UNCERTAIN"

    else:
        raise ValueError("Unsupported model number")

    return {
        "model_id": f"healops_model_{model_number}",
        "state": state,
        "score": bounded_score(score),
        "score_source": score_source,
        "age_seconds": age_seconds,
        "service_id": service_id,
        "incident_id": incident_id,
        "recovery_authorized": False,
        **extra
    }
