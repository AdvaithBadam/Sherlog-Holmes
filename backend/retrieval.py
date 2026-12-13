"""Graph-guided evidence retrieval.

Instead of sending every telemetry record to the AI, we start from the incident's affected
service, follow failed traces and the dependency graph, restrict to the incident window
(plus a short pre-incident baseline), deduplicate and redact. Healthy neighbouring services
are kept as compact context so competing hypotheses can be ruled out."""
from __future__ import annotations

import json
from collections import OrderedDict, defaultdict
from typing import Any, Dict, Iterable, List, Optional, Set

import graph as graph_mod
from config import settings
from redaction import redact
from stats import service_stats
from storage import get_storage
from timeline import METRIC_THRESHOLDS, build_timeline, template
from timeutil import now as _now
from timeutil import to_epoch, to_iso

BUNDLE_VERSION = "1.0"
MAX_FAILED_TRACES = 6
MAX_LOG_GROUPS = 25
MAX_CONTEXT_LOG_GROUPS = 6


def clean(record: Dict[str, Any]) -> Dict[str, Any]:
    """Public evidence form: redacted, without internal fields."""
    out = {k: v for k, v in record.items() if k not in ("ts_epoch",)}
    identifiers = {'id', 'trace_id', 'span_id', 'parent_span_id', 'duplicate_ids', 'evidence_ids', 'evidence_id'}
    return {k: v if k in identifiers else redact({k: v})[k] for k, v in out.items()}


def _types(t: Any) -> Optional[List[str]]:
    if t is None or t == "":
        return None
    items = [t] if isinstance(t, str) else list(t)
    norm = []
    for x in items:
        for y in str(x).split(","):
            y = y.strip().lower().rstrip("s") if y.strip().lower() in ("logs", "metrics", "traces") else y.strip().lower()
            if y in ("log", "metric", "trace"):
                norm.append(y)
    return norm or None


def retrieve_evidence(
    service: Any = None,
    type: Any = None,  # noqa: A002 - matches the documented filter name
    start: Any = None,
    end: Any = None,
    trace_id: Optional[str] = None,
    metric_name: Optional[str] = None,
    level: Optional[str] = None,
    status: Optional[str] = None,
    contains: Optional[str] = None,
    limit: int = 50,
    **_ignored: Any,
) -> List[Dict[str, Any]]:
    """Reusable evidence query used by the bundle builder and by the AI engine.

    service: name or list of names (matches the emitting service *or* a span's target_service)
    type: "log" | "metric" | "trace" (or list)
    start/end: ISO-8601 or epoch seconds
    """
    limit = max(1, min(int(limit or 50), settings.max_evidence_per_request))
    svc = service
    if isinstance(svc, str):
        svc = [s.strip() for s in svc.split(",") if s.strip()]
    from collector import normalize_service  # local import to avoid a cycle at import time

    svc = [normalize_service(s) for s in svc] if svc else None
    records = get_storage().query_telemetry(
        service_or_target=svc,
        types=_types(type),
        start=to_epoch(start),
        end=to_epoch(end),
        trace_id=trace_id,
        name=metric_name,
        level=level,
        status=status,
        contains=contains,
        limit=limit,
        newest_first=trace_id is None,
    )
    records.sort(key=lambda r: r["ts_epoch"])
    return [clean(r) for r in records]


# --------------------------------------------------------------------------- bundle helpers
def _incident_window(incident: Dict[str, Any]) -> Dict[str, float]:
    tw = incident.get("time_window_epoch") or {}
    start = tw.get("start") or to_epoch((incident.get("time_window") or {}).get("start")) or _now() - 60
    end = max(tw.get("end") or 0, incident.get("last_signal_epoch") or 0) + 5
    return {"start": start, "end": end, "baseline_start": start - settings.baseline_s}


def _pick_failed_traces(spans: List[Dict[str, Any]], limit: int) -> List[str]:
    """Pick diverse failed traces: one per distinct failure signature, newest first."""
    by_trace: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for s in spans:
        if s.get("trace_id"):
            by_trace[s["trace_id"]].append(s)
    signatures: "OrderedDict[str, List[str]]" = OrderedDict()
    for tid, ss in sorted(by_trace.items(), key=lambda kv: -max(x["ts_epoch"] for x in kv[1])):
        sig = "|".join(sorted({f"{x['service']}:{x.get('operation')}:{x.get('target_service')}" for x in ss}))
        signatures.setdefault(sig, []).append(tid)
    chosen: List[str] = []
    while len(chosen) < limit and any(signatures.values()):
        for sig in list(signatures):
            if signatures[sig] and len(chosen) < limit:
                chosen.append(signatures[sig].pop(0))
    return chosen


def _log_groups(logs: Iterable[Dict[str, Any]], max_groups: int, trace_ids=()) -> List[Dict[str, Any]]:
    groups: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
    for l in logs:
        key = (l["service"], l.get("level"), template(l.get("message", "")))
        g = groups.get(key)
        if g is None:
            rec = clean(l)
            rec.update(occurrences=1, first_seen=l["timestamp"], last_seen=l["timestamp"], duplicate_ids=[])
            groups[key] = rec
        else:
            g["occurrences"] += 1
            g["last_seen"] = l["timestamp"]
            # Prefer a representative whose corresponding spans are in the bundle.
            if l.get("trace_id") in trace_ids and g.get("trace_id") not in trace_ids:
                old_id = g["id"]
                g.update(clean(l))
                g["duplicate_ids"] = ([old_id] + g["duplicate_ids"])[:3]
                continue
            if len(g["duplicate_ids"]) < 3:
                g["duplicate_ids"].append(l["id"])
    ordered = sorted(groups.values(), key=lambda g: (-(g["level"] in ("ERROR", "FATAL", "CRITICAL")), -g["occurrences"]))
    return sorted(ordered[:max_groups], key=lambda g: g["first_seen"])


def _metric_evidence(metrics: List[Dict[str, Any]], incident_start: float, full: bool):
    series: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
    for m in metrics:
        series[(m["service"], m["name"])].append(m)
    summaries, raw = [], OrderedDict()  # type: List[Dict[str, Any]], OrderedDict
    for (svc, name), pts in sorted(series.items()):
        base = [p for p in pts if p["ts_epoch"] < incident_start]
        inc = [p for p in pts if p["ts_epoch"] >= incident_start]
        threshold = METRIC_THRESHOLDS[name]() if name in METRIC_THRESHOLDS else None
        peak = max(inc or pts, key=lambda p: p["value"])
        first_breach = None
        if threshold is not None:
            first_breach = next((p for p in pts if p["value"] > threshold), None)
        summary = {
            "service": svc,
            "metric": name,
            "unit": pts[-1].get("unit"),
            "baseline_mean": round(sum(p["value"] for p in base) / len(base), 2) if base else None,
            "incident_mean": round(sum(p["value"] for p in inc) / len(inc), 2) if inc else None,
            "incident_max": round(max(p["value"] for p in inc), 2) if inc else None,
            "last_value": pts[-1]["value"],
            "threshold": threshold,
            "first_breach_at": first_breach["timestamp"] if first_breach else None,
            "first_breach_id": first_breach["id"] if first_breach else None,
            "peak_id": peak["id"],
            "samples": len(pts),
        }
        summaries.append(summary)
        picks = [pts[-1]]
        if full:
            picks = ([base[-1]] if base else []) + ([first_breach] if first_breach else []) + [peak, pts[-1]]
        for p in picks:
            raw.setdefault(p["id"], clean(p))
    return summaries, list(raw.values())


def _span_summaries(spans: List[Dict[str, Any]], incident_start: float, services: Set[str]) -> List[Dict[str, Any]]:
    agg: Dict[tuple, Dict[str, Any]] = {}
    for s in spans:
        if s["service"] not in services and s.get("target_service") not in services:
            continue
        key = (s["service"], s.get("operation"), s.get("target_service"))
        a = agg.setdefault(key, {"service": key[0], "operation": key[1], "target_service": key[2],
                                 "baseline": [0, 0, 0.0], "incident": [0, 0, 0.0], "sample_error_id": None})
        bucket = a["incident"] if s["ts_epoch"] >= incident_start else a["baseline"]
        bucket[0] += 1
        bucket[2] += float(s.get("duration_ms") or 0)
        if s.get("status") == "ERROR":
            bucket[1] += 1
            if s["ts_epoch"] >= incident_start and a["sample_error_id"] is None:
                a["sample_error_id"] = s["id"]
    out = []
    for a in agg.values():
        b, i = a.pop("baseline"), a.pop("incident")
        a["baseline"] = {"count": b[0], "errors": b[1], "avg_ms": round(b[2] / b[0], 1) if b[0] else None}
        a["incident"] = {"count": i[0], "errors": i[1], "avg_ms": round(i[2] / i[0], 1) if i[0] else None,
                         "error_rate": round(i[1] / i[0], 3) if i[0] else None}
        out.append(a)
    return sorted(out, key=lambda a: (-(a["incident"]["errors"] or 0), a["service"]))


def _health_snapshot(st: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "health": st["health"],
        "status_label": st["status_label"],
        "request_count": st["request_count"],
        "error_rate": round(st["error_rate"], 4),
        "avg_latency_ms": round(st["avg_latency_ms"], 1),
        "p95_latency_ms": round(st["p95_latency_ms"], 1),
        "error_logs": st["error_logs"],
        "utilization": st.get("utilization"),
    }


# --------------------------------------------------------------------------- bundle
def build_evidence_bundle(incident: Dict[str, Any]) -> Dict[str, Any]:
    storage = get_storage()
    g = graph_mod.build_graph(use_cache=False)
    w = _incident_window(incident)
    start, end, bstart = w["start"], w["end"], w["baseline_start"]
    affected = incident["affected_service"]

    # 1-2. Failed traces touching the affected service.
    failed_spans = storage.query_telemetry(
        types="trace", status="ERROR", service_or_target=[affected], start=start, end=end, limit=5000
    )
    trace_ids = _pick_failed_traces(failed_spans, MAX_FAILED_TRACES)
    trace_spans: List[Dict[str, Any]] = []
    trace_services: Set[str] = set()
    for tid in trace_ids:
        for s in storage.query_telemetry(trace_id=tid, types="trace", limit=200):
            trace_spans.append(s)
            trace_services.update(x for x in (s["service"], s.get("target_service")) if x)

    # 3. Focus vs context services from the graph.
    alerting = set(incident.get("affected_services") or [])
    focus = {affected} | trace_services | alerting
    neighbourhood = set(graph_mod.downstream(affected, g)) | set(graph_mod.upstream(affected, g))
    for f in list(focus):
        if f in g:
            neighbourhood |= set(g.successors(f)) | set(g.predecessors(f))
    context = neighbourhood - focus
    focus_list = graph_mod.ordered(focus, g)
    context_list = graph_mod.ordered(context, g)
    relevant = focus | context

    # 4. Logs.
    focus_logs = storage.query_telemetry(service=focus_list, types="log", level="ERROR,WARN,FATAL,CRITICAL",
                                         start=start, end=end, limit=5000)
    log_groups = _log_groups(focus_logs, MAX_LOG_GROUPS, trace_ids)
    if context_list:
        ctx_logs = storage.query_telemetry(service=context_list, types="log", level="ERROR,WARN,FATAL,CRITICAL",
                                           start=start, end=end, limit=500)
        log_groups += _log_groups(ctx_logs, MAX_CONTEXT_LOG_GROUPS)

    # 5. Metrics (baseline + incident), full detail for focus, compact for context.
    focus_metrics = storage.query_telemetry(service=focus_list, types="metric", start=bstart, end=end, limit=20000)
    ctx_metrics = storage.query_telemetry(service=context_list, types="metric", start=bstart, end=end, limit=20000) if context_list else []
    m_sum_f, m_raw_f = _metric_evidence(focus_metrics, start, full=True)
    m_sum_c, m_raw_c = _metric_evidence(ctx_metrics, start, full=False)

    # 6. Comparison traces: one successful trace per context service + one healthy baseline trace via the affected service.
    ok_traces: List[str] = []
    for svc in context_list:
        rows = storage.query_telemetry(service=[svc], types="trace", status="OK", start=start, end=end, limit=1, newest_first=True)
        if rows and rows[0].get("trace_id") and rows[0]["trace_id"] not in trace_ids:
            ok_traces.append(rows[0]["trace_id"])
    base_ok = storage.query_telemetry(service_or_target=[affected], types="trace", status="OK", start=bstart, end=start,
                                      limit=1, newest_first=True)
    if base_ok and base_ok[0].get("trace_id"):
        ok_traces.append(base_ok[0]["trace_id"])
    comparison_spans: List[Dict[str, Any]] = []
    for tid in dict.fromkeys(ok_traces):
        comparison_spans.extend(storage.query_telemetry(trace_id=tid, types="trace", limit=200))

    # 7. Health snapshot (baseline vs incident) and span aggregates.
    inc_stats = service_stats(start, end)
    base_stats = service_stats(bstart, start)
    health = {
        svc: {
            "role": "focus" if svc in focus else "context",
            "incident": _health_snapshot(inc_stats[svc]) if svc in inc_stats else None,
            "baseline": _health_snapshot(base_stats[svc]) if svc in base_stats else None,
        }
        for svc in graph_mod.ordered(relevant, g)
    }
    all_window_spans = storage.query_telemetry(service_or_target=list(relevant), types="trace", start=bstart, end=end, limit=50000)
    span_summaries = _span_summaries(all_window_spans, start, relevant)

    # 8. Timeline.
    timeline = build_timeline(bstart, end, incident=incident)

    traces_out = [clean(s) for s in sorted(trace_spans, key=lambda s: (s["trace_id"], s["ts_epoch"]))]
    comparison_out = [clean(s) for s in sorted(comparison_spans, key=lambda s: (s["trace_id"], s["ts_epoch"]))]
    metrics_out = m_raw_f + m_raw_c

    # 9. Retrieval statistics (supports the token-reduction claim).
    window_counts = storage.count_telemetry(bstart, end)
    included_ids = {r["id"] for r in log_groups} | {r["id"] for r in metrics_out} | {s["id"] for s in traces_out} | {s["id"] for s in comparison_out}
    bundle: Dict[str, Any] = {
        "bundle_version": BUNDLE_VERSION,
        "generated_at": to_iso(_now()),
        "incident_id": incident["id"],
        "affected_service": affected,
        "alert": incident.get("alert"),
        "severity": incident.get("severity"),
        "detected_at": incident.get("detected_at"),
        "time_window": {"start": to_iso(start), "end": to_iso(end)},
        "baseline_window": {"start": to_iso(bstart), "end": to_iso(start)},
        "signals": [
            {k: s.get(k) for k in ("service", "rule", "description", "first_seen", "last_seen", "peak_value", "threshold", "evidence_ids")}
            for s in incident.get("signals", [])
        ],
        "topology": {"services": list(g.nodes()), "edges": [[a, b] for a, b in g.edges()]},
        "dependencies": graph_mod.subgraph_edges(relevant, g),
        "focus_services": focus_list,
        "context_services": context_list,
        "service_health": health,
        "logs": log_groups,
        "metrics": metrics_out,
        "metric_summaries": m_sum_f + m_sum_c,
        "traces": traces_out,
        "comparison_traces": comparison_out,
        "span_summaries": span_summaries,
        "timeline": [{k: v for k, v in e.items() if k != "ts"} for e in timeline],
        "notes": [
            "Every telemetry record has a unique `id`; cite these ids as evidence_ids.",
            "Logs are deduplicated by message template: `occurrences`, `first_seen`, `last_seen`, `duplicate_ids`.",
            "`service_health` compares the incident window with the pre-incident baseline window.",
            "context services are healthy-neighbour evidence for ruling out competing hypotheses.",
            "Sensitive values are redacted. Call retrieve_evidence(...) for more records.",
        ],
    }
    raw_bytes_est = 0
    sample = metrics_out[:5] + traces_out[:5] + log_groups[:5]
    if sample:
        raw_bytes_est = int(window_counts["total"] * (sum(len(json.dumps(s)) for s in sample) / len(sample)))
    bundle_bytes = len(json.dumps(bundle))
    bundle["retrieval_stats"] = {
        "records_in_window": window_counts["total"],
        "records_in_window_by_type": {k: v for k, v in window_counts.items() if k != "total"},
        "records_included": len(included_ids),
        "record_reduction_pct": round(100 * (1 - len(included_ids) / window_counts["total"]), 1) if window_counts["total"] else 0.0,
        "approx_bundle_tokens": bundle_bytes // 4,
        "approx_raw_window_tokens": raw_bytes_est // 4,
        "token_reduction_pct": round(100 * (1 - bundle_bytes / raw_bytes_est), 1) if raw_bytes_est > bundle_bytes else 0.0,
    }
    return bundle


def all_evidence_ids(bundle: Dict[str, Any]) -> Set[str]:
    ids: Set[str] = set()
    for key in ("logs", "metrics", "traces", "comparison_traces"):
        for r in bundle.get(key, []):
            if r.get("id"):
                ids.add(r["id"])
            for d in r.get("duplicate_ids", []) or []:
                ids.add(d)
    return ids
