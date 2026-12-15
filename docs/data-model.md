# MongoDB schema design

The database handles have separate names for HealOps, Hospital, and Inventory. The Phase A backend pings Atlas through the HealOps handle and initializes indexes in that database. Hospital and Inventory are reserved for their respective demo applications.

Phase A repositories validate documents with the Pydantic models in `backend/app/schemas`. Public IDs are 32-character UUID hex strings. MongoDB stores application, user, and agent timestamps as BSON dates and the driver returns timezone-aware UTC datetimes. Active repositories write records only as a result of actual provisioning or API activity.

## Active collections

| Collection | Main fields | Installed indexes |
| --- | --- | --- |
| `users` | User ID, username, Argon2id hash, role, active flag, creation time | Unique user ID and username |
| `applications` | Application ID, monitoring config, agent binding, recovery permissions, registration time | Unique application ID. Compound agent ID, monitoring mode, application ID for assignments. |
| `agents` | Agent ID, name, enrollment digest and expiry while pending, credential digest while active, heartbeat and lifecycle timestamps | Unique agent ID. Sparse unique digest indexes. TTL on pending enrollment expiration. |

Enrollment updates a single agent document atomically. The operation checks the expiry while it consumes the token and installs the credential digest. The TTL index eventually removes expired pending documents. Heartbeats update the stored timestamp monotonically. Revocation removes valid credential and enrollment digests.

## Reserved collections

The models in `backend/app/schemas/operations.py` define future document shapes. These indexes describe the intended query patterns and are deferred until the corresponding repository is implemented. Each collection has a proposed unique `record_id`.

| Collection | Association and payload | Proposed secondary indexes |
| --- | --- | --- |
| `services` | Application, service name, optional agent | Application ID and name |
| `dependencies` | Application and directed service edge | Unique application, source and target |
| `health_checks` | Application, service, observed status, HTTP status and latency | Application, service, time |
| `system_metrics` | Application, service, metric name, observed value and unit | Application, metric name, time |
| `error_logs` | Application, service, severity, source and message | Application, severity, time |
| `incidents` | Application, service, state and resolution time | Application, state, time |
| `root_cause_analyses` | Incident, suspected service and evidence IDs | Incident ID and time |
| `recovery_policies` | Application, typed action, approval and enabled flags | Application ID and action |
| `recovery_attempts` | Incident, policy and attempt state | Incident ID and time |
| `recovery_verifications` | Attempt, health-check evidence and verification state | Attempt ID and time |
| `configuration_versions` | Service, version and backup ID | Unique service ID and version |
| `resource_backups` | Application, storage key and checksum | Application ID and time |
| `approvals` | Attempt, approver and decision state | Attempt ID and decision state |
| `audit_logs` | Actor, action, resource and result | Actor ID and time. Resource ID and time. |
| `notifications` | Recipient, incident and read time | Recipient ID, read time and creation time |
| `chaos_experiments` | Application, name and disabled state | Application ID and time |
| `predictions` | Application, model ID, availability, optional prediction and confidence | Application ID and time |
| `model_registry` | Model name, version, optional artifact key and availability | Unique model name and version |
| `circuit_breakers` | Application, policy and breaker state | Unique application ID and policy ID |
| `settings` | Non-secret setting key and JSON value | Unique key |

Intelligence adapters have explicit result types for anomaly detection, log classification, forecasting, dependency reasoning, recovery recommendations, and uncertainty. All six adapters return `MODEL_NOT_READY` with null prediction and confidence in Phase A. The model artifact loader is an interface reserved for future Joblib integration.
