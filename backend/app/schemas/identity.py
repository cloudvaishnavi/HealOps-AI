from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from backend.app.core.config import Username
from healops_agent.protocol import AgentMetadata

Identifier = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Role(StrEnum):
    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"


class Login(StrictInput):
    username: Username
    password: Annotated[SecretStr, Field(min_length=1, max_length=128)]


class CreateUser(Login):
    password: Annotated[SecretStr, Field(min_length=12, max_length=128)]
    role: Role


class UserView(BaseModel):
    user_id: Identifier
    username: Username
    role: Role
    created_at: AwareDatetime


class UserDocument(UserView):
    password_hash: str
    active: bool = True


class AccessToken(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class EnrollmentRequest(StrictInput):
    name: Name


class EnrollmentToken(BaseModel):
    agent_id: Identifier
    enrollment_token: str
    expires_at: AwareDatetime


class EnrollAgent(StrictInput):
    enrollment_token: Annotated[SecretStr, Field(min_length=43, max_length=128)]


class AgentCredential(BaseModel):
    agent_id: Identifier
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class AgentDocument(BaseModel):
    agent_id: Identifier
    name: Name
    created_at: AwareDatetime
    enrollment_digest: Digest | None = None
    enrollment_expires_at: AwareDatetime | None = None
    credential_digest: Digest | None = None
    enrolled_at: AwareDatetime | None = None
    last_heartbeat_at: AwareDatetime | None = None
    revoked_at: AwareDatetime | None = None
    metadata: AgentMetadata | None = None


class AgentView(BaseModel):
    agent_id: Identifier
    name: Name
    created_at: AwareDatetime
    enrolled_at: AwareDatetime | None
    last_heartbeat_at: AwareDatetime | None
    revoked_at: AwareDatetime | None
    status: Literal["ONLINE", "OFFLINE"]
    metadata: AgentMetadata | None = None
