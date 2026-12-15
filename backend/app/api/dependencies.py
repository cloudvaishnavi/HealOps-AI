from typing import Annotated

from fastapi import Depends, Query, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.app.authentication.security import invalid_credentials, token_subject
from backend.app.core.config import Settings
from backend.app.core.responses import ApiError
from backend.app.repositories.mongo import Repository
from backend.app.schemas.identity import Identifier, Role, UserDocument


def settings(request: Request) -> Settings:
    return request.app.state.settings


async def repository(request: Request) -> Repository:
    mongo = request.app.state.mongo
    if not mongo.initialized and not await mongo.ready():
        raise ApiError(503, "DATABASE_UNAVAILABLE", "Database is not ready")
    return Repository(mongo.healops)


Config = Annotated[Settings, Depends(settings)]
Store = Annotated[Repository, Depends(repository)]
PageAfter = Annotated[Identifier | None, Query()]
PageLimit = Annotated[int, Query(ge=1, le=100)]
JWTBearer = HTTPBearer(auto_error=False, scheme_name="DashboardJWT", bearerFormat="JWT")
AgentBearer = HTTPBearer(auto_error=False, scheme_name="AgentCredential")


def bearer_value(credentials: HTTPAuthorizationCredentials | None, maximum: int) -> str:
    if credentials is None or len(credentials.credentials) > maximum:
        raise invalid_credentials()
    return credentials.credentials


async def signed_in(
    token: Annotated[HTTPAuthorizationCredentials | None, Security(JWTBearer)],
    config: Config,
    repo: Store,
) -> UserDocument:
    user = await repo.user_by_id(token_subject(config, bearer_value(token, 4096)))
    if user is None or not user.active:
        raise invalid_credentials()
    return user


def require_role(*roles: Role):
    async def check(user: Annotated[UserDocument, Depends(signed_in)]) -> UserDocument:
        if user.role not in roles:
            raise ApiError(403, "FORBIDDEN", "Insufficient permissions")
        return user

    return check


SignedIn = Annotated[UserDocument, Depends(signed_in)]
Administrator = Annotated[UserDocument, Depends(require_role(Role.ADMIN))]
Writer = Annotated[UserDocument, Depends(require_role(Role.ADMIN, Role.OPERATOR))]
AgentToken = Annotated[HTTPAuthorizationCredentials | None, Security(AgentBearer)]
