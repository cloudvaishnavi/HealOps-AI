from datetime import timedelta

from backend.app.authentication.security import utc_now
from backend.app.schemas.identity import AgentDocument, AgentView


def agent_view(agent: AgentDocument, heartbeat_timeout_seconds: int) -> AgentView:
    now = utc_now()
    online = (
        agent.revoked_at is None
        and agent.enrolled_at is not None
        and agent.last_heartbeat_at is not None
        and now - timedelta(seconds=heartbeat_timeout_seconds) <= agent.last_heartbeat_at <= now
    )
    return AgentView(
        **agent.model_dump(include={"agent_id", "name", "created_at", "enrolled_at",
                                   "last_heartbeat_at", "revoked_at", "metadata"}),
        status="ONLINE" if online else "OFFLINE",
    )
