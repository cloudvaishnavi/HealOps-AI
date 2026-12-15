import json
import logging
from datetime import UTC, datetime
from typing import Generic, TypeVar

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pymongo.errors import PyMongoError
from starlette.exceptions import HTTPException

T = TypeVar("T")
logger = logging.getLogger("healops")


class Response(BaseModel, Generic[T]):
    data: T


class ValidationIssue(BaseModel):
    location: list[str | int]
    type: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    issues: list[ValidationIssue] | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class ApiError(HTTPException):
    def __init__(self, status: int, code: str, message: str, *, bearer: bool = False):
        super().__init__(status, message, {"WWW-Authenticate": "Bearer"} if bearer else None)
        self.code = code


def error_response(status, code, message, *, issues=None, headers=None):
    body = ErrorResponse(error=ErrorDetail(code=code, message=message, issues=issues))
    return JSONResponse(status_code=status, content=body.model_dump(exclude_none=True), headers=headers)


def event(level: int, name: str, **fields) -> None:
    logger.log(level, json.dumps(
        {"timestamp": datetime.now(UTC).isoformat(), "event": name, **fields}
    ))


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def handle_http(_: Request, exc: HTTPException):
        code = exc.code if isinstance(exc, ApiError) else f"HTTP_{exc.status_code}"
        return error_response(exc.status_code, code, str(exc.detail), headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def handle_validation(_: Request, exc: RequestValidationError):
        # Validation locations can include untrusted request keys.
        issues = [ValidationIssue(location=[item["loc"][0]], type=item["type"])
                  for item in exc.errors() if item["loc"]]
        return error_response(422, "INVALID_INPUT", "Request validation failed", issues=issues)

    @app.exception_handler(PyMongoError)
    async def handle_database(_: Request, exc: PyMongoError):
        event(logging.WARNING, "database_operation_failed", error_type=type(exc).__name__)
        return error_response(503, "DATABASE_UNAVAILABLE", "Database operation unavailable")

