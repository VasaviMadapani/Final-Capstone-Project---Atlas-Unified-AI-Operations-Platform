from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from atlas.config import settings
from atlas.db import initialize_schema
from atlas.gateway import (
    create_completion,
    load_test_result,
    routing_evaluation,
    stream_completion,
    usage_summary,
)
from atlas.security import authenticate_api_key, require_admin, seed_gateway_keys
from atlas.support import (
    create_action_approval,
    decide_support_approval,
    draft_reply,
    evaluate_support,
    get_ticket,
    initialize_support_data,
    list_drafts,
    list_knowledge_documents,
    list_tickets,
    support_overview,
    triage_ticket,
)
from atlas.workflows import (
    create_workflow,
    decide_workflow_approval,
    get_run,
    get_workflow,
    initialize_workflows,
    list_runs,
    list_workflow_approvals,
    list_workflows,
    publish_workflow,
    trigger_run,
    trigger_webhook,
    update_workflow,
    worker_loop,
    workflow_stats,
)


FRONTEND = Path(__file__).resolve().parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_schema()
    seed_gateway_keys()
    initialize_support_data()
    initialize_workflows()
    stop = asyncio.Event()
    worker = asyncio.create_task(worker_loop(stop), name="atlas-workflow-worker")
    app.state.worker_stop = stop
    app.state.worker_task = worker
    try:
        yield
    finally:
        stop.set()
        await worker


app = FastAPI(
    title="Atlas AI Operations Platform",
    description="A unified, auditable platform for AI gateway traffic, support operations, and durable workflows.",
    version="1.0.0",
    lifespan=lifespan,
)
app.mount("/assets", StaticFiles(directory=str(FRONTEND)), name="assets")


class ChatRequest(BaseModel):
    model: str
    messages: list[dict[str, Any]] = Field(min_length=1)
    stream: bool = False
    temperature: float = Field(default=0, ge=0, le=2)
    max_tokens: int = Field(default=256, ge=1, le=4096)


class WorkflowBody(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=1000)
    definition: dict[str, Any]


class RunBody(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)


class TicketActionBody(BaseModel):
    action_type: str
    reason: str = Field(min_length=3, max_length=500)


class DecisionBody(BaseModel):
    approved: bool
    reason: str = Field(default="", max_length=500)


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(FRONTEND / "index.html")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "atlas"}


@app.post("/v1/chat/completions")
async def chat_completions(
    request: ChatRequest,
    key: dict[str, Any] = Depends(authenticate_api_key),
) -> Any:
    body = request.model_dump()
    if request.stream:
        chunks, headers = await stream_completion(body, key)
        return StreamingResponse(
            chunks,
            media_type="text/event-stream",
            headers={**headers, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    response, headers = await create_completion(body, key)
    return JSONResponse(content=response, headers=headers)


@app.get("/v1/models")
async def models(key: dict[str, Any] = Depends(authenticate_api_key)) -> dict[str, Any]:
    return {
        "object": "list",
        "data": [{"id": name, "object": "model", "owned_by": "atlas"} for name in key["models"]],
    }


@app.get("/api/overview")
async def overview(_: str = Depends(require_admin)) -> dict[str, Any]:
    return {
        "gateway": usage_summary(),
        "support": support_overview(),
        "workflows": workflow_stats(),
        "runs": list_runs(10),
    }


@app.get("/api/gateway/usage")
async def gateway_usage(_: str = Depends(require_admin)) -> dict[str, Any]:
    return usage_summary()


@app.post("/api/gateway/routing-evaluation")
async def gateway_routing_evaluation(_: str = Depends(require_admin)) -> dict[str, Any]:
    return routing_evaluation()


@app.post("/api/gateway/load-report")
async def gateway_load_report(_: str = Depends(require_admin)) -> dict[str, Any]:
    return load_test_result()


@app.get("/api/tickets")
async def tickets(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    return list_tickets()


@app.get("/api/tickets/{ticket_id}")
async def ticket(ticket_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    return get_ticket(ticket_id)


@app.get("/api/tickets/{ticket_id}/drafts")
async def ticket_drafts(ticket_id: str, _: str = Depends(require_admin)) -> list[dict[str, Any]]:
    return list_drafts(ticket_id)


@app.post("/api/tickets/{ticket_id}/triage")
async def ticket_triage(ticket_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    return triage_ticket(ticket_id)


@app.post("/api/tickets/{ticket_id}/draft")
async def ticket_draft(ticket_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    return draft_reply(ticket_id)


@app.post("/api/tickets/{ticket_id}/actions")
async def ticket_action(
    ticket_id: str,
    request: TicketActionBody,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=200),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    return create_action_approval(ticket_id, request.action_type, request.reason, idempotency_key)


@app.get("/api/support/approvals")
async def support_approvals(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    return [item for item in support_overview()["approvals"] if item["ticket_id"] is not None]


@app.post("/api/support/approvals/{approval_id}/decision")
async def support_approval_decision(
    approval_id: str,
    request: DecisionBody,
    actor: str = Depends(require_admin),
) -> dict[str, Any]:
    return decide_support_approval(approval_id, request.approved, actor, request.reason)


@app.get("/api/support/knowledge")
async def knowledge_documents(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    return list_knowledge_documents()


@app.post("/api/support/evaluations/run")
async def support_evaluation(_: str = Depends(require_admin)) -> dict[str, Any]:
    return evaluate_support()


@app.get("/api/workflows")
async def workflows(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    return list_workflows()


@app.post("/api/workflows")
async def workflow_create(request: WorkflowBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    return create_workflow(request.name, request.description, request.definition)


@app.get("/api/workflows/{workflow_id}")
async def workflow_detail(workflow_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    return get_workflow(workflow_id)


@app.put("/api/workflows/{workflow_id}")
async def workflow_update(
    workflow_id: str, request: WorkflowBody, _: str = Depends(require_admin)
) -> dict[str, Any]:
    return update_workflow(workflow_id, request.name, request.description, request.definition)


@app.post("/api/workflows/{workflow_id}/publish")
async def workflow_publish(workflow_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    return publish_workflow(workflow_id)


@app.post("/api/workflows/{workflow_id}/runs")
async def workflow_run(
    workflow_id: str,
    request: RunBody,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=200),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    return trigger_run(workflow_id, request.input, idempotency_key)


@app.post("/api/workflows/{workflow_id}/webhook")
async def workflow_webhook(
    workflow_id: str,
    request: RunBody,
    secret: str = Header(alias="X-Workflow-Secret"),
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=200),
) -> dict[str, Any]:
    return trigger_webhook(workflow_id, secret, request.input, idempotency_key)


@app.get("/api/workflow-runs")
async def workflow_runs(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    return list_runs()


@app.get("/api/workflow-runs/{run_id}")
async def workflow_run_detail(run_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    return get_run(run_id)


@app.get("/api/workflow-approvals")
async def workflow_approvals(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    return list_workflow_approvals()


@app.post("/api/workflow-approvals/{approval_id}/decision")
async def workflow_approval_decision(
    approval_id: str,
    request: DecisionBody,
    actor: str = Depends(require_admin),
) -> dict[str, Any]:
    return decide_workflow_approval(approval_id, request.approved, actor, request.reason)
