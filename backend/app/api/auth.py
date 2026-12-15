from fastapi import APIRouter
from fastapi import Response as HTTPResponse
from pymongo.errors import DuplicateKeyError

from backend.app.api.dependencies import Administrator, Config, SignedIn, Store
from backend.app.authentication.security import issue_token, new_user, signing_key, verify_login
from backend.app.core.responses import ApiError, Response
from backend.app.schemas.identity import AccessToken, CreateUser, Login, UserView

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/token", response_model=Response[AccessToken])
async def login(body: Login, response: HTTPResponse, config: Config, repo: Store):
    signing_key(config)
    user = await verify_login(repo, body.username, body.password.get_secret_value())
    response.headers["Cache-Control"] = "no-store"
    return Response(data=issue_token(config, user))


@router.post("/users", status_code=201, response_model=Response[UserView])
async def create_user(body: CreateUser, _: Administrator, repo: Store):
    user = await new_user(body.username, body.password.get_secret_value(), body.role)
    try:
        await repo.add_user(user)
    except DuplicateKeyError:
        raise ApiError(409, "USERNAME_EXISTS", "Username is already registered") from None
    return Response(data=UserView.model_validate(user.model_dump()))


@router.get("/me", response_model=Response[UserView])
async def current_user(user: SignedIn):
    return Response(data=UserView.model_validate(user.model_dump()))
