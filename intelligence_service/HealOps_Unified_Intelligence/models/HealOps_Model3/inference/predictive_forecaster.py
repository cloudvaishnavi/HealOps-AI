
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import joblib

PROJECT_ROOT = Path(__file__).resolve().parents[1]

MODEL_PATH = (
    PROJECT_ROOT
    / "models"
    / "predictive_forecaster_v1.joblib"
)

EXPECTED_SHA256 = "19b5c10462ec9c26b3fc92ec000cf18c785234b3b4ce94dc6b7f561cf2c7d397"

actual_hash = hashlib.sha256(
    MODEL_PATH.read_bytes()
).hexdigest()

if actual_hash != EXPECTED_SHA256:
    raise RuntimeError("Model integrity verification failed")

bundle = joblib.load(MODEL_PATH)

MODEL_ID = bundle["model_id"]
MODEL_VERSION = bundle["version"]

ridge_model = bundle["ridge_model"]
boosting_models = bundle["boosting_models"]

HYBRID_SELECTION = bundle["hybrid_selection"]
UNCERTAINTY_BOUNDS = bundle["uncertainty_bounds"]

FEATURE_COLUMNS = bundle["feature_columns"]
TARGET_COLUMNS = bundle["target_columns"]

TELEMETRY_FEATURES = bundle["telemetry_features"]
FORECAST_TARGETS = bundle["forecast_targets"]

HISTORY_WINDOW = bundle["history_window"]
FEATURE_WINDOWS = bundle["feature_windows"]
LAG_STEPS = bundle["lag_steps"]
HORIZON_STEPS = bundle["horizon_steps"]

DEFAULT_THRESHOLDS = bundle["default_thresholds"]

SAMPLE_INTERVAL_SECONDS = bundle[
    "sample_interval_seconds"
]


def calculate_slope(values):

    values = np.asarray(
        values,
        dtype=np.float64
    )

    x = np.arange(len(values), dtype=float)

    x = x - x.mean()

    denominator = np.dot(x, x)

    if denominator == 0:
        return 0.0

    return float(
        np.dot(x, values) / denominator
    )


def extract_forecast_features(history):

    if len(history) != HISTORY_WINDOW:

        raise ValueError(
            f"Exactly {HISTORY_WINDOW} "
            "observations are required."
        )

    features = {}

    for metric in TELEMETRY_FEATURES:

        values = history[metric].to_numpy(
            dtype=np.float64
        )

        features[f"{metric}_current"] = (
            float(values[-1])
        )

        for window in FEATURE_WINDOWS:

            recent = values[-window:]

            prefix = f"{metric}_w{window}"

            features[f"{prefix}_mean"] = (
                float(np.mean(recent))
            )

            features[f"{prefix}_std"] = (
                float(np.std(recent))
            )

            features[f"{prefix}_min"] = (
                float(np.min(recent))
            )

            features[f"{prefix}_max"] = (
                float(np.max(recent))
            )

            features[f"{prefix}_slope"] = (
                calculate_slope(recent)
            )

            features[f"{prefix}_change"] = (
                float(recent[-1] - recent[0])
            )

        for lag in LAG_STEPS:

            features[f"{metric}_lag{lag}"] = (
                float(values[-1 - lag])
            )

        recent_slope = calculate_slope(
            values[-6:]
        )

        previous_slope = calculate_slope(
            values[-12:-6]
        )

        features[f"{metric}_acceleration"] = (
            recent_slope - previous_slope
        )

        if metric in DEFAULT_THRESHOLDS:

            threshold = DEFAULT_THRESHOLDS[metric]

            features[f"{metric}_threshold_ratio"] = (
                float(values[-1] / threshold)
            )

            features[f"{metric}_threshold_distance"] = (
                float(threshold - values[-1])
            )

    return features


def clip_forecast_predictions(predictions):

    predictions = np.asarray(
        predictions,
        dtype=float
    ).copy()

    for index, column in enumerate(
        TARGET_COLUMNS
    ):

        metric = column.rsplit("_h", 1)[0]

        if metric in [
            "cpu_percent",
            "memory_percent",
            "disk_percent",
            "error_rate"
        ]:

            predictions[:, index] = np.clip(
                predictions[:, index],
                0,
                100
            )

        else:

            predictions[:, index] = np.maximum(
                predictions[:, index],
                0
            )

    return predictions


def persistence_forecast(X):

    predictions = []

    for horizon in HORIZON_STEPS:

        for metric in FORECAST_TARGETS:

            predictions.append(
                X[f"{metric}_current"].to_numpy()
            )

    return clip_forecast_predictions(
        np.column_stack(predictions)
    )


def linear_trend_forecast(X):

    predictions = []

    for horizon in HORIZON_STEPS:

        for metric in FORECAST_TARGETS:

            current = X[
                f"{metric}_current"
            ].to_numpy()

            slope = X[
                f"{metric}_w12_slope"
            ].to_numpy()

            prediction = current + slope * horizon

            predictions.append(prediction)

    return clip_forecast_predictions(
        np.column_stack(predictions)
    )


def boosting_forecast(X, models):

    predictions = np.column_stack([
        models[target].predict(X)
        for target in TARGET_COLUMNS
    ])

    return clip_forecast_predictions(
        predictions
    )


def hybrid_forecast(X):

    all_predictions = {
        "Persistence":
            persistence_forecast(X),

        "Linear Trend":
            linear_trend_forecast(X),

        "Ridge Regression":
            clip_forecast_predictions(
                ridge_model.predict(X)
            ),

        "Gradient Boosting":
            boosting_forecast(
                X, boosting_models
            )
    }

    predictions = np.column_stack([
        all_predictions[
            HYBRID_SELECTION[target]
        ][:, index]

        for index, target in enumerate(
            TARGET_COLUMNS
        )
    ])

    return clip_forecast_predictions(
        predictions
    )


def forecast_intervals(predictions):

    lower = predictions.copy()
    upper = predictions.copy()

    for index, target in enumerate(TARGET_COLUMNS):

        bounds = UNCERTAINTY_BOUNDS[target]

        lower[:, index] += bounds["lower_error"]
        upper[:, index] += bounds["upper_error"]

    return (
        clip_forecast_predictions(lower),
        clip_forecast_predictions(upper)
    )


def predict_failure_risk(history, thresholds=None):

    def abstain(reason):

        return {
            "model_id": MODEL_ID,
            "version": MODEL_VERSION,
            "status": "ABSTAIN",
            "risk_level": "UNKNOWN",
            "reason": reason,
            "forecasts": [],
            "recovery_authorized": False,
            "recommended_next_step":
                "COLLECT_MORE_EVIDENCE"
        }

    try:

        frame = pd.DataFrame(history)

        if len(frame) < HISTORY_WINDOW:

            return abstain(
                "Insufficient historical telemetry"
            )

        if not all(
            metric in frame.columns
            for metric in TELEMETRY_FEATURES
        ):

            return abstain(
                "Required telemetry features missing"
            )

        frame = frame.tail(
            HISTORY_WINDOW
        ).copy()

        if "timestamp" in frame.columns:

            timestamps = pd.to_datetime(
                frame["timestamp"],
                utc=True,
                errors="coerce"
            )

        elif "elapsed_seconds" in frame.columns:

            timestamps = pd.to_datetime(
                frame["elapsed_seconds"],
                unit="s",
                utc=True,
                errors="coerce"
            )

        else:

            return abstain(
                "Sampling timestamps required"
            )

        intervals = (
            timestamps.diff()
            .dt.total_seconds()
            .dropna()
        )

        if (
            timestamps.isna().any()
            or len(intervals) != HISTORY_WINDOW - 1
            or not intervals.between(4, 6).all()
        ):

            return abstain(
                "Invalid telemetry sampling intervals"
            )

        frame[TELEMETRY_FEATURES] = (
            frame[TELEMETRY_FEATURES]
            .apply(pd.to_numeric, errors="raise")
        )

        if not np.isfinite(
            frame[TELEMETRY_FEATURES].to_numpy()
        ).all():

            return abstain(
                "Non-finite telemetry values"
            )

        for metric in [
            "cpu_percent",
            "memory_percent",
            "disk_percent",
            "error_rate"
        ]:

            if not frame[metric].between(
                0, 100
            ).all():

                return abstain(
                    f"Invalid range: {metric}"
                )

        for metric in [
            "latency_ms",
            "requests_per_second"
        ]:

            if (frame[metric] < 0).any():

                return abstain(
                    f"Negative telemetry: {metric}"
                )

        active_thresholds = DEFAULT_THRESHOLDS.copy()

        if thresholds is not None:

            if not isinstance(thresholds, dict):

                return abstain("Invalid thresholds")

            for metric, value in thresholds.items():

                if metric not in active_thresholds:

                    return abstain(
                        f"Unknown threshold: {metric}"
                    )

                value = float(value)

                if not np.isfinite(value) or value <= 0:

                    return abstain(
                        f"Invalid threshold: {metric}"
                    )

                if metric.endswith("percent") or metric == "error_rate":

                    if value > 100:

                        return abstain(
                            f"Invalid threshold: {metric}"
                        )

                active_thresholds[metric] = value

        features = extract_forecast_features(frame)

        X = pd.DataFrame(
            [features],
            columns=FEATURE_COLUMNS
        )

        predictions = hybrid_forecast(X)

        lower, upper = forecast_intervals(
            predictions
        )

        forecasts = []

        for index, target in enumerate(TARGET_COLUMNS):

            metric, horizon = target.rsplit("_h", 1)

            horizon_seconds = (
                int(horizon) * SAMPLE_INTERVAL_SECONDS
            )

            threshold = active_thresholds[metric]

            current = float(
                frame[metric].iloc[-1]
            )

            predicted = float(
                predictions[0, index]
            )

            lower_bound = float(lower[0, index])
            upper_bound = float(upper[0, index])

            if current >= threshold:

                risk = "CURRENT_CRITICAL"

            elif lower_bound >= threshold:

                risk = "HIGH"

            elif predicted >= threshold:

                risk = "ELEVATED"

            elif upper_bound >= threshold:

                risk = "POSSIBLE"

            else:

                risk = "LOW"

            forecasts.append({
                "metric": metric,
                "horizon_seconds": horizon_seconds,
                "current_value": round(current, 4),
                "predicted_value": round(predicted, 4),
                "lower_bound": round(lower_bound, 4),
                "upper_bound": round(upper_bound, 4),
                "critical_threshold": threshold,
                "risk_level": risk,
                "algorithm": HYBRID_SELECTION[target],
                "recent_slope_per_sample": round(
                    features[f"{metric}_w12_slope"],
                    4
                )
            })

        risk_priority = {
            "LOW": 0,
            "POSSIBLE": 1,
            "ELEVATED": 2,
            "HIGH": 3,
            "CURRENT_CRITICAL": 4
        }

        overall_risk = max(
            (item["risk_level"] for item in forecasts),
            key=lambda risk: risk_priority[risk]
        )

        warnings = [
            item for item in forecasts
            if item["risk_level"] != "LOW"
        ]

        predicted_crossings = [
            item["horizon_seconds"]
            for item in forecasts
            if item["risk_level"] in [
                "HIGH", "ELEVATED"
            ]
        ]

        return {
            "model_id": MODEL_ID,
            "version": MODEL_VERSION,
            "status": "FORECAST_GENERATED",
            "risk_level": overall_risk,
            "forecasts": forecasts,
            "warnings": warnings,
            "earliest_predicted_critical_horizon_seconds":
                min(predicted_crossings)
                if predicted_crossings else None,
            "interval_method":
                "EMPIRICAL_CALIBRATION_RESIDUALS",
            "recovery_authorized": False,
            "recommended_next_step":
                "CONTINUE_MONITORING"
                if overall_risk == "LOW"
                else "INVESTIGATE_WITH_ROOT_CAUSE_ENGINE"
        }

    except (ValueError, TypeError, KeyError, OverflowError):

        return abstain(
            "Invalid telemetry or configuration"
        )




class PredictiveForecaster:

    model_id = MODEL_ID
    version = MODEL_VERSION

    def predict(self, history, thresholds=None):

        return predict_failure_risk(
            history,
            thresholds
        )
