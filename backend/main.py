"""Sherlog Holmes core API.

Run from the backend/ directory:
    uvicorn main:app --reload --port 8000
Swagger docs: http://localhost:8000/docs"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import collector
import demo_proxy
import detector
import graph as graph_mod
import investigation_adapter
import replay as replay_mod
from config import DISPLAY_NAMES, ENTRYPOINTS, settings
from retrieval import build_evidence_bundle, clean, retrieve_evidence
from schemas import EvidenceQuery, IngestResult, ReplayRequest, ReviewRequest
from stats import overview, service_stats, timeseries
from storage import get_storage
from timeline import build_timeline
from timeutil import to_epoch, to_iso

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("sherlog")

_last_source_ingest: Dict[str, float] = {}
_stop: Optional[asyncio.Event] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_storage()
    investigation_adapter.manager.recover_interrupted()
    global _stop
    _stop = asyncio.Event()  # created inside the running loop (Python 3.9 binds events to a loop)
    task = None
    if settings.detector_enabled:
        task = asyncio.create_task(detector.run_loop(_stop))
    log.info("Sherlog Holmes backend ready (investigation mode: %s)", settings.investigation_mode)
    yield
    _stop.set()
    if task:
        await task


app = FastAPI(
    title="Sherlog Holmes API",
    description="From Symptoms to Source — telemetry ingestion, incident detection, dependency graph, "
    "graph-guided evidence retrieval and AI investigation orchestration.",
    version="1.0.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["*"],
    allow_headers=["*"],
)


# ----------------------------------------------------------------------------- helpers
def _data_source() -> Dict[str, Any]:
    now = time.time()
    rp = replay_mod.manager
    if rp.is_running() or (rp.last_active_epoch and now - rp.last_active_epoch < 15):
        mode = "replay"
    else:
        recent = {k: v for k, v in _last_source_ingest.items() if now - v < 15}
        mode = max(recent, key=recent.get) if recent else "idle"
    return {"mode": mode, "replay": rp.status()}


def _monitoring() -> Dict[str, Any]:
    st = get_storage()
    now = time.time()
    age = (now - st.last_ingest_epoch) if st.last_ingest_epoch else None
    if age is None:
        status = "no_data"
    elif age <= 10:
        status = "receiving"
    else:
        status = "stale"
    return {
        "status": status,
        "last_ingest_age_s": round(age, 1) if age is not None else None,
        "last_record_at": to_iso(st.last_record_epoch),
        "detector_enabled": settings.detector_enabled,
        "window_seconds": settings.detection_window_s,
    }


def _has_telemetry(inc: Dict[str, Any]) -> bool:
    window = inc["time_window_epoch"]
    return bool(get_storage().query_telemetry(
        start=window["start"], end=max(window["end"], inc["last_signal_epoch"]) + 5,
        service_or_target=inc.get("affected_services") or [inc["affected_service"]], limit=1,
    ))


def _incident_summary(inc: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "status", "severity", "detected_at", "affected_service", "affected_services", "alert",
            "investigation_status", "investigation_id", "investigation_mode", "investigation_error", "probable_root_cause",
            "resolved_at", "time_window")
    out = {k: inc.get(k) for k in keys}
    out["signal_count"] = len(inc.get("signals", []))
    out["investigating"] = investigation_adapter.manager.is_running(inc["id"])
    out["telemetry_available"] = _has_telemetry(inc)
    if out["investigating"]:
        active = investigation_adapter.manager.active.get(inc["id"], {})
        out["stage"] = active.get("stage")
        out["elapsed_s"] = int(time.time() - active.get("started_epoch", time.time()))
    return out


def _latest_investigation(incident_id: str) -> Optional[Dict[str, Any]]:
    active = investigation_adapter.manager.active.get(incident_id)
    if active:
        return active
    return get_storage().latest_investigation(incident_id)


def _completed_report(incident_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not incident_id:
        return None
    inv = get_storage().completed_investigation(incident_id)
    if inv:
        return inv.get("report")
    return None


def _focus_incident(incident_id: Optional[str]) -> Optional[Dict[str, Any]]:
    st = get_storage()
    if incident_id:
        return st.get_incident(incident_id)
    for inc in st.list_incidents(limit=10):
        if inc.get("status") != "resolved":
            return inc
    return None


def _require_incident(incident_id: str) -> Dict[str, Any]:
    inc = get_storage().get_incident(incident_id)
    if inc is None:
        raise HTTPException(404, f"incident {incident_id} not found")
    return inc


def _ordered_services(stats: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    g = graph_mod.build_graph()
    return [stats[s] for s in graph_mod.ordered(set(stats), g)]


# ----------------------------------------------------------------------------- health
@app.get("/health", tags=["system"])
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "investigation_mode": settings.investigation_mode,
        "data_source": _data_source()["mode"],
        "monitoring": _monitoring(),
    }


# ----------------------------------------------------------------------------- telemetry
@app.post("/telemetry", response_model=IngestResult, tags=["telemetry"])
async def post_telemetry(request: Request, payload: Any = Body(...)) -> Dict[str, Any]:
    """Ingest one record, a list of records, or {"records": [...]}. Invalid records are reported
    individually in `rejected`; duplicates (same `id`) are ignored and counted."""
    source = (request.headers.get("x-sherlog-source") or "live").strip().lower()[:20]
    try:
        result = await asyncio.to_thread(collector.ingest, payload)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if result["accepted"] or result["duplicates"]:
        _last_source_ingest[source] = time.time()
    return result


@app.get("/telemetry", tags=["telemetry"])
def get_telemetry(
    service: Optional[str] = Query(None, description="comma-separated service ids"),
    type: Optional[str] = Query(None, description="log | metric | trace (comma-separated)"),
    trace_id: Optional[str] = None,
    start: Optional[str] = Query(None, description="ISO-8601 or epoch seconds"),
    end: Optional[str] = None,
    name: Optional[str] = Query(None, description="metric name or span operation"),
    level: Optional[str] = None,
    status: Optional[str] = None,
    contains: Optional[str] = None,
    limit: int = Query(200, ge=1, le=2000),
    offset: int = Query(0, ge=0),
    newest_first: bool = True,
) -> Dict[str, Any]:
    records = get_storage().query_telemetry(
        service=service, types=type, trace_id=trace_id, start=to_epoch(start), end=to_epoch(end), name=name,
        level=level, status=status, contains=contains, limit=limit, offset=offset, newest_first=newest_first,
    )
    return {"count": len(records), "records": [clean(r) for r in records]}


@app.get("/evidence/{record_id}", tags=["evidence"])
def get_evidence(record_id: str) -> Dict[str, Any]:
    rec = get_storage().get_telemetry(record_id)
    if rec is None:
        raise HTTPException(404, f"evidence {record_id} not found")
    return clean(rec)


@app.post("/evidence/query", tags=["evidence"])
async def evidence_query(q: EvidenceQuery) -> Dict[str, Any]:
    """Targeted evidence retrieval for the AI engine (HTTP integration mode). Pass `incident_id`
    to have the request logged on that incident's running investigation."""
    filters = q.model_dump(exclude={"incident_id"})
    budget = investigation_adapter.manager.budget_for(q.incident_id) if q.incident_id else None
    if budget:
        records = await budget.async_(filters)
    else:
        records = await asyncio.to_thread(lambda: retrieve_evidence(**filters))
    return {"count": len(records), "records": records}


# ----------------------------------------------------------------------------- services / graph / metrics
@app.get("/services", tags=["services"])
def get_services(window: float = Query(None, description="seconds; default = detection window")) -> Dict[str, Any]:
    w = window or settings.detection_window_s
    now = time.time()
    stats = service_stats(now - w, now)
    return {"window_seconds": w, "services": _ordered_services(stats)}


@app.get("/services/{service_id}", tags=["services"])
def get_service(service_id: str, window: float = Query(None)) -> Dict[str, Any]:
    svc = collector.normalize_service(service_id)
    w = window or settings.detection_window_s
    now = time.time()
    stats = service_stats(now - w, now)
    if svc not in stats:
        raise HTTPException(404, f"unknown service {service_id}")
    st = get_storage()
    g = graph_mod.build_graph()
    recent_logs = st.query_telemetry(service=[svc], types="log", limit=25, newest_first=True)
    failed = st.query_telemetry(service_or_target=[svc], types="trace", status="ERROR", limit=10, newest_first=True)
    recent = st.query_telemetry(service_or_target=[svc], types="trace", limit=10, newest_first=True)
    metrics = st.query_telemetry(service=[svc], types="metric", start=now - 120, limit=200, newest_first=True)
    latest_metrics: Dict[str, Any] = {}
    for m in metrics:
        latest_metrics.setdefault(m["name"], clean(m))
    incs = [_incident_summary(i) for i in st.list_incidents(limit=50) if svc in (i.get("affected_services") or [])
            or (i.get("probable_root_cause") or {}).get("service") == svc]
    return {
        "service": svc,
        "display_name": DISPLAY_NAMES.get(svc, svc),
        "stats": stats[svc],
        "upstream": graph_mod.upstream(svc, g),
        "downstream": graph_mod.downstream(svc, g),
        "recent_logs": [clean(r) for r in recent_logs],
        "failed_spans": [clean(r) for r in failed],
        "recent_spans": [clean(r) for r in recent],
        "latest_metrics": latest_metrics,
        "incidents": incs,
    }


@app.get("/graph", tags=["services"])
def get_graph(incident_id: Optional[str] = None) -> Dict[str, Any]:
    now = time.time()
    stats = service_stats(now - settings.detection_window_s, now)
    inc = _focus_incident(incident_id)
    return graph_mod.to_frontend(stats, inc, _completed_report(inc["id"]) if inc else None)


@app.get("/graph/paths", tags=["services"])
def get_paths(source: str, target: str) -> Dict[str, Any]:
    return {"paths": graph_mod.paths(collector.normalize_service(source), collector.normalize_service(target))}


@app.get("/metrics/timeseries", tags=["metrics"])
def get_timeseries(window: float = Query(300, ge=30, le=3600), bucket: float = Query(5, ge=1, le=60)) -> Dict[str, Any]:
    data = timeseries(window, bucket)
    start = time.time() - window
    markers = []
    for inc in get_storage().list_incidents(limit=20):
        if inc["detected_epoch"] >= start:
            markers.append({"incident_id": inc["id"], "ts": inc["detected_epoch"], "time": inc["detected_at"], "kind": "detected"})
        if inc.get("resolved_epoch") and inc["resolved_epoch"] >= start:
            markers.append({"incident_id": inc["id"], "ts": inc["resolved_epoch"], "time": inc["resolved_at"], "kind": "resolved"})
    data["incident_markers"] = markers
    data["thresholds"] = {
        "error_rate_percent": settings.error_rate_threshold * 100,
        "latency_ms": settings.latency_threshold_ms,
        "pool_utilization_percent": settings.pool_utilization_threshold,
    }
    return data


# ----------------------------------------------------------------------------- dashboard
@app.get("/dashboard", tags=["dashboard"])
def dashboard(incident_id: Optional[str] = None) -> Dict[str, Any]:
    """Everything the dashboard polls every ~2 s, in one call."""
    now = time.time()
    stats = service_stats(now - settings.detection_window_s, now)
    incs = get_storage().list_incidents(limit=30)
    focus = _focus_incident(incident_id)
    ov = overview(stats, ENTRYPOINTS)
    ov["active_incidents"] = sum(1 for i in incs if i.get("status") != "resolved")
    return {
        "generated_at": to_iso(now),
        "modes": {
            "investigation_mode": settings.investigation_mode,
            "data_source": _data_source(),
            "demo_control_configured": bool(settings.demo_control_url),
        },
        "monitoring": _monitoring(),
        "overview": ov,
        "services": _ordered_services(stats),
        "graph": graph_mod.to_frontend(stats, focus, _completed_report(focus["id"]) if focus else None),
        "incidents": [_incident_summary(i) for i in incs],
        "thresholds": {
            "error_rate": settings.error_rate_threshold,
            "latency_ms": settings.latency_threshold_ms,
            "pool_utilization": settings.pool_utilization_threshold,
            "consecutive_failures": settings.consecutive_failures_threshold,
            "window_seconds": settings.detection_window_s,
        },
    }


# ----------------------------------------------------------------------------- incidents
@app.get("/incidents", tags=["incidents"])
def list_incidents(status: Optional[str] = None, limit: int = Query(50, ge=1, le=500)) -> Dict[str, Any]:
    return {"incidents": [_incident_summary(i) for i in get_storage().list_incidents(limit=limit, status=status)]}


def _group_evidence(check: Optional[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    groups: Dict[str, List[Dict[str, Any]]] = {"logs": [], "metrics": [], "traces": [], "unverified": []}
    if not check:
        return groups
    for eid, status in check.get("status", {}).items():
        rec = check.get("records", {}).get(eid)
        if rec is None:
            groups["unverified"].append({"id": eid, "verification": status})
            continue
        item = dict(rec, verification=status)
        groups[{"log": "logs", "metric": "metrics", "trace": "traces"}[rec["type"]]].append(item)
    for k in ("logs", "metrics", "traces"):
        groups[k].sort(key=lambda r: r.get("timestamp") or "")
    return groups


@app.get("/incidents/{incident_id}", tags=["incidents"])
def get_incident(incident_id: str) -> Dict[str, Any]:
    inc = _require_incident(incident_id)
    inc.update(_incident_summary(inc))
    inv = _latest_investigation(incident_id)
    successful = get_storage().completed_investigation(incident_id)
    inv_out = _public_investigation(inv)
    successful_out = _public_investigation(successful)
    tw = inc.get("time_window_epoch") or {}
    start = (tw.get("start") or inc["detected_epoch"]) - settings.baseline_s
    end = max(tw.get("end") or 0, inc.get("last_signal_epoch") or 0) + 5
    timeline = build_timeline(start, end, incident=inc, investigation=successful or inv)
    return {
        "incident": inc,
        "investigating": investigation_adapter.manager.is_running(incident_id),
        "investigation": inv_out,
        "successful_investigation": successful_out,
        "timeline": [{k: v for k, v in e.items() if k != "ts"} for e in timeline],
        "reviews": get_storage().list_reviews(incident_id),
    }


def _public_investigation(inv):
    inv_out = None
    if inv:
        inv_out = {k: v for k, v in inv.items() if k not in ("bundle",)}
        check = inv_out.get("evidence_check")
        inv_out["evidence"] = _group_evidence(check)
        if check:
            inv_out["evidence_check"] = {k: v for k, v in check.items() if k != "records"}
    return inv_out


@app.get("/incidents/{incident_id}/evidence-bundle", tags=["incidents"])
async def get_bundle(incident_id: str, fresh: bool = False) -> Dict[str, Any]:
    """The exact evidence bundle sent to the AI engine (stored with the latest investigation),
    or a freshly built one when `fresh=true` / none exists yet."""
    inc = _require_incident(incident_id)
    if not fresh:
        inv = get_storage().latest_investigation(incident_id)
        if inv and inv.get("bundle"):
            return inv["bundle"]
    return await asyncio.to_thread(build_evidence_bundle, inc)


async def _start_investigation(incident_id: str, mode: Optional[str]) -> JSONResponse:
    inc = _require_incident(incident_id)
    if mode and mode not in ("mock", "live", "http"):
        raise HTTPException(400, "mode must be mock, live or http")
    if not _has_telemetry(inc):
        raise HTTPException(410, "Telemetry expired. Replay the recording to investigate a new incident.")
    try:
        inv = await investigation_adapter.manager.start(incident_id, mode)
    except investigation_adapter.InvestigationConflict as e:
        raise HTTPException(409, str(e))
    return JSONResponse(status_code=202, content={k: v for k, v in inv.items() if k != "bundle"})


@app.post("/incidents/{incident_id}/investigate", status_code=202, tags=["incidents"])
async def investigate(incident_id: str, mode: Optional[str] = Query(None, description="override INVESTIGATION_MODE")):
    """Start an investigation in the background. Poll GET /incidents/{id} for progress.
    Returns 409 if one is already running for this incident."""
    return await _start_investigation(incident_id, mode)


@app.post("/investigate/{incident_id}", status_code=202, tags=["incidents"], include_in_schema=False)
async def investigate_alias(incident_id: str, mode: Optional[str] = None):
    return await _start_investigation(incident_id, mode)


@app.post("/incidents/{incident_id}/review", tags=["incidents"])
def review(incident_id: str, body: ReviewRequest) -> Dict[str, Any]:
    """Record a human approve/reject decision on the recommended remediation.
    This only records the decision: it never executes infrastructure or database changes."""
    _require_incident(incident_id)
    inv = get_storage().completed_investigation(incident_id, body.investigation_id)
    if not inv:
        raise HTTPException(409, "no completed investigation to review")
    recs = (inv.get("report") or {}).get("recommendations") or []
    if body.recommendation_index is not None and not (0 <= body.recommendation_index < len(recs)):
        raise HTTPException(400, "recommendation_index out of range")
    rec = {
        "investigation_id": inv["id"],
        "decision": body.decision,
        "reviewer": body.reviewer,
        "comment": body.comment,
        "recommendation_index": body.recommendation_index,
        "recommendation": recs[body.recommendation_index] if body.recommendation_index is not None else None,
        "created_at": to_iso(time.time()),
        "executed": False,
    }
    return get_storage().add_review(incident_id, rec)


# ----------------------------------------------------------------------------- replay / demo / admin
@app.get("/replay/datasets", tags=["replay"])
def replay_datasets() -> Dict[str, Any]:
    return {"datasets": replay_mod.list_datasets()}


@app.post("/replay", tags=["replay"])
async def replay_start(body: ReplayRequest) -> Dict[str, Any]:
    try:
        return await replay_mod.manager.start(body.dataset, body.speed, body.rebase_timestamps)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except (RuntimeError, ValueError) as e:
        raise HTTPException(409, str(e))


@app.get("/replay/status", tags=["replay"])
def replay_status() -> Dict[str, Any]:
    return replay_mod.manager.status()


@app.post("/replay/stop", tags=["replay"])
async def replay_stop() -> Dict[str, Any]:
    return await replay_mod.manager.stop()


@app.post("/demo/{action}", tags=["demo"])
async def demo_action(action: str, payload: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    """Proxy to Person 3's demo controller (start-traffic, stop-traffic, inject-fault, reset)."""
    try:
        return await demo_proxy.call(action, payload)
    except demo_proxy.DemoNotConfigured as e:
        raise HTTPException(503, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"demo controller unreachable: {e}")


@app.post("/admin/reset", tags=["system"])
async def admin_reset() -> Dict[str, Any]:
    """Development helper: stop any replay and clear all telemetry, incidents and investigations."""
    await replay_mod.manager.stop()
    get_storage().reset()
    graph_mod.invalidate()
    _last_source_ingest.clear()
    return {"status": "cleared"}
