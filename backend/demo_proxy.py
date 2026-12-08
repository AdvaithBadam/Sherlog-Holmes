"""Thin proxy to Person 3's demo environment controller (traffic, fault injection, reset).

Only operates the demo environment. Nothing from these calls is visible to the detector or
the investigation engine."""
from __future__ import annotations

from typing import Any, Dict

import httpx

from config import settings

ACTIONS = ("start-traffic", "stop-traffic", "inject-fault", "reset")


class DemoNotConfigured(Exception):
    pass


async def call(action: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    if action not in ACTIONS:
        raise ValueError(f"unknown action '{action}' (expected one of {', '.join(ACTIONS)})")
    if not settings.demo_control_url:
        raise DemoNotConfigured(
            "DEMO_CONTROL_URL is not set. Point it at the demo environment's control API, "
            "or operate the demo with Person 3's terminal scripts."
        )
    url = settings.demo_control_url + settings.demo_paths[action]
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(url, json=payload or {})
    try:
        body: Any = resp.json()
    except ValueError:
        body = resp.text[:500]
    return {"action": action, "url": url, "status_code": resp.status_code, "ok": resp.is_success, "response": body}
