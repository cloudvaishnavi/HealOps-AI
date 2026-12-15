"""Enroll, validate and run a standalone HealOps monitoring agent."""

import argparse
import asyncio
import getpass
import json
import sqlite3
import sys
import warnings
from pathlib import Path

from . import __version__
from .legacy import check, dashboard_url
from .legacy import main as legacy_main
from .runner import AgentRejected, backend_client, data_request, fetch_assignments, log, run
from .state import Spool, default_state, prepare_state, read_identity, state_lock, write_identity
from .config import load_config


async def enroll(config, directory: Path, token: str):
    if not 43 <= len(token) <= 128 or not token.isascii():
        raise ValueError("An enrollment token is required")
    if (directory / "identity.bin").exists():
        raise ValueError("State directory is already enrolled")
    async with backend_client(config) as client:
        data = await data_request(client, "POST", "/api/v1/agents/enroll", json={"enrollment_token": token})
    return write_identity(directory, data["agent_id"], str(config.backend), data["access_token"])


async def diagnostics(config, identity):
    async with backend_client(config, identity.access_token.get_secret_value()) as client:
        live = await data_request(client, "GET", "/health/live")
        configured = {item.application_id for item in config.applications}
        assigned = await fetch_assignments(client, configured)
        log("diagnostics", backend_live=live.get("status") == "LIVE",
            configured=len(configured), assigned=len(assigned))


def read_status(directory: Path, identity):
    result = {"agent_id": identity.agent_id, "host_id": identity.host_id, "version": __version__,
              "queued_events": 0, "dropped_events": 0}
    file = directory / "spool.sqlite3"
    if file.exists():
        connection = sqlite3.connect(file.absolute().as_uri() + "?mode=ro", uri=True)
        try:
            result["queued_events"] = connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            result["dropped_events"] = connection.execute("SELECT value FROM stats WHERE key='dropped'").fetchone()[0]
        finally:
            connection.close()
    print(json.dumps(result))


def main() -> int:
    if "--dashboard" in sys.argv[1:]:
        return legacy_main()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("healops-agent.toml"))
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("enroll")
    register.add_argument("--token-stdin", action="store_true")
    for command in ("validate", "start", "status", "diagnostics"):
        commands.add_parser(command)
    options = parser.parse_args()
    try:
        config = load_config(options.config)
        if options.command == "validate":
            log("configuration_valid", applications=len(config.applications))
            return 0
        directory = prepare_state(options.state_dir or default_state())
        if options.command == "enroll":
            with state_lock(directory), warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                token = sys.stdin.readline(130).strip() if options.token_stdin else getpass.getpass("Enrollment token: ")
                identity = asyncio.run(enroll(config, directory, token))
            log("agent_enrolled", agent_id=identity.agent_id, version=__version__)
            return 0
        identity = read_identity(directory, str(config.backend))
        if options.command == "status":
            read_status(directory, identity)
        elif options.command == "diagnostics":
            asyncio.run(diagnostics(config, identity))
        else:
            with state_lock(directory):
                spool = Spool(directory, config.queue_events, config.queue_bytes)
                try:
                    log("agent_started", agent_id=identity.agent_id, version=__version__)
                    return asyncio.run(run(config, identity, spool))
                finally:
                    log("agent_stopped", **spool.status())
                    spool.close()
        return 0
    except KeyboardInterrupt:
        return 0
    except AgentRejected:
        log("agent_credential_rejected")
        return 1
    except Exception as error:
        # Libraries may retain token-bearing request data on exceptions. Emit exception classes only.
        log("agent_command_failed", command=options.command, error_type=type(error).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
