# Phase C completion report

Phase C ships HealOps Agent 0.3.0 as an independently installable Python package. The Windows agent enrolls through the Phase A API, authenticates with a protected local credential, and monitors explicitly assigned applications. It sends heartbeat messages over an authenticated outbound WebSocket with HTTP fallback and posts batched telemetry to the backend. Phase A enrollment, application registration, and role behavior remain in place.

## Verification

| Check | Actual result |
| --- | --- |
| Full pytest suite | 38 passed. 35 isolated tests and 3 live Atlas cases. |
| Phase A regression coverage | All 23 existing isolated cases and both existing Atlas regression cases passed. |
| Standalone installation | Installed into a dedicated Windows virtual environment and ran the CLI from outside the project source tree. pip check passed. |
| Enrollment and credentials | Enrolled via the real API and rejected token reuse. Verified current-user DPAPI, a protected owner/SYSTEM ACL, and origin binding. |
| Real monitoring | One installed agent watched both independently started demo applications. Atlas held host CPU, memory, disk and network observations, verified process CPU, RSS and uptime, health and readiness timings, explicitly configured dependency and app-storage probes, selected application metrics, and application request logs. |
| Heartbeat and revocation | Verified WebSocket heartbeat and version/host metadata persistence. Revocation caused credential rejection and the agent exited with its spool closed. |
| Authorization and retention | Missing and revoked credentials returned 401. Cross-application submission returned 403. Verified the telemetry TTL index and replay deduplication. |
| Offline and reconnect | An isolated transport failure retained a batch across reopening the queue. In the live test a controlled 503 upload pause populated the spool; releasing it delivered observations to Atlas. |
| Log safety | Tested JSON and text parsing, UTC normalization, allowlist withholding, redaction, durable offsets, copy-truncate handling, and Windows rename rotation with the previous handle drained. |
| Main backend separation | The Atlas-backed test backend remained ready while one registered managed target was offline. OpenAPI exposed no demo routes. The Phase B dataset hashes, row counts, and source fingerprints remained intact. |

Phase C integration writes went only to the dedicated Atlas test database. The live test created scoped registration, identity, and telemetry fixtures, then removed them. The demo processes were left running. The agent made read-only requests to their approved endpoints. A separate demo client generated ordinary synthetic transactions to supply real application logs.

## Observed sample

The following samples were read from the test database after the live agent uploaded them. Latency samples are individual observed probe timings.

| Application | Health HTTP status | Health latency | Process CPU | Process RSS |
| --- | ---: | ---: | ---: | ---: |
| Hospital | 200 | 7.499 ms | 0.3% | 30,683,136 bytes |
| Inventory | 200 | 7.805 ms | 0.6% | 35,622,912 bytes |

The shared host snapshot reported 11.98% CPU, 82.6% memory utilization, 111,493,697,536 free disk bytes, and 1,039,830,982 cumulative received network bytes. These are host-level values. Application process and request values are scoped to each registered service.

## Operational limits

- Windows foreground operation was verified. The implementation has POSIX filesystem and locking paths. Linux and Windows service-manager operation were outside this verification.
- HTTPS and WSS are enforced by the agent for remote production. Live integration used explicit loopback HTTP and WS development mode.
- Process counters require an explicit verified PID or PID file and executable. Restart counts reflect identity changes the agent actually observes during its run. The live test left both monitored demo processes running.
- Network counters are cumulative host totals. Database probes report app-provided health responses. Application metrics collection accepts selected numeric keys from bounded JSON responses.
- Log collection reads configured local files. Unapproved messages are withheld. An agent that is offline during rotation can miss bytes remaining in older renamed files. The bounded local queue drops oldest events when it fills. Atlas deduplication lasts for the record's retention period.

See [installation and exact PowerShell commands](agent-installation.md), [agent configuration](agent-configuration.md), and the [telemetry schema](telemetry-schema.md). Phase D awaits approval.
