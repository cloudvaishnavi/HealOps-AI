
from engine.model_registry import registry
from adapters.telemetry_adapter import to_model1, to_model3


def validate_output(result, model_number):

    if not isinstance(result, dict):
        raise RuntimeError("Invalid model response")

    if result.get("model_id") != f"healops_model_{model_number}":
        raise RuntimeError("Model identity mismatch")

    if result.get("recovery_authorized") is not False:
        raise RuntimeError("Unauthorized recovery claim")

    if result.get("execution_performed", False) is not False:
        raise RuntimeError("Unauthorized execution claim")

    return result


class IntelligenceAdapters:

    def __init__(self, model_registry=None):

        self.registry = model_registry or registry
        self.registry.load_all()

    def calibrate_anomaly(self, healthy_samples):

        samples = [
            to_model1(row)
            for row in healthy_samples
        ]

        return self.registry.get(1).calibrate(samples)

    def anomaly(self, metrics, profile=None):

        result = self.registry.get(1).predict(
            to_model1(metrics),
            profile
        )

        return validate_output(result, 1)

    def classify_log(self, message):

        result = self.registry.get(2).predict(message)

        return validate_output(result, 2)

    def classify_logs(self, messages):

        return [
            self.classify_log(message)
            for message in messages
        ]

    def forecast(self, history, thresholds=None):

        try:
            converted = to_model3(history)

        except (ValueError, KeyError, TypeError):

            # Let the original model handle unavailable input.
            return validate_output(
                self.registry.get(3).predict([]),
                3
            )

        converted_thresholds = None

        if thresholds is not None:

            converted_thresholds = dict(thresholds)

            if "error_rate" in converted_thresholds:

                value = converted_thresholds["error_rate"]

                if not 0 < value <= 1:
                    raise ValueError(
                        "Unified error-rate threshold must be a fraction"
                    )

                converted_thresholds["error_rate"] = value * 100

        result = self.registry.get(3).predict(
            converted,
            converted_thresholds
        )

        return validate_output(result, 3)

    def diagnose(
        self,
        services,
        dependencies,
        health_states,
        evidence
    ):

        result = self.registry.get(4).predict(
            services,
            dependencies,
            health_states,
            evidence
        )

        return validate_output(result, 4)

    def recommend(self, context, history=None):

        result = self.registry.get(5).predict(
            context,
            history
        )

        return validate_output(result, 5)

    def assess(self, context, evidence):

        result = self.registry.get(6).predict(
            context,
            evidence
        )

        return validate_output(result, 6)
