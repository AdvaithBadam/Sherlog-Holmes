"""Incident record helpers shared by the detector and the investigation adapter.

All read-modify-write updates go through `update_incident` under one lock so the background
detector and investigation tasks never overwrite each other's changes."""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional

from storage import get_storage
from timeutil import now, to_iso

_lock = threading.RLock()

STATUSES = ["detected", "investigating", "investigation_completed", "resolved"]


def derive_status(inc: Dict[str, Any]) -> str:
    if inc.get("resolved_epoch"):
        return "resolved"
    inv = inc.get("investigation_status")
    if inv == "running":
        return "investigating"
    if inv == "completed":
        return "investigation_completed"
    return "detected"


def _record_status(inc: Dict[str, Any]) -> None:
    new = derive_status(inc)
    if inc.get("status") != new:
        inc["status"] = new
        inc.setdefault("status_history", []).append({"status": new, "at": to_iso(now())})


def save(inc: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        _record_status(inc)
        get_storage().save_incident(inc)
    return inc


def update_incident(incident_id: str, fn: Callable[[Dict[str, Any]], None]) -> Optional[Dict[str, Any]]:
    with _lock:
        inc = get_storage().get_incident(incident_id)
        if inc is None:
            return None
        fn(inc)
        _record_status(inc)
        get_storage().save_incident(inc)
        return inc


def lock() -> threading.RLock:
    return _lock
