
import os
import secrets

from fastapi import Header, HTTPException


def verify_api_key(
    x_api_key: str | None = Header(default=None)
):

    expected_key = os.getenv(
        "HEALOPS_API_KEY", ""
    )

    if len(expected_key) < 32:

        raise HTTPException(
            status_code=503,
            detail="API authentication not configured"
        )

    if not x_api_key:

        raise HTTPException(
            status_code=401,
            detail="API key required"
        )

    if not secrets.compare_digest(
        x_api_key.encode("utf-8"),
        expected_key.encode("utf-8")
    ):

        raise HTTPException(
            status_code=401,
            detail="Invalid API key"
        )

    return True
