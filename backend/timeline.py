"""Incident timeline built from telemetry: the first occurrence of each significant event."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from config import DISPLAY_NAMES, settings
from storage import get_storage
from timeutil import to_epoch, to_iso

_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_HEX = re.compile(r"\b[0-9a-f]{12,}\b", re.I)
_NUM = re.compile(r"\d+(\.\d+)?")

# metric name -> (threshold, comparison unit text)
METRIC_THRESHOLDS = {
    "pool_utilization": lambda: settings.pool_utilization_threshold,
    "http_error_rate": lambda: settings.error_rate_threshold * 100,
    "request_latency_ms": lambda: settings.latency_threshold_ms,
}


def template(message: str) -> str:
    m = _UUID.sub("<id>", message or "")
    m = _HEX.sub("<hex>", m)
    m = _NUM.sub("#", m)
    return m.strip()


def _name(svc: Optional[str]) -> str:
    return DISPLAY_NAMES.get(svc or "", svc or "?")


def _op(s: Dict[str, Any]) -> str:
    """Readable operation label: prefer 'METHOD /route' over generic span names like handle_request."""
    attrs = s.get("attributes") or {}
    route = attrs.get("route")
    if route and s.get("operation") in ("handle_request", "downstream_http", None, ""):
        return f"{attrs.get('method', '')} {route}".strip()
    return str(s.get("operation"))


def _event(ts: float, service: Optional[str], kind: str, title: str, evidence_id: Optional[str],
           severity: str = "error", detail: Optional[str] = None) -> Dict[str, Any]:
    return {"ts": ts, "time": to_iso(ts), "service": service, "kind": kind, "title": title,
            "detail": detail, "evidence_id": evidence_id, "severity": severity}


def build_timeline(start: float, end: float, incident: Optional[Dict[str, Any]] = None,
                   investigation: Optional[Dict[str, Any]] = None, max_events: int = 30) -> List[Dict[str, Any]]:
    storage = get_storage()
    events: List[Dict[str, Any]] = []

    # 1. First threshold breach per (service, metric).
    seen_metric = set()
    for m in storage.query_telemetry(types="metric", start=start, end=end, limit=20000):
        name = m.get("name")
        if name not in METRIC_THRESHOLDS or (m["service"], name) in seen_metric:
            continue
        if float(m.get("value") or 0) > METRIC_THRESHOLDS[name]():
            seen_metric.add((m["service"], name))
            attrs = m.get("attributes") or {}
            if name == "pool_utilization":
                extra = ""
                if "active_connections" in attrs and "max_connections" in attrs:
                    extra = f" ({attrs['active_connections']}/{attrs['max_connections']} connections)"
                title = f"{_name(m['service'])} utilization reached {m['value']:.0f}%{extra}"
            elif name == "http_error_rate":
                title = f"{_name(m['service'])} reported error rate {m['value']:.0f}%"
            else:
                title = f"{_name(m['service'])} reported latency {m['value']:.0f} ms"
            events.append(_event(m["ts_epoch"], m["service"], "metric", title, m["id"], "warn"))

    # 2. First failed span per (service, operation, target).
    seen_span = set()
    for s in storage.query_telemetry(types="trace", status="ERROR", start=start, end=end, limit=20000):
        key = (s["service"], s.get("operation"), s.get("target_service"))
        if key in seen_span:
            continue
        seen_span.add(key)
        attrs = s.get("attributes") or {}
        bits = []
        if attrs.get("error_type"):
            bits.append(str(attrs["error_type"]))
        if attrs.get("http_status_code"):
            bits.append(f"HTTP {attrs['http_status_code']}")
        bits.append(f"{float(s.get('duration_ms') or 0):.0f} ms")
        if s.get("target_service"):
            title = f"{_name(s['service'])} → {_name(s['target_service'])}: {_op(s)} failed"
        elif s["service"] in ("gateway",) and attrs.get("http_status_code"):
            title = f"{_name(s['service'])} returned HTTP {attrs['http_status_code']} for {_op(s)}"
        else:
            title = f"{_name(s['service'])}: {_op(s)} failed"
        events.append(_event(s["ts_epoch"], s["service"], "trace", title, s["id"], "error", ", ".join(bits)))

    # 3. First ERROR/WARN log per (service, message template), max 3 per service.
    seen_log, per_service = set(), {}  # type: set, Dict[str, int]
    for l in storage.query_telemetry(types="log", level="ERROR,WARN,FATAL,CRITICAL", start=start, end=end, limit=20000):
        key = (l["service"], template(l.get("message", "")))
        if key in seen_log or per_service.get(l["service"], 0) >= 3:
            continue
        seen_log.add(key)
        per_service[l["service"]] = per_service.get(l["service"], 0) + 1
        sev = "error" if l.get("level") in ("ERROR", "FATAL", "CRITICAL") else "warn"
        attrs = l.get("attributes") or {}
        ctx = []
        if attrs.get("route"):
            ctx.append(f"{attrs.get('method', '')} {attrs['route']}".strip())
        if attrs.get("http_status_code") and str(attrs["http_status_code"]) not in l.get("message", ""):
            ctx.append(f"HTTP {attrs['http_status_code']}")
        if attrs.get("error_type") and str(attrs["error_type"]) not in l.get("message", ""):
            ctx.append(str(attrs["error_type"]))
        events.append(_event(l["ts_epoch"], l["service"], "log", f"{_name(l['service'])} {l.get('level')}: {l.get('message','')[:140]}",
                             l["id"], sev, ", ".join(ctx) or None))

    events.sort(key=lambda e: e["ts"])
    events = events[:max_events]

    # 4. Platform events.
    if incident:
        events.append(_event(incident["detected_epoch"], incident.get("affected_service"), "incident",
                             f"Incident {incident['id']} detected: {incident.get('alert','')}", None, "error"))
        if incident.get("resolved_epoch"):
            events.append(_event(incident["resolved_epoch"], None, "incident", "Thresholds back to normal — incident resolved", None, "ok"))
    if investigation:
        st = to_epoch(investigation.get("started_at"))
        if st:
            events.append(_event(st, None, "investigation", f"Investigation started ({investigation.get('mode')} mode)", None, "info"))
        ft = to_epoch(investigation.get("finished_at"))
        if ft:
            ok = investigation.get("status") == "completed"
            events.append(_event(ft, None, "investigation",
                                 "Investigation completed" if ok else f"Investigation failed: {investigation.get('error','')}",
                                 None, "info" if ok else "error"))
    events.sort(key=lambda e: e["ts"])
    return events
