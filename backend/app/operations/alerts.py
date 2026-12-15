"""Persistent, deduplicated in-app alert center for HealOps AI."""

from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from backend.app.agents.status import agent_view
from backend.app.schemas.applications import MonitoringMode
from backend.app.schemas.identity import AgentDocument, Identifier, UserDocument

AlertType = Literal[
    "APPLICATION_FAILURE",
    "HIGH_RISK_PREDICTION",
    "AGENT_OFFLINE",
    "RECOVERY_STARTED",
    "RECOVERY_SUCCEEDED",
    "RECOVERY_FAILED",
    "HUMAN_APPROVAL_REQUIRED",
    "INTELLIGENCE_UNAVAILABLE",
]
AlertSeverity = Literal["INFO", "WARNING", "HIGH", "CRITICAL"]

_INTELLIGENCE_OUTAGE_ID = "system:intelligence_outage"


def _strip_id(record: dict | None) -> dict | None:
    if record is None:
        return None
    return {key: value for key, value in record.items() if key != "_id"}


class AlertDocument(BaseModel):
    alert_id: Identifier
    dedupe_key: str = Field(min_length=3, max_length=200)
    alert_type: AlertType
    severity: AlertSeverity
    title: str = Field(min_length=1, max_length=160)
    message: str = Field(min_length=1, max_length=512)
    application_id: Identifier | None = None
    agent_id: Identifier | None = None
    incident_id: Identifier | None = None
    job_id: Identifier | None = None
    attempt_id: Identifier | None = None
    approval_id: Identifier | None = None
    read: bool = False
    read_by: Identifier | None = None
    read_by_username: str | None = None
    read_at: AwareDatetime | None = None
    created_at: AwareDatetime
    details: dict[str, Any] = Field(default_factory=dict)


class AlertStore:
    """Atomic persistence and deduplication for operational alerts."""

    def __init__(self, database: AsyncDatabase):
        self.db = database

    async def emit(
        self,
        *,
        dedupe_key: str,
        alert_type: AlertType,
        severity: AlertSeverity,
        title: str,
        message: str,
        occurred_at: datetime,
        application_id: str | None = None,
        agent_id: str | None = None,
        incident_id: str | None = None,
        job_id: str | None = None,
        attempt_id: str | None = None,
        approval_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> tuple[AlertDocument, bool]:
        """Insert an alert once per dedupe_key; returns (document, created)."""
        doc = AlertDocument(
            alert_id=uuid4().hex,
            dedupe_key=dedupe_key[:200],
            alert_type=alert_type,
            severity=severity,
            title=title[:160],
            message=message[:512],
            application_id=application_id,
            agent_id=agent_id,
            incident_id=incident_id,
            job_id=job_id,
            attempt_id=attempt_id,
            approval_id=approval_id,
            created_at=occurred_at,
            details=details or {},
        )
        payload = doc.model_dump(mode="json") | {"created_at": doc.created_at}
        try:
            res = await self.db.alerts.update_one(
                {"dedupe_key": doc.dedupe_key},
                {"$setOnInsert": payload},
                upsert=True,
            )
            created = bool(res.upserted_id is not None or res.matched_count == 0)
        except DuplicateKeyError:
            created = False
        existing = await self.db.alerts.find_one({"dedupe_key": doc.dedupe_key})
        if existing is None:
            return doc, created
        return AlertDocument.model_validate(_strip_id(existing)), created

    async def list_alerts(
        self,
        *,
        application_id: str | None = None,
        alert_type: str | None = None,
        severity: str | None = None,
        unread_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AlertDocument]:
        filters: dict[str, Any] = {}
        if application_id:
            filters["application_id"] = application_id
        if alert_type:
            filters["alert_type"] = alert_type
        if severity:
            filters["severity"] = severity
        if unread_only:
            filters["read"] = False
        cursor = (
            self.db.alerts.find(filters)
            .sort([("created_at", -1), ("alert_id", -1)])
            .skip(offset)
            .limit(limit)
        )
        return [AlertDocument.model_validate(_strip_id(row)) async for row in cursor]

    async def summary(self, *, application_id: str | None = None) -> dict[str, Any]:
        filters: dict[str, Any] = {"application_id": application_id} if application_id else {}
        rows = await self.db.alerts.find(filters).limit(2000).to_list(length=2000)
        by_severity: dict[str, int] = {}
        by_type: dict[str, int] = {}
        unread = 0
        for row in rows:
            if not row.get("read"):
                unread += 1
            sev = str(row.get("severity") or "INFO")
            by_severity[sev] = by_severity.get(sev, 0) + 1
            kind = str(row.get("alert_type") or "UNKNOWN")
            by_type[kind] = by_type.get(kind, 0) + 1
        return {
            "total": len(rows),
            "unread": unread,
            "by_severity": by_severity,
            "by_type": by_type,
        }

    async def mark_read(self, alert_id: str, user: UserDocument, now: datetime) -> AlertDocument | None:
        existing = await self.db.alerts.find_one({"alert_id": alert_id})
        if existing is None:
            return None
        if existing.get("read"):
            return AlertDocument.model_validate(_strip_id(existing))
        await self.db.alerts.update_one(
            {"alert_id": alert_id, "read": False},
            {
                "$set": {
                    "read": True,
                    "read_by": user.user_id,
                    "read_by_username": user.username,
                    "read_at": now,
                }
            },
        )
        updated = await self.db.alerts.find_one({"alert_id": alert_id})
        return AlertDocument.model_validate(_strip_id(updated)) if updated else None

    async def mark_all_read(
        self, user: UserDocument, now: datetime, *, application_id: str | None = None
    ) -> int:
        filters: dict[str, Any] = {"read": False}
        if application_id:
            filters["application_id"] = application_id
        res = await self.db.alerts.update_many(
            filters,
            {
                "$set": {
                    "read": True,
                    "read_by": user.user_id,
                    "read_by_username": user.username,
                    "read_at": now,
                }
            },
        )
        return int(res.modified_count)

    async def raise_application_failure(
        self,
        incident: dict[str, Any],
        now: datetime,
        *,
        application_name: str | None = None,
    ) -> AlertDocument:
        rank = incident.get("severity_rank") or 2
        severity: AlertSeverity = "CRITICAL" if rank >= 3 else "HIGH" if rank == 2 else "WARNING"
        triggers = ", ".join(incident.get("triggers") or []) or "failure detected"
        label = application_name or incident.get("service_label") or incident["application_id"]
        doc, _ = await self.emit(
            dedupe_key=f"APPLICATION_FAILURE:{incident['incident_id']}",
            alert_type="APPLICATION_FAILURE",
            severity=severity,
            title=f"Application failure detected ({label})",
            message=f"Incident {incident['incident_id']} opened due to {triggers}.",
            occurred_at=incident.get("created_at") or now,
            application_id=incident["application_id"],
            agent_id=incident.get("agent_id"),
            incident_id=incident["incident_id"],
            details={"triggers": list(incident.get("triggers") or []), "severity_rank": rank},
        )
        return doc

    async def raise_high_risk_prediction(
        self,
        *,
        incident_id: str,
        application_id: str,
        agent_id: str | None,
        risk_summary: dict[str, Any],
        now: datetime,
    ) -> AlertDocument:
        risk_level = str(risk_summary.get("risk_level") or "HIGH")
        severity: AlertSeverity = "CRITICAL" if risk_level == "CRITICAL" else "HIGH"
        doc, _ = await self.emit(
            dedupe_key=f"HIGH_RISK_PREDICTION:{incident_id}",
            alert_type="HIGH_RISK_PREDICTION",
            severity=severity,
            title="High-risk failure prediction detected",
            message="Model forecasting or anomaly detection indicates elevated near-term failure risk.",
            occurred_at=now,
            application_id=application_id,
            agent_id=agent_id,
            incident_id=incident_id,
            details=risk_summary,
        )
        return doc


async def sync_agent_offline_alerts(
    database: AsyncDatabase, heartbeat_timeout_seconds: int, now: datetime
) -> list[AlertDocument]:
    """Emit one deduplicated alert per offline transition for enrolled agents serving managed apps."""
    managed_cursor = database.applications.find({"monitoring_mode": MonitoringMode.MANAGED.value})
    agent_apps: dict[str, list[str]] = {}
    async for app in managed_cursor:
        aid = app.get("agent_id")
        if aid:
            agent_apps.setdefault(aid, []).append(app["application_id"])
    if not agent_apps:
        return []

    store = AlertStore(database)
    created_alerts: list[AlertDocument] = []
    agents_cursor = database.agents.find({"agent_id": {"$in": list(agent_apps)}})
    async for raw_agent in agents_cursor:
        cleaned = _strip_id(raw_agent)
        if cleaned is None:
            continue
        agent = AgentDocument.model_validate(cleaned)
        if agent.revoked_at is not None or agent.enrolled_at is None:
            continue
        view = agent_view(agent, heartbeat_timeout_seconds)
        if view.status != "OFFLINE":
            continue
        # Only raise after initial enrollment grace window when never heartbeated.
        if agent.last_heartbeat_at is None and (now - agent.enrolled_at).total_seconds() < heartbeat_timeout_seconds:
            continue
        hb_marker = agent.last_heartbeat_at.isoformat() if agent.last_heartbeat_at else "never"
        doc, created = await store.emit(
            dedupe_key=f"AGENT_OFFLINE:{agent.agent_id}:{hb_marker}",
            alert_type="AGENT_OFFLINE",
            severity="HIGH",
            title=f"Monitoring agent offline ({agent.name})",
            message=f"Agent {agent.agent_id} missed its {heartbeat_timeout_seconds}s heartbeat window.",
            occurred_at=now,
            application_id=agent_apps[agent.agent_id][0],
            agent_id=agent.agent_id,
            details={"application_ids": agent_apps[agent.agent_id], "last_heartbeat_marker": hb_marker},
        )
        if created:
            created_alerts.append(doc)
    return created_alerts


async def record_intelligence_unavailable_alert(
    database: AsyncDatabase,
    now: datetime,
    *,
    application_id: str | None = None,
    incident_id: str | None = None,
    reason: str = "Intelligence service is unavailable",
) -> AlertDocument:
    """Emit at most one alert per active intelligence unavailability outage episode."""
    state = await database.diagnosis_state.find_one({"_id": _INTELLIGENCE_OUTAGE_ID})
    if state and state.get("active") and state.get("episode_id"):
        episode_id = state["episode_id"]
    else:
        episode_id = uuid4().hex
        await database.diagnosis_state.update_one(
            {"_id": _INTELLIGENCE_OUTAGE_ID},
            {"$set": {"active": True, "episode_id": episode_id, "started_at": now, "updated_at": now}},
            upsert=True,
        )
    doc, _ = await AlertStore(database).emit(
        dedupe_key=f"INTELLIGENCE_UNAVAILABLE:{episode_id}",
        alert_type="INTELLIGENCE_UNAVAILABLE",
        severity="WARNING",
        title="Intelligence service unavailable",
        message=reason[:512],
        occurred_at=now,
        application_id=application_id,
        incident_id=incident_id,
        details={"episode_id": episode_id},
    )
    return doc


async def clear_intelligence_unavailable_alert(database: AsyncDatabase, now: datetime) -> None:
    """Close an active intelligence outage episode once service readiness/calls succeed."""
    await database.diagnosis_state.update_one(
        {"_id": _INTELLIGENCE_OUTAGE_ID, "active": True},
        {"$set": {"active": False, "resolved_at": now, "updated_at": now}},
    )
