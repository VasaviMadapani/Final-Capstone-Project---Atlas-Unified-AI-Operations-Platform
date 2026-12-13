from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import Header, HTTPException

from atlas.config import settings
from atlas.db import connect, transaction


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def require_admin(authorization: str | None = Header(default=None)) -> str:
    supplied = authorization.removeprefix("Bearer ").strip() if authorization else ""
    if not supplied or not hmac.compare_digest(supplied, settings.admin_token):
        raise HTTPException(status_code=401, detail={"code": "admin_auth_required"})
    return "admin"


def _roll_month(row: Any, connection: Any) -> Any:
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    if row["usage_month"] != month:
        connection.execute(
            "UPDATE api_keys SET usage_month = ?, month_used_usd = 0, month_reserved_usd = 0 WHERE id = ?",
            (month, row["id"]),
        )
        return connection.execute("SELECT * FROM api_keys WHERE id = ?", (row["id"],)).fetchone()
    return row


def authenticate_api_key(x_api_key: str | None = Header(default=None)) -> dict[str, Any]:
    if not x_api_key:
        raise HTTPException(status_code=401, detail={"code": "invalid_api_key"})
    with transaction() as connection:
        row = connection.execute(
            "SELECT * FROM api_keys WHERE secret_hash = ?", (hash_secret(x_api_key),)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail={"code": "invalid_api_key"})
        row = _roll_month(row, connection)
        return {
            "id": row["id"],
            "team": row["team"],
            "models": row["model_allowlist"].split(","),
            "requests_per_minute": row["requests_per_minute"],
            "monthly_budget_usd": row["monthly_budget_usd"],
            "month_used_usd": row["month_used_usd"],
            "month_reserved_usd": row["month_reserved_usd"],
        }


def seed_gateway_keys() -> None:
    import json
    from pathlib import Path

    seed_path = Path(__file__).resolve().parent / "data" / "gateway_keys.json"
    seed_data = json.loads(seed_path.read_text(encoding="utf-8"))
    current_month = datetime.now(timezone.utc).strftime("%Y-%m")
    with transaction() as connection:
        for item in seed_data["keys"]:
            connection.execute(
                """INSERT OR IGNORE INTO api_keys
                   (id, secret_hash, team, model_allowlist, requests_per_minute,
                    monthly_budget_usd, usage_month)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    item["id"],
                    hash_secret(item["secret"]),
                    item["team"],
                    ",".join(item["models"]),
                    item["requests_per_minute"],
                    item["monthly_budget_usd"],
                    current_month,
                ),
            )


def internal_api_key(team: str) -> dict[str, Any]:
    with transaction() as connection:
        row = connection.execute("SELECT * FROM api_keys WHERE team = ? ORDER BY id LIMIT 1", (team,)).fetchone()
        if row is None:
            raise RuntimeError(f"No virtual API key is configured for team {team!r}")
        row = _roll_month(row, connection)
        return {
            "id": row["id"],
            "team": row["team"],
            "models": row["model_allowlist"].split(","),
            "requests_per_minute": row["requests_per_minute"],
            "monthly_budget_usd": row["monthly_budget_usd"],
            "month_used_usd": row["month_used_usd"],
            "month_reserved_usd": row["month_reserved_usd"],
        }


def assert_key_model(key: dict[str, Any], requested_model: str) -> None:
    if requested_model not in key["models"]:
        raise HTTPException(status_code=403, detail={"code": "model_not_allowed"})
