"""Regression tests against a real recording from Person 3's demo environment
(feature/demo-environment: demo/recordings/full_incident.jsonl, copied to tests/fixtures)."""
import asyncio
import json
from pathlib import Path

from conftest import run_dataset
from fastapi.testclient import TestClient

import collector
import investigation_adapter
import main
import mock_investigator
import retrieval
from storage import get_storage

FIXTURE = Path(__file__).parent / "fixtures" / "demo_full_incident.jsonl"


def _records():
    return [json.loads(line) for line in FIXTURE.read_text().splitlines() if line.strip()]


def test_real_recording_is_fully_accepted():
    res = collector.ingest(_records())
    assert res["rejected"] == []
    assert res["accepted"] == 2089
    # request_latency (demo name) is normalized to the canonical metric name
    assert get_storage().query_telemetry(types="metric", name="request_latency_ms", limit=1)
    # WARNING -> WARN, status_code attribute promoted
    span = get_storage().query_telemetry(types="trace", status="ERROR", service="gateway", limit=1)[0]
    assert span["attributes"]["http_status_code"] >= 500


def test_real_recording_one_incident_and_correct_mock_diagnosis():
    events = run_dataset(_records(), tail=45)
    assert [e[1] for e in events] == ["created", "resolved"]
    (inc,) = get_storage().list_incidents()
    assert inc["affected_service"] == "gateway"
    assert {"gateway", "order-service", "postgresql-pool"} <= set(inc["affected_services"])
    assert not {"auth-service", "user-service"} & set(inc["affected_services"])

    bundle = retrieval.build_evidence_bundle(inc)
    assert set(bundle["context_services"]) == {"auth-service", "user-service"}
    assert bundle["retrieval_stats"]["records_included"] < 100

    async def retrieve(**f):
        return retrieval.retrieve_evidence(**f)

    raw = asyncio.run(mock_investigator.investigate_incident(bundle, retrieve))
    report = investigation_adapter.normalize_report(raw, inc["id"])
    assert report["root_cause"]["service"] == "postgresql-pool"
    assert report["failure_propagation"] == ["postgresql-pool", "order-service", "gateway"]
    check = investigation_adapter.check_references(report, retrieval.all_evidence_ids(bundle))
    assert check["missing"] == []

    titles = " ".join(e["title"] for e in bundle["timeline"])
    assert "handle_request" not in titles  # routes are shown instead of generic span names
    assert "HTTP 502" in titles


def test_exporter_style_single_object_posts_and_retries():
    recs = _records()[:50]
    with TestClient(main.app) as client:
        for r in recs:
            assert client.post("/telemetry", json=r).json()["accepted"] == 1
        # exporter retries after a timeout must not duplicate evidence
        assert client.post("/telemetry", json=recs[0]).json() == {"accepted": 0, "duplicates": 1, "rejected": []}
    assert len(get_storage().query_telemetry(limit=None)) == 50

def test_numeric_uuid_round_trip_through_bundle_and_citation():
    records = _records()
    eid = "cca0867b-eec3-412f-9233-261527320163"
    row = next(r for r in records if r["id"] == eid)
    row["attributes"]["password"] = "private-test-marker"
    run_dataset(records, tail=45)
    inc, = get_storage().list_incidents()
    assert get_storage().get_telemetry(eid)["id"] == eid
    bundle = retrieval.build_evidence_bundle(inc)
    assert eid in retrieval.all_evidence_ids(bundle)
    report = investigation_adapter.normalize_report({"root_cause": {"evidence_ids": [eid]}}, inc["id"])
    assert investigation_adapter.check_references(report, retrieval.all_evidence_ids(bundle))["verified"] == [eid]
    with TestClient(main.app) as client:
        public = client.get("/evidence/" + eid).json()
        assert client.get("/evidence/" + public["id"]).status_code == 200
        assert all(public[k] == row[k] for k in ("id", "trace_id", "span_id", "parent_span_id"))
        assert "private-test-marker" not in json.dumps(public)
    numeric = "1234567890123456"
    for k in ("id", "trace_id", "span_id", "parent_span_id"):
        assert retrieval.clean({k: numeric})[k] == numeric
