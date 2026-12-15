"""Restricted local recovery executor for the standalone monitoring agent."""

import asyncio
from datetime import UTC, datetime
import os
from pathlib import Path
import subprocess
import tempfile
from time import perf_counter

import httpx
import psutil

from . import __version__
from .collect import probe
from .config import AgentConfig, Application, ProcessTarget, RestartDefinition, endpoint
from .protocol import AgentJobAck, AgentJobAckReceipt, AgentJobResult, AgentRecoveryJob

SUPPORTED_AGENT_ACTIONS = frozenset({"RESTART_SERVICE", "RETRY_WITH_BACKOFF"})


def configured_capabilities(config: AgentConfig) -> dict[str, list[str]]:
    capabilities: dict[str, list[str]] = {}
    for app in config.applications:
        if app.recovery and app.recovery.enabled:
            allowed = [action for action in app.recovery.allowed_actions if action in SUPPORTED_AGENT_ACTIONS]
            if allowed:
                capabilities[app.application_id] = allowed
    return capabilities


def _read_pid_from_target(target: ProcessTarget | None, fallback_pid_file: Path | None) -> int | None:
    pid_file = target.pid_file if (target and target.pid_file is not None) else fallback_pid_file
    if pid_file is not None and pid_file.exists():
        raw = pid_file.read_text(encoding="ascii").strip()
        if raw.isascii() and raw.isdecimal() and len(raw) <= 10:
            return int(raw)
        return None
    return target.pid if target else None


def _write_pid_file(pid_file: Path, pid: int) -> None:
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="ascii", dir=pid_file.parent, prefix=".pid-", delete=False
        ) as stream:
            pending = Path(stream.name)
            stream.write(str(pid))
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(pid_file)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _verify_existing_process(pid: int, expected_exe: Path, required_arguments: list[str]) -> psutil.Process | None:
    try:
        proc = psutil.Process(pid)
        if not proc.is_running():
            return None
        if Path(proc.exe()).resolve() != expected_exe.resolve():
            return None
        if required_arguments:
            cmdline = proc.cmdline()
            if not all(arg in cmdline for arg in required_arguments):
                return None
        return proc
    except (OSError, ValueError, psutil.Error):
        return None


async def _stop_verified_process(proc: psutil.Process, timeout: float) -> None:
    def terminate_and_wait() -> None:
        children = []
        try:
            children = proc.children(recursive=True)
        except psutil.Error:
            children = []
        for child in children:
            try:
                child.terminate()
            except psutil.Error:
                pass
        try:
            proc.terminate()
        except psutil.Error:
            pass
        _, alive = psutil.wait_procs([*children, proc], timeout=timeout)
        for target in alive:
            try:
                target.kill()
            except psutil.Error:
                pass
        if alive:
            psutil.wait_procs(alive, timeout=3.0)

    await asyncio.to_thread(terminate_and_wait)


async def execute_restart_service(
    app: Application,
    restart: RestartDefinition,
    timeout_seconds: float,
    cancel_event: asyncio.Event,
) -> AgentJobResult:
    started = perf_counter()
    if cancel_event.is_set():
        return AgentJobResult(
            status="CANCELLED",
            observed_at=datetime.now(UTC),
            duration_seconds=round(perf_counter() - started, 3),
            error_code="CANCELLED",
            message="Recovery cancelled before restart started",
        )

    existing_pid = _read_pid_from_target(app.process, restart.pid_file)
    req_args = app.process.required_arguments if app.process else []
    if existing_pid:
        verified = _verify_existing_process(existing_pid, restart.executable, req_args)
        if verified is not None:
            await _stop_verified_process(verified, min(restart.stop_timeout_seconds, timeout_seconds))

    if cancel_event.is_set():
        return AgentJobResult(
            status="CANCELLED",
            observed_at=datetime.now(UTC),
            duration_seconds=round(perf_counter() - started, 3),
            error_code="CANCELLED",
            message="Recovery cancelled before starting managed process",
        )

    env = os.environ.copy()
    env.update(restart.environment)
    kwargs: dict = {
        "cwd": str(restart.working_directory),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS

    process = await asyncio.create_subprocess_exec(str(restart.executable), *restart.arguments, **kwargs)
    if restart.pid_file is not None:
        _write_pid_file(restart.pid_file, process.pid)

    await asyncio.sleep(min(restart.startup_wait_seconds, max(0.2, timeout_seconds - 0.5)))
    alive = _verify_existing_process(process.pid, restart.executable, req_args)
    duration = round(perf_counter() - started, 3)
    if alive is None or process.returncode is not None:
        return AgentJobResult(
            status="FAILED",
            observed_at=datetime.now(UTC),
            duration_seconds=duration,
            exit_code=process.returncode,
            pid=process.pid,
            error_code="PROCESS_FAILED_TO_STAY_UP",
            message="Restarted managed process did not remain running",
        )
    return AgentJobResult(
        status="SUCCEEDED",
        observed_at=datetime.now(UTC),
        duration_seconds=duration,
        exit_code=None,
        pid=process.pid,
        message=f"Managed process restarted cleanly (PID {process.pid})",
        details={"pid": process.pid},
    )


async def execute_retry_with_backoff(
    app: Application,
    parameters: dict,
    allow_http_loopback: bool,
    cancel_event: asyncio.Event,
) -> AgentJobResult:
    started = perf_counter()
    retry_cfg = app.recovery.retry if (app.recovery and app.recovery.retry) else None
    target_probe = str(parameters.get("target_probe") or (retry_cfg.target_probe if retry_cfg else "health"))
    max_retries = int(parameters.get("max_retries") or (retry_cfg.max_retries if retry_cfg else 3))
    backoff = float(parameters.get("backoff_seconds") or (retry_cfg.backoff_seconds if retry_cfg else 1.0))

    target_url = app.health_url if target_probe == "health" else next(
        (item.url for item in app.probes if item.name == target_probe), None
    )
    if target_url is None:
        return AgentJobResult(
            status="REJECTED",
            observed_at=datetime.now(UTC),
            duration_seconds=round(perf_counter() - started, 3),
            error_code="UNKNOWN_PROBE",
            message=f"Target probe '{target_probe}' is not locally configured",
        )

    url = endpoint(target_url, allow_http_loopback)
    last_result = "UNKNOWN"
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=app.timeout_seconds) as local:
        for attempt_idx in range(1, max_retries + 1):
            if cancel_event.is_set():
                return AgentJobResult(
                    status="CANCELLED",
                    observed_at=datetime.now(UTC),
                    duration_seconds=round(perf_counter() - started, 3),
                    error_code="CANCELLED",
                    message="Retry operation cancelled before completion",
                )
            reading = await probe(local, url, app.timeout_seconds, [])
            last_result = reading.result
            if reading.result == "HEALTHY":
                return AgentJobResult(
                    status="SUCCEEDED",
                    observed_at=datetime.now(UTC),
                    duration_seconds=round(perf_counter() - started, 3),
                    message=f"Probe '{target_probe}' succeeded on retry attempt {attempt_idx}",
                    details={"attempts": attempt_idx, "http_status": reading.status},
                )
            if attempt_idx < max_retries:
                await asyncio.sleep(backoff * attempt_idx)

    return AgentJobResult(
        status="FAILED",
        observed_at=datetime.now(UTC),
        duration_seconds=round(perf_counter() - started, 3),
        error_code="RETRY_EXHAUSTED",
        message=f"Probe '{target_probe}' remained {last_result} after {max_retries} retries",
        details={"attempts": max_retries, "last_result": last_result},
    )


async def process_recovery_job(
    *,
    job: AgentRecoveryJob,
    config: AgentConfig,
    active_assignments: set[str],
    spool,
    client: httpx.AsyncClient,
    cancel_event: asyncio.Event,
) -> AgentJobResult | None:
    """Validate job locally, acknowledge with backend, execute within timeout, and report outcome."""
    configured = {app.application_id: app for app in config.applications}
    now = datetime.now(UTC)

    if spool.has_executed_job(job.job_id):
        return None

    async def report(res: AgentJobResult) -> AgentJobResult:
        spool.record_executed_job(job.job_id, res.status, datetime.now(UTC).isoformat())
        response = await client.post(
            f"/api/v1/agents/recovery/jobs/{job.job_id}/result",
            json=res.model_dump(mode="json"),
        )
        response.raise_for_status()
        return res

    if job.expires_at <= now:
        return None
    if job.application_id not in configured or job.application_id not in active_assignments:
        return await report(
            AgentJobResult(
                status="REJECTED",
                observed_at=now,
                duration_seconds=0.0,
                error_code="APPLICATION_NOT_ASSIGNED",
                message="Application is not locally configured and assigned to this agent",
            )
        )

    app = configured[job.application_id]
    if (
        job.action not in SUPPORTED_AGENT_ACTIONS
        or app.recovery is None
        or not app.recovery.enabled
        or job.action not in app.recovery.allowed_actions
    ):
        return await report(
            AgentJobResult(
                status="REJECTED",
                observed_at=now,
                duration_seconds=0.0,
                error_code="ACTION_NOT_ALLOWLISTED",
                message=f"Action '{job.action}' is not enabled in the agent's local allowlist",
            )
        )

    ack_response = await client.post(
        f"/api/v1/agents/recovery/jobs/{job.job_id}/ack",
        json=AgentJobAck(agent_version=__version__, observed_at=now).model_dump(mode="json"),
    )
    if ack_response.status_code in (401, 403):
        ack_response.raise_for_status()
    ack_receipt = AgentJobAckReceipt.model_validate(ack_response.json()["data"])
    if not ack_receipt.accepted:
        spool.record_executed_job(job.job_id, f"SKIPPED:{ack_receipt.status}", datetime.now(UTC).isoformat())
        return None

    started = perf_counter()
    try:
        async with asyncio.timeout(job.execution_timeout_seconds):
            if job.action == "RESTART_SERVICE":
                if app.recovery.restart is None:
                    result = AgentJobResult(
                        status="REJECTED",
                        observed_at=datetime.now(UTC),
                        duration_seconds=0.0,
                        error_code="MISSING_RESTART_DEFINITION",
                        message="No local startup definition configured for RESTART_SERVICE",
                    )
                else:
                    result = await execute_restart_service(
                        app, app.recovery.restart, float(job.execution_timeout_seconds), cancel_event
                    )
            else:
                result = await execute_retry_with_backoff(
                    app, job.parameters, config.allow_http_loopback, cancel_event
                )
    except TimeoutError:
        result = AgentJobResult(
            status="TIMED_OUT",
            observed_at=datetime.now(UTC),
            duration_seconds=round(perf_counter() - started, 3),
            error_code="EXECUTION_TIMEOUT",
            message=f"Recovery execution exceeded {job.execution_timeout_seconds}s timeout",
        )

    return await report(result)
