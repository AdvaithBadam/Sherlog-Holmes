"""Per-service health statistics and chart time series, computed from stored telemetry.

Request statistics come from trace spans:
  * a service's own *server* spans (spans whose `target_service` is empty), or
  * when a service emits no server spans (e.g. postgresql-pool), the *client* spans of its
    callers whose `target_service` is that service.
Reported metrics (`http_error_rate`, `request_latency_ms`, `pool_utilization`) are used as a
fallback / complement when spans are missing."""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional

from config import DISPLAY_NAMES, SERVICES, settings
from storage import get_storage
from timeutil import now as _now
from timeutil import to_iso

UTILIZATION_METRICS = ("pool_utilization",)


def _p95(values: List[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = max(0, int(math.ceil(0.95 * len(s))) - 1)
    return s[k]


def _inbound(spans: Iterable[Any]) -> Dict[str, List[Any]]:
    """Map service -> list of spans that represent requests *into* that service."""
    server: Dict[str, List[Any]] = defaultdict(list)
    client: Dict[str, List[Any]] = defaultdict(list)
    for s in spans:
        if s["target_service"]:
            client[s["target_service"]].append(s)
        else:
            server[s["service"]].append(s)
    out: Dict[str, List[Any]] = {}
    for svc in set(server) | set(client):
        out[svc] = server[svc] if server.get(svc) else client.get(svc, [])
    return out


def _all_services(extra: Iterable[str] = ()) -> List[str]:
    seen = list(SERVICES)
    for s in extra:
        if s and s not in seen:
            seen.append(s)
    return seen


def classify(st: Dict[str, Any]) -> None:
    """Fill `health` and `status_label` on a stats dict (in place)."""
    er = st["error_rate"]
    n = st["request_count"]
    util = st.get("utilization")
    enough = n >= settings.min_requests
    has_data = n > 0 or util is not None or st["error_logs"] > 0 or st.get("reported_error_rate") is not None
    health, label = "healthy", "Healthy"
    if not has_data:
        health, label = "unknown", "No data"
    if util is not None and util >= settings.pool_utilization_threshold:
        health, label = "degraded", "Saturated"
    if enough and er > settings.error_rate_threshold:
        health, label = "degraded", "Elevated errors"
    if enough and st["avg_latency_ms"] > settings.latency_threshold_ms and health == "healthy":
        health, label = "degraded", "High latency"
    if st["consecutive_failures"] >= settings.consecutive_failures_threshold and health == "healthy":
        health, label = "degraded", "Consecutive failures"
    if enough and er >= 0.5:
        health, label = "failing", "Failing"
    if util is not None and util >= 100 and (enough and er > settings.error_rate_threshold):
        health, label = "failing", "Saturated"
    st["health"] = health
    st["status_label"] = label


def service_stats(start: Optional[float] = None, end: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    storage = get_storage()
    end = end if end is not None else _now()
    start = start if start is not None else end - settings.detection_window_s
    spans = storage.span_rows(start, end)
    metrics = storage.metric_rows(start, end)
    logs = storage.log_rows(start, end)

    inbound = _inbound(spans)
    services = _all_services(list(inbound) + [m["service"] for m in metrics] + [l["service"] for l in logs])

    latest_metric: Dict[str, Dict[str, Any]] = defaultdict(dict)
    max_metric: Dict[str, Dict[str, float]] = defaultdict(dict)
    for m in metrics:
        latest_metric[m["service"]][m["name"]] = {"value": m["value"], "id": m["id"], "ts": m["ts_epoch"]}
        prev = max_metric[m["service"]].get(m["name"])
        max_metric[m["service"]][m["name"]] = m["value"] if prev is None else max(prev, m["value"])

    log_counts: Dict[str, Dict[str, int]] = defaultdict(lambda: {"ERROR": 0, "WARN": 0})
    for l in logs:
        lvl = "ERROR" if l["level"] in ("ERROR", "FATAL", "CRITICAL") else "WARN"
        log_counts[l["service"]][lvl] += 1

    out: Dict[str, Dict[str, Any]] = {}
    for svc in services:
        rows = inbound.get(svc, [])
        n = len(rows)
        errors = [r for r in rows if (r["status"] or "").upper() == "ERROR"]
        durations = [float(r["duration_ms"] or 0) for r in rows]
        consecutive = 0
        for r in reversed(rows):
            if (r["status"] or "").upper() == "ERROR":
                consecutive += 1
            else:
                break
        lm = latest_metric.get(svc, {})
        reported_er = lm.get("http_error_rate", {}).get("value")
        reported_lat = lm.get("request_latency_ms", {}).get("value")
        util_entry = None
        for name in UTILIZATION_METRICS:
            if name in lm:
                util_entry = lm[name]
        st: Dict[str, Any] = {
            "service": svc,
            "display_name": DISPLAY_NAMES.get(svc, svc),
            "request_count": n,
            "error_count": len(errors),
            "error_rate": (len(errors) / n) if n else (reported_er / 100.0 if reported_er is not None else 0.0),
            "avg_latency_ms": (sum(durations) / n) if n else (reported_lat or 0.0),
            "p95_latency_ms": _p95(durations) if n else (reported_lat or 0.0),
            "consecutive_failures": consecutive,
            "error_logs": log_counts[svc]["ERROR"],
            "warn_logs": log_counts[svc]["WARN"],
            "utilization": util_entry["value"] if util_entry else None,
            "utilization_max": max_metric.get(svc, {}).get("pool_utilization"),
            "reported_error_rate": reported_er,
            "metrics": {k: v["value"] for k, v in lm.items()},
            "source": "spans" if n else ("metrics" if lm else "none"),
            "sample_error_span_ids": [r["id"] for r in errors[-3:]],
            "latest_metric_ids": {k: v["id"] for k, v in lm.items()},
        }
        if not n and reported_er is not None:
            st["request_count"] = int(lm.get("http_request_count", {}).get("value") or 0)
        classify(st)
        out[svc] = st
    return out


def overview(stats: Dict[str, Dict[str, Any]], entrypoints: List[str]) -> Dict[str, Any]:
    known = [s for s in stats.values() if s["health"] != "unknown"]
    entry = [stats[e] for e in entrypoints if e in stats]
    total = sum(e["request_count"] for e in entry)
    errs = sum(e["error_count"] for e in entry)
    lat = (sum(e["avg_latency_ms"] * e["request_count"] for e in entry) / total) if total else 0.0
    return {
        "healthy_services": sum(1 for s in known if s["health"] == "healthy"),
        "degraded_services": sum(1 for s in known if s["health"] == "degraded"),
        "failing_services": sum(1 for s in known if s["health"] == "failing"),
        "unknown_services": sum(1 for s in stats.values() if s["health"] == "unknown"),
        "request_error_rate": (errs / total) if total else 0.0,
        "avg_latency_ms": lat,
        "requests_in_window": total,
    }


def timeseries(window_s: float = 300, bucket_s: float = 5, end: Optional[float] = None) -> Dict[str, Any]:
    storage = get_storage()
    end = end if end is not None else _now()
    start = end - window_s
    bucket_s = max(1.0, bucket_s)
    nb = int(math.ceil(window_s / bucket_s))
    base = math.floor(start / bucket_s) * bucket_s
    spans = storage.span_rows(base, end)
    metrics = storage.metric_rows(base, end, name="pool_utilization")

    buckets: List[Dict[str, Any]] = []
    for i in range(nb + 1):
        t = base + i * bucket_s
        buckets.append({"ts": t, "time": to_iso(t), "latency": {}, "error_rate": {}, "requests": {}, "pool_utilization": None})

    def idx(ts: float) -> int:
        return min(len(buckets) - 1, max(0, int((ts - base) // bucket_s)))

    per: Dict[int, Dict[str, List[Any]]] = defaultdict(lambda: defaultdict(list))
    for s in spans:
        per[idx(s["ts_epoch"])]["__all__"].append(s)
    for i, groups in per.items():
        inbound = _inbound(groups["__all__"])
        for svc, rows in inbound.items():
            n = len(rows)
            if not n:
                continue
            buckets[i]["requests"][svc] = n
            buckets[i]["latency"][svc] = round(sum(float(r["duration_ms"] or 0) for r in rows) / n, 1)
            buckets[i]["error_rate"][svc] = round(100.0 * sum(1 for r in rows if (r["status"] or "").upper() == "ERROR") / n, 1)

    util: Dict[int, List[float]] = defaultdict(list)
    for m in metrics:
        util[idx(m["ts_epoch"])].append(m["value"])
    last, last_ts = None, None
    for i, b in enumerate(buckets):
        if util.get(i):
            last, last_ts = round(max(util[i]), 1), b["ts"]
            b["pool_utilization"] = last
        elif last is not None and b["ts"] <= end and b["ts"] - last_ts <= 15:
            b["pool_utilization"] = last  # carry forward between metric emissions
    return {"start": to_iso(base), "end": to_iso(end), "bucket_seconds": bucket_s, "points": buckets}
