from datetime import timedelta
from secrets import token_urlsafe
from uuid import uuid4

from fastapi import APIRouter
from fastapi import Response as HTTPResponse

from backend.app.agents.status import agent_view
from backend.app.api.dependencies import (
    Administrator, AgentToken, Config, PageAfter, PageLimit, SignedIn, Store, bearer_value,
)
from backend.app.authentication.security import digest, invalid_credentials, utc_now
from backend.app.core.responses import ApiError, Response
from backend.app.schemas.applications import ManagedTarget
from backend.app.schemas.identity import (
    AgentCredential, AgentDocument, AgentView, EnrollAgent, EnrollmentRequest, EnrollmentToken, Identifier,
)
from healops_agent.protocol import AgentMetadata

router = APIRouter(prefix="/agents", tags=["Agents"])


@router.post("/enrollment-tokens", status_code=201, response_model=Response[EnrollmentToken])
async def create_enrollment(body: EnrollmentRequest, response: HTTPResponse, _: Administrator, repo: Store, config: Config):
    token = token_urlsafe(32)
    now = utc_now()
    expires = now + timedelta(seconds=config.enrollment_ttl_seconds)
    agent = AgentDocument(
        agent_id=uuid4().hex, name=body.name, created_at=now,
        enrollment_digest=digest(token), enrollment_expires_at=expires,
    )
    await repo.add_agent(agent)
    response.headers["Cache-Control"] = "no-store"
    return Response(data=EnrollmentToken(agent_id=agent.agent_id, enrollment_token=token, expires_at=expires))


@router.post("/enroll", status_code=201, response_model=Response[AgentCredential])
async def enroll(body: EnrollAgent, response: HTTPResponse, repo: Store):
    token = "hoa_" + token_urlsafe(32)
    enrollment = digest(body.enrollment_token.get_secret_value())
    agent = await repo.enroll(enrollment, digest(token), utc_now())
    if agent is None:
        raise ApiError(401, "INVALID_ENROLLMENT", "Enrollment token is invalid, expired, or already used")
    response.headers["Cache-Control"] = "no-store"
    return Response(data=AgentCredential(agent_id=agent.agent_id, access_token=token))


@router.post("/heartbeat", response_model=Response[AgentView])
async def heartbeat(credential: AgentToken, repo: Store, config: Config, body: AgentMetadata | None = None):
    agent = await repo.heartbeat(digest(bearer_value(credential, 128)), utc_now(), body)
    if agent is None:
        raise invalid_credentials()
    return Response(data=agent_view(agent, config.heartbeat_timeout_seconds))


@router.get("/assignments", response_model=Response[list[ManagedTarget]])
async def assignments(credential: AgentToken, repo: Store, after: PageAfter = None, limit: PageLimit = 100):
    agent = await repo.authenticate_agent(digest(bearer_value(credential, 128)))
    if agent is None:
        raise invalid_credentials()
    items = await repo.applications(after, limit, agent_id=agent.agent_id)
    return Response(data=[
        ManagedTarget(application_id=item.application_id, health_url=item.health_url,
                      monitoring_interval_seconds=item.monitoring_interval_seconds) for item in items
    ])


@router.get("/{agent_id}", response_model=Response[AgentView])
async def agent_status(agent_id: Identifier, _: SignedIn, repo: Store, config: Config):
    agent = await repo.agent(agent_id)
    if agent is None:
        raise ApiError(404, "AGENT_NOT_FOUND", "Agent does not exist")
    return Response(data=agent_view(agent, config.heartbeat_timeout_seconds))


@router.post("/{agent_id}/revoke", response_model=Response[AgentView])
async def revoke(agent_id: Identifier, _: Administrator, repo: Store, config: Config):
    agent = await repo.revoke_agent(agent_id, utc_now())
    if agent is None:
        raise ApiError(404, "AGENT_NOT_FOUND", "Agent does not exist")
    return Response(data=agent_view(agent, config.heartbeat_timeout_seconds))
