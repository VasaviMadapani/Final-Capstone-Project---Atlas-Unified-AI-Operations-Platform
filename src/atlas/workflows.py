from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from jsonschema import Draft202012Validator, SchemaError

from atlas.config import settings
from atlas.db import connect, transaction
from atlas.security import hash_secret, new_id, utc_now
from atlas.support import perform_approved_action, triage_ticket


SEED_PATH = Path(__file__).resolve().parent / "data" / "workflow_seed.json"
WORKFLOW_SEED = json.loads(SEED_PATH.read_text(encoding="utf-8"))
MAX_STEPS = 100
NODE_TYPES = {"start", "ticket_triage", "ai", "condition", "delay", "notify", "approval", "action", "http_request", "end"}
CONDITION_OPERATORS = {"equals", "not_equals", "in", "contains", "truthy"}


def initialize_workflows() -> None:
    seed = WORKFLOW_SEED
    with transaction() as connection:
        connection.execute(
            """INSERT OR IGNORE INTO workflows
               (id, name, description, draft_json, published_version, webhook_secret_hash)
               VALUES (?, ?, ?, ?, 1, ?)""",
            (seed["id"], seed["name"], seed["description"], json.dumps(seed["definition"]), hash_secret(seed["webhook_secret"])),
        )
        connection.execute(
            """INSERT OR IGNORE INTO workflow_versions
               (id, workflow_id, version, definition_json, created_at)
               VALUES (?, ?, 1, ?, ?)""",
            (f"{seed['id']}-v1", seed["id"], json.dumps(seed["definition"]), utc_now()),
        )


def _workflow_view(row: Any, include_definition: bool = True) -> dict[str, Any]:
    result = {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "published_version": row["published_version"],
    }
    if include_definition:
        result["definition"] = json.loads(row["draft_json"])
    return result


def list_workflows() -> list[dict[str, Any]]:
    connection = connect()
    try:
        rows = connection.execute("SELECT * FROM workflows ORDER BY name").fetchall()
        return [_workflow_view(row) for row in rows]
    finally:
        connection.close()


def get_workflow(workflow_id: str) -> dict[str, Any]:
    connection = connect()
    try:
        row = connection.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"code": "workflow_not_found"})
        return _workflow_view(row)
    finally:
        connection.close()


def create_workflow(name: str, description: str, definition: dict[str, Any]) -> dict[str, Any]:
    workflow_id = new_id("wf")
    secret = secrets.token_urlsafe(32)
    with transaction() as connection:
        connection.execute(
            """INSERT INTO workflows
               (id, name, description, draft_json, webhook_secret_hash)
               VALUES (?, ?, ?, ?, ?)""",
            (workflow_id, name, description, json.dumps(definition), hash_secret(secret)),
        )
    return {"id": workflow_id, "name": name, "description": description, "definition": definition, "webhook_secret": secret}


def update_workflow(workflow_id: str, name: str, description: str, definition: dict[str, Any]) -> dict[str, Any]:
    with transaction() as connection:
        row = connection.execute("SELECT id FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"code": "workflow_not_found"})
        connection.execute(
            "UPDATE workflows SET name = ?, description = ?, draft_json = ? WHERE id = ?",
            (name, description, json.dumps(definition), workflow_id),
        )
    return get_workflow(workflow_id)


def validate_definition(definition: dict[str, Any]) -> dict[str, Any]:
    nodes = definition.get("nodes")
    edges = definition.get("edges", [])
    if not isinstance(nodes, list) or not nodes or len(nodes) > MAX_STEPS:
        raise HTTPException(status_code=422, detail={"code": "invalid_node_count", "max_steps": MAX_STEPS})
    if not isinstance(edges, list):
        raise HTTPException(status_code=422, detail={"code": "invalid_edges"})
    node_by_id: dict[str, dict[str, Any]] = {}
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", node["id"]):
            raise HTTPException(status_code=422, detail={"code": "invalid_node_id"})
        if node["id"] in node_by_id:
            raise HTTPException(status_code=422, detail={"code": "duplicate_node_id", "node_id": node["id"]})
        if node.get("type") not in NODE_TYPES:
            raise HTTPException(status_code=422, detail={"code": "unknown_node_type", "node_id": node["id"]})
        config = node.get("config", {})
        if not isinstance(config, dict):
            raise HTTPException(status_code=422, detail={"code": "invalid_node_config", "node_id": node["id"]})
        if node["type"] == "condition" and config.get("operator", "truthy") not in CONDITION_OPERATORS:
            raise HTTPException(status_code=422, detail={"code": "unsupported_condition_operator", "node_id": node["id"]})
        if node["type"] == "delay":
            try:
                delay_seconds = float(config.get("seconds", 0))
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail={"code": "delay_out_of_range", "node_id": node["id"]})
            if not 0 <= delay_seconds <= 10:
                raise HTTPException(status_code=422, detail={"code": "delay_out_of_range", "node_id": node["id"]})
        if node["type"] == "ai":
            schema = config.get("schema")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise HTTPException(status_code=422, detail={"code": "ai_schema_must_be_object", "node_id": node["id"]})
            if len(json.dumps(schema)) > 16000 or _schema_has_references(schema):
                raise HTTPException(status_code=422, detail={"code": "ai_schema_not_supported", "node_id": node["id"]})
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError as error:
                raise HTTPException(status_code=422, detail={"code": "invalid_ai_schema", "node_id": node["id"]}) from error
        node_by_id[node["id"]] = node
    adjacency: dict[str, list[str]] = defaultdict(list)
    incoming: dict[str, int] = {node_id: 0 for node_id in node_by_id}
    for edge in edges:
        if not isinstance(edge, dict) or edge.get("from") not in node_by_id or edge.get("to") not in node_by_id:
            raise HTTPException(status_code=422, detail={"code": "invalid_edge"})
        when = edge.get("when", "always")
        if when not in {"always", "true", "false"}:
            raise HTTPException(status_code=422, detail={"code": "invalid_edge_condition"})
        adjacency[edge["from"]].append(edge["to"])
        incoming[edge["to"]] += 1
    roots = [node_id for node_id, count in incoming.items() if count == 0]
    if len(roots) != 1 or node_by_id[roots[0]]["type"] != "start":
        raise HTTPException(status_code=422, detail={"code": "workflow_requires_one_start"})
    queue = deque(node_id for node_id, count in incoming.items() if count == 0)
    remaining = dict(incoming)
    visited: list[str] = []
    while queue:
        current = queue.popleft()
        visited.append(current)
        for target in adjacency[current]:
            remaining[target] -= 1
            if remaining[target] == 0:
                queue.append(target)
    if len(visited) != len(nodes):
        raise HTTPException(status_code=422, detail={"code": "workflow_contains_cycle"})
    if set(visited) != set(node_by_id):
        raise HTTPException(status_code=422, detail={"code": "unreachable_workflow_node"})
    for node in nodes:
        outgoing = [edge for edge in edges if edge["from"] == node["id"]]
        if node["type"] == "end" and outgoing:
            raise HTTPException(status_code=422, detail={"code": "end_node_has_outgoing_edges", "node_id": node["id"]})
        if node["type"] in {"condition", "approval"}:
            branches = [edge.get("when", "always") for edge in outgoing]
            if len(branches) != 2 or set(branches) != {"true", "false"}:
                raise HTTPException(status_code=422, detail={"code": "branch_edges_required", "node_id": node["id"]})
        elif node["type"] != "end" and (
            len(outgoing) != 1 or outgoing[0].get("when", "always") != "always"
        ):
            raise HTTPException(status_code=422, detail={"code": "next_edge_required", "node_id": node["id"]})
        if node["type"] == "approval":
            action_type = node.get("config", {}).get("action_type")
            if isinstance(action_type, str) and not action_type.startswith("${") and action_type not in {"start_refund_review", "create_replacement_order"}:
                raise HTTPException(status_code=422, detail={"code": "unsupported_action", "node_id": node["id"]})
        if node["type"] == "action":
            action_type = node.get("config", {}).get("action_type")
            if isinstance(action_type, str) and not action_type.startswith("${") and action_type not in {"start_refund_review", "create_replacement_order"}:
                raise HTTPException(status_code=422, detail={"code": "unsupported_action", "node_id": node["id"]})
    return {"nodes": node_by_id, "edges": edges, "start": roots[0]}


def publish_workflow(workflow_id: str) -> dict[str, Any]:
    with transaction() as connection:
        row = connection.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"code": "workflow_not_found"})
        definition = json.loads(row["draft_json"])
        validate_definition(definition)
        version = connection.execute(
            "SELECT coalesce(max(version), 0) + 1 AS next_version FROM workflow_versions WHERE workflow_id = ?",
            (workflow_id,),
        ).fetchone()["next_version"]
        connection.execute(
            """INSERT INTO workflow_versions
               (id, workflow_id, version, definition_json, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (f"{workflow_id}-v{version}", workflow_id, version, json.dumps(definition), utc_now()),
        )
        connection.execute("UPDATE workflows SET published_version = ? WHERE id = ?", (version, workflow_id))
        return {"workflow_id": workflow_id, "version": version, "state": "published"}


def trigger_run(workflow_id: str, payload: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
    if not idempotency_key or len(idempotency_key) > 200:
        raise HTTPException(status_code=422, detail={"code": "valid_idempotency_key_required"})
    with transaction() as connection:
        prior = connection.execute("SELECT * FROM workflow_runs WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
        if prior:
            if prior["workflow_version_id"].rsplit("-v", 1)[0] != workflow_id or json.loads(prior["input_json"]) != payload:
                raise HTTPException(status_code=409, detail={"code": "idempotency_key_conflict"})
            return _run_view(prior)
        workflow = connection.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
        if workflow is None:
            raise HTTPException(status_code=404, detail={"code": "workflow_not_found"})
        if workflow["published_version"] is None:
            raise HTTPException(status_code=409, detail={"code": "workflow_not_published"})
        version_id = f"{workflow_id}-v{workflow['published_version']}"
        version = connection.execute("SELECT definition_json FROM workflow_versions WHERE id = ?", (version_id,)).fetchone()
        definition = json.loads(version["definition_json"])
        graph = validate_definition(definition)
        run_id = new_id("run")
        now = utc_now()
        connection.execute(
            """INSERT INTO workflow_runs
               (id, workflow_version_id, state, input_json, cursor, results_json,
                idempotency_key, created_at, updated_at)
               VALUES (?, ?, 'queued', ?, 0, ?, ?, ?, ?)""",
            (run_id, version_id, json.dumps(payload, sort_keys=True), json.dumps({"current_node": graph["start"], "steps": {}}), idempotency_key, now, now),
        )
        row = connection.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
        return _run_view(row)


def trigger_webhook(workflow_id: str, secret: str, payload: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
    from atlas.security import hash_secret

    connection = connect()
    try:
        row = connection.execute("SELECT webhook_secret_hash FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
    finally:
        connection.close()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "workflow_not_found"})
    if not secret or not hmac.compare_digest(row["webhook_secret_hash"], hash_secret(secret)):
        raise HTTPException(status_code=401, detail={"code": "invalid_webhook_secret"})
    return trigger_run(workflow_id, payload, idempotency_key)


def _run_view(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "workflow_version_id": row["workflow_version_id"],
        "state": row["state"],
        "input": json.loads(row["input_json"]),
        "cursor": row["cursor"],
        "results": json.loads(row["results_json"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "error": row["error"],
    }


def get_run(run_id: str) -> dict[str, Any]:
    connection = connect()
    try:
        row = connection.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"code": "run_not_found"})
        view = _run_view(row)
        view["steps"] = [
            dict(step) for step in connection.execute(
                """SELECT node_id, node_type, attempt, state, input_json, output_json,
                          error, started_at, completed_at FROM workflow_steps
                   WHERE run_id = ? ORDER BY started_at""", (run_id,)
            ).fetchall()
        ]
        for step in view["steps"]:
            step["input"] = json.loads(step.pop("input_json"))
            step["output"] = json.loads(step.pop("output_json")) if step["output_json"] else None
        view["approvals"] = [
            {**dict(approval), "payload": json.loads(approval["payload_json"])}
            for approval in connection.execute(
                "SELECT * FROM approvals WHERE run_id = ? ORDER BY created_at", (run_id,)
            ).fetchall()
        ]
        return view
    finally:
        connection.close()


def list_runs(limit: int = 50) -> list[dict[str, Any]]:
    connection = connect()
    try:
        rows = connection.execute(
            """SELECT r.*, w.name AS workflow_name FROM workflow_runs r
               JOIN workflow_versions v ON v.id = r.workflow_version_id
               JOIN workflows w ON w.id = v.workflow_id
               ORDER BY r.created_at DESC LIMIT ?""",
            (min(max(limit, 1), 100),),
        ).fetchall()
        return [{**_run_view(row), "workflow_name": row["workflow_name"]} for row in rows]
    finally:
        connection.close()


def list_workflow_approvals() -> list[dict[str, Any]]:
    connection = connect()
    try:
        rows = connection.execute(
            """SELECT * FROM approvals WHERE run_id IS NOT NULL
               ORDER BY created_at DESC LIMIT 50"""
        ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload_json"])} for row in rows]
    finally:
        connection.close()


def decide_workflow_approval(approval_id: str, approved: bool, actor: str, reason: str) -> dict[str, Any]:
    with transaction() as connection:
        approval = connection.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if approval is None or approval["run_id"] is None:
            raise HTTPException(status_code=404, detail={"code": "workflow_approval_not_found"})
        if approval["status"] != "pending":
            return {**dict(approval), "payload": json.loads(approval["payload_json"])}
        run = connection.execute("SELECT * FROM workflow_runs WHERE id = ?", (approval["run_id"],)).fetchone()
        version = connection.execute(
            "SELECT definition_json FROM workflow_versions WHERE id = ?", (run["workflow_version_id"],)
        ).fetchone()
        definition = json.loads(version["definition_json"])
        graph = validate_definition(definition)
        results = json.loads(run["results_json"])
        approval_node_id = results.get("waiting_approval_node")
        approval_node = graph["nodes"].get(approval_node_id)
        if approval_node is None:
            raise HTTPException(status_code=409, detail={"code": "workflow_approval_state_invalid"})
        waiting_step = results.get("steps", {}).get(approval_node_id, {})
        if waiting_step.get("approval_id") != approval_id or run["state"] != "waiting_approval":
            raise HTTPException(status_code=409, detail={"code": "workflow_approval_state_invalid"})
        now = utc_now()
        status = "approved" if approved else "rejected"
        connection.execute(
            """UPDATE approvals SET status = ?, decided_by = ?, decision_reason = ?, decided_at = ?
               WHERE id = ? AND status = 'pending'""",
            (status, actor, reason, now, approval_id),
        )
        steps = results.setdefault("steps", {})
        steps[approval_node_id] = {"approved": approved, "approval_id": approval_id, "reason": reason}
        results.pop("waiting_approval_node", None)
        results["current_node"] = _next_node(graph, approval_node_id, "true" if approved else "false")
        connection.execute(
            """UPDATE workflow_steps SET state = ?, output_json = ?, completed_at = ?
               WHERE run_id = ? AND node_id = ?""",
            ("completed", json.dumps(steps[approval_node_id]), now, run["id"], approval_node_id),
        )
        connection.execute(
            """UPDATE workflow_runs SET state = 'queued', results_json = ?, cursor = cursor + 1, updated_at = ?
               WHERE id = ?""",
            (json.dumps(results), now, run["id"]),
        )
        connection.execute(
            """INSERT INTO audit_events
               (id, actor, event_type, resource_type, resource_id, detail_json, created_at)
               VALUES (?, ?, ?, 'workflow_approval', ?, ?, ?)""",
            (new_id("audit"), actor, status, approval_id, json.dumps({"reason": reason, "run_id": run["id"]}), now),
        )
        updated = connection.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return {**dict(updated), "payload": json.loads(updated["payload_json"])}


def _resolve(value: Any, run: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {key: _resolve(item, run) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve(item, run) for item in value]
    if isinstance(value, str):
        pattern = re.compile(r"\$\{(input|steps)\.([a-zA-Z0-9_.-]+)\}")

        def lookup(source: str, path: str) -> Any:
            current: Any = run["input"] if source == "input" else run["steps"]
            for part in path.split("."):
                if not isinstance(current, dict) or part not in current:
                    return None
                current = current[part]
            return current

        match = pattern.fullmatch(value)
        if match:
            return lookup(*match.groups())

        def replace(match: re.Match[str]) -> str:
            resolved = lookup(*match.groups())
            if resolved is None:
                return ""
            if isinstance(resolved, (dict, list)):
                return json.dumps(resolved, sort_keys=True)
            return str(resolved)

        return pattern.sub(replace, value)
    return value


def _next_node(graph: dict[str, Any], source: str, decision: str | None = None) -> str | None:
    outgoing = [edge for edge in graph["edges"] if edge["from"] == source]
    if decision is not None:
        selected = next((edge for edge in outgoing if edge.get("when", "always") == decision), None)
        if selected:
            return selected["to"]
    always = next((edge for edge in outgoing if edge.get("when", "always") == "always"), None)
    return always["to"] if always else None


def _condition_result(config: dict[str, Any], run: dict[str, Any]) -> bool:
    actual = _resolve(config.get("path"), run)
    expected = _resolve(config.get("value"), run)
    operator = config.get("operator", "truthy")
    if operator == "equals":
        return actual == expected
    if operator == "not_equals":
        return actual != expected
    if operator == "in":
        return actual in expected if isinstance(expected, (list, tuple, str)) else False
    if operator == "contains":
        return expected in actual if isinstance(actual, (list, tuple, str)) else False
    return bool(actual)


def _schema_value(schema: dict[str, Any], prompt: str = "") -> Any:
    schema_type = schema.get("type", "string")
    if schema_type == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", list(properties))
        return {key: _schema_value(properties[key], prompt) for key in required if key in properties}
    if schema_type == "array":
        return []
    if schema_type == "boolean":
        return False
    if schema_type == "integer":
        return 0
    if schema_type == "number":
        return 0.0
    if schema_type == "null":
        return None
    enum = schema.get("enum")
    if enum:
        lowered = prompt.lower()
        return next((value for value in enum if str(value).lower() in lowered), enum[0])
    return "Mock structured response"


def _schema_has_references(value: Any) -> bool:
    if isinstance(value, dict):
        return any(key in {"$ref", "$dynamicRef"} or _schema_has_references(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_schema_has_references(item) for item in value)
    return False


def _validate_json_schema(value: Any, schema: dict[str, Any], path: str = "$") -> None:
    try:
        Draft202012Validator.check_schema(schema)
        errors = sorted(
            Draft202012Validator(schema).iter_errors(value),
            key=lambda error: tuple(str(part) for part in error.absolute_path),
        )
    except SchemaError as error:
        raise ValueError(f"{path} has an invalid JSON schema") from error
    if errors:
        raise ValueError(f"{path} {errors[0].message}")


async def _execute_node(node: dict[str, Any], run: dict[str, Any], run_id: str) -> tuple[dict[str, Any], str | None, bool]:
    from atlas.gateway import structured_completion

    node_type = node["type"]
    config = _resolve(node.get("config", {}), run)
    if node_type == "start":
        return {"accepted": True, "input": run["input"]}, None, False
    if node_type == "end":
        return {"completed": True}, None, False
    if node_type == "ticket_triage":
        ticket_id = config.get("ticket_id") or run["input"].get("ticket_id")
        if not ticket_id:
            raise ValueError("ticket_triage requires input.ticket_id")
        return triage_ticket(ticket_id), None, False
    if node_type == "ai":
        schema = config.get("schema")
        if not isinstance(schema, dict):
            raise ValueError("ai node requires a JSON schema")
        prompt = str(config.get("prompt", ""))[:10000]
        output = await structured_completion(prompt, schema)
        _validate_json_schema(output, schema)
        return output, None, False
    if node_type == "condition":
        result = _condition_result(config, run)
        return {"result": result}, "true" if result else "false", False
    if node_type == "delay":
        seconds = float(config.get("seconds", 0))
        if not 0 <= seconds <= 10:
            raise ValueError("delay must be between 0 and 10 seconds")
        await asyncio.sleep(seconds)
        return {"delayed_seconds": seconds}, None, False
    if node_type == "approval":
        action_type = str(config.get("action_type", ""))
        if action_type not in {"start_refund_review", "create_replacement_order"}:
            raise ValueError("approval node action_type is not allowed")
        payload = config.get("payload", {})
        payload.setdefault("action_type", action_type)
        payload.setdefault("run_id", run_id)
        approval_id = new_id("approval")
        idem = f"workflow:{run_id}:{node['id']}"
        with transaction() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO approvals
                   (id, run_id, action_type, payload_json, status, idempotency_key, created_at)
                   VALUES (?, ?, ?, ?, 'pending', ?, ?)""",
                (approval_id, run_id, action_type, json.dumps(payload), idem, utc_now()),
            )
            approval = connection.execute("SELECT * FROM approvals WHERE idempotency_key = ?", (idem,)).fetchone()
        return {"approval_id": approval["id"], "status": approval["status"], "action_type": action_type}, None, True
    if node_type == "action":
        action_type = str(config.get("action_type", ""))
        if action_type not in {"start_refund_review", "create_replacement_order"}:
            raise ValueError("action node action_type is not allowed")
        with transaction() as connection:
            approval = connection.execute(
                """SELECT * FROM approvals WHERE run_id = ? AND action_type = ? AND status = 'approved'
                   ORDER BY decided_at DESC LIMIT 1""",
                (run_id, action_type),
            ).fetchone()
            if approval is None:
                raise ValueError("sensitive action blocked: an approved gate is required")
            payload = config.get("payload", {})
            approved_payload = json.loads(approval["payload_json"])
            if payload.get("ticket_id") != approved_payload.get("ticket_id"):
                raise ValueError("approved action payload does not match the requested action")
            result = perform_approved_action(connection, action_type, payload, approval["idempotency_key"])
        return result, None, False
    if node_type == "notify":
        message = str(config.get("message", "Workflow notification"))[:1000]
        idem = f"notify:{run_id}:{node['id']}"
        result = {"status": "sent", "message": message}
        with transaction() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO tool_actions
                   (id, idempotency_key, action_type, payload_json, result_json, created_at)
                   VALUES (?, ?, 'notify', ?, ?, ?)""",
                (new_id("action"), idem, json.dumps({"message": message}), json.dumps(result), utc_now()),
            )
            row = connection.execute("SELECT result_json FROM tool_actions WHERE idempotency_key = ?", (idem,)).fetchone()
        return json.loads(row["result_json"]), None, False
    if node_type == "http_request":
        method = str(config.get("method", "GET")).upper()
        path = str(config.get("path", ""))
        if method != "GET" or not re.fullmatch(r"/tickets/[A-Za-z0-9_-]+", path):
            raise ValueError("mock-world only permits GET /tickets/{ticket_id}")
        from atlas.support import get_ticket
        return {"status_code": 200, "body": get_ticket(path.rsplit("/", 1)[-1])}, None, False
    raise ValueError(f"unsupported node type: {node_type}")


async def _process_run(run_id: str) -> None:
    with transaction() as connection:
        run_row = connection.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
        if run_row is None or run_row["state"] not in {"queued", "running"}:
            return
        run = _run_view(run_row)
        version = connection.execute(
            "SELECT definition_json FROM workflow_versions WHERE id = ?", (run["workflow_version_id"],)
        ).fetchone()
        definition = json.loads(version["definition_json"])
        graph = validate_definition(definition)
        current_node = run["results"].get("current_node")
        if not current_node:
            connection.execute("UPDATE workflow_runs SET state = 'completed', updated_at = ? WHERE id = ?", (utc_now(), run_id))
            return
        if run["cursor"] >= MAX_STEPS:
            connection.execute(
                "UPDATE workflow_runs SET state = 'failed', error = 'step_cap_exceeded', updated_at = ? WHERE id = ?",
                (utc_now(), run_id),
            )
            return
        node = graph["nodes"].get(current_node)
        if node is None:
            connection.execute(
                "UPDATE workflow_runs SET state = 'failed', error = 'current_node_not_found', updated_at = ? WHERE id = ?",
                (utc_now(), run_id),
            )
            return
        now = utc_now()
        connection.execute("UPDATE workflow_runs SET state = 'running', updated_at = ? WHERE id = ?", (now, run_id))
        step = connection.execute(
            "SELECT * FROM workflow_steps WHERE run_id = ? AND node_id = ?", (run_id, current_node)
        ).fetchone()
        if step is None:
            connection.execute(
                """INSERT INTO workflow_steps
                   (id, run_id, node_id, node_type, attempt, state, input_json, started_at)
                   VALUES (?, ?, ?, ?, 1, 'running', ?, ?)""",
                (new_id("step"), run_id, current_node, node["type"], json.dumps({"input": run["input"], "steps": run["results"].get("steps", {})}), now),
            )
        else:
            connection.execute(
                """UPDATE workflow_steps SET attempt = attempt + 1, state = 'running',
                   error = NULL, started_at = ?, completed_at = NULL WHERE run_id = ? AND node_id = ?""",
                (now, run_id, current_node),
            )
    try:
        run["steps"] = run["results"].get("steps", {})
        output, branch, waiting = await _execute_node(node, run, run_id)
    except Exception as error:
        with transaction() as connection:
            connection.execute(
                """UPDATE workflow_steps SET state = 'failed', error = ?, completed_at = ?
                   WHERE run_id = ? AND node_id = ?""",
                (str(error)[:1000], utc_now(), run_id, current_node),
            )
            connection.execute(
                "UPDATE workflow_runs SET state = 'failed', error = ?, updated_at = ? WHERE id = ?",
                (str(error)[:1000], utc_now(), run_id),
            )
        return
    with transaction() as connection:
        current = connection.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
        results = json.loads(current["results_json"])
        steps = results.setdefault("steps", {})
        steps[current_node] = output
        now = utc_now()
        if waiting:
            results["waiting_approval_node"] = current_node
            connection.execute(
                """UPDATE workflow_steps SET state = 'waiting_approval', output_json = ?, completed_at = NULL
                   WHERE run_id = ? AND node_id = ?""",
                (json.dumps(output), run_id, current_node),
            )
            connection.execute(
                "UPDATE workflow_runs SET state = 'waiting_approval', results_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(results), now, run_id),
            )
            return
        next_node = _next_node(graph, current_node, branch)
        results["current_node"] = next_node
        state = "completed" if next_node is None else "queued"
        connection.execute(
            """UPDATE workflow_steps SET state = 'completed', output_json = ?, completed_at = ?
               WHERE run_id = ? AND node_id = ?""",
            (json.dumps(output), now, run_id, current_node),
        )
        connection.execute(
            """UPDATE workflow_runs SET state = ?, results_json = ?, cursor = cursor + 1,
               updated_at = ?, error = NULL WHERE id = ?""",
            (state, json.dumps(results), now, run_id),
        )


async def worker_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        now_cutoff = (datetime_now_minus_seconds(60))
        with transaction() as connection:
            row = connection.execute(
                """SELECT id FROM workflow_runs
                   WHERE state = 'queued' OR (state = 'running' AND updated_at < ?)
                   ORDER BY created_at LIMIT 1""",
                (now_cutoff,),
            ).fetchone()
            run_id = None
            if row:
                run_id = row["id"]
                connection.execute(
                    "UPDATE workflow_runs SET state = 'running', updated_at = ? WHERE id = ?",
                    (utc_now(), run_id),
                )
        if run_id:
            await _process_run(run_id)
            continue
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
        except asyncio.TimeoutError:
            pass


def datetime_now_minus_seconds(seconds: int) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def workflow_stats() -> dict[str, Any]:
    connection = connect()
    try:
        counts = connection.execute(
            """SELECT state, count(*) AS count FROM workflow_runs GROUP BY state"""
        ).fetchall()
        return {"runs_by_state": {row["state"]: row["count"] for row in counts}, "max_steps": MAX_STEPS}
    finally:
        connection.close()
