"""Bounded local HTTP adapter for the supplied intelligence API."""

import asyncio
import json
from math import isfinite

import httpx
from pydantic import JsonValue

from backend.app.intelligence.contracts import ModelResult

MODEL_ROUTES = {
    1: "anomaly", 2: "log", 3: "forecast", 4: "root-cause", 5: "recovery", 6: "uncertainty",
}
MAX_RESPONSE_BYTES = 512 * 1024


class IntelligenceUnavailable(Exception):
    pass


class IntelligenceRejected(Exception):
    pass


def fenced(value):
    """Treat all returned model decisions as evidence, including nested outputs."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"recovery_authorized", "execution_performed"} and item is not False:
                raise IntelligenceRejected("Model returned an unsafe execution or authorization claim")
            fenced(item)
    elif isinstance(value, list):
        for item in value:
            fenced(item)
    elif isinstance(value, float) and not isfinite(value):
        raise IntelligenceRejected("Nonfinite model output")


class IntelligenceClient:
    def __init__(self, url: str | None, api_key: str | None, timeout: float = 8, *, transport=None):
        self.configured = bool(url and api_key)
        self.timeout = timeout
        self.client = httpx.AsyncClient(
            base_url=url or "http://127.0.0.1:8003",
            headers={"X-API-Key": api_key or "", "Accept-Encoding": "identity"},
            timeout=timeout, follow_redirects=False, trust_env=False, transport=transport,
        )

    async def close(self):
        await self.client.aclose()

    async def request(self, path, payload=None):
        if not self.configured:
            raise IntelligenceUnavailable("Intelligence is not configured")
        try:
            async with asyncio.timeout(self.timeout), self.client.stream(
                "GET" if payload is None else "POST", path, json=payload
            ) as response:
                if response.status_code == 422:
                    raise IntelligenceRejected("Intelligence rejected the input")
                if response.status_code != 200:
                    raise IntelligenceUnavailable(f"Intelligence HTTP {response.status_code}")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise IntelligenceRejected("Unexpected intelligence content encoding")
                data = bytearray()
                async for chunk in response.aiter_raw(chunk_size=16384):
                    if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise IntelligenceRejected("Intelligence response exceeded its size limit")
                    data.extend(chunk)
            output = json.loads(data)
            if not isinstance(output, dict) or output.get("recovery_authorized") is not False:
                raise IntelligenceRejected("Missing model safety assertion")
            fenced(output)
            return output
        except (httpx.HTTPError, TimeoutError):
            raise IntelligenceUnavailable("Intelligence connection failed") from None
        except (ValueError, RecursionError):
            raise IntelligenceRejected("Invalid intelligence response") from None

    async def model(self, number: int, payload: dict) -> dict:
        output = await self.request(f"/v1/models/{MODEL_ROUTES[number]}", payload)
        if output.get("model_id") != f"healops_model_{number}" or not isinstance(output.get("status"), str):
            raise IntelligenceRejected("Unexpected model identity or status")
        return output

    async def result(self, number: int, payload: dict) -> ModelResult[JsonValue]:
        """Compatibility adapter for the Phase A result envelope."""
        try:
            output = await self.model(number, payload)
        except IntelligenceUnavailable:
            return ModelResult[JsonValue](status="MODEL_NOT_READY")
        except IntelligenceRejected:
            return ModelResult[JsonValue](status="ABSTAINED")
        if output["status"] in {"ABSTAIN", "ABSTAINED", "BLOCKED", "CALIBRATION_REQUIRED", "INSUFFICIENT_DATA"}:
            return ModelResult[JsonValue](status="ABSTAINED")
        return ModelResult[JsonValue](status="READY", prediction=output)

    async def analyze(self, payload: dict) -> dict:
        output = await self.request("/v1/analyze", payload)
        keys = {"application_id": "application_id", "incident_id": "incident_id", "symptom_service": "service_id"}
        if any(output.get(out) != payload[source] for out, source in keys.items()):
            raise IntelligenceRejected("Diagnosis identity mismatch")
        if (
            output.get("root_service") != payload["service_id"]
            or output.get("execution_performed") is not False
            or not isinstance(output.get("status"), str)
            or not all(isinstance(output.get(field), dict) for field in (
                "root_cause_analysis", "recovery_recommendation", "uncertainty_assessment"
            ))
        ):
            raise IntelligenceRejected("Unexpected diagnosis response")
        return output
