"""Directed service dependency graph (caller -> dependency), built with NetworkX.

The predefined topology is merged with edges observed in distributed traces
(`target_service` on client spans, and parent/child spans that cross service boundaries)."""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Set

import networkx as nx

from config import DISPLAY_NAMES, ENTRYPOINTS, SERVICES, STATIC_EDGES
from storage import get_storage

_cache: Dict[str, Any] = {"graph": None, "at": 0.0}
_CACHE_SECONDS = 5.0


def build_graph(use_cache: bool = True) -> nx.DiGraph:
    if use_cache and _cache["graph"] is not None and time.time() - _cache["at"] < _CACHE_SECONDS:
        return _cache["graph"]
    g = nx.DiGraph()
    for s in SERVICES:
        g.add_node(s, label=DISPLAY_NAMES.get(s, s))
    for a, b in STATIC_EDGES:
        g.add_edge(a, b, source="static")
    try:
        observed = get_storage().observed_edges()
    except Exception:
        observed = []
    for a, b in observed:
        if not a or not b or a == b:
            continue
        if g.has_edge(a, b):
            g.edges[a, b]["source"] = "static+observed" if g.edges[a, b]["source"] == "static" else g.edges[a, b]["source"]
        else:
            for n in (a, b):
                if n not in g:
                    g.add_node(n, label=DISPLAY_NAMES.get(n, n))
            g.add_edge(a, b, source="observed")
    _cache.update(graph=g, at=time.time())
    return g


def invalidate() -> None:
    _cache.update(graph=None, at=0.0)


def upstream(service: str, g: Optional[nx.DiGraph] = None) -> List[str]:
    """Services that (transitively) call `service`."""
    g = g or build_graph()
    return sorted(nx.ancestors(g, service)) if service in g else []


def downstream(service: str, g: Optional[nx.DiGraph] = None) -> List[str]:
    """Services that `service` (transitively) depends on."""
    g = g or build_graph()
    return sorted(nx.descendants(g, service)) if service in g else []


def direct_dependencies(service: str, g: Optional[nx.DiGraph] = None) -> List[str]:
    g = g or build_graph()
    return sorted(g.successors(service)) if service in g else []


def paths(src: str, dst: str, g: Optional[nx.DiGraph] = None) -> List[List[str]]:
    g = g or build_graph()
    if src not in g or dst not in g:
        return []
    return [list(p) for p in nx.all_simple_paths(g, src, dst, cutoff=8)]


def depth(service: str, g: Optional[nx.DiGraph] = None) -> int:
    """Distance from the nearest entrypoint (0 = gateway). Unknown services sort last."""
    g = g or build_graph()
    best = 99
    for e in ENTRYPOINTS:
        if e in g and service in g:
            try:
                best = min(best, nx.shortest_path_length(g, e, service))
            except nx.NetworkXNoPath:
                pass
    return best


def services_for_trace(trace_id: str) -> List[str]:
    spans = get_storage().query_telemetry(trace_id=trace_id, types="trace", limit=500)
    seen: List[str] = []
    for s in spans:
        for svc in (s.get("service"), s.get("target_service")):
            if svc and svc not in seen:
                seen.append(svc)
    return seen


def subgraph_edges(services: Set[str], g: Optional[nx.DiGraph] = None) -> List[List[str]]:
    g = g or build_graph()
    return [[a, b] for a, b in g.edges() if a in services and b in services]


def ordered(services: Set[str], g: Optional[nx.DiGraph] = None) -> List[str]:
    """Stable, topology-based order (entrypoint first). Never encodes a root-cause guess."""
    g = g or build_graph()
    return sorted(services, key=lambda s: (depth(s, g), s))


def to_frontend(
    stats: Dict[str, Dict[str, Any]],
    incident: Optional[Dict[str, Any]] = None,
    report: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """React-Flow-friendly payload. Root-cause flags only come from a *completed* report."""
    g = build_graph()
    affected = set((incident or {}).get("affected_services") or [])
    root = None
    propagation: List[str] = []
    if report:
        root = ((report.get("root_cause") or {}).get("service")) or None
        propagation = [p for p in (report.get("failure_propagation") or []) if isinstance(p, str)]
    prop_edges = set()
    for a, b in zip(propagation, propagation[1:]):
        prop_edges.add((a, b))
        prop_edges.add((b, a))

    nodes = []
    for n in g.nodes():
        st = stats.get(n, {})
        nodes.append(
            {
                "id": n,
                "label": g.nodes[n].get("label", n),
                "health": st.get("health", "unknown"),
                "status_label": st.get("status_label", "No data"),
                "error_rate": st.get("error_rate", 0.0),
                "avg_latency_ms": st.get("avg_latency_ms", 0.0),
                "request_count": st.get("request_count", 0),
                "utilization": st.get("utilization"),
                "depth": depth(n, g),
                "affected": n in affected,
                "probable_root_cause": bool(root and n == root),
                "on_propagation_path": n in propagation,
            }
        )
    edges = []
    for a, b in g.edges():
        edges.append(
            {
                "id": f"{a}->{b}",
                "source": a,
                "target": b,
                "origin": g.edges[a, b].get("source", "static"),
                "target_health": stats.get(b, {}).get("health", "unknown"),
                "target_error_rate": stats.get(b, {}).get("error_rate", 0.0),
                "on_propagation_path": (a, b) in prop_edges,
            }
        )
    return {
        "nodes": nodes,
        "edges": edges,
        "root_cause": root,
        "failure_propagation": propagation,
        "incident_id": (incident or {}).get("id"),
    }
