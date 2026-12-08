import collector
from storage import get_storage


def _log(**kw):
    rec = {
        "id": "log-1", "type": "log", "timestamp": "2026-12-08T14:00:00Z", "service": "order-service",
        "trace_id": "t1", "level": "ERROR", "message": "Database connection acquisition timed out",
        "attributes": {"error_type": "PoolTimeout"},
    }
    rec.update(kw)
    return rec


METRIC = {
    "id": "metric-1", "type": "metric", "timestamp": "2026-12-08T14:00:00Z", "service": "postgresql-pool",
    "trace_id": None, "name": "pool_utilization", "value": 100, "unit": "percent",
    "attributes": {"active_connections": 5, "max_connections": 5},
}
TRACE = {
    "id": "trace-1", "type": "trace", "timestamp": "2026-12-08T14:00:00Z", "service": "order-service",
    "trace_id": "t1", "span_id": "s1", "parent_span_id": "p1", "operation": "acquire_db_connection",
    "target_service": "postgresql-pool", "duration_ms": 2000, "status": "ERROR",
    "attributes": {"error_type": "PoolTimeout"},
}


def test_accepts_all_three_formats():
    res = collector.ingest([_log(), METRIC, TRACE])
    assert res == {"accepted": 3, "duplicates": 0, "rejected": []}
    st = get_storage()
    assert st.get_telemetry("metric-1")["value"] == 100
    assert st.get_telemetry("trace-1")["target_service"] == "postgresql-pool"
    assert len(st.query_telemetry(types="log", service="order-service")) == 1


def test_single_object_and_wrapped_payloads():
    assert collector.ingest(METRIC)["accepted"] == 1
    assert collector.ingest({"records": [TRACE]})["accepted"] == 1


def test_duplicates_are_ignored():
    collector.ingest([_log()])
    res = collector.ingest([_log(), _log()])
    assert res["accepted"] == 0
    assert res["duplicates"] == 2
    assert len(get_storage().query_telemetry()) == 1


def test_missing_optional_fields_are_filled():
    res = collector.ingest([{"type": "log", "service": "gateway", "message": "hello"}])
    assert res["accepted"] == 1
    rec = get_storage().query_telemetry()[0]
    assert rec["id"].startswith("auto-log-")
    assert rec["level"] == "INFO"
    assert rec["timestamp"].endswith("Z")
    assert rec["attributes"] == {}
    # same content -> same generated id -> deduplicated
    again = collector.ingest([{"type": "log", "service": "gateway", "message": "hello", "timestamp": rec["timestamp"]}])
    assert again["accepted"] == 0 and again["duplicates"] == 1


def test_invalid_records_rejected_individually():
    res = collector.ingest([METRIC, {"type": "metric", "service": "x"}, "nonsense", {"service": "gateway"}])
    assert res["accepted"] == 1
    assert [r["index"] for r in res["rejected"]] == [1, 2, 3]


def test_normalization_aliases_and_timestamps():
    collector.ingest([dict(TRACE, id="t-alias", service="Orders", target_service="postgres", status="STATUS_CODE_ERROR",
                           timestamp=1796738400000)])
    rec = get_storage().get_telemetry("t-alias")
    assert rec["service"] == "order-service"
    assert rec["target_service"] == "postgresql-pool"
    assert rec["status"] == "ERROR"
    assert rec["timestamp"].startswith("2026-12-08T")


def test_http_5xx_marks_span_as_error():
    collector.ingest([dict(TRACE, id="t-502", service="gateway", target_service=None, status="OK",
                           attributes={"status_code": 502})])
    rec = get_storage().get_telemetry("t-502")
    assert rec["status"] == "ERROR"
    assert rec["attributes"]["http_status_code"] == 502


def test_sensitive_values_redacted_on_ingest():
    collector.ingest([_log(
        id="secret-log",
        message="connect failed postgresql://admin:hunter2@db:5432/orders password=hunter2 user=a@b.com",
        attributes={"api_key": "AIzaSyD-123456789012345678901234", "Authorization": "Bearer abc.def.ghi", "pool": "orders"},
    )])
    rec = get_storage().get_telemetry("secret-log")
    assert "hunter2" not in rec["message"]
    assert "a@b.com" not in rec["message"]
    assert rec["attributes"]["api_key"] == "[REDACTED]"
    assert rec["attributes"]["Authorization"] == "[REDACTED]"
    assert rec["attributes"]["pool"] == "orders"


def test_filters_by_service_type_trace_and_time():
    collector.ingest([_log(), METRIC, TRACE, _log(id="log-2", timestamp="2026-12-08T15:00:00Z", trace_id="t2")])
    st = get_storage()
    assert len(st.query_telemetry(trace_id="t1")) == 2
    assert len(st.query_telemetry(types="metric")) == 1
    from timeutil import to_epoch

    window = st.query_telemetry(start=to_epoch("2026-12-08T14:30:00Z"), end=to_epoch("2026-12-08T15:30:00Z"))
    assert [r["id"] for r in window] == ["log-2"]


def test_api_ingest_and_query():
    from fastapi.testclient import TestClient
    import main

    with TestClient(main.app) as client:
        r = client.post("/telemetry", json=[_log(), METRIC, {"bad": True}])
        assert r.status_code == 200
        body = r.json()
        assert body["accepted"] == 2 and len(body["rejected"]) == 1
        r = client.get("/telemetry", params={"service": "order-service", "type": "log"})
        assert r.json()["count"] == 1
        assert client.get("/evidence/metric-1").json()["value"] == 100
        assert client.get("/evidence/nope").status_code == 404
