
import math


def validate_number(value, name, minimum=0, maximum=None):

    if isinstance(value, bool):
        raise ValueError(f"Invalid numeric value: {name}")

    if not isinstance(value, (int, float)):
        raise ValueError(f"Invalid numeric value: {name}")

    value = float(value)

    if not math.isfinite(value):
        raise ValueError(f"Non-finite value: {name}")

    if value < minimum:
        raise ValueError(f"Below minimum: {name}")

    if maximum is not None and value > maximum:
        raise ValueError(f"Above maximum: {name}")

    return value


def normalize_telemetry(metrics):

    if not isinstance(metrics, dict):
        raise ValueError("Telemetry must be an object")

    result = {}

    percent_fields = [
        "cpu_percent",
        "memory_percent",
        "disk_percent"
    ]

    for field in percent_fields:
        result[field] = validate_number(
            metrics[field], field, 0, 100
        )

    for field in [
        "latency_ms",
        "process_cpu_percent",
        "process_memory_mb",
        "requests_per_second"
    ]:
        result[field] = validate_number(
            metrics[field], field
        )

    # Unified telemetry uses fractions from 0 to 1.
    result["error_rate"] = validate_number(
        metrics["error_rate"],
        "error_rate",
        0,
        1
    )

    for field in ["timestamp", "elapsed_seconds"]:
        if field in metrics:
            result[field] = metrics[field]

    return result


def to_model1(metrics):

    normalized = normalize_telemetry(metrics)

    fields = [
        "cpu_percent",
        "memory_percent",
        "disk_percent",
        "latency_ms",
        "error_rate",
        "process_cpu_percent",
        "process_memory_mb"
    ]

    return {
        field: normalized[field]
        for field in fields
    }


def to_model3(history):

    if not isinstance(history, list):
        raise ValueError("History must be a list")

    if len(history) < 24:
        raise ValueError(
            "Model 3 requires at least 24 observations"
        )

    converted = []

    for row in history:

        normalized = normalize_telemetry(row)

        output = {
            field: normalized[field]
            for field in [
                "cpu_percent",
                "memory_percent",
                "disk_percent",
                "latency_ms",
                "requests_per_second"
            ]
        }

        # Model 3 expects percentages.
        output["error_rate"] = (
            normalized["error_rate"] * 100
        )

        for field in ["timestamp", "elapsed_seconds"]:
            if field in normalized:
                output[field] = normalized[field]

        converted.append(output)

    return converted
