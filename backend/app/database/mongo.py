import asyncio
import logging
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qsl, urlsplit

from dns.asyncresolver import get_default_resolver
from pymongo import AsyncMongoClient, IndexModel
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from backend.app.core.config import Settings
from backend.app.core.responses import event


async def ensure_indexes(database: AsyncDatabase) -> None:
    await database.users.create_indexes([
        IndexModel("user_id", unique=True),
        IndexModel("username", unique=True),
    ])
    await database.applications.create_indexes([
        IndexModel("application_id", unique=True),
        IndexModel([("agent_id", 1), ("monitoring_mode", 1), ("application_id", 1)]),
    ])
    await database.agents.create_indexes([
        IndexModel("agent_id", unique=True),
        IndexModel("enrollment_digest", unique=True, sparse=True),
        IndexModel("enrollment_expires_at", expireAfterSeconds=0),
        IndexModel("credential_digest", unique=True, sparse=True),
    ])
    await database.telemetry.create_indexes([
        IndexModel([("application_id", 1), ("observed_at", -1)]),
        IndexModel("expires_at", expireAfterSeconds=0),
    ])
    await database.incidents.create_indexes([
        IndexModel("incident_id", unique=True),
        IndexModel([("application_id", 1), ("service_id", 1)], unique=True,
                   name="one_open_per_service", partialFilterExpression={"status": "OPEN"}),
        IndexModel([("application_id", 1), ("created_at", -1)]),
        IndexModel([("created_at", -1), ("incident_id", -1)]),
    ])
    await database.recovery_policies.create_indexes([
        IndexModel("policy_id", unique=True),
        IndexModel("application_id", unique=True),
    ])
    await database.recovery_jobs.create_indexes([
        IndexModel("job_id", unique=True),
        IndexModel("idempotency_key", unique=True),
        IndexModel(
            "application_id",
            unique=True,
            name="one_active_job_per_application",
            partialFilterExpression={
                "status": {"$in": ["PENDING_APPROVAL", "QUEUED", "DISPATCHED", "ACKNOWLEDGED", "RUNNING"]}
            },
        ),
        IndexModel([("agent_id", 1), ("status", 1), ("expires_at", 1)]),
        IndexModel([("incident_id", 1), ("created_at", -1)]),
        IndexModel([("application_id", 1), ("created_at", -1)]),
    ])
    await database.recovery_attempts.create_indexes([
        IndexModel("attempt_id", unique=True),
        IndexModel("job_id", unique=True),
        IndexModel([("incident_id", 1), ("created_at", -1)]),
        IndexModel([("application_id", 1), ("created_at", -1)]),
    ])
    await database.approvals.create_indexes([
        IndexModel("approval_id", unique=True),
        IndexModel([("incident_id", 1), ("status", 1)]),
        IndexModel([("application_id", 1), ("status", 1)]),
        IndexModel("expires_at"),
    ])
    await database.recovery_verifications.create_indexes([
        IndexModel("verification_id", unique=True),
        IndexModel("attempt_id", unique=True),
        IndexModel([("incident_id", 1), ("started_at", -1)]),
        IndexModel([("status", 1), ("timeout_at", 1)]),
    ])
    await database.emergency_stops.create_indexes([
        IndexModel("scope", unique=True),
        IndexModel([("application_id", 1), ("active", 1)]),
    ])
    await database.audit_events.create_indexes([
        IndexModel("event_id", unique=True),
        IndexModel([("application_id", 1), ("occurred_at", -1)]),
        IndexModel([("incident_id", 1), ("occurred_at", -1)]),
        IndexModel([("occurred_at", -1), ("event_id", -1)]),
    ])
    await database.configuration_versions.create_indexes([
        IndexModel("version_id", unique=True),
        IndexModel([("application_id", 1), ("version", 1)], unique=True),
    ])
    await database.alerts.create_indexes([
        IndexModel("alert_id", unique=True),
        IndexModel("dedupe_key", unique=True),
        IndexModel([("created_at", -1), ("alert_id", -1)]),
        IndexModel([("read", 1), ("created_at", -1)]),
        IndexModel([("application_id", 1), ("created_at", -1)]),
    ])


def atlas_uri(uri: str) -> str:
    parsed = urlsplit(uri)
    if parsed.scheme != "mongodb+srv" or not parsed.hostname or not parsed.hostname.endswith(".mongodb.net"):
        raise ValueError("An Atlas mongodb+srv connection URI is required")
    if any(key.lower() in {
        "tls", "ssl", "tlsinsecure", "tlsallowinvalidcertificates", "tlsallowinvalidhostnames",
        "tlscafile", "tlscertificatekeyfile", "tlscertificatekeyfilepassword", "tlsdisableocspendpointcheck",
    } for key, _ in parse_qsl(parsed.query)):
        raise ValueError("TLS settings are managed by HealOps")
    return uri


class Mongo:
    def __init__(self, settings: Settings, bootstrap: Callable[[AsyncDatabase], Awaitable[None]]):
        self.settings = settings
        self.bootstrap = bootstrap
        self.client: AsyncMongoClient | None = None
        self.initialized = False
        self.lock = asyncio.Lock()

    def database(self, name: str) -> AsyncDatabase | None:
        return self.client[name] if self.client is not None else None

    @property
    def healops(self) -> AsyncDatabase | None:
        return self.database(self.settings.mongodb_database)

    @property
    def hospital(self) -> AsyncDatabase | None:
        return self.database(self.settings.hospital_database)

    @property
    def inventory(self) -> AsyncDatabase | None:
        return self.database(self.settings.inventory_database)

    async def ready(self) -> bool:
        if self.settings.mongodb_uri is None:
            return False

        async with self.lock:
            try:
                if self.client is None:
                    if self.settings.mongodb_dns_server is not None:
                        get_default_resolver().nameservers = [str(self.settings.mongodb_dns_server)]
                    self.client = AsyncMongoClient(
                        atlas_uri(self.settings.mongodb_uri.get_secret_value()),
                        tz_aware=True,
                        tls=True,
                        timeoutMS=self.settings.mongodb_timeout_ms,
                        connectTimeoutMS=self.settings.mongodb_timeout_ms,
                        serverSelectionTimeoutMS=self.settings.mongodb_timeout_ms,
                        appname="HealOps-Phase-A",
                    )
                database = self.client[self.settings.mongodb_database]
                reply = await database.command("ping")
                if reply.get("ok") != 1:
                    return False
                if not self.initialized:
                    await ensure_indexes(database)
                    await self.bootstrap(database)
                    self.initialized = True
                    event(logging.INFO, "database_initialized")
                return True
            except (PyMongoError, ValueError) as exc:
                event(logging.WARNING, "database_not_ready", error_type=type(exc).__name__,
                      code=getattr(exc, "code", None))
                return False

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()
            self.client = None
            self.initialized = False
