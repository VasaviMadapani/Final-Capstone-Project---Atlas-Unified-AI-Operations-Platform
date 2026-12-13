# API reference

The running application exposes the full OpenAPI document at `/openapi.json` and Swagger UI at `/docs`.

## Authentication

- Administration and console APIs: `Authorization: Bearer <ATLAS_ADMIN_TOKEN>`.
- OpenAI-compatible gateway: `X-API-Key: atlas-support-demo-key` or `X-API-Key: atlas-ops-demo-key`.
- Workflow webhook: `X-Workflow-Secret: atlas-workflow-demo-secret` plus a unique `Idempotency-Key`.
- Mutating operations that can create workflow runs or support approvals require `Idempotency-Key`.

## OpenAI-compatible gateway

### `POST /v1/chat/completions`

Request body follows the common Chat Completions shape:

```json
{
  "model": "auto",
  "messages": [{"role": "user", "content": "Compare two queue recovery strategies."}],
  "stream": false,
  "temperature": 0,
  "max_tokens": 256
}
```

Supported aliases: `auto`, `fast`, `smart`. Response headers:

- `x-prism-provider`: `cedar`, `maple`, or `cache`
- `x-prism-cache`: `hit` or `miss`
- `x-prism-fallback`: `true` or `false`
- `x-prism-cost-usd`: request cost (streaming responses report `0` in the header because final usage is known after streaming; persisted metering is still finalized)

`stream: true` returns SSE chunks and a final `data: [DONE]`. Model keys, RPM limits, monthly budgets, semantic cache, fallbacks, and request logs are enforced for both modes.

### `GET /v1/models`

Returns the models/aliases allowed for the authenticated virtual key.

## Support operations

- `GET /api/tickets` — list seeded tickets and current triage state.
- `GET /api/tickets/{ticket_id}` — ticket plus linked customer/order context.
- `POST /api/tickets/{ticket_id}/triage` — classify intent, priority, and escalation.
- `POST /api/tickets/{ticket_id}/draft` — create a persisted grounded draft with citation IDs and a guardrail result.
- `GET /api/support/knowledge` — list policy documents and trust status.
- `POST /api/support/evaluations/run` — run seeded triage, citation, escalation, and adversarial cases.

Action proposal:

```http
POST /api/tickets/TKT-3003/actions
Authorization: Bearer local-admin-token
Idempotency-Key: demo-refund-review-001
Content-Type: application/json

{"action_type":"start_refund_review","reason":"Agent requested policy review."}
```

Allowed action types are `start_refund_review` and `create_replacement_order`. Response state is `pending`; no action occurs before a human decision.

- `GET /api/support/approvals`
- `POST /api/support/approvals/{approval_id}/decision` with `{"approved":true,"reason":"Reviewed."}`

## Workflows

### Definition lifecycle

- `GET /api/workflows` and `GET /api/workflows/{workflow_id}`
- `POST /api/workflows` to create a draft. The response includes the generated webhook secret once.
- `PUT /api/workflows/{workflow_id}` to update its draft.
- `POST /api/workflows/{workflow_id}/publish` to validate and create the next immutable version.

Definition shape:

```json
{
  "nodes": [
    {"id":"start","type":"start"},
    {"id":"lookup","type":"http_request","config":{"method":"GET","path":"/tickets/TKT-3003"}},
    {"id":"end","type":"end"}
  ],
  "edges": [
    {"from":"start","to":"lookup"},
    {"from":"lookup","to":"end"}
  ]
}
```

Available node types: `start`, `ticket_triage`, `ai`, `condition`, `delay`, `notify`, `approval`, `action`, `http_request`, and `end`. Template paths use `${input.ticket_id}` and `${steps.triage.category}`. `condition` and `approval` nodes require `true` and `false` edges. Graphs must be acyclic and contain one start. `http_request` is restricted to mock-world `GET /tickets/{ticket_id}`.

AI nodes require a JSON Schema object. Output is parsed and validated before the run advances. Sensitive actions require an approval node and a matching engine-recorded approval; the action node performs a second policy and identity check.

### Runs and decisions

- `POST /api/workflows/{workflow_id}/runs` with `Idempotency-Key` and `{"input":{"ticket_id":"TKT-3003","action_type":"start_refund_review"}}`.
- `POST /api/workflows/{workflow_id}/webhook` with `X-Workflow-Secret`, `Idempotency-Key`, and the same body.
- `GET /api/workflow-runs` and `GET /api/workflow-runs/{run_id}` show run state, per-node traces, and approvals.
- `GET /api/workflow-approvals`.
- `POST /api/workflow-approvals/{approval_id}/decision` with `{"approved":true,"reason":"Reviewed."}`.

Run states are `queued`, `running`, `waiting_approval`, `completed`, and `failed`. Steps include attempt counts and persisted input/output snapshots.

## Operations and reporting

- `GET /api/overview` — combined dashboard metrics.
- `GET /api/gateway/usage` — per-key counters, recent request logs, cache hits, and latency.
- `POST /api/gateway/routing-evaluation` — report accuracy on labeled prompt cases.
- `POST /api/gateway/load-report` — consistency snapshot of current usage/budget totals.
- `GET /health` — liveness endpoint.

Error responses include explicit `detail.code` values. Common statuses include 401 invalid credentials, 402 budget exhausted, 403 model disallowed, 409 conflicting state/idempotency, 422 invalid payload/definition, 429 rate limited, and 503 provider unavailable.
