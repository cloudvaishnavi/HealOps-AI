# Agent telemetry schema v1

The agent sends an outbound HTTPS POST to `/api/v1/agents/telemetry` with its Phase A bearer credential. Explicit loopback HTTP development is supported by agent configuration. The endpoint accepts uncompressed `application/json` up to 256 KiB and 100 events. A batch contains `schema_version` (1), one `application_id`, and `events`. The authenticated agent must own the current managed assignment.

Every event carries `event_id` (32 lowercase hexadecimal digits), an aware UTC `observed_at`, and a configured `service` label. Types are distinguished by `kind`.

| Kind | Observed fields |
| --- | --- |
| `host` | CPU percentage, memory percentage and available/total bytes, disk percentage and free/total bytes, and cumulative sent/received network bytes. Host snapshots are copied into the scopes of the applications sampled at that time. |
| `process` | Verified process status and PID, CPU percentage, RSS bytes, uptime seconds, and observed restart count. Process CPU can exceed 100% for multiple active cores. |
| `probe` | Name and category, result, HTTP status or null, round-trip milliseconds, and consecutive failures. Categories include health, readiness, dependency, database, and metrics. |
| `application` | A map of up to 16 locally selected numeric metrics from the authorized application metrics endpoint. |
| `log` | Severity, configured source label, safe message, and timestamp source. The agent sends an approved redacted message or a withheld marker. |

Probe outcomes are HEALTHY, UNHEALTHY, TIMEOUT, UNREACHABLE, and REDIRECT_BLOCKED. Non-2xx responses and transport failures increment the count for that probe until a successful response. CPU values derive from successive samples. Missing process or disk observations stay null.

A success returns `{"data":{"inserted":n,"duplicates":m}}`. The backend stores one immutable document per agent and event ID. Replays return duplicates and preserve the first receipt and expiry. The server adds `agent_id`, `application_id`, `received_at`, and `expires_at`. Atlas indexes observations by application and UTC sample time. A TTL index uses `expires_at`. The default retention is 30 days after receipt, controlled by `HEALOPS_TELEMETRY_RETENTION_DAYS` for newly received records. [MongoDB index documentation](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/indexes/)

HTTP 401 indicates an invalid or revoked agent credential. HTTP 403 indicates no active assignment for the application. HTTP 413 limits body size, HTTP 415 limits body type, and HTTP 422 indicates a schema error. Transient upload failures keep the batch in the local queue. Atlas deduplicates stored event IDs until their records expire.

Outbound WebSocket at `/api/v1/agents/ws` uses the `healops.agent.v1` subprotocol and a bearer-authenticated handshake. The first message is `hello` with the credential-bound agent ID and optional agent version and random host ID. The agent sends `heartbeat` messages and receives `heartbeat.accepted` acknowledgements. Revocation is checked at each heartbeat. The existing HTTP heartbeat supports the same optional metadata. The socket handles heartbeat messages only.
