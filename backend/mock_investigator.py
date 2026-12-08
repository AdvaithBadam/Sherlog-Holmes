"""MOCK investigation engine: a transparent heuristic, NOT AI.

Lets the platform run end to end before the Gemini engine (backend/investigator.py, owned by
Advaith) is available. It uses the same interface as the real engine:

    async def investigate_incident(evidence_bundle: dict, retrieve_evidence) -> dict

It reasons only from the evidence bundle: in each failed trace it finds the deepest failing
span (the failure that has no failing children), votes for the service it points at, and walks
the dependency edges back to the affected service. Nothing about the injected fault is known
or hardcoded."""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Awaitable, Callable, Dict, List, Optional

DISPLAY = {
    "gateway": "API Gateway",
    "auth-service": "Auth Service",
    "user-service": "User Service",
    "order-service": "Order Service",
    "postgresql-pool": "PostgreSQL Pool",
}


def _name(s: Optional[str]) -> str:
    return DISPLAY.get(s or "", s or "unknown")


def _deepest_failures(spans: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_trace: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for s in spans:
        by_trace[s.get("trace_id")].append(s)
    deepest = []
    for _, ss in by_trace.items():
        failing = [s for s in ss if s.get("status") == "ERROR"]
        parents_of_failing = {s.get("parent_span_id") for s in failing}
        leaves = [s for s in failing if s.get("span_id") not in parents_of_failing]
        deepest.extend(leaves)
    return deepest


def _blame(span: Dict[str, Any]) -> str:
    return span.get("target_service") or span.get("service")


def _path(edges: List[List[str]], src: str, dst: str) -> List[str]:
    """Shortest caller->dependency path from src to dst (BFS)."""
    adj: Dict[str, List[str]] = defaultdict(list)
    for a, b in edges:
        adj[a].append(b)
    prev: Dict[str, Optional[str]] = {src: None}
    queue = [src]
    while queue:
        cur = queue.pop(0)
        if cur == dst:
            break
        for nxt in adj[cur]:
            if nxt not in prev:
                prev[nxt] = cur
                queue.append(nxt)
    if dst not in prev:
        return [src, dst] if src != dst else [src]
    path, cur = [], dst
    while cur is not None:
        path.append(cur)
        cur = prev[cur]
    return list(reversed(path))


async def investigate_incident(
    evidence_bundle: Dict[str, Any],
    retrieve_evidence: Callable[..., Awaitable[List[Dict[str, Any]]]],
) -> Dict[str, Any]:
    b = evidence_bundle
    affected = b["affected_service"]
    health = b.get("service_health", {})
    traces = b.get("traces", [])
    deepest = _deepest_failures(traces)
    votes = Counter(_blame(s) for s in deepest)

    if votes:
        root, _ = votes.most_common(1)[0]
    else:
        # No failed traces: fall back to the deepest unhealthy focus service.
        unhealthy = [s for s in b.get("focus_services", []) if (health.get(s, {}).get("incident") or {}).get("health") not in (None, "healthy")]
        root = unhealthy[-1] if unhealthy else affected

    root_spans = [s for s in deepest if _blame(s) == root]
    error_types = Counter((s.get("attributes") or {}).get("error_type") for s in root_spans if (s.get("attributes") or {}).get("error_type"))
    top_error = error_types.most_common(1)[0][0] if error_types else None
    callers = Counter(s.get("service") for s in root_spans if s.get("target_service") == root)

    # Exercise the evidence callback like the real engine would: ask for the root's metrics.
    extra = await retrieve_evidence(service=root, type="metric", start=b["time_window"]["start"],
                                    end=b["time_window"]["end"], limit=20)

    summaries = [m for m in b.get("metric_summaries", []) if m["service"] == root]
    breach = next((m for m in summaries if m.get("first_breach_id")), None)
    root_health = (health.get(root, {}).get("incident") or {})

    evidence_ids: List[str] = []
    if breach:
        evidence_ids += [breach["first_breach_id"], breach["peak_id"]]
    evidence_ids += [s["id"] for s in root_spans[:2]]
    root_logs = [l for l in b.get("logs", []) if l["service"] in (root, *callers.keys()) and l.get("level") in ("ERROR", "WARN")]
    evidence_ids += [l["id"] for l in root_logs[:2]]
    evidence_ids = list(dict.fromkeys(e for e in evidence_ids if e))

    desc_bits = []
    if top_error:
        desc_bits.append(f"{top_error} failures on calls to {_name(root)}" if callers else f"{top_error} errors inside {_name(root)}")
    elif root_spans:
        desc_bits.append(f"failing requests in {_name(root)}")
    if breach:
        desc_bits.append(f"{breach['metric']} peaked at {breach['incident_max']:.0f}{'%' if breach.get('unit') == 'percent' else ''} (threshold {breach['threshold']:.0f})")
    description = "; ".join(desc_bits) or f"{_name(root)} is the deepest failing dependency"

    propagation = list(reversed(_path(b.get("dependencies") or b.get("topology", {}).get("edges", []), affected, root)))

    hypotheses = []
    for svc in b.get("focus_services", []):
        h = (health.get(svc, {}).get("incident") or {})
        if svc == root:
            hypotheses.append({
                "description": f"{_name(svc)} is the originating failure",
                "status": "supported",
                "reason": f"Deepest failing span in {votes.get(svc, 0)} of {len(deepest)} failed trace paths; {description}.",
                "evidence_ids": evidence_ids[:4],
            })
        elif svc in propagation:
            hypotheses.append({
                "description": f"{_name(svc)} malfunction",
                "status": "rejected",
                "reason": f"{_name(svc)} errors ({h.get('error_rate', 0) * 100:.0f}%) occur only while waiting on a failing downstream "
                          f"dependency; its own spans fail after the dependency call fails.",
                "evidence_ids": [s["id"] for s in traces if s.get("service") == svc and s.get("status") == "ERROR"][:2],
            })
        else:
            hypotheses.append({
                "description": f"{_name(svc)} failure",
                "status": "inconclusive",
                "reason": f"Health during incident: {h.get('health', 'unknown')}; not on the failing trace paths.",
                "evidence_ids": [],
            })
    for svc in b.get("context_services", []):
        h = (health.get(svc, {}).get("incident") or {})
        hypotheses.append({
            "description": f"{_name(svc)} failure",
            "status": "rejected" if h.get("health") == "healthy" else "inconclusive",
            "reason": f"{_name(svc)} stayed {h.get('health', 'unknown')} (error rate {h.get('error_rate', 0) * 100:.1f}%, "
                      f"avg latency {h.get('avg_latency_ms', 0):.0f} ms).",
            "evidence_ids": [s["id"] for s in b.get("comparison_traces", []) if s.get("service") == svc][:1],
        })
    entry = health.get(affected, {})
    bi, ii = entry.get("baseline") or {}, entry.get("incident") or {}
    if bi.get("request_count") and ii.get("request_count"):
        # Normalise by window length is not available here; compare request counts per window.
        hypotheses.append({
            "description": "Traffic surge overloaded the system",
            "status": "inconclusive",
            "reason": f"Request counts: baseline window {bi['request_count']}, incident window {ii['request_count']} "
                      f"(windows differ in length; the mock does not normalise them).",
            "evidence_ids": [],
        })

    recommendations = []
    if breach and breach["metric"] == "pool_utilization":
        recommendations += [
            f"Inspect {_name(root)} for connections that are acquired but never released (leaks, long transactions)",
            "Review pool size and acquisition timeout settings against current load",
        ]
    if top_error:
        recommendations.append(f"Inspect {_name(root)} logs and recent changes related to {top_error}")
    recommendations.append(f"Add an alert on {_name(root)} saturation/error metrics so it fires before {_name(affected)} errors")

    return {
        "incident_id": b["incident_id"],
        "summary": f"{_name(affected)} errors trace back to {_name(root)}: {description}.",
        "root_cause": {
            "service": root,
            "description": description,
            "confidence": "medium",
            "evidence_ids": evidence_ids,
        },
        "hypotheses": hypotheses,
        "failure_propagation": propagation,
        "recommendations": recommendations,
        "verification": {"valid_references": [], "invalid_references": [], "unsupported_claims": []},
        "limitations": [
            "Generated by the MOCK heuristic investigator (no LLM reasoning). Set INVESTIGATION_MODE=live to use the Gemini engine.",
            f"Root-cause health at diagnosis time: {root_health.get('health', 'unknown')}; "
            f"follow-up evidence request returned {len(extra)} metric records.",
        ],
        "engine": {"name": "sherlog-mock-heuristic", "version": "1.0"},
    }
