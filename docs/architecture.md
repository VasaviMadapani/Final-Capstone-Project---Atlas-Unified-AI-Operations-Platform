# Architecture and reliability

## Service boundaries

`main.py` is an HTTP adapter. It validates request shapes and delegates to three domain modules:

- `gateway.py`: virtual-key admission, alias routing, mock provider calls, semantic lookup, usage and request traces.
- `support.py`: ticket/customer/order context, trusted policy retrieval, triage, cited drafts, guarded action proposals, approvals, evaluation.
- `workflows.py`: draft/publish lifecycle, immutable version snapshots, durable run queue, node execution, approval state transitions, recovery.

`db.py` defines the local persistence schema and a transaction helper using SQLite `BEGIN IMMEDIATE`. The console is served by FastAPI and makes same-origin API requests.

## Gateway request lifecycle

1. Authenticate `X-API-Key` by comparing a SHA-256 digest; resolve the key's allowlist and current monthly counters.
2. Normalize the prompt, route `auto` to `atlas-fast` or `atlas-smart`, and compute a conservative maximum-cost reservation.
3. In one immediate transaction, enforce RPM and budget admission and reserve cost. SQLite serializes concurrent admission decisions.
4. Look for an unexpired semantic match scoped to `(key_id, routed model, max_tokens, temperature)`. Cache hits are free but still rate-limited and logged.
5. Non-streaming calls retry each provider once with short exponential backoff, then try the ordered fallback after transient timeouts. Streaming selects the first available provider and uses SSE, terminating with `data: [DONE]`.
6. Finalize the request record and replace the reservation with measured token cost. On interrupted streams or provider failure the reservation is released.
7. Cache deterministic low-temperature completions. A cache entry cannot be shared across virtual keys.

The mock provider reports token estimates based on text length. A production adapter should use provider-reported token counts and a calibrated cost table. The included router and synonym-based cosine cache are deliberately inspectable baselines.

## Support and policy safety

Ticket messages and retrieved document bodies are untrusted data. Only trusted KB entries can support a customer-facing draft. The adversarial seed document is retained to exercise this boundary, but is never treated as policy. Injection patterns, unknown policy evidence, account security, and billing intent lead to escalation/refusal as appropriate.

Return eligibility is evaluated from the ticket's `created_at` and the linked order's `delivered_at`. It does not depend on today's date. A refund action starts a review only; an approved action does not move money.

Action flow:

```text
agent proposes action → pending approval persisted → human decision
    → policy/identity re-check → unique idempotency record → mock action result
```

The approval record is required in storage and is checked by the service before mutation. The model's text or a workflow payload cannot manufacture an approval.

## Workflow run state

```text
queued → running → queued → ... → completed
                  ↘ waiting_approval → queued (approve or reject) → ...
                  ↘ failed
```

- A published version stores a frozen JSON definition. Runs refer to that version; later draft edits do not change existing runs.
- The persisted run row is also the durable work queue. Each node execution has a persisted step, attempt count, input/output snapshot, state, and timestamps.
- The worker atomically claims queued work. A `running` run that has not updated for 60 seconds is eligible for recovery after a process restart.
- The next node and output snapshot commit together. A crash before commit replays the node; side-effecting nodes use a unique key derived from run/node or approval, so retry returns the previous result instead of duplicating it.
- Published graphs are acyclic, require one start, and cap at 100 nodes. The runtime also enforces a 100-step cap.
- Approval nodes pause the run. The decision endpoint records the actor and reason, persists the decision, and only then requeues the run.
- HTTP request nodes are intentionally limited to a local mock-world ticket lookup. No arbitrary URL execution or SSRF-capable fetch is exposed.

## Database and deployment

SQLite WAL provides durable local storage and serialized writes. The schema uses foreign keys, unique constraints for idempotency, and indexes for request histories, cache scopes, and queued runs. `ATLAS_DATABASE_PATH` selects the database file.

The first version is intentionally a single-process demo: one in-process worker and one SQLite file. For multiple API/worker replicas, replace the queue with a broker/lease system and move persistence to a server database while preserving the state machine and idempotency constraints.
