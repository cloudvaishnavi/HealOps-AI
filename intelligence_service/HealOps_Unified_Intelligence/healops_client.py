
import os
import httpx


class HealOpsClient:

    def __init__(
        self,
        base_url="http://127.0.0.1:8001",
        api_key=None,
        timeout=30
    ):

        self.api_key = api_key or os.getenv(
            "HEALOPS_API_KEY"
        )

        if not self.api_key:
            raise ValueError("HealOps API key required")

        self.client = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            headers={
                "X-API-Key": self.api_key
            }
        )

    def request(self, method, endpoint, payload=None):

        response = self.client.request(
            method,
            endpoint,
            json=payload
        )

        response.raise_for_status()

        return response.json()

    def readiness(self):

        return self.request(
            "GET", "/ready"
        )

    def calibrate(
        self,
        application_id,
        service_id,
        healthy_samples
    ):

        return self.request(
            "POST",
            "/v1/calibrate",
            {
                "application_id": application_id,
                "service_id": service_id,
                "healthy_samples": healthy_samples
            }
        )

    def analyze(self, payload):

        result = self.request(
            "POST",
            "/v1/analyze",
            payload
        )

        if result.get("recovery_authorized") is not False:
            raise RuntimeError("Unsafe intelligence response")

        if result.get("execution_performed") is not False:
            raise RuntimeError("Unexpected execution claim")

        return result

    def close(self):
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
