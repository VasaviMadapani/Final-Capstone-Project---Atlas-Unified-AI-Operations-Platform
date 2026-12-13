from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    database_path: Path = Path(os.getenv("ATLAS_DATABASE_PATH", str(ROOT / "var" / "atlas.db")))
    admin_token: str = os.getenv("ATLAS_ADMIN_TOKEN", "local-admin-token")
    worker_poll_seconds: float = float(os.getenv("ATLAS_WORKER_POLL_SECONDS", "1"))
    provider_timeout_seconds: float = float(os.getenv("ATLAS_PROVIDER_TIMEOUT_SECONDS", "12"))
    mock_fail_provider: str = os.getenv("ATLAS_MOCK_FAIL_PROVIDER", "")


settings = Settings()
