from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import HTTPException

from atlas.config import settings
from atlas.db import connect, transaction
from atlas.security import _roll_month, assert_key_model, new_id, utc_now


PRICING_PATH = Path(__file__).resolve().parent / "data" / "model_pricing.json"
PRICING = json.loads(PRICING_PATH.read_text(encoding="utf-8"))
MODELS = PRICING["models"]
SYNONYMS = {
    "purchase": "order", "buy": "order", "bought": "order", "refund": "reimburse",
    "reimbursement": "reimburse", "cancel": "cancellation", "cancelled": "cancellation",
    "delivery": "shipping", "shipment": "shipping", "arrive": "shipping",
    "problem": "issue", "help": "assist", "assistance": "assist", "quick": "fast",
    "simple": "basic", "explain": "describe", "summarize": "summary", "brief": "summary",
    "costs": "cost", "prices": "price", "pricing": "price",
}
STOP_WORDS = {
    "a", "an", "the", "is", "are", "was", "were", "to", "of", "for", "in", "on",
    "at", "and", "or", "with", "my", "me", "i", "you", "it", "please", "can", "could",
    "would", "what", "how", "do", "does", "tell",
}
HARD_SIGNALS = {
    "compare", "tradeoff", "trade-off", "design", "debug", "diagnose", "prove",
    "step-by-step", "reason", "analyze", "analyse", "architecture", "security",
    "concurrency", "failure", "evaluate", "derive",
}


def _message_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for message in messages:
        content = message.get("content", "")
        role = str(message.get("role", "user"))
        if isinstance(content, str):
            parts.append(f"{role}: {content}")
        elif isinstance(content, list):
            parts.extend(f"{role}: {part.get('text', '')}" for part in content if isinstance(part, dict))
    return "\n".join(parts)


def classify_difficulty(text: str) -> str:
    words = re.findall(r"[a-zA-Z0-9'-]+", text.lower())
    hard_hits = sum(1 for word in words if word in HARD_SIGNALS)
    multiple_tasks = sum(text.lower().count(term) for term in (" and ", " then ", " versus ", " vs "))
    has_constraints = any(term in text.lower() for term in ("unless", "however", "while", "under ", "edge case"))
    return "smart" if hard_hits or multiple_tasks >= 2 or has_constraints else "fast"


def _canonical_features(text: str) -> Counter[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return Counter(
        hashlib.sha256(SYNONYMS.get(word, word).encode("utf-8")).hexdigest()[:16]
        for word in words
        if word not in STOP_WORDS
    )


def _cosine(left: Counter[str], right: Counter[str]) -> float:
    if not left or not right:
        return 0.0
    shared = set(left) & set(right)
    dot = sum(left[word] * right[word] for word in shared)
    left_norm = math.sqrt(sum(value * value for value in left.values()))
    right_norm = math.sqrt(sum(value * value for value in right.values()))
    return dot / (left_norm * right_norm) if left_norm and right_norm else 0.0


def _semantic_cache_lookup(key_id: str, model: str, text: str) -> dict[str, Any] | None:
    threshold = PRICING["semantic_cache"]["similarity_threshold"]
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=PRICING["semantic_cache"]["ttl_hours"])).isoformat()
    query_features = _canonical_features(text)
    connection = connect()
    try:
        rows = connection.execute(
            """SELECT response_json, features FROM semantic_cache
               WHERE key_id = ? AND model = ? AND created_at >= ?""",
            (key_id, model, cutoff),
        ).fetchall()
    finally:
        connection.close()
    best: tuple[float, dict[str, Any]] | None = None
    for row in rows:
        similarity = _cosine(query_features, Counter(json.loads(row["features"])))
        if similarity >= threshold and (best is None or similarity > best[0]):
            best = (similarity, json.loads(row["response_json"]))
    return best[1] if best else None


def _store_cache(key_id: str, model: str, text: str, response: dict[str, Any]) -> None:
    features = dict(_canonical_features(text))
    with transaction() as connection:
        connection.execute(
            """INSERT INTO semantic_cache
               (id, key_id, model, query_fingerprint, features, response_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                new_id("cache"), key_id, model, hashlib.sha256(text.encode("utf-8")).hexdigest(),
                json.dumps(features), json.dumps(response), utc_now(),
            ),
        )


def _route(requested_model: str, text: str) -> str:
    alias = classify_difficulty(text) if requested_model == "auto" else requested_model
    model = {"fast": "atlas-fast", "smart": "atlas-smart"}.get(alias, alias)
    if model not in MODELS:
        raise HTTPException(status_code=400, detail={"code": "model_not_found"})
    return model


def _estimate_cost(model: str, prompt_tokens: int, max_tokens: int) -> float:
    price = MODELS[model]
    return (prompt_tokens * price["input_usd_per_1k"] + max_tokens * price["output_usd_per_1k"]) / 1000


def _prepare_request(body: dict[str, Any], key: dict[str, Any]) -> dict[str, Any]:
    requested_model = str(body.get("model", ""))
    assert_key_model(key, requested_model)
    messages = body.get("messages")
    if not requested_model or not isinstance(messages, list) or not messages:
        raise HTTPException(status_code=400, detail={"code": "invalid_request", "message": "model and messages are required"})
    if any(not isinstance(message, dict) for message in messages):
        raise HTTPException(status_code=400, detail={"code": "invalid_messages"})
    text = _message_text(messages)
    if len(text) > 20000:
        raise HTTPException(status_code=413, detail={"code": "prompt_too_large"})
    model = _route(requested_model, text)
    max_tokens = min(max(int(body.get("max_tokens", 256)), 1), 4096)
    temperature = float(body.get("temperature", 0) or 0)
    prompt_tokens = max(1, math.ceil(len(text) / 4))
    reservation = _estimate_cost(model, prompt_tokens, max_tokens)
    request_id = new_id("req")
    created_at = utc_now()
    cacheable = bool(body.get("cache", True)) and temperature <= 0.2
    cache_model = f"{model}:tokens={max_tokens}:temperature={temperature:.3g}"
    cached = _semantic_cache_lookup(key["id"], cache_model, text) if cacheable else None
    if cached:
        reservation = 0.0
    with transaction() as connection:
        current = connection.execute("SELECT * FROM api_keys WHERE id = ?", (key["id"],)).fetchone()
        if current is None:
            raise HTTPException(status_code=401, detail={"code": "invalid_api_key"})
        now = datetime.now(timezone.utc)
        minute_ago = (now - timedelta(minutes=1)).isoformat()
        recent = connection.execute(
            "SELECT count(*) AS count FROM gateway_requests WHERE key_id = ? AND created_at >= ?",
            (key["id"], minute_ago),
        ).fetchone()["count"]
        if recent >= current["requests_per_minute"]:
            raise HTTPException(status_code=429, detail={"code": "rate_limited"})
        if current["month_used_usd"] + current["month_reserved_usd"] + reservation > current["monthly_budget_usd"]:
            raise HTTPException(status_code=402, detail={"code": "budget_exhausted"})
        connection.execute(
            "UPDATE api_keys SET month_reserved_usd = month_reserved_usd + ? WHERE id = ?",
            (reservation, key["id"]),
        )
        connection.execute(
            """INSERT INTO gateway_requests
               (id, key_id, requested_model, routed_model, provider, status, created_at)
               VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
            (request_id, key["id"], requested_model, model, MODELS[model]["provider"], created_at),
        )
    return {
        "request_id": request_id,
        "key": key,
        "requested_model": requested_model,
        "model": model,
        "cache_model": cache_model,
        "text": text,
        "messages": messages,
        "prompt_tokens": prompt_tokens,
        "reservation": reservation,
        "max_tokens": max_tokens,
        "cached": cached,
        "cacheable": cacheable,
        "started": time.monotonic(),
    }


def _mock_answer(text: str, model: str, max_tokens: int = 256) -> str:
    marker = "ATLAS_STRUCTURED_OUTPUT:\n"
    marker_index = text.find(marker)
    if marker_index >= 0:
        from atlas.workflows import _schema_value

        schema_line, _, prompt = text[marker_index + len(marker):].partition("\n")
        try:
            schema = json.loads(schema_line)
        except json.JSONDecodeError:
            return "{malformed-json"
        return json.dumps(_schema_value(schema, prompt))
    compact = " ".join(text.split())
    if not compact:
        return "Please provide a question or task so I can help."
    prefix = "A careful analysis" if model == "atlas-smart" else "A concise answer"
    return f"{prefix}: {compact[: max_tokens * 4]}"


def _provider_order(model: str) -> list[str]:
    primary = MODELS[model]["provider"]
    return [primary, "maple" if primary == "cedar" else "cedar"]


def _provider_should_fail(provider: str, text: str) -> bool:
    configured = settings.mock_fail_provider == provider
    requested = f"[fail-{provider}]".lower() in text.lower()
    return configured or requested


async def _call_provider(provider: str, text: str, model: str, max_tokens: int = 256) -> str:
    async def invoke() -> str:
        await asyncio.sleep(0)
        if _provider_should_fail(provider, text):
            raise TimeoutError(f"Provider {provider} timed out")
        return _mock_answer(text, model, max_tokens)
    return await asyncio.wait_for(invoke(), timeout=settings.provider_timeout_seconds)


async def _stream_mock_provider(
    provider: str, text: str, model: str, max_tokens: int
) -> AsyncIterator[str]:
    if _provider_should_fail(provider, text):
        raise TimeoutError(f"Provider {provider} timed out")
    marker = "ATLAS_STRUCTURED_OUTPUT:\n"
    if marker in text:
        answer = _mock_answer(text, model, max_tokens)
        for token in re.findall(r"\S+\s*", answer):
            yield token
            await asyncio.sleep(0)
        return
    compact = " ".join(text.split())[: max_tokens * 4]
    prefix = "A careful analysis:" if model == "atlas-smart" else "A concise answer:"
    yield prefix + " "
    await asyncio.sleep(0)
    for token in re.findall(r"\S+\s*", compact):
        yield token
        await asyncio.sleep(0)


def _finish(
    context: dict[str, Any],
    *,
    provider: str,
    status: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cost: float = 0,
    cache_hit: bool = False,
    fallback: bool = False,
    error_code: str | None = None,
) -> None:
    latency = max(0, int((time.monotonic() - context["started"]) * 1000))
    with transaction() as connection:
        connection.execute(
            """UPDATE gateway_requests
               SET provider = ?, status = ?, prompt_tokens = ?, completion_tokens = ?,
                   cost_usd = ?, cache_hit = ?, fallback = ?, latency_ms = ?, error_code = ?
               WHERE id = ?""",
            (
                provider, status, prompt_tokens, completion_tokens, cost, int(cache_hit),
                int(fallback), latency, error_code, context["request_id"],
            ),
        )
        connection.execute(
            """UPDATE api_keys
               SET month_reserved_usd = max(0, month_reserved_usd - ?),
                   month_used_usd = month_used_usd + ?
               WHERE id = ?""",
            (context["reservation"], cost, context["key"]["id"]),
        )


def _completion(text: str, model: str, usage: dict[str, int]) -> dict[str, Any]:
    return {
        "id": new_id("chatcmpl"),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": usage,
    }


def _cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    price = MODELS[model]
    return round(
        (prompt_tokens * price["input_usd_per_1k"] + completion_tokens * price["output_usd_per_1k"]) / 1000,
        8,
    )


async def create_completion(body: dict[str, Any], key: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    context = _prepare_request(body, key)
    if context["cached"]:
        response = context["cached"]
        _finish(
            context, provider="cache", status="succeeded", cache_hit=True,
            prompt_tokens=0, completion_tokens=0, cost=0,
        )
        return response, _response_headers(context, "cache", False, 0)
    provider_used = ""
    fallback = False
    answer = ""
    errors: list[str] = []
    for provider_index, provider in enumerate(_provider_order(context["model"])):
        for retry in range(2):
            if provider_index or retry:
                await asyncio.sleep(0.05 * (2**retry))
            try:
                answer = await _call_provider(provider, context["text"], context["model"], context["max_tokens"])
                provider_used = provider
                fallback = provider_index > 0
                break
            except (TimeoutError, asyncio.TimeoutError):
                errors.append(provider)
        if provider_used:
            break
    if not provider_used:
        _finish(context, provider=errors[-1] if errors else "unknown", status="failed", error_code="provider_unavailable")
        raise HTTPException(status_code=503, detail={"code": "provider_unavailable"})
    completion_tokens = max(1, math.ceil(len(answer) / 4))
    usage = {"prompt_tokens": context["prompt_tokens"], "completion_tokens": completion_tokens, "total_tokens": context["prompt_tokens"] + completion_tokens}
    response = _completion(answer, context["model"], usage)
    cost = _cost(context["model"], context["prompt_tokens"], completion_tokens)
    _finish(
        context, provider=provider_used, status="succeeded", prompt_tokens=context["prompt_tokens"],
        completion_tokens=completion_tokens, cost=cost, fallback=fallback,
    )
    if context["cacheable"]:
        _store_cache(key["id"], context["cache_model"], context["text"], response)
    return response, _response_headers(context, provider_used, fallback, cost)


async def stream_completion(body: dict[str, Any], key: dict[str, Any]) -> tuple[AsyncIterator[str], dict[str, str]]:
    context = _prepare_request(body, key)
    if context["cached"]:
        provider, fallback = "cache", False
    else:
        providers = _provider_order(context["model"])
        available = [provider_name for provider_name in providers if not _provider_should_fail(provider_name, context["text"])]
        if not available:
            _finish(context, provider="unknown", status="failed", error_code="provider_unavailable")
            raise HTTPException(status_code=503, detail={"code": "provider_unavailable"})
        provider = available[0]
        fallback = provider != providers[0]

    async def generate() -> AsyncIterator[str]:
        finalized = False
        cache_hit = bool(context["cached"])
        try:
            yield "data: " + json.dumps({"id": context["request_id"], "object": "chat.completion.chunk", "model": context["model"], "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}) + "\n\n"
            answer_parts: list[str] = []
            if cache_hit:
                token_source = _cached_tokens(context["cached"]["choices"][0]["message"]["content"])
            else:
                token_source = _stream_mock_provider(provider, context["text"], context["model"], context["max_tokens"])
            async for token in _with_provider_timeout(token_source):
                answer_parts.append(token)
                yield "data: " + json.dumps({"id": context["request_id"], "object": "chat.completion.chunk", "model": context["model"], "choices": [{"index": 0, "delta": {"content": token}, "finish_reason": None}]}) + "\n\n"
            answer = "".join(answer_parts)
            yield "data: " + json.dumps({"id": context["request_id"], "object": "chat.completion.chunk", "model": context["model"], "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}) + "\n\n"
            completion_tokens = max(1, math.ceil(len(answer) / 4)) if not cache_hit else 0
            cost = _cost(context["model"], context["prompt_tokens"], completion_tokens) if not cache_hit else 0
            _finish(
                context, provider=provider, status="succeeded",
                prompt_tokens=context["prompt_tokens"] if not cache_hit else 0,
                completion_tokens=completion_tokens, cost=cost, cache_hit=cache_hit, fallback=fallback,
            )
            finalized = True
            if context["cacheable"] and not cache_hit:
                usage = {"prompt_tokens": context["prompt_tokens"], "completion_tokens": completion_tokens, "total_tokens": context["prompt_tokens"] + completion_tokens}
                _store_cache(key["id"], context["cache_model"], context["text"], _completion(answer, context["model"], usage))
            yield "data: [DONE]\n\n"
        except (TimeoutError, asyncio.TimeoutError):
            _finish(context, provider=provider, status="failed", fallback=fallback, error_code="provider_timeout")
            finalized = True
            yield "data: " + json.dumps({"error": {"code": "provider_timeout"}}) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            if not finalized:
                _finish(context, provider=provider, status="failed", fallback=fallback, error_code="stream_interrupted")

    return generate(), _response_headers(context, provider, fallback, 0)


async def _cached_tokens(text: str) -> AsyncIterator[str]:
    for token in re.findall(r"\S+\s*", text):
        yield token
        await asyncio.sleep(0)


async def _with_provider_timeout(source: AsyncIterator[str]) -> AsyncIterator[str]:
    iterator = source.__aiter__()
    while True:
        try:
            token = await asyncio.wait_for(
                iterator.__anext__(), timeout=settings.provider_timeout_seconds
            )
        except StopAsyncIteration:
            return
        yield token


async def structured_completion(prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    from atlas.security import internal_api_key

    encoded_schema = json.dumps(schema, separators=(",", ":"), sort_keys=True)
    body = {
        "model": "auto",
        "messages": [{"role": "user", "content": f"ATLAS_STRUCTURED_OUTPUT:\n{encoded_schema}\n{prompt}"}],
        "temperature": 0,
        "max_tokens": 1024,
        "cache": False,
    }
    response, _ = await create_completion(body, internal_api_key("operations"))
    content = response["choices"][0]["message"]["content"]
    try:
        value = json.loads(content)
    except json.JSONDecodeError as error:
        raise ValueError("AI node returned invalid JSON") from error
    if not isinstance(value, dict):
        raise ValueError("AI node output must be a JSON object")
    return value


def _response_headers(context: dict[str, Any], provider: str, fallback: bool, cost: float) -> dict[str, str]:
    return {
        "x-prism-provider": provider,
        "x-prism-cache": "hit" if context["cached"] else "miss",
        "x-prism-fallback": str(fallback).lower(),
        "x-prism-cost-usd": f"{cost:.8f}",
    }


def usage_summary() -> dict[str, Any]:
    with transaction() as current_month_transaction:
        for row in current_month_transaction.execute("SELECT * FROM api_keys").fetchall():
            _roll_month(row, current_month_transaction)
    connection = connect()
    try:
        keys = connection.execute(
            "SELECT id, team, month_used_usd, month_reserved_usd, monthly_budget_usd FROM api_keys ORDER BY team"
        ).fetchall()
        requests = connection.execute(
            """SELECT count(*) AS requests,
                      sum(cache_hit) AS cache_hits,
                      sum(cost_usd) AS cost_usd,
                      avg(latency_ms) AS avg_latency_ms
               FROM gateway_requests"""
        ).fetchone()
        recent = connection.execute(
            """SELECT id, key_id, requested_model, routed_model, provider, status,
                      prompt_tokens, completion_tokens, cost_usd, cache_hit, fallback, latency_ms, created_at
               FROM gateway_requests ORDER BY created_at DESC LIMIT 50"""
        ).fetchall()
        return {
            "keys": [dict(row) for row in keys],
            "totals": {
                "requests": requests["requests"] or 0,
                "cache_hits": requests["cache_hits"] or 0,
                "cost_usd": round(requests["cost_usd"] or 0, 8),
                "average_latency_ms": round(requests["avg_latency_ms"] or 0, 1),
            },
            "recent_requests": [dict(row) for row in recent],
        }
    finally:
        connection.close()


def routing_evaluation() -> dict[str, Any]:
    cases = [
        ("Summarize this short paragraph in one sentence.", "fast"),
        ("What is the capital of Japan?", "fast"),
        ("List three common vegetables.", "fast"),
        ("Convert 20 Celsius to Fahrenheit.", "fast"),
        ("Compare these two database designs and explain concurrency tradeoffs.", "smart"),
        ("Diagnose why retries can duplicate payments after a worker crash.", "smart"),
        ("Design a secure multi-tenant cache and analyze its failure modes.", "smart"),
        ("Prove whether this invariant holds under concurrent updates.", "smart"),
        ("Give me a brief summary of the attached meeting notes.", "fast"),
        ("Explain the edge cases and constraints for this migration plan.", "smart"),
        ("Write a one-sentence summary of this routine notice: The office will close on Monday for scheduled maintenance. Employees should save all work files before leaving. Desk equipment may be powered down as usual. The facilities desk handles building access questions during the closure. Normal office hours resume Tuesday morning. The current project schedule and planned deliverables remain unchanged. No extra action is needed beyond the standard closing checklist.", "fast"),
    ]
    results = []
    for prompt, expected in cases:
        actual = classify_difficulty(prompt)
        length_baseline = "smart" if len(prompt.split()) > 50 else "fast"
        results.append(
            {
                "expected": expected,
                "actual": actual,
                "length_baseline": length_baseline,
                "correct": actual == expected,
                "baseline_correct": length_baseline == expected,
            }
        )
    accuracy = sum(row["correct"] for row in results) / len(results)
    baseline_accuracy = sum(row["baseline_correct"] for row in results) / len(results)
    return {
        "accuracy": accuracy,
        "length_baseline_accuracy": baseline_accuracy,
        "beats_length_baseline": accuracy > baseline_accuracy,
        "cases": results,
    }


def load_test_result() -> dict[str, Any]:
    with transaction() as current_month_transaction:
        for row in current_month_transaction.execute("SELECT * FROM api_keys").fetchall():
            _roll_month(row, current_month_transaction)
    connection = connect()
    try:
        rows = connection.execute(
            """SELECT k.id, k.monthly_budget_usd, k.month_used_usd, k.month_reserved_usd,
                      count(r.id) AS request_count, coalesce(sum(r.cost_usd), 0) AS logged_cost
               FROM api_keys k LEFT JOIN gateway_requests r ON r.key_id = k.id
               GROUP BY k.id"""
        ).fetchall()
        key_results = [dict(row) for row in rows]
        return {
            "within_budget": all(r["month_used_usd"] + r["month_reserved_usd"] <= r["monthly_budget_usd"] for r in key_results),
            "keys": key_results,
            "note": "The SQLite immediate-transaction admission path serializes budget reservations and RPM checks.",
        }
    finally:
        connection.close()
