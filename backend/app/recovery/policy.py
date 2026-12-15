"""Independent deterministic recovery policy engine."""

from datetime import datetime

from backend.app.recovery.registry import SUPPORTED_ACTIONS, validate_action
from backend.app.schemas.applications import ApplicationDocument, MonitoringMode
from backend.app.schemas.identity import AgentDocument
from backend.app.schemas.recovery import (
    ApprovalDocument,
    PolicyDecisionStatus,
    PolicyEvaluation,
    PolicyReason,
    RecoveryAttemptDocument,
    RecoveryJobDocument,
    RecoveryPolicyDocument,
    TriggerMode,
)

NON_EXECUTION_OUTCOMES = frozenset({"EXPIRED", "CANCELLED"})


def evaluate_recovery_policy(
    *,
    application: ApplicationDocument | None,
    agent: AgentDocument | None,
    heartbeat_timeout_seconds: int,
    incident: dict | None,
    evidence_observed_at: datetime | None,
    policy: RecoveryPolicyDocument | None,
    emergency_stop: dict,
    active_job: RecoveryJobDocument | None,
    incident_attempts: list[RecoveryAttemptDocument],
    recent_attempts: list[RecoveryAttemptDocument],
    approved_record: ApprovalDocument | None,
    has_verified_config: bool,
    has_verified_backup: bool,
    requested_action: str | None,
    parameters: dict | None,
    trigger_mode: TriggerMode,
    now: datetime,
) -> PolicyEvaluation:
    reasons: list[PolicyReason] = []
    checks: dict[str, bool] = {}

    # 1. Application identity and managed mode
    app_ok = application is not None and application.monitoring_mode == MonitoringMode.MANAGED
    checks["application_managed"] = app_ok
    if not app_ok:
        reasons.append(PolicyReason(code="APPLICATION_NOT_MANAGED", message="Application must exist and use MANAGED monitoring"))

    # 2. Agent identity and assignment
    agent_assigned = bool(
        app_ok
        and application.agent_id
        and agent is not None
        and agent.agent_id == application.agent_id
        and agent.enrolled_at is not None
        and agent.revoked_at is None
    )
    checks["agent_assigned"] = agent_assigned
    if not agent_assigned:
        reasons.append(PolicyReason(code="AGENT_NOT_ASSIGNED_OR_REVOKED", message="Assigned enrolled unrevoked agent is missing"))

    agent_online = bool(
        agent_assigned
        and agent.last_heartbeat_at is not None
        and 0 <= (now - agent.last_heartbeat_at).total_seconds() <= heartbeat_timeout_seconds
    )
    checks["agent_online"] = agent_online
    if not agent_online:
        reasons.append(PolicyReason(code="AGENT_OFFLINE", message="Assigned monitoring agent heartbeat is stale or absent"))

    # 3. Incident status
    incident_open = incident is not None and incident.get("status") == "OPEN"
    checks["incident_open"] = incident_open
    if not incident_open:
        reasons.append(PolicyReason(code="INCIDENT_NOT_OPEN", message="Recovery applies only to OPEN incidents"))

    # 4. Emergency stop status (global or application)
    stop_inactive = not bool(emergency_stop.get("active"))
    checks["emergency_stop_inactive"] = stop_inactive
    if not stop_inactive:
        for msg in emergency_stop.get("reasons") or ["Emergency stop is active"]:
            reasons.append(PolicyReason(code="EMERGENCY_STOP_ACTIVE", message=msg))

    # 5. Configured recovery policy
    policy_enabled = policy is not None and policy.enabled
    checks["policy_enabled"] = policy_enabled
    if not policy_enabled:
        reasons.append(PolicyReason(code="POLICY_DISABLED", message="Application recovery policy is disabled or unconfigured"))

    if trigger_mode == "AUTOMATIC":
        auto_enabled = bool(policy_enabled and policy.auto_recovery_enabled)
        checks["auto_recovery_enabled"] = auto_enabled
        if not auto_enabled:
            reasons.append(PolicyReason(code="AUTO_RECOVERY_DISABLED", message="Automatic recovery is not enabled in policy"))
    else:
        checks["auto_recovery_enabled"] = True

    # 6. Observation freshness
    max_age = policy.max_observation_age_seconds if policy else 55
    observation_fresh = bool(
        evidence_observed_at is not None
        and 0 <= (now - evidence_observed_at).total_seconds() <= max_age
    )
    checks["observation_fresh"] = observation_fresh
    if trigger_mode == "AUTOMATIC" and not observation_fresh:
        reasons.append(PolicyReason(code="TELEMETRY_STALE", message="Latest application observation is missing or stale"))

    # 7. Intelligence recommendation, uncertainty, and abstention
    analysis_status = (incident or {}).get("analysis_status") if incident else None
    analysis = (incident or {}).get("analysis") if incident else None
    if trigger_mode == "AUTOMATIC":
        unsafe_claim = bool(
            isinstance(analysis, dict)
            and (analysis.get("recovery_authorized") is not False or analysis.get("execution_performed") is not False)
        )
        not_abstained = (
            analysis_status == "PROCEED_TO_POLICY_CHECK"
            and isinstance(analysis, dict)
            and not unsafe_claim
            and bool(analysis.get("recommended_action"))
        )
        checks["intelligence_eligible"] = not_abstained
        if not not_abstained:
            reasons.append(
                PolicyReason(
                    code="INTELLIGENCE_ABSTAINED_OR_INELIGIBLE",
                    message=f"Intelligence status '{analysis_status or 'NONE'}' does not permit automatic recovery",
                )
            )
        candidate_action = requested_action or (analysis.get("recommended_action") if isinstance(analysis, dict) else None)
    else:
        checks["intelligence_eligible"] = True
        candidate_action = requested_action

    # 8. Restricted action registry validation
    if candidate_action is None or not str(candidate_action).strip():
        checks["action_supported"] = False
        if not reasons:
            reasons.append(PolicyReason(code="NO_ACTION_SPECIFIED", message="No recovery action was recommended or requested"))
        return PolicyEvaluation(
            decision="DENIED",
            action=None,
            risk_level=None,
            requires_approval=True,
            reasons=reasons,
            checks=checks,
            evaluated_at=now,
        )

    validation = validate_action(candidate_action, parameters)
    checks["action_supported"] = validation.status == "SUPPORTED"
    if validation.status != "SUPPORTED":
        reasons.append(PolicyReason(code=f"ACTION_{validation.status}", message=validation.reason))
        decision: PolicyDecisionStatus = "UNSUPPORTED" if validation.status in {"UNSUPPORTED", "PROHIBITED"} else "DENIED"
        return PolicyEvaluation(
            decision=decision,
            action=candidate_action,
            risk_level=validation.definition.risk_level if validation.definition else None,
            requires_approval=True,
            reasons=reasons,
            checks=checks,
            evaluated_at=now,
        )

    assert validation.action is not None and validation.definition is not None
    action = validation.action
    definition = validation.definition

    # 9. Action allowlist (application recovery_permissions AND policy allowed_actions)
    app_allowed = bool(app_ok and action in application.recovery_permissions.actions)
    policy_allowed = bool(policy_enabled and action in policy.allowed_actions)
    checks["action_allowlisted"] = app_allowed and policy_allowed
    if not app_allowed:
        reasons.append(
            PolicyReason(code="ACTION_NOT_PERMITTED_ON_APPLICATION", message=f"Action '{action.value}' is not in application recovery_permissions")
        )
    if not policy_allowed:
        reasons.append(
            PolicyReason(code="ACTION_NOT_IN_POLICY_ALLOWLIST", message=f"Action '{action.value}' is not in policy allowed_actions")
        )

    # 10. Available recovery capabilities
    capability_ok = False
    if definition.executor == "BACKEND":
        if definition.requires_config_version:
            capability_ok = has_verified_config
            if not capability_ok:
                reasons.append(PolicyReason(code="CONFIG_VERSION_UNAVAILABLE", message="No approved configuration version available"))
        elif definition.requires_backup:
            capability_ok = has_verified_backup
            if not capability_ok:
                reasons.append(PolicyReason(code="VERIFIED_BACKUP_UNAVAILABLE", message="No verified backup available"))
        else:
            capability_ok = True
    else:
        caps = (agent.metadata.capabilities.get(application.application_id, []) if agent and agent.metadata and app_ok else [])
        capability_ok = action.value in caps
        if not capability_ok:
            reasons.append(
                PolicyReason(
                    code="AGENT_CAPABILITY_UNAVAILABLE",
                    message=f"Assigned agent does not advertise local capability '{action.value}' for this application",
                )
            )
    checks["capability_available"] = capability_ok

    # 11. Concurrency lock on same application
    no_conflict = active_job is None
    checks["no_concurrent_job"] = no_conflict
    if not no_conflict:
        reasons.append(
            PolicyReason(
                code="CONCURRENT_RECOVERY_ACTIVE",
                message=f"Active job '{active_job.job_id}' ({active_job.status}) already exists for this application",
            )
        )

    # 12. Attempt and retry limits
    executed_incident_attempts = [
        item for item in incident_attempts if item.execution_status not in NON_EXECUTION_OUTCOMES
    ]
    executed_recent_attempts = [
        item for item in recent_attempts if item.execution_status not in NON_EXECUTION_OUTCOMES
    ]
    max_incident = policy.max_attempts_per_incident if policy else 3
    max_hour = policy.max_attempts_per_hour if policy else 5
    within_incident_limit = len(executed_incident_attempts) < max_incident
    within_hourly_limit = len(executed_recent_attempts) < max_hour
    checks["within_attempt_limits"] = within_incident_limit and within_hourly_limit
    if not within_incident_limit:
        reasons.append(
            PolicyReason(
                code="INCIDENT_ATTEMPT_LIMIT_REACHED",
                message=f"Incident reached maximum recovery attempts ({len(executed_incident_attempts)}/{max_incident})",
            )
        )
    if not within_hourly_limit:
        reasons.append(
            PolicyReason(
                code="HOURLY_ATTEMPT_LIMIT_REACHED",
                message=f"Application reached hourly attempt limit ({len(executed_recent_attempts)}/{max_hour})",
            )
        )

    # 13. Cooldown
    cooldown = policy.cooldown_seconds if policy else 60
    cooldown_ok = True
    started_recent_attempts = [
        item for item in executed_recent_attempts if item.execution_status != "PENDING"
    ]
    if started_recent_attempts:
        latest_ts = max(item.finished_at or item.started_at or item.created_at for item in started_recent_attempts)
        elapsed = (now - latest_ts).total_seconds()
        cooldown_ok = elapsed >= cooldown
        if not cooldown_ok:
            reasons.append(
                PolicyReason(
                    code="RECOVERY_COOLDOWN_ACTIVE",
                    message=f"Cooldown active ({int(max(0, cooldown - elapsed))}s remaining of {cooldown}s)",
                )
            )
    checks["cooldown_elapsed"] = cooldown_ok

    # 14. Risk level & human approval requirements
    requires_approval = False
    if trigger_mode == "AUTOMATIC" and policy is not None:
        requires_approval = (
            action in policy.approval_required_actions
            or definition.risk_level in policy.require_approval_for_risk_levels
        )
    elif trigger_mode == "MANUAL":
        requires_approval = False

    approval_ok = True
    if requires_approval:
        approval_ok = bool(
            approved_record is not None
            and approved_record.status == "APPROVED"
            and approved_record.incident_id == (incident or {}).get("incident_id")
            and approved_record.application_id == (application.application_id if application else None)
            and approved_record.action == action
            and approved_record.expires_at > now
        )
    checks["approval_satisfied"] = approval_ok

    hard_checks = [
        value
        for key, value in checks.items()
        if key != "approval_satisfied" and (key != "observation_fresh" or trigger_mode == "AUTOMATIC")
    ]
    if not all(hard_checks):
        return PolicyEvaluation(
            decision="DENIED",
            action=action.value,
            risk_level=definition.risk_level,
            requires_approval=requires_approval,
            reasons=reasons,
            checks=checks,
            evaluated_at=now,
        )

    if not approval_ok:
        reasons.append(
            PolicyReason(
                code="HUMAN_APPROVAL_REQUIRED",
                message=f"Action '{action.value}' (risk {definition.risk_level.value}) requires authorized human approval",
            )
        )
        return PolicyEvaluation(
            decision="APPROVAL_REQUIRED",
            action=action.value,
            risk_level=definition.risk_level,
            requires_approval=True,
            reasons=reasons,
            checks=checks,
            evaluated_at=now,
        )

    reasons.append(
        PolicyReason(
            code="POLICY_AUTHORIZED",
            message=f"All policy, safety, capability, and limit checks passed for '{action.value}' ({trigger_mode})",
        )
    )
    return PolicyEvaluation(
        decision="AUTHORIZED",
        action=action.value,
        risk_level=definition.risk_level,
        requires_approval=requires_approval,
        reasons=reasons,
        checks=checks,
        evaluated_at=now,
    )
