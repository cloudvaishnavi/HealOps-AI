import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from backend.app.authentication.security import digest, utc_now
from backend.app.repositories.mongo import Repository
from healops_agent.protocol import AGENT_SOCKET_SUBPROTOCOL, AgentHeartbeat, AgentHello, HeartbeatAccepted

router = APIRouter(prefix="/agents", tags=["Agents"])


async def read_message(socket, schema, timeout):
    async with asyncio.timeout(timeout):
        message = await socket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect
    text = message.get("text")
    if text is None or len(text) > 1024:
        raise ValueError("Invalid agent frame")
    return schema.model_validate_json(text)


@router.websocket("/ws")
async def agent_socket(socket: WebSocket):
    header = socket.headers.get("authorization", "")
    scheme, separator, token = header.partition(" ")
    if (
        not separator or scheme.lower() != "bearer" or not 1 <= len(token) <= 128
        or AGENT_SOCKET_SUBPROTOCOL not in socket.scope.get("subprotocols", [])
    ):
        await socket.close(code=1008)
        return
    credential = digest(token)
    mongo = socket.app.state.mongo
    try:
        if not mongo.initialized and not await mongo.ready():
            await socket.close(code=1013)
            return
        repository = Repository(mongo.healops)
        agent = await repository.authenticate_agent(credential)
        if agent is None:
            await socket.close(code=1008)
            return
        await socket.accept(subprotocol=AGENT_SOCKET_SUBPROTOCOL)
        hello = await read_message(socket, AgentHello, 8)
        if hello.agent_id != agent.agent_id:
            await socket.close(code=1008)
            return
        while True:
            await read_message(socket, AgentHeartbeat, socket.app.state.settings.heartbeat_timeout_seconds + 5)
            now = utc_now()
            if await repository.heartbeat(credential, now, hello.metadata) is None:
                await socket.close(code=1008)
                return
            await socket.send_text(HeartbeatAccepted(received_at=now).model_dump_json())
    except WebSocketDisconnect:
        return
    except (ValidationError, ValueError):
        await socket.close(code=1008)
    except (PyMongoError, TimeoutError):
        await socket.close(code=1013)
