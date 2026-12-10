"""Central configuration. Every value can be overridden with an environment variable
(or a .env file in the repo root / backend directory)."""
from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    _ROOT = Path(__file__).resolve().parent.parent
    load_dotenv(_ROOT / ".env")
    load_dotenv(Path(__file__).resolve().parent / ".env")
except Exception:  # pragma: no cover - dotenv is optional
    pass

BACKEND_DIR = Path(__file__).resolve().parent
ROOT_DIR = BACKEND_DIR.parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT_DIR / "data"))).resolve()


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


def _i(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


class Settings:
    def __init__(self) -> None:
        self.reload()

    def reload(self) -> None:
        # Storage
        self.db_path: str = os.getenv("DB_PATH", str(DATA_DIR / "sherlog.db"))
        self.retention_minutes: float = _f("RETENTION_MINUTES", 60)
        self.max_records: int = _i("MAX_RECORDS", 200_000)
        self.max_batch_size: int = _i("MAX_BATCH_SIZE", 5_000)

        # Detection (threshold based, configurable)
        self.detector_enabled: bool = os.getenv("DETECTOR_ENABLED", "1") not in ("0", "false", "False")
        self.detector_interval_s: float = _f("DETECTOR_INTERVAL_SECONDS", 2)
        self.detection_window_s: float = _f("DETECTION_WINDOW_SECONDS", 30)
        self.error_rate_threshold: float = _f("ERROR_RATE_THRESHOLD", 0.10)  # fraction
        self.min_requests: int = _i("MIN_REQUESTS_FOR_ERROR_RATE", 5)
        self.latency_threshold_ms: float = _f("LATENCY_THRESHOLD_MS", 1000)
        self.pool_utilization_threshold: float = _f("POOL_UTILIZATION_THRESHOLD", 90)  # percent
        self.consecutive_failures_threshold: int = _i("CONSECUTIVE_FAILURES_THRESHOLD", 5)
        self.incident_merge_s: float = _f("INCIDENT_MERGE_SECONDS", 120)
        self.resolve_after_s: float = _f("RESOLVE_AFTER_SECONDS", 30)
        self.baseline_s: float = _f("BASELINE_SECONDS", 60)

        # Investigation
        self.investigation_mode: str = os.getenv("INVESTIGATION_MODE", "mock").lower()  # mock | live | http
        self.investigator_url: str = os.getenv("INVESTIGATOR_URL", "")
        self.investigation_timeout_s: float = _f("INVESTIGATION_TIMEOUT_SECONDS", 120)
        self.max_evidence_requests: int = _i("MAX_EVIDENCE_REQUESTS", 10)
        self.max_evidence_per_request: int = _i("MAX_EVIDENCE_PER_REQUEST", 100)

        # Demo environment (Person 3) control proxy
        self.demo_control_url: str = os.getenv("DEMO_CONTROL_URL", "").rstrip("/")
        self.demo_paths = {
            "start-traffic": os.getenv("DEMO_PATH_START_TRAFFIC", "/traffic/start"),
            "stop-traffic": os.getenv("DEMO_PATH_STOP_TRAFFIC", "/traffic/stop"),
            "inject-fault": os.getenv("DEMO_PATH_INJECT_FAULT", "/fault/inject"),
            "reset": os.getenv("DEMO_PATH_RESET", "/fault/reset"),
        }

        # HTTP
        # Address the investigation engine uses to call back into this API (http mode).
        self.public_api_url: str = os.getenv("PUBLIC_API_URL", "http://localhost:8000").rstrip("/")
        self.cors_origins = [
            o.strip()
            for o in os.getenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
            if o.strip()
        ]


settings = Settings()

# Service identifiers agreed with Person 3.
SERVICES = ["gateway", "auth-service", "user-service", "order-service", "postgresql-pool"]

DISPLAY_NAMES = {
    "gateway": "API Gateway",
    "auth-service": "Auth Service",
    "user-service": "User Service",
    "order-service": "Order Service",
    "postgresql-pool": "PostgreSQL Pool",
}

# Static (predefined) topology: caller -> dependency.
STATIC_EDGES = [
    ("gateway", "auth-service"),
    ("gateway", "order-service"),
    ("gateway", "user-service"),
    ("order-service", "postgresql-pool"),
]

ENTRYPOINTS = ["gateway"]

# Normalization layer: accept common alternative spellings from exporters.
SERVICE_ALIASES = {
    "api-gateway": "gateway",
    "api_gateway": "gateway",
    "apigateway": "gateway",
    "gateway-service": "gateway",
    "auth": "auth-service",
    "auth_service": "auth-service",
    "user": "user-service",
    "users": "user-service",
    "user_service": "user-service",
    "order": "order-service",
    "orders": "order-service",
    "order_service": "order-service",
    "postgres": "postgresql-pool",
    "postgresql": "postgresql-pool",
    "postgres-pool": "postgresql-pool",
    "db-pool": "postgresql-pool",
    "postgresql_pool": "postgresql-pool",
}

# Metric names (see docs/CONTRACTS.md). Aliases map to a canonical name.
METRIC_ALIASES = {
    "pool_utilization_percent": "pool_utilization",
    "db_pool_utilization": "pool_utilization",
    "latency_ms": "request_latency_ms",
    "request_latency": "request_latency_ms",  # demo environment: one observation per request
    "http_request_duration_ms": "request_latency_ms",
    "error_rate": "http_error_rate",
    "http_error_rate_percent": "http_error_rate",
}
