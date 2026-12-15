# Agent configuration

The agent reads TOML. A starting template is available at `healops_agent/agent.example.toml`. The CLI takes `--config` and `--state-dir` before the subcommand. The Windows default state directory is `%LOCALAPPDATA%\HealOps\Agent`. Use a dedicated directory. Keep copies of the enrollment token and protected credential file out of version control.

| Key | Behavior |
| --- | --- |
| `backend_url` | Exact HealOps origin. Enrollment binds the credential to this origin. |
| `allow_http_loopback` | Enables HTTP only for literal loopback addresses. Defaults to false. The same transport rule applies to local probes. |
| `websocket_heartbeat` | Enables authenticated outbound WebSocket heartbeat. On connection failure the agent uses HTTP heartbeat and periodically retries the WebSocket. |
| `heartbeat_seconds` | Defaults to 15 seconds. Choose a value below the server's online threshold. |
| `assignment_refresh_seconds` | Defaults to 15 seconds. Fetches assignments through the Phase A API. |
| `offline_assignment_seconds` | Defaults to 300 seconds. During a connection failure, the agent can observe recently verified in-memory assignments for this period. Set zero to stop when refresh fails. |
| `queue_events`, `queue_bytes` | Default to 5,000 events and 10 MB of serialized observations. Oldest observations are dropped at capacity, and the local status counter records drops. |
| `log_bytes_per_poll` | Defaults to 64 KiB per configured log source in one poll. Individual lines are capped at 4 KiB. |
| `disk_path` | Optional absolute local path on the volume to observe. Defaults to the host user's root volume. |

An application requires its HealOps ID, a service label, and the full health URL. Collection requires a current managed assignment and an exact match between the backend's health URL and the operator's local entry. Override the assignment interval locally with `interval_seconds` if needed. Use `timeout_seconds` to bound each probe.

Optional probes each specify a name, a URL, and a type of `readiness`, `dependency`, or `database`. Only configure database probes on app-provided, authorized HTTP health interfaces. The agent uses GET with redirects and proxy inheritance disabled. If you configure an optional metrics endpoint, select up to 16 numeric top-level JSON fields. Names, URLs and responses from other endpoints stay local.

Process configuration requires an exact executable path and either a PID or a local PID file. Add required arguments for shared executable names. A PID alone does not establish process identity or its relationship to a service. Restart count reports verified PID or creation-time changes observed during the current agent run. The first CPU sample and inaccessible metrics are null where appropriate.

Each log source has its own exact local path, source and service labels, and approved messages. The agent resolves an active file without walking directories, consumes complete bounded lines, and resumes from a durable byte checkpoint. It follows a new file after draining complete lines in the old open handle and detects local truncation or replacement. Files rotated while the agent is offline can have unread lines. The first read starts at end of file unless `start_at_beginning = true`.

JSON and text logs both normalize timezone-aware timestamps to UTC. Missing, timezone-less, or future timestamps use the collection time. Severity is normalized, unknown levels are preserved as UNKNOWN, and unrecognized messages are withheld. Known token, credential, URI, email, and number patterns are redacted before applying the exact message allowlist. Approve only reviewed, non-private log messages. Raw input, arbitrary JSON fields, and log filesystem paths stay local.

A single instance may run per state directory. A bounded local SQLite spool makes checkpoints and event writes atomic. Atlas remains the backend data store. Retry uses capped exponential backoff with jitter, and replay keeps event IDs stable. Authentication rejection stops the current agent without automatically enrolling a new identity.
