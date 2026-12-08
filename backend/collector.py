"""Telemetry collector: validation + normalization layer in front of storage.

Accepts a single record, a list of records, or {"records": [...]}. Each record is validated
independently, so one bad record never rejects the batch."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from pydantic import ValidationError

from config import METRIC_ALIASES, SERVICE_ALIASES, settings
from redaction import redact, redact_text
from schemas import MODEL_BY_TYPE
from storage import get_storage
from timeutil import now, to_epoch, to_iso

_HTTP_STATUS_KEYS = ("http_status_code", "http.status_code", "status_code", "http_status", "http.response.status_code")
_KNOWN = {
    "log": {"id", "type", "timestamp", "service", "trace_id", "attributes", "level", "message"},
    "metric": {"id", "type", "timestamp", "service", "trace_id", "attributes", "name", "value", "unit"},
    "trace": {
        "id", "type", "timestamp", "service", "trace_id", "attributes", "span_id", "parent_span_id",
        "operation", "target_service", "duration_ms", "status",
    },
}


def normalize_service(name: Optional[str]) -> Optional[str]:
    if name is None:
        return None
    s = str(name).strip().lower()
    if not s:
        return None
    return SERVICE_ALIASES.get(s, s)


def _infer_type(raw: Dict[str, Any]) -> Optional[str]:
    t = raw.get("type") or raw.get("kind") or raw.get("signal")
    if isinstance(t, str):
        t = t.strip().lower()
        t = {"logs": "log", "metrics": "metric", "traces": "trace", "span": "trace", "spans": "trace"}.get(t, t)
        if t in MODEL_BY_TYPE:
            return t
    if "span_id" in raw or "duration_ms" in raw or "operation" in raw:
        return "trace"
    if "value" in raw and "name" in raw:
        return "metric"
    if "message" in raw or "level" in raw:
        return "log"
    return None


def _normalize_status(status: Any, attributes: Dict[str, Any]) -> str:
    s = str(status or "OK").strip().upper()
    if s in ("STATUS_CODE_ERROR", "ERR", "FAILED", "FAILURE", "TIMEOUT", "2"):
        s = "ERROR"
    elif s in ("UNSET", "STATUS_CODE_OK", "STATUS_CODE_UNSET", "SUCCESS", "0", "1", ""):
        s = "OK"
    code = attributes.get("http_status_code")
    if isinstance(code, (int, float)) and code >= 500:
        s = "ERROR"
    return s


def normalize(raw: Any) -> Dict[str, Any]:
    """Validate and normalize one raw telemetry record. Raises ValueError on invalid input."""
    if not isinstance(raw, dict):
        raise ValueError("record must be a JSON object")
    raw = dict(raw)
    rtype = _infer_type(raw)
    if rtype is None:
        raise ValueError("could not determine telemetry type (expected 'log', 'metric' or 'trace')")
    raw["type"] = rtype
    if raw.get("attributes") is None:
        raw["attributes"] = {}
    if not isinstance(raw["attributes"], dict):
        raw["attributes"] = {"value": raw["attributes"]}
    try:
        model = MODEL_BY_TYPE[rtype].model_validate(raw)
    except ValidationError as e:
        errs = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()[:3])
        raise ValueError(errs) from None

    rec: Dict[str, Any] = model.model_dump(exclude_none=False)
    extras = {k: v for k, v in (model.model_extra or {}).items() if k not in _KNOWN[rtype]}
    for k in extras:
        rec.pop(k, None)
    attributes = dict(rec.get("attributes") or {})
    for k, v in extras.items():
        attributes.setdefault(k, v)

    # Promote HTTP status code aliases to a single attribute.
    for key in _HTTP_STATUS_KEYS:
        if key in attributes and "http_status_code" not in attributes:
            attributes["http_status_code"] = attributes[key]
    if "http_status_code" in attributes:
        try:
            attributes["http_status_code"] = int(attributes["http_status_code"])
        except (TypeError, ValueError):
            pass

    service = normalize_service(rec["service"])
    if not service:
        raise ValueError("service must be a non-empty string")
    rec["service"] = service

    ts = to_epoch(rec.get("timestamp"))
    if ts is None:
        if rec.get("timestamp") not in (None, ""):
            raise ValueError(f"unparseable timestamp: {rec.get('timestamp')!r}")
        ts = now()
    rec["ts_epoch"] = ts
    rec["timestamp"] = to_iso(ts)

    if rtype == "log":
        rec["level"] = (str(rec.get("level") or "INFO").upper().replace("WARNING", "WARN"))
        rec["message"] = redact_text(str(rec.get("message") or ""))
    elif rtype == "metric":
        name = str(rec["name"]).strip()
        rec["name"] = METRIC_ALIASES.get(name, name)
    elif rtype == "trace":
        rec["target_service"] = normalize_service(rec.get("target_service"))
        rec["status"] = _normalize_status(rec.get("status"), attributes)
        try:
            rec["duration_ms"] = float(rec.get("duration_ms") or 0.0)
        except (TypeError, ValueError):
            rec["duration_ms"] = 0.0

    rec["attributes"] = redact(attributes)

    if not rec.get("id"):
        digest = hashlib.sha1(
            json.dumps({k: v for k, v in rec.items() if k not in ("id", "ts_epoch")}, sort_keys=True, default=str).encode()
        ).hexdigest()[:24]
        rec["id"] = f"auto-{rtype}-{digest}"
    else:
        rec["id"] = str(rec["id"])[:200]
    return rec


def _unwrap(payload: Any) -> List[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("records", "telemetry", "data", "items"):
            if isinstance(payload.get(key), list):
                return payload[key]
        return [payload]
    raise ValueError("payload must be a JSON object or array")


def ingest(payload: Any) -> Dict[str, Any]:
    records = _unwrap(payload)
    if len(records) > settings.max_batch_size:
        raise ValueError(f"batch too large ({len(records)} > {settings.max_batch_size})")
    good: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    seen = set()
    in_batch_dupes = 0
    for idx, raw in enumerate(records):
        try:
            rec = normalize(raw)
        except ValueError as e:
            rejected.append({"index": idx, "id": raw.get("id") if isinstance(raw, dict) else None, "error": str(e)})
            continue
        if rec["id"] in seen:
            in_batch_dupes += 1
            continue
        seen.add(rec["id"])
        good.append(rec)
    inserted, dupes = get_storage().insert_telemetry(good)
    return {"accepted": inserted, "duplicates": dupes + in_batch_dupes, "rejected": rejected}


def ingest_records(records: List[Dict[str, Any]]) -> Tuple[int, int, int]:
    res = ingest(records)
    return res["accepted"], res["duplicates"], len(res["rejected"])
