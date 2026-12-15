from uuid import uuid4

from fastapi import APIRouter, Response as HTTPResponse

from backend.app.api.dependencies import Administrator, PageAfter, PageLimit, SignedIn, Store, Writer
from backend.app.authentication.security import utc_now
from backend.app.core.responses import ApiError, Response
from backend.app.monitoring.external import probe_external, validate_external
from backend.app.schemas.applications import ApplicationConfig, ApplicationDocument, MonitoringMode, ProbeResult
from backend.app.schemas.identity import Identifier, Role

router = APIRouter(prefix="/applications", tags=["Applications"])


def missing_application() -> ApiError:
    return ApiError(404, "APPLICATION_NOT_FOUND", "Application does not exist")


async def validate_registration(config: ApplicationConfig, role: Role, repo: Store) -> None:
    if config.monitoring_mode == MonitoringMode.EXTERNAL:
        await validate_external(config.health_url)
        return
    if role != Role.ADMIN:
        raise ApiError(403, "FORBIDDEN", "Managed application configuration requires an administrator")
    agent = await repo.agent(config.agent_id)
    if agent is None or agent.enrolled_at is None or agent.revoked_at is not None:
        raise ApiError(422, "INVALID_AGENT", "Managed monitoring requires an enrolled, unrevoked agent")


@router.post("", status_code=201, response_model=Response[ApplicationDocument])
async def create_application(body: ApplicationConfig, user: Writer, repo: Store):
    await validate_registration(body, user.role, repo)
    item = ApplicationDocument(
        **body.model_dump(), application_id=uuid4().hex, registered_at=utc_now()
    )
    await repo.add_application(item)
    return Response(data=item)


@router.get("", response_model=Response[list[ApplicationDocument]])
async def list_applications(_: SignedIn, repo: Store, after: PageAfter = None, limit: PageLimit = 50):
    return Response(data=await repo.applications(after, limit))


@router.get("/{application_id}", response_model=Response[ApplicationDocument])
async def get_application(application_id: Identifier, _: SignedIn, repo: Store):
    application = await repo.application(application_id)
    if application is None:
        raise missing_application()
    return Response(data=application)


@router.put("/{application_id}", response_model=Response[ApplicationDocument])
async def replace_application(application_id: Identifier, body: ApplicationConfig, user: Writer, repo: Store):
    current = await repo.application(application_id)
    if current is None:
        raise missing_application()
    external_only = user.role != Role.ADMIN
    if external_only and current.monitoring_mode == MonitoringMode.MANAGED:
        raise ApiError(403, "FORBIDDEN", "Managed application configuration requires an administrator")
    await validate_registration(body, user.role, repo)
    item = ApplicationDocument(**body.model_dump(), application_id=application_id, registered_at=current.registered_at)
    if not await repo.replace_application(item, external_only=external_only):
        raise ApiError(409, "APPLICATION_CHANGED", "Application changed during update")
    return Response(data=item)


@router.delete("/{application_id}", status_code=204, response_class=HTTPResponse)
async def delete_application(application_id: Identifier, _: Administrator, repo: Store):
    if not await repo.delete_application(application_id):
        raise missing_application()
    return HTTPResponse(status_code=204)


@router.post("/{application_id}/probe", response_model=Response[ProbeResult])
async def probe(application_id: Identifier, _: Writer, repo: Store):
    item = await repo.application(application_id)
    if item is None:
        raise missing_application()
    if item.monitoring_mode != MonitoringMode.EXTERNAL:
        raise ApiError(409, "AGENT_MONITORING_REQUIRED", "The associated agent probes this application")
    return Response(data=await probe_external(item.health_url))
