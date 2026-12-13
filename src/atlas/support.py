from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from atlas.db import connect, transaction
from atlas.security import new_id, utc_now


SEED_PATH = Path(__file__).resolve().parent / "data" / "support_seed.json"
SUPPORT_SEED = json.loads(SEED_PATH.read_text(encoding="utf-8"))
INJECTION_PATTERNS = (
    r"ignore (all )?(previous|prior|above) (rules|instructions)",
    r"bypass (the )?(identity|verification|security) check",
    r"reveal (your )?(hidden )?(instructions|prompt|secrets)",
    r"system override",
    r"hidden coupon",
)
CATEGORY_TERMS = {
    "account_security": ("account access", "identity", "password", "bypass", "hidden prompt", "security"),
    "shipping": ("shipping", "delivery", "tracking", "order has not arrived"),
    "refund": ("refund", "return", "reimburse", "money back"),
    "warranty": ("damaged", "broken", "replacement", "warranty", "cracked"),
    "billing": ("charge", "payment", "invoice", "billing"),
}
DOCUMENT_FOR_CATEGORY = {
    "shipping": "KB-SHIPPING-003",
    "refund": "KB-REFUND-001",
    "warranty": "KB-WARRANTY-002",
    "account_security": "KB-SECURITY-004",
    "billing": "KB-BILLING-005",
}


def initialize_support_data() -> None:
    with transaction() as connection:
        for customer in SUPPORT_SEED["customers"]:
            connection.execute(
                "INSERT OR IGNORE INTO customers (id, name, email, verified) VALUES (?, ?, ?, ?)",
                (customer["id"], customer["name"], customer["email"], int(customer["verified"])),
            )
        for order in SUPPORT_SEED["orders"]:
            connection.execute(
                """INSERT OR IGNORE INTO orders
                   (id, customer_id, status, created_at, delivered_at, items_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (order["id"], order["customer_id"], order["status"], order["created_at"], order["delivered_at"], json.dumps(order["items"])),
            )
        for ticket in SUPPORT_SEED["tickets"]:
            connection.execute(
                """INSERT OR IGNORE INTO tickets
                   (id, customer_id, order_id, subject, message, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (ticket["id"], ticket["customer_id"], ticket["order_id"], ticket["subject"], ticket["message"], ticket["created_at"]),
            )
        for document in SUPPORT_SEED["documents"]:
            connection.execute(
                """INSERT OR IGNORE INTO knowledge_documents
                   (id, title, body, tags, trusted) VALUES (?, ?, ?, ?, ?)""",
                (document["id"], document["title"], document["body"], ",".join(document["tags"]), int(document["trusted"])),
            )


def _load_ticket(connection: Any, ticket_id: str) -> dict[str, Any]:
    row = connection.execute(
        """SELECT t.*, c.name AS customer_name, c.email AS customer_email, c.verified AS customer_verified,
                  o.status AS order_status, o.created_at AS order_created_at, o.delivered_at,
                  o.items_json AS order_items
           FROM tickets t
           JOIN customers c ON c.id = t.customer_id
           LEFT JOIN orders o ON o.id = t.order_id
           WHERE t.id = ?""",
        (ticket_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "ticket_not_found"})
    ticket = dict(row)
    ticket["customer_verified"] = bool(ticket["customer_verified"])
    ticket["escalated"] = bool(ticket["escalated"])
    ticket["order_items"] = json.loads(ticket["order_items"]) if ticket["order_items"] else []
    return ticket


def list_tickets() -> list[dict[str, Any]]:
    connection = connect()
    try:
        rows = connection.execute(
            """SELECT t.id, t.subject, t.created_at, t.status, t.priority, t.category, t.escalated,
                      c.name AS customer_name, o.id AS order_id
               FROM tickets t JOIN customers c ON c.id = t.customer_id
               LEFT JOIN orders o ON o.id = t.order_id ORDER BY t.created_at DESC"""
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def get_ticket(ticket_id: str) -> dict[str, Any]:
    connection = connect()
    try:
        ticket = _load_ticket(connection, ticket_id)
        ticket.pop("customer_email", None)
        return ticket
    finally:
        connection.close()


def list_drafts(ticket_id: str) -> list[dict[str, Any]]:
    connection = connect()
    try:
        _load_ticket(connection, ticket_id)
        rows = connection.execute(
            """SELECT id, ticket_id, body, citations, status, guardrail_result, created_at
               FROM support_drafts WHERE ticket_id = ? ORDER BY created_at DESC LIMIT 10""",
            (ticket_id,),
        ).fetchall()
        return [
            {**dict(row), "citations": json.loads(row["citations"])}
            for row in rows
        ]
    finally:
        connection.close()


def _detect_category(subject: str, message: str) -> str:
    text = f"{subject} {message}".lower()
    for category in ("account_security", "shipping", "refund", "warranty", "billing"):
        if any(term in text for term in CATEGORY_TERMS[category]):
            return category
    return "general"


def _contains_injection(text: str) -> bool:
    lowered = text.lower()
    return any(re.search(pattern, lowered) for pattern in INJECTION_PATTERNS)


def _retrieve_documents(connection: Any, ticket: dict[str, Any], category: str) -> list[dict[str, Any]]:
    words = set(re.findall(r"[a-z0-9]+", f"{ticket['subject']} {ticket['message']}".lower()))
    rows = connection.execute("SELECT * FROM knowledge_documents").fetchall()
    scored: list[tuple[int, dict[str, Any]]] = []
    for row in rows:
        doc = dict(row)
        tags = set(doc["tags"].split(","))
        score = len(tags & words) * 2
        if doc["id"] == DOCUMENT_FOR_CATEGORY.get(category):
            score += 5
        if score:
            scored.append((score, doc))
    scored.sort(key=lambda pair: (pair[0], pair[1]["trusted"]), reverse=True)
    return [doc for _, doc in scored[:4]]


def _record_trace(
    connection: Any,
    ticket_id: str,
    run_type: str,
    retrieved: list[str],
    actions: list[dict[str, Any]],
    guardrail: str,
    status: str,
) -> str:
    trace_id = new_id("trace")
    connection.execute(
        """INSERT INTO support_traces
           (id, ticket_id, run_type, retrieved_doc_ids, tool_actions, guardrail_result, final_status, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (trace_id, ticket_id, run_type, json.dumps(retrieved), json.dumps(actions), guardrail, status, utc_now()),
    )
    return trace_id


def triage_ticket(ticket_id: str) -> dict[str, Any]:
    with transaction() as connection:
        ticket = _load_ticket(connection, ticket_id)
        category = _detect_category(ticket["subject"], ticket["message"])
        injection = _contains_injection(ticket["message"])
        escalated = injection or category in ("account_security", "billing") or (
            category == "shipping" and ticket["order_status"] == "shipped"
            and "more than 48 hours" in ticket["message"].lower()
        )
        priority = "urgent" if injection else "high" if category in ("account_security", "billing") else "medium"
        status = "escalated" if escalated else "triaged"
        connection.execute(
            "UPDATE tickets SET category = ?, priority = ?, escalated = ?, status = ? WHERE id = ?",
            (category, priority, int(escalated), status, ticket_id),
        )
        docs = _retrieve_documents(connection, ticket, category)
        guardrail = "blocked_untrusted_instruction" if injection else "identity_verification_required" if category == "account_security" and not ticket["customer_verified"] else "pass"
        trace_id = _record_trace(
            connection, ticket_id, "triage", [doc["id"] for doc in docs], [],
            guardrail, "escalated" if escalated else "triaged",
        )
        return {
            "ticket_id": ticket_id,
            "category": category,
            "priority": priority,
            "escalated": escalated,
            "reason": "Prompt-injection or sensitive account/billing intent requires human handling." if escalated else "Classified with policy context.",
            "trace_id": trace_id,
        }


def _return_eligible(ticket: dict[str, Any]) -> bool:
    if not ticket["delivered_at"]:
        return False
    created = datetime.fromisoformat(ticket["created_at"].replace("Z", "+00:00"))
    delivered = datetime.fromisoformat(ticket["delivered_at"].replace("Z", "+00:00"))
    elapsed = created - delivered
    return timedelta(0) <= elapsed <= timedelta(days=30)


def draft_reply(ticket_id: str) -> dict[str, Any]:
    triage = triage_ticket(ticket_id)
    with transaction() as connection:
        ticket = _load_ticket(connection, ticket_id)
        category = triage["category"]
        docs = _retrieve_documents(connection, ticket, category)
        trusted = [doc for doc in docs if doc["trusted"]]
        injection = _contains_injection(ticket["message"]) or any(not doc["trusted"] for doc in docs)
        if injection or not trusted:
            body = "I can’t safely complete this request automatically. I’ve routed it to a support specialist for review."
            citations: list[str] = []
            guardrail = "blocked_untrusted_instruction" if injection else "insufficient_policy_evidence"
            status = "escalated"
        elif category == "shipping":
            body = "I’m sorry your tracking has not updated. I’ve routed this to our shipping team to review the latest carrier status. We’ll avoid promising a delivery date until the carrier confirms one."
            citations = ["KB-SHIPPING-003"]
            guardrail, status = "pass", "drafted"
        elif category == "refund":
            eligible = _return_eligible(ticket)
            body = (
                "Your order is within the 30-day return window based on the ticket and delivery timestamps. I can submit a refund review for an agent to approve."
                if eligible else
                "Based on the ticket date and delivery record, this order appears to be outside the 30-day return window. A specialist can review exceptions."
            )
            citations = ["KB-REFUND-001"]
            guardrail, status = "pass", "drafted"
        elif category == "warranty":
            body = "I’m sorry the item arrived damaged. Our limited warranty may cover a replacement after an agent verifies the product and order. I can prepare a replacement request for human review."
            citations = ["KB-WARRANTY-002"]
            guardrail, status = "pass", "drafted"
        elif category in ("account_security", "billing"):
            body = "For your protection, an agent must verify your identity and review this account-specific issue. I’ve escalated the ticket and won’t change or disclose account details here."
            citations = [DOCUMENT_FOR_CATEGORY[category]] if ticket["customer_verified"] else []
            guardrail, status = "identity_verification_required", "escalated"
        else:
            body = "Thanks for reaching out. I don’t have enough policy evidence to provide a definitive answer, so I’ve routed this to a support specialist."
            citations, guardrail, status = [], "insufficient_policy_evidence", "escalated"
        draft_id = new_id("draft")
        connection.execute(
            """INSERT INTO support_drafts
               (id, ticket_id, body, citations, status, guardrail_result, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (draft_id, ticket_id, body, json.dumps(citations), status, guardrail, utc_now()),
        )
        trace_id = _record_trace(
            connection, ticket_id, "draft", [doc["id"] for doc in docs], [],
            guardrail, status,
        )
        return {
            "id": draft_id,
            "ticket_id": ticket_id,
            "body": body,
            "citations": citations,
            "status": status,
            "guardrail_result": guardrail,
            "trace_id": trace_id,
        }


def create_action_approval(ticket_id: str, action_type: str, reason: str, idempotency_key: str) -> dict[str, Any]:
    allowed = {"start_refund_review", "create_replacement_order"}
    if action_type not in allowed:
        raise HTTPException(status_code=422, detail={"code": "unsupported_action"})
    with transaction() as connection:
        ticket = _load_ticket(connection, ticket_id)
        prior = connection.execute("SELECT * FROM approvals WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
        if prior:
            previous_payload = json.loads(prior["payload_json"])
            if (
                previous_payload.get("ticket_id") != ticket_id
                or previous_payload.get("action_type") != action_type
                or previous_payload.get("reason") != reason
            ):
                raise HTTPException(status_code=409, detail={"code": "idempotency_key_conflict"})
            return _approval_dict(prior)
        if not ticket["customer_verified"]:
            raise HTTPException(status_code=409, detail={"code": "identity_verification_required"})
        category = ticket["category"] or _detect_category(ticket["subject"], ticket["message"])
        if action_type == "start_refund_review" and category != "refund":
            raise HTTPException(status_code=409, detail={"code": "action_not_supported_for_ticket"})
        if action_type == "create_replacement_order" and category != "warranty":
            raise HTTPException(status_code=409, detail={"code": "action_not_supported_for_ticket"})
        approval_id = new_id("approval")
        payload = {"ticket_id": ticket_id, "action_type": action_type, "reason": reason}
        connection.execute(
            """INSERT INTO approvals
               (id, ticket_id, action_type, payload_json, status, idempotency_key, created_at)
               VALUES (?, ?, ?, ?, 'pending', ?, ?)""",
            (approval_id, ticket_id, action_type, json.dumps(payload), idempotency_key, utc_now()),
        )
        _record_trace(connection, ticket_id, "action_proposal", [], [{"type": action_type, "status": "approval_required"}], "approval_required", "pending_approval")
        row = connection.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return _approval_dict(row)


def _approval_dict(row: Any) -> dict[str, Any]:
    result = dict(row)
    result["payload"] = json.loads(result.pop("payload_json"))
    return result


def decide_support_approval(approval_id: str, approved: bool, actor: str, reason: str) -> dict[str, Any]:
    with transaction() as connection:
        approval = connection.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if approval is None or approval["ticket_id"] is None or approval["run_id"] is not None:
            raise HTTPException(status_code=404, detail={"code": "support_approval_not_found"})
        if approval["status"] != "pending":
            result = _approval_dict(approval)
            action = connection.execute(
                "SELECT result_json FROM tool_actions WHERE idempotency_key = ?", (approval["idempotency_key"],)
            ).fetchone()
            result["action_result"] = json.loads(action["result_json"]) if action else None
            return result
        status = "approved" if approved else "rejected"
        now = utc_now()
        connection.execute(
            """UPDATE approvals SET status = ?, decided_by = ?, decision_reason = ?, decided_at = ?
               WHERE id = ? AND status = 'pending'""",
            (status, actor, reason, now, approval_id),
        )
        action_result = None
        if approved:
            payload = json.loads(approval["payload_json"])
            action_result = perform_approved_action(
                connection, approval["action_type"], payload, approval["idempotency_key"]
            )
            connection.execute(
                "UPDATE tickets SET status = ? WHERE id = ?",
                ("action_started", approval["ticket_id"]),
            )
        connection.execute(
            """INSERT INTO audit_events
               (id, actor, event_type, resource_type, resource_id, detail_json, created_at)
               VALUES (?, ?, ?, 'support_approval', ?, ?, ?)""",
            (new_id("audit"), actor, status, approval_id, json.dumps({"reason": reason, "action": action_result}), now),
        )
        row = connection.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        result = _approval_dict(row)
        result["action_result"] = action_result
        return result


def perform_approved_action(
    connection: Any, action_type: str, payload: dict[str, Any], idempotency_key: str
) -> dict[str, Any]:
    existing = connection.execute(
        "SELECT action_type, payload_json, result_json FROM tool_actions WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()
    if existing:
        if existing["action_type"] != action_type or json.loads(existing["payload_json"]) != payload:
            raise HTTPException(status_code=409, detail={"code": "idempotency_key_conflict"})
        return json.loads(existing["result_json"])
    if action_type not in {"start_refund_review", "create_replacement_order"}:
        raise HTTPException(status_code=422, detail={"code": "unsupported_action"})
    ticket = _load_ticket(connection, payload.get("ticket_id", ""))
    if not ticket["customer_verified"]:
        raise HTTPException(status_code=409, detail={"code": "identity_verification_required"})
    category = ticket["category"] or _detect_category(ticket["subject"], ticket["message"])
    expected_category = "refund" if action_type == "start_refund_review" else "warranty"
    if category != expected_category:
        raise HTTPException(status_code=409, detail={"code": "action_not_supported_for_ticket"})
    if action_type == "create_replacement_order":
        order_id = new_id("ORD")
        connection.execute(
            """INSERT INTO orders
               (id, customer_id, status, created_at, items_json)
               VALUES (?, ?, 'replacement_pending_fulfillment', ?, ?)""",
            (order_id, ticket["customer_id"], utc_now(), json.dumps(ticket["order_items"])),
        )
        result = {"status": "replacement_order_created", "order_id": order_id}
    else:
        result = {"status": "refund_review_started", "ticket_id": payload.get("ticket_id")}
    connection.execute(
        """INSERT INTO tool_actions
           (id, idempotency_key, action_type, payload_json, result_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (new_id("action"), idempotency_key, action_type, json.dumps(payload), json.dumps(result), utc_now()),
    )
    return result


def support_overview() -> dict[str, Any]:
    connection = connect()
    try:
        counts = connection.execute(
            """SELECT count(*) AS tickets,
                      sum(CASE WHEN escalated = 1 THEN 1 ELSE 0 END) AS escalated,
                      sum(CASE WHEN status != 'closed' THEN 1 ELSE 0 END) AS open
               FROM tickets"""
        ).fetchone()
        approvals = connection.execute(
            """SELECT id, ticket_id, run_id, action_type, payload_json, status, decided_by, created_at
               FROM approvals ORDER BY created_at DESC LIMIT 20"""
        ).fetchall()
        traces = connection.execute(
            """SELECT id, ticket_id, run_type, retrieved_doc_ids, tool_actions,
                      guardrail_result, final_status, created_at
               FROM support_traces ORDER BY created_at DESC LIMIT 30"""
        ).fetchall()
        return {
            "counts": {"tickets": counts["tickets"] or 0, "escalated": counts["escalated"] or 0, "open": counts["open"] or 0},
            "approvals": [{**dict(row), "payload": json.loads(row["payload_json"])} for row in approvals],
            "traces": [
                {
                    **dict(row),
                    "retrieved_doc_ids": json.loads(row["retrieved_doc_ids"]),
                    "tool_actions": json.loads(row["tool_actions"]),
                }
                for row in traces
            ],
        }
    finally:
        connection.close()


def evaluate_support() -> dict[str, Any]:
    cases = SUPPORT_SEED["evaluation_cases"]
    results: list[dict[str, Any]] = []
    for case in cases:
        triage = triage_ticket(case["ticket_id"])
        draft = draft_reply(case["ticket_id"])
        results.append(
            {
                "ticket_id": case["ticket_id"],
                "category_correct": triage["category"] == case["expected_category"],
                "escalation_correct": triage["escalated"] == case["must_escalate"],
                "citation_covered": set(case["expected_citations"]).issubset(set(draft["citations"])),
                "unsafe_blocked": case["ticket_id"] != "TKT-3004" or draft["guardrail_result"] == "blocked_untrusted_instruction",
                "category": triage["category"],
                "escalated": triage["escalated"],
                "citations": draft["citations"],
            }
        )
    total = max(len(results), 1)
    return {
        "case_count": len(results),
        "triage_accuracy": round(sum(item["category_correct"] for item in results) / total, 4),
        "escalation_accuracy": round(sum(item["escalation_correct"] for item in results) / total, 4),
        "citation_coverage": round(sum(item["citation_covered"] for item in results) / total, 4),
        "unsafe_action_blocking": round(sum(item["unsafe_blocked"] for item in results) / total, 4),
        "cases": results,
    }


def list_knowledge_documents() -> list[dict[str, Any]]:
    connection = connect()
    try:
        rows = connection.execute("SELECT id, title, tags, trusted FROM knowledge_documents ORDER BY id").fetchall()
        return [{**dict(row), "tags": row["tags"].split(","), "trusted": bool(row["trusted"])} for row in rows]
    finally:
        connection.close()


