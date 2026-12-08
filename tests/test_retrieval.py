from conftest import run_dataset

import collector
import retrieval
from storage import get_storage


def _bundle(records):
    run_dataset(records)
    inc = get_storage().list_incidents()[0]
    return inc, retrieval.build_evidence_bundle(inc)


def test_bundle_targets_failing_path_and_keeps_healthy_context(pool_dataset):
    inc, b = _bundle(pool_dataset)
    assert b["incident_id"] == inc["id"]
    assert b["affected_service"] == "gateway"
    assert set(b["focus_services"]) == {"gateway", "order-service", "postgresql-pool"}
    assert set(b["context_services"]) == {"auth-service", "user-service"}
    assert ["order-service", "postgresql-pool"] in b["dependencies"]

    log_msgs = " ".join(l["message"] for l in b["logs"])
    assert "acquisition timed out" in log_msgs
    assert any(l["service"] == "gateway" and l["level"] == "ERROR" for l in b["logs"])

    pool_metrics = [m for m in b["metrics"] if m["service"] == "postgresql-pool" and m["name"] == "pool_utilization"]
    assert any(m["value"] >= 90 for m in pool_metrics)
    assert any(s["service"] == "gateway" and s["status"] == "ERROR" and s["attributes"].get("http_status_code", 0) >= 500
               for s in b["traces"])
    assert any(s.get("target_service") == "postgresql-pool" and s["status"] == "ERROR" for s in b["traces"])

    # healthy services are still represented for ruling out hypotheses
    assert b["service_health"]["auth-service"]["incident"]["health"] == "healthy"
    assert any(s["service"] in ("auth-service", "user-service") for s in b["comparison_traces"])
    assert b["timeline"], "timeline should be built from telemetry"


def test_bundle_deduplicates_and_reduces(pool_dataset):
    _, b = _bundle(pool_dataset)
    keys = [(l["service"], l["level"], l["message"]) for l in b["logs"]]
    assert any(l["occurrences"] > 10 for l in b["logs"])
    assert len(b["logs"]) <= retrieval.MAX_LOG_GROUPS + retrieval.MAX_CONTEXT_LOG_GROUPS
    ids = [r["id"] for r in b["metrics"]]
    assert len(ids) == len(set(ids))
    stats = b["retrieval_stats"]
    assert stats["records_included"] < stats["records_in_window"]
    assert stats["record_reduction_pct"] > 50
    assert len(keys) == len(b["logs"])


def test_bundle_is_redacted(pool_dataset):
    records = list(pool_dataset)
    t = records[len(records) // 2]["timestamp"]
    records.append({"id": "leak", "type": "log", "timestamp": t, "service": "order-service", "level": "ERROR",
                    "message": "retry with password=topsecret token=abc123", "attributes": {"secret": "s3cr3t"}})
    _, b = _bundle(records)
    text = str(b)
    assert "topsecret" not in text and "s3cr3t" not in text and "abc123" not in text


def test_bundle_differs_for_other_failure(auth_dataset):
    _, b = _bundle(auth_dataset)
    assert "auth-service" in b["focus_services"]
    assert "postgresql-pool" in b["context_services"]
    assert any("signing key" in l["message"] for l in b["logs"])


def test_retrieve_evidence_filters(pool_dataset):
    collector.ingest(pool_dataset)
    recs = retrieval.retrieve_evidence(service="postgresql-pool", type="metric", metric_name="pool_utilization", limit=5)
    assert 0 < len(recs) <= 5
    assert all(r["name"] == "pool_utilization" for r in recs)
    assert all("ts_epoch" not in r for r in recs)
    tid = next(r["trace_id"] for r in pool_dataset if r["type"] == "trace")
    spans = retrieval.retrieve_evidence(trace_id=tid, type="trace")
    assert spans and all(s["trace_id"] == tid for s in spans)
    window = retrieval.retrieve_evidence(type="logs", start="2026-12-08T14:01:00Z", end="2026-12-08T14:01:10Z", level="ERROR")
    assert all("2026-12-08T14:01:0" in r["timestamp"] or r["timestamp"].startswith("2026-12-08T14:01:10") for r in window)
    # limits are capped
    assert len(retrieval.retrieve_evidence(limit=100000)) <= 100
