"""Threshold-based incident detection over a rolling window of observed telemetry.

The detector only looks at stored telemetry. It has no knowledge of the demo fault controller.
Related signals are grouped into one open incident instead of one incident per failure."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

import graph as graph_mod
import incidents
from config import DISPLAY_NAMES, ENTRYPOINTS, settings
from stats import service_stats
from storage import get_storage
from timeutil import now as _now
from timeutil import to_iso

log = logging.getLogger("sherlog.detector")

SEVERITY_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def check_rules(stats: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return the list of threshold breaches (signals) in the current window."""
    signals: List[Dict[str, Any]] = []
    for svc, st in stats.items():
        name = DISPLAY_NAMES.get(svc, svc)
        n = st["request_count"]
        if n >= settings.min_requests and st["error_rate"] > settings.error_rate_threshold:
            signals.append({
                "service": svc, "rule": "error_rate", "value": round(st["error_rate"], 4),
                "threshold": settings.error_rate_threshold,
                "description": f"Elevated error rate on {name}: {_pct(st['error_rate'])} of {n} requests "
                               f"(threshold {_pct(settings.error_rate_threshold)})",
                "evidence_ids": st.get("sample_error_span_ids", []),
            })
        if n >= max(3, settings.min_requests // 2) and st["avg_latency_ms"] > settings.latency_threshold_ms:
            signals.append({
                "service": svc, "rule": "latency", "value": round(st["avg_latency_ms"], 1),
                "threshold": settings.latency_threshold_ms,
                "description": f"High latency on {name}: avg {st['avg_latency_ms']:.0f} ms "
                               f"(threshold {settings.latency_threshold_ms:.0f} ms)",
                "evidence_ids": st.get("sample_error_span_ids", [])[:1],
            })
        util = st.get("utilization")
        if util is not None and util > settings.pool_utilization_threshold:
            mid = st.get("latest_metric_ids", {}).get("pool_utilization")
            signals.append({
                "service": svc, "rule": "utilization", "value": round(util, 1),
                "threshold": settings.pool_utilization_threshold,
                "description": f"Resource saturation on {name}: utilization {util:.0f}% "
                               f"(threshold {settings.pool_utilization_threshold:.0f}%)",
                "evidence_ids": [mid] if mid else [],
            })
        if st["consecutive_failures"] >= settings.consecutive_failures_threshold:
            signals.append({
                "service": svc, "rule": "consecutive_failures", "value": st["consecutive_failures"],
                "threshold": settings.consecutive_failures_threshold,
                "description": f"{st['consecutive_failures']} consecutive failed requests to {name}",
                "evidence_ids": st.get("sample_error_span_ids", []),
            })
    return signals


def _severity(signals: List[Dict[str, Any]], stats: Dict[str, Dict[str, Any]]) -> str:
    entry_err = max((stats.get(e, {}).get("error_rate", 0.0) for e in ENTRYPOINTS), default=0.0)
    entry_alerting = any(s["service"] in ENTRYPOINTS for s in signals)
    any_failing = any(stats.get(s["service"], {}).get("health") == "failing" for s in signals)
    if entry_err >= 0.25 or (entry_alerting and any_failing):
        return "critical"
    if entry_alerting or any_failing:
        return "high"
    return "medium"


def _primary(signals: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The user-facing symptom: the alerting service closest to the entrypoint."""
    g = graph_mod.build_graph()
    rule_rank = {"error_rate": 0, "consecutive_failures": 1, "latency": 2, "utilization": 3}
    return sorted(signals, key=lambda s: (graph_mod.depth(s["service"], g), rule_rank.get(s["rule"], 9)))[0]


def _open_incident() -> Optional[Dict[str, Any]]:
    for inc in get_storage().list_incidents(limit=20):
        if inc.get("status") != "resolved":
            return inc
    return None


def evaluate(now: Optional[float] = None) -> Dict[str, Any]:
    """Run one detection cycle. Pure function of stored telemetry + `now` (testable)."""
    now = now if now is not None else _now()
    stats = service_stats(now - settings.detection_window_s, now)
    signals = check_rules(stats)
    result: Dict[str, Any] = {"signals": signals, "created": None, "updated": None, "resolved": None}

    with incidents.lock():
        open_inc = _open_incident()
        if signals:
            if open_inc and now - open_inc.get("last_signal_epoch", 0) <= settings.incident_merge_s:
                def merge(inc: Dict[str, Any]) -> None:
                    _merge_signals(inc, signals, now)
                    sev = _severity(signals, stats)
                    if SEVERITY_ORDER[sev] > SEVERITY_ORDER.get(inc.get("severity", "low"), 0):
                        inc["severity"] = sev
                    primary = _primary(signals)
                    g = graph_mod.build_graph()
                    if graph_mod.depth(primary["service"], g) < graph_mod.depth(inc["affected_service"], g):
                        inc["affected_service"] = primary["service"]
                        inc["alert"] = primary["description"]
                    inc["last_signal_epoch"] = now
                    inc["time_window"]["end"] = to_iso(now)
                    inc["time_window_epoch"]["end"] = now
                incidents.update_incident(open_inc["id"], merge)
                result["updated"] = open_inc["id"]
            else:
                inc = _new_incident(signals, stats, now)
                incidents.save(inc)
                result["created"] = inc["id"]
                log.warning("incident %s detected: %s", inc["id"], inc["alert"])
        elif open_inc and now - open_inc.get("last_signal_epoch", now) >= settings.resolve_after_s:
            def resolve(inc: Dict[str, Any]) -> None:
                inc["resolved_epoch"] = now
                inc["resolved_at"] = to_iso(now)
                inc["resolution"] = "auto: no threshold breaches for %.0fs" % settings.resolve_after_s
            incidents.update_incident(open_inc["id"], resolve)
            result["resolved"] = open_inc["id"]
            log.warning("incident %s resolved (recovered)", open_inc["id"])
    result["stats"] = stats
    return result


def _merge_signals(inc: Dict[str, Any], signals: List[Dict[str, Any]], now: float) -> None:
    existing = {(s["service"], s["rule"]): s for s in inc.get("signals", [])}
    for s in signals:
        key = (s["service"], s["rule"])
        if key in existing:
            e = existing[key]
            e["last_seen"] = to_iso(now)
            e["current_value"] = s["value"]
            e["peak_value"] = max(e.get("peak_value", s["value"]), s["value"])
            e["occurrences"] = e.get("occurrences", 1) + 1
            for eid in s.get("evidence_ids", []):
                if eid not in e["evidence_ids"] and len(e["evidence_ids"]) < 6:
                    e["evidence_ids"].append(eid)
        else:
            existing[key] = dict(s, first_seen=to_iso(now), last_seen=to_iso(now), current_value=s["value"],
                                 peak_value=s["value"], occurrences=1)
    inc["signals"] = sorted(existing.values(), key=lambda s: s["first_seen"])
    affected = list(inc.get("affected_services", []))
    for s in signals:
        if s["service"] not in affected:
            affected.append(s["service"])
    inc["affected_services"] = affected


def _new_incident(signals: List[Dict[str, Any]], stats: Dict[str, Dict[str, Any]], now: float) -> Dict[str, Any]:
    seq = get_storage().next_incident_seq()
    primary = _primary(signals)
    start = now - settings.detection_window_s
    inc: Dict[str, Any] = {
        "id": f"INC-{seq:03d}",
        "seq": seq,
        "status": "detected",
        "detected_at": to_iso(now),
        "detected_epoch": now,
        "affected_service": primary["service"],
        "affected_services": [],
        "alert": primary["description"],
        "severity": _severity(signals, stats),
        "time_window": {"start": to_iso(start), "end": to_iso(now)},
        "time_window_epoch": {"start": start, "end": now},
        "last_signal_epoch": now,
        "signals": [],
        "investigation_status": "not_started",
        "investigation_id": None,
        "resolved_at": None,
        "resolved_epoch": None,
        "status_history": [{"status": "detected", "at": to_iso(now)}],
    }
    _merge_signals(inc, signals, now)
    return inc


async def run_loop(stop_event: asyncio.Event) -> None:
    log.info("detector loop started (interval %.1fs)", settings.detector_interval_s)
    ticks = 0
    while not stop_event.is_set():
        try:
            await asyncio.to_thread(evaluate)
            ticks += 1
            if ticks % 30 == 0:
                await asyncio.to_thread(get_storage().prune)
                graph_mod.invalidate()
        except Exception:  # never let the loop die
            log.exception("detector cycle failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.detector_interval_s)
        except asyncio.TimeoutError:
            pass
