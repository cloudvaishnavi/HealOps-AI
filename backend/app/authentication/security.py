from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import uuid4

import jwt
from pydantic import TypeAdapter, ValidationError
from pwdlib import PasswordHash
from starlette.concurrency import run_in_threadpool

from backend.app.core.config import Settings
from backend.app.core.responses import ApiError
from backend.app.repositories.mongo import Repository
from backend.app.schemas.identity import AccessToken, Identifier, Role, UserDocument

ISSUER = "healops"
AUDIENCE = "healops-dashboard"
PASSWORDS = PasswordHash.recommended()
DUMMY_HASH = PASSWORDS.hash(token_urlsafe(32))
USER_ID = TypeAdapter(Identifier)


def utc_now() -> datetime:
    now = datetime.now(UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def invalid_credentials() -> ApiError:
    return ApiError(401, "INVALID_CREDENTIALS", "Invalid or expired credentials", bearer=True)


async def new_user(username: str, password: str, role: Role, *, user_id: str | None = None) -> UserDocument:
    return UserDocument(
        user_id=user_id or uuid4().hex, username=username, role=role, created_at=utc_now(),
        password_hash=await run_in_threadpool(PASSWORDS.hash, password),
    )


async def bootstrap_admin(settings: Settings, repository: Repository) -> None:
    if settings.bootstrap_username is None or settings.bootstrap_password is None:
        return
    # A reserved ID makes initial provisioning idempotent across concurrent API workers.
    bootstrap_id = "0" * 32
    if await repository.user_by_id(bootstrap_id) is None:
        await repository.bootstrap_user(await new_user(
            settings.bootstrap_username, settings.bootstrap_password.get_secret_value(),
            Role.ADMIN, user_id=bootstrap_id,
        ))


async def verify_login(repository: Repository, username: str, password: str) -> UserDocument:
    user = await repository.user_by_name(username)
    verified = await run_in_threadpool(PASSWORDS.verify, password, user.password_hash if user else DUMMY_HASH)
    if not verified or user is None or not user.active:
        raise invalid_credentials()
    return user


def signing_key(settings: Settings) -> str:
    if settings.jwt_secret is None:
        raise ApiError(503, "AUTH_UNAVAILABLE", "JWT authentication is unconfigured")
    return settings.jwt_secret.get_secret_value()


def issue_token(settings: Settings, user: UserDocument) -> AccessToken:
    now = utc_now()
    claims = {"sub": user.user_id, "iss": ISSUER, "aud": AUDIENCE,
              "iat": now, "exp": now + timedelta(seconds=settings.jwt_ttl_seconds)}
    return AccessToken(
        access_token=jwt.encode(claims, signing_key(settings), algorithm="HS256"),
        expires_in=settings.jwt_ttl_seconds,
    )


def token_subject(settings: Settings, token: str) -> str:
    try:
        claims = jwt.decode(
            token, signing_key(settings), algorithms=["HS256"], audience=AUDIENCE, issuer=ISSUER,
            options={"require": ["sub", "exp", "iat", "iss", "aud"]},
        )
        return USER_ID.validate_python(claims["sub"])
    except (jwt.InvalidTokenError, ValidationError):
        raise invalid_credentials() from None
