from datetime import datetime

from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from backend.app.schemas.applications import ApplicationDocument, MonitoringMode
from backend.app.schemas.identity import AgentDocument, UserDocument
from healops_agent.protocol import AgentMetadata


def document(model, record):
    return model.model_validate(record) if record is not None else None


def application_document(record) -> ApplicationDocument | None:
    if record is None:
        return None
    # MongoDB's internal ObjectId is separate from the public ID.
    return ApplicationDocument.model_validate({key: value for key, value in record.items() if key != "_id"})


class Repository:
    def __init__(self, database: AsyncDatabase):
        self.database = database

    async def user_by_name(self, username: str) -> UserDocument | None:
        return document(UserDocument, await self.database.users.find_one({"username": username}))

    async def user_by_id(self, user_id: str) -> UserDocument | None:
        return document(UserDocument, await self.database.users.find_one({"user_id": user_id}))

    async def add_user(self, user: UserDocument) -> None:
        await self.database.users.insert_one(user.model_dump(mode="json") | {"created_at": user.created_at})

    async def bootstrap_user(self, user: UserDocument) -> None:
        users = self.database.users
        try:
            await users.update_one(
                {"user_id": user.user_id},
                {"$setOnInsert": user.model_dump(mode="json") | {"created_at": user.created_at}},
                upsert=True,
            )
        except DuplicateKeyError:
            if await self.user_by_id(user.user_id) is None:
                raise

    async def add_application(self, application: ApplicationDocument) -> None:
        await self.database.applications.insert_one(
            application.model_dump(mode="json") | {"registered_at": application.registered_at}
        )

    async def application(self, application_id: str) -> ApplicationDocument | None:
        return application_document(await self.database.applications.find_one({"application_id": application_id}))

    async def applications(
        self, after: str | None, limit: int, *, agent_id: str | None = None
    ) -> list[ApplicationDocument]:
        filters = {}
        if after is not None:
            filters["application_id"] = {"$gt": after}
        if agent_id is not None:
            filters.update(agent_id=agent_id, monitoring_mode=MonitoringMode.MANAGED.value)
        cursor = self.database.applications.find(filters).sort("application_id", 1).limit(limit)
        return [application_document(item) async for item in cursor]

    async def replace_application(self, application: ApplicationDocument, *, external_only: bool) -> bool:
        filters = {"application_id": application.application_id}
        if external_only:
            filters["monitoring_mode"] = MonitoringMode.EXTERNAL.value
        result = await self.database.applications.replace_one(
            filters,
            application.model_dump(mode="json") | {"registered_at": application.registered_at},
        )
        return result.matched_count == 1

    async def delete_application(self, application_id: str) -> bool:
        return (await self.database.applications.delete_one({"application_id": application_id})).deleted_count == 1

    async def add_agent(self, agent: AgentDocument) -> None:
        await self.database.agents.insert_one(agent.model_dump(exclude_none=True))

    async def agent(self, agent_id: str) -> AgentDocument | None:
        return document(AgentDocument, await self.database.agents.find_one({"agent_id": agent_id}))

    async def enroll(self, enrollment: str, credential: str, now: datetime) -> AgentDocument | None:
        item = await self.database.agents.find_one_and_update(
            {"enrollment_digest": enrollment, "enrollment_expires_at": {"$gt": now},
             "enrolled_at": None, "revoked_at": None},
            {"$unset": {"enrollment_digest": "", "enrollment_expires_at": ""},
             "$set": {"credential_digest": credential, "enrolled_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return document(AgentDocument, item)

    async def authenticate_agent(self, credential: str) -> AgentDocument | None:
        item = await self.database.agents.find_one({"credential_digest": credential, "revoked_at": None})
        return document(AgentDocument, item)

    async def heartbeat(
        self, credential: str, now: datetime, metadata: AgentMetadata | None = None
    ) -> AgentDocument | None:
        update = {"$max": {"last_heartbeat_at": now}}
        if metadata is not None:
            update["$set"] = {"metadata": metadata.model_dump()}
        item = await self.database.agents.find_one_and_update(
            {"credential_digest": credential, "revoked_at": None},
            update,
            return_document=ReturnDocument.AFTER,
        )
        return document(AgentDocument, item)

    async def revoke_agent(self, agent_id: str, now: datetime) -> AgentDocument | None:
        item = await self.database.agents.find_one_and_update(
            {"agent_id": agent_id, "revoked_at": None},
            {"$set": {"revoked_at": now}, "$unset": {"credential_digest": "", "enrollment_digest": ""}},
            return_document=ReturnDocument.AFTER,
        )
        return document(AgentDocument, item) if item is not None else await self.agent(agent_id)
