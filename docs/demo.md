# Demo narration and verification plan

## Suggested 3-minute walkthrough

1. **Platform overview:** show the shared dashboard and name the Prism gateway, TrustDesk support desk, and Relay workflow studio.
2. **Grounded support:** open `TKT-3001`, run triage, generate its cited draft, and point out the trusted policy citation.
3. **Human approval:** trigger the `Support refund review` workflow for `TKT-3003`. Show that it pauses at the approval gate, approve it, and explain that the mock action starts a review only; it never issues a refund.
4. **Metered gateway:** send a streaming completion, show its provider and usage record, then mention tenant-scoped caching and the routing evaluation.

The recorded companion clip is intentionally shorter than this walkthrough; use this sequence as an optional expanded narration.

## Verification checklist

- Invalid key returns `401 invalid_api_key`.
- Unlisted model returns `403 model_not_allowed`.
- Repeated requests count toward RPM; over-budget reservations are rejected before provider work.
- Two similar requests under the same key/model/settings can hit cache; a second virtual key cannot see that entry.
- `stream: true` ends with `data: [DONE]` and produces a metered request record.
- A simulated primary provider timeout uses the secondary provider and records `fallback=true`.
- Support drafts cite existing trusted KB IDs; injection cases refuse/escalate.
- A sensitive action remains pending until approved. Repeating an idempotency key does not duplicate its side effect.
- Published workflow versions do not change when drafts are updated.
- Rejecting an approval skips the action branch; approving resumes the run.
- A worker restart reclaims stale run state, and idempotency protects a side effect completed just before a crash.

This plan is not a claimed test report. Run the included test suite and demo in the target environment before presenting measured results.
