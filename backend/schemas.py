"""Pydantic models for telemetry, incidents, investigations and API payloads.

Telemetry models follow the format agreed with Person 3 (see docs/CONTRACTS.md). They are
lenient: missing optional fields are filled, unknown fields are folded into `attributes`."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

TelemetryType = Literal["log", "metric", "trace"]


class _Base(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[str] = None
    type: TelemetryType
    timestamp: Optional[Any] = None  # ISO-8601 string or epoch seconds/ms
    service: str
    trace_id: Optional[str] = None
    attributes: Dict[str, Any] = Field(default_factory=dict)


class LogRecord(_Base):
    type: Literal["log"] = "log"
    level: str = "INFO"
    message: str = ""


class MetricRecord(_Base):
    type: Literal["metric"] = "metric"
    name: str
    value: float
    unit: Optional[str] = None


class TraceRecord(_Base):
    type: Literal["trace"] = "trace"
    span_id: Optional[str] = None
    parent_span_id: Optional[str] = None
    operation: str = "unknown"
    target_service: Optional[str] = None
    duration_ms: float = 0.0
    status: str = "OK"


MODEL_BY_TYPE = {"log": LogRecord, "metric": MetricRecord, "trace": TraceRecord}


class IngestResult(BaseModel):
    accepted: int
    duplicates: int
    rejected: List[Dict[str, Any]]


class EvidenceQuery(BaseModel):
    """Filters accepted by retrieve_evidence / POST /evidence/query."""

    service: Optional[Any] = None  # str or list[str]
    type: Optional[Any] = None  # "log" | "metric" | "trace" or list
    start: Optional[str] = None
    end: Optional[str] = None
    trace_id: Optional[str] = None
    metric_name: Optional[str] = None
    level: Optional[str] = None
    status: Optional[str] = None
    contains: Optional[str] = None
    limit: int = 50
    incident_id: Optional[str] = None  # optional: attribute the request to an investigation


class ReviewRequest(BaseModel):
    investigation_id: Optional[str] = None
    decision: Literal["approved", "rejected"]
    reviewer: Optional[str] = "on-call engineer"
    comment: Optional[str] = None
    recommendation_index: Optional[int] = None  # None = whole remediation plan


class ReplayRequest(BaseModel):
    dataset: str
    speed: float = 1.0
    rebase_timestamps: bool = True
