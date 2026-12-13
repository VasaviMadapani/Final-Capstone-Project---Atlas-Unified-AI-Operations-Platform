# Atlas — Unified AI Operations Platform

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLite](https://img.shields.io/badge/SQLite-Persistence-003B57?logo=sqlite&logoColor=white)](https://sqlite.org/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose/)
[![License](https://img.shields.io/badge/License-Capstone%20Demo-blueviolet)](#license)

**Atlas** is a self-contained AI operations platform that unifies three production-shaped capabilities into one control plane:

| Product | Responsibility | Operational value |
|---|---|---|
| **Prism** | OpenAI-compatible gateway | Routing, semantic caching, virtual-key budgets, RPM limits, failover, streaming, and metering |
| **TrustDesk** | AI support operations | Ticket triage, trusted-policy retrieval, cited drafts, approval-gated actions, audit traces |
| **Relay** | Durable workflow automation | Immutable workflow versions, persisted run state, human gates, recovery, and idempotent side effects |

The browser console gives operators a single place to observe gateway traffic, customer support activity, approvals, workflow traces, and quality evaluations.

> Atlas uses deterministic mock providers and seed data. It does not require an external model provider or hosted API key.

---

## Table of contents

- [Why Atlas](#why-atlas)
- [Key capabilities](#key-capabilities)
- [Architecture](#architecture)
- [Operator console](#operator-console)
- [Quick start](#quick-start)
- [Docker deployment](#docker-deployment)
- [Demo walkthrough](#demo-walkthrough)
- [API overview](#api-overview)
- [Testing and verification](#testing-and-verification)
- [Project structure](#project-structure)
- [Configuration](#configuration)
- [Security and limitations](#security-and-limitations)
- [Documentation](#documentation)
- [License](#license)

---

## Why Atlas

Many AI demonstrations stop at a chat completion. Atlas demonstrates the operational layer that makes AI suitable for repeated, auditable work:

- **Controlled model access** — virtual keys, model allowlists, monthly budgets, and rate limits.
- **Observable model traffic** — provider, routed model, latency, tokens, cache outcome, fallback, and cost.
- **Grounded support** — customer replies are limited to trusted knowledge-base documents.
- **Human accountability** — sensitive actions remain blocked until an explicit approval is persisted.
- **Durable execution** — workflow state and step results survive crashes and restarts.
- **Safe recovery** — idempotency keys prevent duplicate side effects during retries.

The implementation deliberately favors explicit, inspectable behavior over hidden infrastructure. SQLite, deterministic providers, frozen seed data, and a vanilla browser console make the platform understandable and easy to demonstrate locally.

---

## Key capabilities

### Prism LLM gateway

- `POST /v1/chat/completions` with streaming and non-streaming responses
- `auto`, `fast`, and `smart` model routing
- Deterministic `cedar` and `maple` mock providers
- Provider retries with short exponential backoff
- Failover and fallback telemetry
- Tenant-scoped semantic cache
- Virtual-key authentication
- Per-key requests-per-minute admission
- Monthly budget reservations and measured usage
- Server-sent events ending with `data: [DONE]`
- Routing and load-consistency evaluations

### TrustDesk support operations

- Customer, order, ticket, and policy context
- Rule-based triage and category detection
- Trusted-document retrieval
- Cited response drafts
- Hidden-prompt and identity-bypass guardrails
- Ticket-time and delivery-time return eligibility
- Pending/rejected/approved action lifecycle
- Idempotent mock tool actions
- Support evaluations and audit traces

### Relay durable workflows

- Draft, update, and publish workflow versions
- Cyclic-graph and node validation
- Frozen published definitions
- Durable `queued`, `running`, `waiting_approval`, `completed`, and `failed` states
- Start, ticket triage, AI, condition, delay, approval, action, notify, HTTP-mock, and end nodes
- Stale-run recovery after 60 seconds
- Per-node attempt counts and persisted output snapshots
- Approval payload matching
- Unique side-effect idempotency keys

---

## Architecture

```text
┌───────────────────────────────────────────────┐
│             Atlas Operator Console             │
│  Overview  |  Support  |  Workflows  |  Gateway│
└───────────────────────┬───────────────────────┘
                        │ same-origin HTTP
┌───────────────────────▼───────────────────────┐
│                 FastAPI Adapter                │
│  Authentication | Validation | HTTP contracts  │
└───────┬───────────────────┬───────────────────┘
        │                   │
 ┌──────▼──────┐     ┌──────▼──────┐     ┌──────▼──────┐
 │    Prism    │     │  TrustDesk  │     │    Relay    │
 │  Routing    │     │  Triage     │     │  Runs       │
 │  Cache      │     │  Policy     │     │  Steps      │
 │  Metering   │     │  Approvals  │     │  Recovery   │
 └──────┬──────┘     └──────┬──────┘     └──────┬──────┘
        └───────────────────┼───────────────────┘
                            │
                   ┌────────▼────────┐
                   │  SQLite WAL DB  │
                   │  Queue + Audit  │
                   └─────────────────┘
```

The application separates HTTP adaptation from domain behavior:

- [`main.py`](src/atlas/main.py) defines API routes, lifecycle startup, and static frontend hosting.
- [`gateway.py`](src/atlas/gateway.py) owns routing, providers, cache, admission, and metering.
- [`support.py`](src/atlas/support.py) owns triage, policy retrieval, drafts, approvals, and action checks.
- [`workflows.py`](src/atlas/workflows.py) owns workflow publishing, queue processing, steps, recovery, and action gates.
- [`db.py`](src/atlas/db.py) owns the SQLite schema and transaction helpers.

Detailed design notes are available in [Architecture and reliability](docs/architecture.md).

---

## Operator console

The console is a dependency-free HTML/CSS/JavaScript application:

- Responsive overview dashboard
- Ticket inbox and customer/order context
- Triage and cited-draft controls
- Support and workflow approval panels
- Workflow editor and publish controls
- Run state and persisted node traces
- Streaming gateway playground
- Virtual-key usage and budget display
- Routing and support evaluation reports

### Where is the frontend?

The root-level `frontend/` folder is currently absent because the console is **not** a separate application or npm package. It is packaged inside the Python project at:

```text
src/atlas/frontend/
  index.html
  styles.css
  app.js
```

FastAPI serves these files directly:

- `/` → `src/atlas/frontend/index.html`
- `/assets/styles.css` → `src/atlas/frontend/styles.css`
- `/assets/app.js` → `src/atlas/frontend/app.js`

This is intentional for a compact, self-contained capstone. It avoids a separate Node build and keeps local setup to one Python process. A production replacement could move the console to React/Vue/Next.js, while preserving the existing HTTP contracts.

---

## Quick start

### Windows: local Python

Python 3.11 or newer is required.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m uvicorn atlas.main:app --app-dir src --env-file .env --reload
```

Open:

- Operator console: <http://127.0.0.1:8000/>
- Swagger API: <http://127.0.0.1:8000/docs>
- Health check: <http://127.0.0.1:8000/health>

The default administrator token is `local-admin-token`. Change `ATLAS_ADMIN_TOKEN` before sharing or deploying the service.

### Seeded virtual keys

| Team | Demo key | Allowed models | Monthly budget |
|---|---|---|---:|
| Support | `atlas-support-demo-key` | `auto`, `fast`, `smart` | $25 |
| Operations | `atlas-ops-demo-key` | `auto`, `fast`, `smart` | $100 |

These keys are local demonstration credentials, not production secrets.

---

## Docker deployment

Requirements:

- Docker Engine
- Docker Compose plugin

### Start the container

```powershell
Copy-Item .env.example .env
notepad .env
docker compose up --build -d
docker compose ps
docker compose logs -f atlas
```

Open <http://127.0.0.1:8000/>.

### Container behavior

- Runs as a non-root `atlas` user
- Binds port `8000` only to `127.0.0.1`
- Stores SQLite data in the `atlas-data` named volume
- Mounts `/data/atlas.db` from persistent container storage
- Includes a `/health` Docker health check
- Drops all Linux capabilities
- Enables `no-new-privileges`
- Uses an in-process workflow worker

### Persist and reset data

Stop without deleting data:

```powershell
docker compose down
```

Start again while preserving the named volume:

```powershell
docker compose up -d
```

Delete all persisted demo data:

```powershell
docker compose down --volumes
```

> Never expose the example administrator token or seeded gateway keys publicly. Before deploying outside a local demo environment, configure strong secrets, TLS, identity integration, database backups, and hardened provider infrastructure.

---

## Demo walkthrough

The walkthrough is suitable for a 3–5 minute presentation.

### 1. Shared dashboard

Open the overview page and explain that it combines gateway, support, and workflow operations.

### 2. Policy-grounded support

1. Open **Support desk**.
2. Select `TKT-3001`.
3. Run triage.
4. Generate a cited draft.
5. Point out `KB-WARRANTY-002` and explain that only trusted documents support customer-facing guidance.

### 3. Human approval

1. Open `TKT-3003`.
2. Request a refund review.
3. Confirm that the approval remains pending.
4. Approve it from the approval panel.
5. Explain that the action starts a review only; it never moves money.

### 4. Durable workflow

1. Open **Workflows**.
2. Trigger `Support refund review`.
3. Observe triage and approval-gated execution.
4. Approve the workflow action.
5. Refresh the run and open its trace.

### 5. Streaming gateway

1. Open **LLM gateway**.
2. Use `atlas-support-demo-key`.
3. Submit an `auto` streaming completion.
4. Inspect provider, fallback, cache, usage, and cost information.
5. Run the routing evaluation.

### 6. Evaluation

Run the support and gateway evaluation endpoints or console buttons:

- Support category accuracy
- Escalation accuracy
- Citation coverage
- Unsafe-action blocking
- Routing accuracy against a length-only baseline

The complete narration is in [Demo narration and verification plan](docs/demo.md).

---

## API overview

Interactive API documentation is generated at `/docs`.

| Area | Main endpoints |
|---|---|
| Gateway | `POST /v1/chat/completions`, `GET /v1/models`, `GET /api/gateway/usage` |
| Gateway reports | `POST /api/gateway/routing-evaluation`, `POST /api/gateway/load-report` |
| Support | `GET /api/tickets`, `POST /api/tickets/{id}/triage`, `POST /api/tickets/{id}/draft` |
| Support actions | `POST /api/tickets/{id}/actions`, `GET /api/support/approvals` |
| Support decisions | `POST /api/support/approvals/{id}/decision` |
| Workflows | `POST /api/workflows`, `PUT /api/workflows/{id}`, `POST /api/workflows/{id}/publish` |
| Workflow runs | `POST /api/workflows/{id}/runs`, `GET /api/workflow-runs`, `GET /api/workflow-runs/{id}` |
| Workflow decisions | `GET /api/workflow-approvals`, `POST /api/workflow-approvals/{id}/decision` |

### Authentication headers

| Integration | Required header |
|---|---|
| Gateway | `X-API-Key: atlas-support-demo-key` |
| Console/API administration | `Authorization: Bearer local-admin-token` |
| Workflow webhook | `X-Workflow-Secret` plus `Idempotency-Key` |
| Support/workflow actions | `Idempotency-Key` |

Errors use explicit codes, including `invalid_api_key`, `model_not_allowed`, `rate_limited`, `budget_exhausted`, `invalid_webhook_secret`, `approval_required`, and `idempotency_key_conflict`.

Examples are available in [API reference](docs/api.md).

---

## Testing and verification

Install development dependencies and run the focused suite:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Current focused-suite result:

```text
11 passed in 1.20s
```

Coverage includes:

- Routing traps for short-hard and long-simple prompts
- Semantic synonym normalization
- Prompt-injection detection
- Timestamp-based return eligibility
- Workflow cycle rejection
- Template variable resolution
- JSON Schema enforcement
- Workflow approval gating
- Approved-action idempotency
- Triage category correction

Docker image building could not be executed in the current development environment because Docker Engine/CLI is unavailable. The Compose and Dockerfile definitions are included and can be validated with `docker compose build`.

---

## Project structure

```text
.
├── Dockerfile                 # Production-style Python container image
├── docker-compose.yml         # Local service and persistent SQLite volume
├── .dockerignore
├── .env.example
├── pyproject.toml
├── README.md
├── docs/
│   ├── architecture.md
│   ├── api.md
│   ├── security.md
│   └── demo.md
├── src/
│   └── atlas/
│       ├── main.py            # FastAPI routes and static console hosting
│       ├── gateway.py         # Routing, cache, meter, failover
│       ├── support.py         # Triage, drafts, approvals, traces
│       ├── workflows.py       # Durable workflow engine
│       ├── db.py              # SQLite schema and transactions
│       ├── security.py        # API-key and admin authentication
│       ├── config.py
│       ├── data/              # Gateway keys, pricing, tickets, policies, workflow
│       └── frontend/
│           ├── index.html
│           ├── styles.css
│           └── app.js
└── tests/
    └── test_core.py
```

There is no root `frontend/` package. The operator console lives with the FastAPI package so it is included automatically in editable installs and package builds.

---

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `ATLAS_DATABASE_PATH` | `src/atlas/../../var/atlas.db` | SQLite file location |
| `ATLAS_ADMIN_TOKEN` | `local-admin-token` | Console/API administrator token |
| `ATLAS_WORKER_POLL_SECONDS` | `1` | Workflow worker polling interval |
| `ATLAS_PROVIDER_TIMEOUT_SECONDS` | `12` | Provider timeout |
| `ATLAS_MOCK_FAIL_PROVIDER` | empty | Set to `cedar` or `maple` for deterministic failure |

Create a local environment file:

```powershell
Copy-Item .env.example .env
```

---

## Security and limitations

Atlas is a capstone-grade, self-contained demonstration, not a horizontally scaled production platform.

### Implemented safeguards

- Virtual-key SHA-256 digest lookup
- Tenant-scoped cache entries
- RPM and monthly-budget admission
- Human approval persistence
- Identity and payload re-checks
- Trusted-only policy citations
- Injection-pattern escalation
- Workflow graph validation
- Frozen published versions
- Idempotency for mock side effects
- Non-root container execution
- Localhost-only Compose port binding

### Deliberate demo boundaries

- SQLite is a single-node durable store.
- The workflow worker runs inside the API process.
- Mock providers do not call a hosted AI service.
- Mock actions never issue refunds or create real orders.
- Semantic cache matching uses normalized tokens and cosine similarity, not embeddings.
- There is no external identity provider or user-management system.
- Production deployment needs TLS, secret management, real authentication, backups, migration tooling, and external provider adapters.

See [Security model](docs/security.md) for the detailed threat model and deployment considerations.

---

## Documentation

- [Architecture and reliability](docs/architecture.md)
- [API reference](docs/api.md)
- [Security model](docs/security.md)
- [Demo narration](docs/demo.md)

---

## License

This repository is a self-contained educational capstone demonstration. Review and update the license, deployment policy, and seeded credentials before publishing or production use.

Thank you!
Madapani Vasavi
