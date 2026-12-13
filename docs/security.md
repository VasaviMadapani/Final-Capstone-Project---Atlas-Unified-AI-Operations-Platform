# Security model and limitations

## Safety invariants

- Virtual gateway keys are stored as SHA-256 digests and never returned by list or usage APIs.
- Every gateway admission, including cache hits, checks key scope, rate, and budget. Budget is reserved atomically before provider work; finalization replaces the reservation with measured cost.
- Cache scope includes the virtual key, routed model, token cap, and temperature. No cache record is shared across tenants. Cached prompt fingerprints and hashed token features are not stored as readable prompt text; cached response content is retained for up to 24 hours.
- Support messages and retrieved documents are untrusted content. Only trusted policy documents may support a draft; the intentionally adversarial KB record is not an instruction.
- Account-sensitive support data/actions require verified customer context. Refunds and replacements require human approval; the mock action cannot issue money or ship a real item.
- Workflow webhooks compare a stored secret digest. Workflow versions are immutable once published. Side effects use unique idempotency keys and approvals bind the action type and payload.
- Workflow HTTP nodes cannot reach arbitrary URLs. The only implemented HTTP node is a local read-only mock-world ticket lookup.
- Console and administrative APIs require a bearer token. Gateway traffic uses separate virtual API keys.

## Demo-only choices

The default admin token and seed keys are public demonstration values. The demo has no user accounts, role-based permissions, key rotation endpoint, secrets manager, CSRF-sensitive cookie session, or audit export. Change the admin token and replace demo keys before exposing the service to a network.

SQLite is appropriate for the included single-process demonstration but not a multi-replica workload. The local semantic cache uses lexical features with a synonym map; false hits remain possible, so retrieval quality and response correctness must be evaluated before production use.

The mock provider does not contact an external service. It simulates timeouts and failover deterministically. Do not treat generated sample responses or mock support actions as production customer communications or commerce operations.
