"""Integration boundary between the platform and the AI investigation engine.

Modes (INVESTIGATION_MODE):
  mock  - backend/mock_investigator.py (heuristic, clearly labelled, no AI)
  live  - backend/investigator.py :: investigate_incident(evidence_bundle, retrieve_evidence)  [Advaith]
  http  - POST the bundle to INVESTIGATOR_URL; the engine calls back POST /evidence/query

Whatever the mode, the report is normalized leniently and every cited evidence id is checked
against stored telemetry, so invalid references are shown as unverified rather than valid."""
from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import time
import traceback
import uuid
from typing import Any, Callable, Dict, List, Optional

import httpx

import incidents
from collector import normalize_service
from config import settings
from retrieval import all_evidence_ids, build_evidence_bundle, clean, retrieve_evidence
from storage import get_storage
from timeutil import to_iso

log = logging.getLogger("sherlog.investigation")

VALID_HYPOTHESIS_STATUS = {"supported", "rejected", "inconclusive"}


class InvestigationConflict(Exception):
    pass


class EvidenceBudget:
    """Wraps retrieve_evidence for the engine: logs every request and caps how many it may make."""

    def __init__(self, investigation: Dict[str, Any]) -> None:
        self.inv = investigation
        self.calls = 0
        self.returned_ids = set()

    def _record(self, filters: Dict[str, Any], returned: int, note: Optional[str] = None) -> None:
        entry = {"at": to_iso(time.time()), "filters": {k: v for k, v in filters.items() if v is not None}, "returned": returned}
        if note:
            entry["note"] = note
        self.inv.setdefault("evidence_requests", []).append(entry)

    def sync(self, filters: Optional[Dict[str, Any]] = None, **kwargs: Any) -> List[Dict[str, Any]]:
        f = dict(filters or {})
        f.update(kwargs)
        if self.calls >= settings.max_evidence_requests:
            self._record(f, 0, f"denied: limit of {settings.max_evidence_requests} evidence requests reached")
            return []
        self.calls += 1
        try:
            records = retrieve_evidence(**f)
        except Exception as e:  # bad filters must not crash the engine
            self._record(f, 0, f"error: {e}")
            return []
        self.returned_ids.update(r['id'] for r in records)
        self._record(f, len(records))
        return records

    async def async_(self, filters: Optional[Dict[str, Any]] = None, **kwargs: Any) -> List[Dict[str, Any]]:
        return await asyncio.to_thread(self.sync, filters, **kwargs)


# ----------------------------------------------------------------------------- normalization
def _as_list(v: Any) -> List[Any]:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def _confidence(v: Any) -> str:
    if isinstance(v, (int, float)):
        x = float(v) / (100.0 if v > 1 else 1.0)
        return "high" if x >= 0.75 else "medium" if x >= 0.45 else "low"
    s = str(v or "unknown").strip().lower()
    return s if s in ("high", "medium", "low") else (s or "unknown")


def _ids(v: Any) -> List[str]:
    out = []
    for x in _as_list(v):
        if isinstance(x, dict):
            x = x.get("id") or x.get("evidence_id")
        if isinstance(x, (str, int)):
            out.append(str(x))
    return out


def normalize_report(raw: Any, incident_id: str) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"investigation engine returned {type(raw).__name__}, expected a JSON object")
    rc = raw.get("root_cause") or {}
    if isinstance(rc, str):
        rc = {"description": rc}
    root_service = normalize_service(rc.get("service")) if rc.get("service") else None
    hypotheses = []
    for h in _as_list(raw.get("hypotheses")):
        if isinstance(h, str):
            h = {"description": h}
        status = str(h.get("status") or "inconclusive").strip().lower()
        status = {"confirmed": "supported", "accepted": "supported", "refuted": "rejected", "unknown": "inconclusive"}.get(status, status)
        hypotheses.append({
            "description": str(h.get("description") or h.get("hypothesis") or "Unnamed hypothesis"),
            "status": status if status in VALID_HYPOTHESIS_STATUS else "inconclusive",
            "reason": str(h.get("reason") or h.get("reasoning") or ""),
            "evidence_ids": _ids(h.get("evidence_ids") or h.get("evidence")),
            "service": normalize_service(h.get("service")) if h.get("service") else None,
        })
    recs = []
    for r in _as_list(raw.get("recommendations")):
        if isinstance(r, dict):
            r = r.get("action") or r.get("description") or r.get("text") or str(r)
        recs.append(str(r))
    propagation = [normalize_service(p) if isinstance(p, str) else normalize_service((p or {}).get("service")) for p in _as_list(raw.get("failure_propagation"))]
    known = {"incident_id", "summary", "root_cause", "hypotheses", "failure_propagation", "recommendations", "verification", "limitations"}
    return {
        "incident_id": raw.get("incident_id") or incident_id,
        "summary": str(raw.get("summary") or ""),
        "root_cause": {
            "service": root_service,
            "description": str(rc.get("description") or ""),
            "confidence": _confidence(rc.get("confidence")),
            "evidence_ids": _ids(rc.get("evidence_ids") or rc.get("evidence")),
        },
        "hypotheses": hypotheses,
        "failure_propagation": [p for p in propagation if p],
        "recommendations": recs,
        "verification": raw.get("verification") if isinstance(raw.get("verification"), dict) else {},
        "limitations": [str(x) for x in _as_list(raw.get("limitations"))],
        "extra": {k: v for k, v in raw.items() if k not in known},
    }


def check_references(report: Dict[str, Any], bundle_ids: set, retrieved_ids=()) -> Dict[str, Any]:
    """Resolve every cited evidence id against storage. Missing ids are flagged as unverified."""
    cited: List[str] = list(report["root_cause"]["evidence_ids"])
    for h in report["hypotheses"]:
        cited.extend(h["evidence_ids"])
    cited = list(dict.fromkeys(cited))
    found = get_storage().get_many(cited)
    status = {}
    for eid in cited:
        if eid in found:
            if eid in bundle_ids:
                status[eid] = "verified"
            elif eid in retrieved_ids:
                status[eid] = "verified_retrieved"
            else:
                status[eid] = "unsupplied"
        else:
            status[eid] = "missing"
    unsupported = []
    if report["root_cause"]["service"] and not report["root_cause"]["evidence_ids"]:
        unsupported.append("Root cause cites no evidence records.")
    if report["root_cause"]["evidence_ids"] and all(status.get(e) == "missing" for e in report["root_cause"]["evidence_ids"]):
        unsupported.append("None of the root-cause evidence references exist in stored telemetry.")
    for h in report["hypotheses"]:
        if h["status"] == "supported" and not h["evidence_ids"]:
            unsupported.append(f"Supported hypothesis without evidence: {h['description']}")
    return {
        "status": status,
        "verified": [e for e, s in status.items() if s in ("verified", "verified_retrieved")],
        "missing": [e for e, s in status.items() if s in ("missing", "unsupplied")],
        "unsupported_claims": unsupported,
        "records": {eid: clean(r) for eid, r in found.items() if status[eid] != "unsupplied"},
    }


# ----------------------------------------------------------------------------- engine calls
def _load_live_engine() -> Callable[..., Any]:
    try:
        module = importlib.import_module("investigator")
    except Exception as e:
        raise RuntimeError(
            f"live mode: could not import backend/investigator.py ({e.__class__.__name__}: {e})"
        ) from None
    fn = getattr(module, "investigate_incident", None)
    if fn is None:
        raise RuntimeError("live mode: backend/investigator.py has no investigate_incident(evidence_bundle, retrieve_evidence)")
    return fn


async def _call_engine(mode: str, bundle: Dict[str, Any], budget: EvidenceBudget) -> Any:
    if mode == "mock":
        import mock_investigator

        return await mock_investigator.investigate_incident(bundle, budget.async_)
    if mode == "live":
        fn = _load_live_engine()
        if inspect.iscoroutinefunction(fn):
            if "progress" in inspect.signature(fn).parameters:
                def progress(stage):
                    budget.inv["stage"] = stage
                return await fn(bundle, budget.async_, progress=progress)
            return await fn(bundle, budget.async_)
        result = await asyncio.to_thread(fn, bundle, budget.sync)
        if inspect.isawaitable(result):
            result = await result
        return result
    if mode == "http":
        if not settings.investigator_url:
            raise RuntimeError("http mode: INVESTIGATOR_URL is not set")
        async with httpx.AsyncClient(timeout=settings.investigation_timeout_s) as client:
            resp = await client.post(
                settings.investigator_url,
                json={
                    "evidence_bundle": bundle,
                    "evidence_query_url": f"{settings.public_api_url}/evidence/query",
                    "incident_id": bundle["incident_id"],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return data.get("report", data) if isinstance(data, dict) else data
    raise RuntimeError(f"unknown INVESTIGATION_MODE '{mode}' (expected mock, live or http)")


# ----------------------------------------------------------------------------- manager
class InvestigationManager:
    def __init__(self) -> None:
        self.tasks: Dict[str, asyncio.Task] = {}
        self.active: Dict[str, Dict[str, Any]] = {}  # incident_id -> live investigation record
        self.budgets: Dict[str, EvidenceBudget] = {}

    def is_running(self, incident_id: str) -> bool:
        t = self.tasks.get(incident_id)
        return t is not None and not t.done()

    def budget_for(self, incident_id: str) -> Optional[EvidenceBudget]:
        if self.is_running(incident_id) and (self.active.get(incident_id) or {}).get("mode") == "http":
            return self.budgets.get(incident_id)
        return None

    async def start(self, incident_id: str, mode: Optional[str] = None) -> Dict[str, Any]:
        incident = get_storage().get_incident(incident_id)
        if incident is None:
            raise KeyError(incident_id)
        if self.is_running(incident_id):
            raise InvestigationConflict(f"an investigation for {incident_id} is already running")
        mode = (mode or settings.investigation_mode).lower()
        inv: Dict[str, Any] = {
            "id": f"INV-{uuid.uuid4().hex[:8]}",
            "incident_id": incident_id,
            "mode": mode,
            "status": "running",
            "started_at": to_iso(time.time()),
            "started_epoch": time.time(),
            "finished_at": None,
            "duration_ms": None,
            "error": None,
            "evidence_requests": [],
            "report": None,
            "evidence_check": None,
            "bundle_stats": None,
        }
        get_storage().save_investigation(inv)

        def mark(inc: Dict[str, Any]) -> None:
            inc.pop("investigation_error", None)
            inc["investigation_status"] = "running"
            inc["investigation_id"] = inv["id"]
            inc["investigation_mode"] = mode

        incidents.update_incident(incident_id, mark)
        self.active[incident_id] = inv
        self.budgets[incident_id] = EvidenceBudget(inv)
        self.tasks[incident_id] = asyncio.create_task(self._run(inv))
        return inv

    async def _run(self, inv: Dict[str, Any]) -> None:
        incident_id = inv["incident_id"]
        budget = self.budgets[incident_id]
        try:
            incident = get_storage().get_incident(incident_id)
            bundle = await asyncio.to_thread(build_evidence_bundle, incident)
            inv["bundle_stats"] = bundle.get("retrieval_stats")
            inv["bundle"] = bundle
            get_storage().save_investigation(inv)
            raw = await asyncio.wait_for(_call_engine(inv["mode"], bundle, budget), timeout=settings.investigation_timeout_s)
            report = normalize_report(raw, incident_id)
            report["mode"] = inv["mode"]
            initial_ids = all_evidence_ids(bundle)
            retrieved_ids = budget.returned_ids
            if inv["mode"] == "live":
                # The engine can exclude IDs mentioned only in aggregates or duplicate lists.
                invalid = set(report["verification"].get("invalid_references", []))
                initial_ids -= invalid
                retrieved_ids = retrieved_ids - invalid
            inv["evidence_check"] = check_references(report, initial_ids, retrieved_ids)
            inv["report"] = report
            inv["status"] = "completed"
        except asyncio.TimeoutError:
            inv["status"] = "failed"
            inv["error"] = f"investigation timed out after {settings.investigation_timeout_s:.0f}s"
        except asyncio.CancelledError:
            inv["status"] = "failed"
            inv["error"] = "investigation cancelled"
        except Exception as e:  # engine errors are reported, never crash the API
            inv["status"] = "failed"
            inv["error"] = f"{e.__class__.__name__}: {e}"
            log.error("investigation %s failed: %s", inv["id"], traceback.format_exc())
        finally:
            inv["finished_at"] = to_iso(time.time())
            inv["duration_ms"] = int((time.time() - inv["started_epoch"]) * 1000)
            get_storage().save_investigation(inv)
            status = inv["status"]

            def done(inc: Dict[str, Any]) -> None:
                inc["investigation_status"] = status
                inc["investigation_id"] = inv["id"]
                if status == "completed" and inv.get("report"):
                    rc = inv["report"]["root_cause"]
                    inc["probable_root_cause"] = {"service": rc["service"], "description": rc["description"],
                                                  "confidence": rc["confidence"]}
                else:
                    inc["investigation_error"] = inv.get("error")

            incidents.update_incident(incident_id, done)
            self.active.pop(incident_id, None)
            self.budgets.pop(incident_id, None)

    def recover_interrupted(self) -> None:
        """Mark investigations left 'running' by a previous process as failed."""
        for inc in get_storage().list_incidents(limit=200):
            if inc.get("investigation_status") == "running":
                inv = get_storage().latest_investigation(inc["id"])
                if inv and inv.get("status") == "running":
                    inv.update(status="failed", error="interrupted by backend restart", finished_at=to_iso(time.time()))
                    get_storage().save_investigation(inv)

                def fail(i: Dict[str, Any]) -> None:
                    i["investigation_status"] = "failed"
                    i["investigation_error"] = "interrupted by backend restart"

                incidents.update_incident(inc["id"], fail)


manager = InvestigationManager()
