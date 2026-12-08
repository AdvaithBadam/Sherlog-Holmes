from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
import pytest

from scripts.merge_recordings import SERVICES, offsets, read_records


def test_live_incident(request):
    if not request.config.getoption("--live"):
        pytest.skip("start Compose and pass --live to run the fault cycle")

    gateway = os.getenv("GATEWAY_URL", "http://127.0.0.1:8001")
    order = os.getenv("ORDER_URL", "http://127.0.0.1:8004")
    directory = Path(os.getenv("RECORDINGS_DIR", "recordings"))
    timeout = float(os.getenv("POOL_ACQUIRE_TIMEOUT", "2"))
    starts = offsets(directory)

    def wait_for_record(predicate):
        deadline = monotonic() + 6
        while monotonic() < deadline:
            for row in reversed(read_records(directory, starts)):
                if predicate(row):
                    return row
            sleep(0.1)
        pytest.fail("expected telemetry missing after 6s")

    def utilization_since(start, saturated):
        return wait_for_record(lambda r: r.get("name") == "pool_utilization"
                               and datetime.fromisoformat(r["timestamp"]).timestamp() >= start
                               and (r["value"] == 100 if saturated else r["value"] < 100))

    with httpx.Client(timeout=timeout + 8, trust_env=False) as client:
        def control(action):
            response = client.post(f"{order}/fault/{action}")
            response.raise_for_status()
            return response.json()

        try:
            assert control("reset")["held_connections"] == 0
            for service, url in [("gateway", gateway), ("order-service", order),
                                 ("auth-service", os.getenv("AUTH_URL", "http://127.0.0.1:8002")),
                                 ("user-service", os.getenv("USER_URL", "http://127.0.0.1:8003"))]:
                assert client.get(url + "/health").json()["service"] == service
            good = client.get(gateway + "/orders")
            assert good.status_code == 200 and len(good.json()) >= 3
            good_trace = good.headers["x-trace-id"]
            for _ in range(2):
                state = control("inject")
                assert control("inject") == state
                assert client.get(order + "/fault/status").json() == state
                metric = utilization_since(datetime.now().timestamp(), True)
                counts = metric["attributes"]
                assert counts["max_connections"] == counts["active_connections"] == state["held_connections"]
                assert counts["idle_connections"] == 0 and counts["total_connections"] == counts["max_connections"]
                assert client.get(order + "/health").json() == {"service": "order-service", "live": True, "ready": False}
                trace = uuid4().hex
                upstream = uuid4().hex
                headers = {"X-Trace-ID": trace, "X-Parent-Span-ID": upstream,
                           "Authorization": "Bearer test-secret-do-not-record"}
                failed = client.get(gateway + "/orders?ignored=test-secret-do-not-record", headers=headers)
                assert failed.status_code == 502 and failed.headers["x-trace-id"] == trace
                assert client.post(gateway + "/auth").json()["authenticated"]
                assert client.get(gateway + "/users").json()[0]["id"] == 1
                assert control("reset") == control("reset") == {"active": False, "held_connections": 0}
                recovered = client.get(gateway + "/orders")
                assert recovered.status_code == 200 and recovered.json() == good.json()
                assert client.get(order + "/health").json()["ready"]
                utilization_since(datetime.now().timestamp(), False)

            rows = read_records(directory, starts)
            assert len({UUID(r["id"]) for r in rows}) == len(rows)
            assert {r["service"] for r in rows} == set(SERVICES)
            assert {r["type"] for r in rows} == {"log", "metric", "trace"}
            assert all(datetime.fromisoformat(r["timestamp"]).utcoffset() == timedelta(0) for r in rows)
            assert "test-secret-do-not-record" not in json.dumps(rows)
            assert "/fault/" not in json.dumps(rows)
            good_spans = [r for r in rows if r["trace_id"] == good_trace and r["type"] == "trace"]
            query = next(r for r in good_spans if r["operation"] == "query_orders")
            assert query["status"] == "OK" and query["duration_ms"] > 0
            spans = {(r["service"], r["operation"]): r for r in rows
                     if r["trace_id"] == trace and r["type"] == "trace"}
            chain = [spans["gateway", "handle_request"], spans["gateway", "downstream_http"],
                     spans["order-service", "handle_request"], spans["order-service", "acquire_db_connection"]]
            assert len(spans) == len({r["span_id"] for r in chain}) == 4
            assert [r["parent_span_id"] for r in chain] == [upstream] + [r["span_id"] for r in chain[:-1]]
            assert all(r["status"] == "ERROR" for r in chain)
            assert [r["attributes"]["status_code"] for r in chain[:3]] == [502, 503, 503]
            assert chain[-1]["target_service"] == "postgresql-pool"
            assert chain[-1]["attributes"]["error_type"] == "TimeoutError"
            assert chain[-1]["duration_ms"] >= timeout * 1000 - 5
            assert any(r["type"] == "log" and r["trace_id"] == trace and
                       r["attributes"].get("error_type") == "TimeoutError" for r in rows)
        finally:
            control("reset")
