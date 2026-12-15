"""Authenticated recovery job polling, acknowledgement, and result reporting for enrolled agents."""

from fastapi import APIRouter

from backend.app.api.dependencies import AgentToken, Config, Store, bearer_value
from backend.app.authentication.security import digest, invalid_credentials, utc_now
from backend.app.core.responses import Response
from backend.app.recovery.workflow import RecoveryCoordinator
from backend.app.schemas.identity import Identifier
from healops_agent.protocol import AgentJobAck, AgentJobAckReceipt, AgentJobResult, AgentRecoveryPoll

router = APIRouter(prefix="/agents/recovery", tags=["Agent recovery"])


async def _authenticated_agent(token: AgentToken, repo: Store):
    agent = await repo.authenticate_agent(digest(bearer_value(token, 128)))
    if agent is None:
        raise invalid_credentials()
    return agent


@router.get("/jobs", response_model=Response[AgentRecoveryPoll])
async def poll_jobs(token: AgentToken, repo: Store, config: Config):
    agent = await _authenticated_agent(token, repo)
    coordinator = RecoveryCoordinator(repo, config)
    return Response(data=await coordinator.poll_agent_jobs(agent.agent_id, utc_now()))


@router.post("/jobs/{job_id}/ack", response_model=Response[AgentJobAckReceipt])
async def acknowledge_job(job_id: Identifier, body: AgentJobAck, token: AgentToken, repo: Store, config: Config):
    agent = await _authenticated_agent(token, repo)
    coordinator = RecoveryCoordinator(repo, config)
    return Response(data=await coordinator.acknowledge_agent_job(agent.agent_id, job_id, body, utc_now()))


@router.post("/jobs/{job_id}/result", response_model=Response[dict])
async def report_result(job_id: Identifier, body: AgentJobResult, token: AgentToken, repo: Store, config: Config):
    agent = await _authenticated_agent(token, repo)
    coordinator = RecoveryCoordinator(repo, config)
    attempt = await coordinator.complete_agent_job(agent.agent_id, job_id, body, utc_now())
    return Response(data=attempt.model_dump(mode="json"))
