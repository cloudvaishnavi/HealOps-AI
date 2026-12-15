
from pathlib import Path

import joblib
import numpy as np
import pandas as pd


class HealOpsAnomalyDetector:

    def __init__(self, model_path=None):

        if model_path is None:
            model_path = (
                Path(__file__).resolve().parents[1]
                / "models"
                / "anomaly_detector_v4.joblib"
            )

        self.bundle = joblib.load(model_path)

        self.model = self.bundle["model"]

        self.features = self.bundle["input_features"]

        self.active_features = (
            self.bundle["active_features"]
        )

        self.baseline_features = (
            self.bundle["baseline_features"]
        )

    def validate_input(self, data):

        if not isinstance(data, dict):
            raise ValueError("Input must be a dictionary")

        missing = [
            feature for feature in self.features
            if feature not in data
        ]

        if missing:
            raise ValueError(
                f"Missing features: {missing}"
            )

        values = {}

        for feature in self.features:

            if isinstance(data[feature], bool):
                raise ValueError(
                    f"Invalid numeric value: {feature}"
                )

            value = float(data[feature])

            if not np.isfinite(value):
                raise ValueError(
                    f"Non-finite value: {feature}"
                )

            if value < 0:
                raise ValueError(
                    f"Negative value: {feature}"
                )

            values[feature] = value

        for feature in [
            "cpu_percent",
            "memory_percent",
            "disk_percent"
        ]:

            if values[feature] > 100:
                raise ValueError(
                    f"{feature} must be between 0 and 100"
                )

        if values["error_rate"] > 1:
            raise ValueError(
                "error_rate must be between 0 and 1"
            )

        return values

    def calibrate(self, healthy_samples):

        if len(healthy_samples) < 100:
            raise ValueError(
                "At least 100 verified healthy samples required"
            )

        validated = [
            self.validate_input(sample)
            for sample in healthy_samples
        ]

        data = pd.DataFrame(validated)

        if (data["error_rate"] > 0).any():
            raise ValueError(
                "Calibration contains failed requests"
            )

        baseline = {}

        for feature in self.baseline_features:

            values = data[feature].to_numpy()

            median = float(np.median(values))

            mad = float(
                np.median(np.abs(values - median))
            )

            baseline[feature] = {
                "median": median,
                "mad": mad,
                "scale": max(
                    1.4826 * mad,
                    self.bundle["minimum_scales"][feature]
                )
            }

        scores = -self.model.score_samples(
            data[self.active_features]
        )

        threshold = max(
            self.bundle["ml_threshold"],
            float(np.quantile(scores, 0.99)) + 0.005
        )

        return {
            "baseline": baseline,
            "ml_threshold": threshold,
            "statistical_threshold": 5.0,
            "error_rate_threshold": 1 / 3,
            "calibration_samples": len(data)
        }

    def predict(self, metrics, profile=None):

        values = self.validate_input(metrics)

        if profile is None:

            return {
                "model_id": "healops_model_1",
                "version": "4.0.0",
                "status": "CALIBRATION_REQUIRED",
                "is_anomaly": None,
                "is_warning": None,
                "recovery_authorized": False,
                "evidence": [
                    "Application-specific baseline required"
                ]
            }

        data = pd.DataFrame([values])

        ml_score = float(
            -self.model.score_samples(
                data[self.active_features]
            )[0]
        )

        deviations = {}
        evidence = []

        for feature in self.baseline_features:

            center = profile["baseline"][feature]["median"]

            scale = profile["baseline"][feature]["scale"]

            deviation = max(
                (values[feature] - center) / scale,
                0
            )

            deviations[feature] = float(deviation)

            if deviation >= profile["statistical_threshold"]:

                evidence.append({
                    "feature": feature,
                    "observed": values[feature],
                    "baseline": center,
                    "deviation_score": float(deviation)
                })

        statistical_score = max(deviations.values())

        ml_alert = (
            ml_score >= profile["ml_threshold"]
        )

        statistical_alert = (
            statistical_score >=
            profile["statistical_threshold"]
        )

        health_alert = (
            values["error_rate"] >=
            profile["error_rate_threshold"] - 1e-9
        )

        if health_alert:

            evidence.append({
                "feature": "error_rate",
                "observed": values["error_rate"],
                "threshold": profile["error_rate_threshold"],
                "reason": "Observed request failures"
            })

        anomaly = statistical_alert or health_alert

        warning = ml_alert and not anomaly

        if anomaly:
            status = "ANOMALY"

        elif warning:
            status = "WARNING"

        else:
            status = "HEALTHY"

        return {
            "model_id": "healops_model_1",
            "version": "4.0.0",
            "status": status,
            "is_anomaly": bool(anomaly),
            "is_warning": bool(warning),
            "ml_score": ml_score,
            "statistical_score": statistical_score,
            "ml_alert": bool(ml_alert),
            "statistical_alert": bool(statistical_alert),
            "health_alert": bool(health_alert),
            "feature_deviations": deviations,
            "evidence": evidence,
            "recovery_authorized": False,
            "recommended_next_step": (
                "ROOT_CAUSE_ANALYSIS" if anomaly
                else "INVESTIGATE_WARNING" if warning
                else "CONTINUE_MONITORING"
            )
        }
