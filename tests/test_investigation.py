import asyncio
import sys
import time
import types

import pytest
from conftest import run_dataset
from fastapi.testclient import TestClient

import investigation_adapter
import main
from config import settings
from storage import get_storage


def _wait(client, incident_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get(f"/incidents/{incident_id}").json()
        inv = body["investigation"]
        if inv and inv["status"] in ("completed", "failed"):
            return body
        time.sleep(0.1)
    raise AssertionError("investigation did not finish")


def _investigate(records, mode="mock"):
    run_dataset(records)
    inc = get_storage().list_incidents()[0]
    with TestClient(main.app) as client:
        r = client.post(f"/incidents/{inc['id']}/investigate", params={"mode": mode})
        assert r.status_code == 202, r.text
        return _wait(client, inc["id"]), inc


def test_mock_investigation_pool_exhaustion(pool_dataset):
    body, inc = _investigate(pool_dataset)
    inv = body["investigation"]
    assert inv["status"] == "completed", inv.get("error")
    report = inv["report"]
    assert report["mode"] == "mock"
    assert report["root_cause"]["service"] == "postgresql-pool"
    assert report["failure_propagation"] == ["postgresql-pool", "order-service", "gateway"]
    assert any(h["status"] == "rejected" and "API Gateway" in h["description"] for h in report["hypotheses"])
    # every cited reference was checked against storage
    assert inv["evidence_check"]["missing"] == []
    assert inv["evidence_check"]["verified"]
    ev = inv["evidence"]
    assert ev["metrics"] and ev["logs"] and ev["traces"]
    # the engine's follow-up evidence request was logged
    assert inv["evidence_requests"] and inv["evidence_requests"][0]["returned"] > 0
    assert body["incident"]["investigation_status"] == "completed"
    assert body["timeline"]


def test_mock_investigation_is_not_hardcoded(auth_dataset):
    body, _ = _investigate(auth_dataset)
    report = body["investigation"]["report"]
    assert report["root_cause"]["service"] == "auth-service"
    assert report["failure_propagation"] == ["auth-service", "gateway"]


def test_graph_marks_root_cause_only_after_investigation(pool_dataset):
    run_dataset(pool_dataset)
    inc = get_storage().list_incidents()[0]
    with TestClient(main.app) as client:
        g = client.get("/graph", params={"incident_id": inc["id"]}).json()
        assert g["root_cause"] is None
        client.post(f"/incidents/{inc['id']}/investigate")
        _wait(client, inc["id"])
        g = client.get("/graph", params={"incident_id": inc["id"]}).json()
        nodes = {n["id"]: n for n in g["nodes"]}
        assert nodes["postgresql-pool"]["probable_root_cause"]
        assert not nodes["gateway"]["probable_root_cause"]
        assert any(e["on_propagation_path"] for e in g["edges"])


def test_concurrent_investigation_rejected(pool_dataset, monkeypatch):
    run_dataset(pool_dataset)
    inc = get_storage().list_incidents()[0]

    async def slow(bundle, retrieve):
        await asyncio.sleep(1.0)
        return {"summary": "x"}

    monkeypatch.setitem(sys.modules, "investigator", types.SimpleNamespace(investigate_incident=slow))
    with TestClient(main.app) as client:
        assert client.post(f"/incidents/{inc['id']}/investigate", params={"mode": "live"}).status_code == 202
        assert client.post(f"/incidents/{inc['id']}/investigate", params={"mode": "live"}).status_code == 409
        _wait(client, inc["id"])


def test_live_mode_without_engine_fails_gracefully(pool_dataset, monkeypatch):
    monkeypatch.setitem(sys.modules, "investigator", None)  # import raises ImportError
    body, _ = _investigate(pool_dataset, mode="live")
    inv = body["investigation"]
    assert inv["status"] == "failed"
    assert "investigator.py" in inv["error"]
    assert body["incident"]["status"] == "resolved"  # the dataset already recovered
    assert body["incident"]["investigation_status"] == "failed"


def test_engine_exception_and_timeout(pool_dataset, monkeypatch):
    def boom(bundle, retrieve):
        raise RuntimeError("Gemini quota exceeded")

    monkeypatch.setitem(sys.modules, "investigator", types.SimpleNamespace(investigate_incident=boom))
    body, _ = _investigate(pool_dataset, mode="live")
    assert body["investigation"]["status"] == "failed"
    assert "Gemini quota exceeded" in body["investigation"]["error"]

    async def hang(bundle, retrieve):
        await asyncio.sleep(10)

    monkeypatch.setitem(sys.modules, "investigator", types.SimpleNamespace(investigate_incident=hang))
    monkeypatch.setattr(settings, "investigation_timeout_s", 0.3)
    inc = get_storage().list_incidents()[0]
    with TestClient(main.app) as client:
        client.post(f"/incidents/{inc['id']}/investigate", params={"mode": "live"})
        body = _wait(client, inc["id"])
    assert "timed out" in body["investigation"]["error"]


def test_sync_engine_with_invalid_references(pool_dataset, monkeypatch):
    calls = []

    def engine(bundle, retrieve_evidence):
        calls.append(retrieve_evidence(service="order-service", type="log", level="ERROR", limit=3))
        real_id = bundle["metrics"][0]["id"]
        return {
            "summary": "test",
            "root_cause": {"service": "postgres", "description": "pool", "confidence": 0.9,
                           "evidence_ids": [real_id, "made-up-id"]},
            "hypotheses": [{"description": "Gateway malfunction", "status": "refuted", "reason": "no"},
                           {"description": "Pool", "status": "supported", "reason": "yes", "evidence_ids": []}],
            "failure_propagation": ["postgresql-pool", "order-service", "gateway"],
            "recommendations": [{"action": "Inspect leaks"}, "Tune pool"],
        }

    monkeypatch.setitem(sys.modules, "investigator", types.SimpleNamespace(investigate_incident=engine))
    body, _ = _investigate(pool_dataset, mode="live")
    inv = body["investigation"]
    assert inv["status"] == "completed", inv.get("error")
    assert calls and len(calls[0]) == 3
    rep = inv["report"]
    assert rep["root_cause"]["service"] == "postgresql-pool"  # alias normalized
    assert rep["root_cause"]["confidence"] == "high"
    assert rep["hypotheses"][0]["status"] == "rejected"
    assert rep["recommendations"] == ["Inspect leaks", "Tune pool"]
    assert inv["evidence_check"]["missing"] == ["made-up-id"]
    assert inv["evidence"]["unverified"] == [{"id": "made-up-id", "verification": "missing"}]
    assert any("Supported hypothesis without evidence" in c for c in inv["evidence_check"]["unsupported_claims"])


def test_review_records_decision_only(pool_dataset):
    run_dataset(pool_dataset)
    inc = get_storage().list_incidents()[0]
    with TestClient(main.app) as client:
        assert client.post(f"/incidents/{inc['id']}/review", json={"decision": "approved"}).status_code == 409
        client.post(f"/incidents/{inc['id']}/investigate")
        _wait(client, inc["id"])
        r = client.post(f"/incidents/{inc['id']}/review", json={"decision": "rejected", "comment": "need more data",
                                                                 "recommendation_index": 0})
        assert r.status_code == 200
        assert r.json()["executed"] is False
        assert client.get(f"/incidents/{inc['id']}").json()["reviews"][0]["decision"] == "rejected"
        assert client.post(f"/incidents/{inc['id']}/review", json={"decision": "maybe"}).status_code == 422


def test_dashboard_and_bundle_endpoints(pool_dataset):
    run_dataset(pool_dataset)
    inc = get_storage().list_incidents()[0]
    with TestClient(main.app) as client:
        d = client.get("/dashboard").json()
        assert d["modes"]["investigation_mode"] == "mock"
        assert len(d["services"]) == 5
        assert d["incidents"][0]["id"] == inc["id"]
        b = client.get(f"/incidents/{inc['id']}/evidence-bundle").json()
        assert b["bundle_version"] == "1.0"
        assert client.get("/incidents/INC-999").status_code == 404
        assert client.post("/demo/inject-fault").status_code == 503  # not configured in tests
        ts = client.get("/metrics/timeseries", params={"window": 60, "bucket": 5}).json()
        assert "points" in ts and "thresholds" in ts


def test_replay_rejects_paths_outside_data():
    with TestClient(main.app) as client:
        assert client.post("/replay", json={"dataset": "../backend/main.py"}).status_code == 404
        names = [d["name"] for d in client.get("/replay/datasets").json()["datasets"]]
        assert "sample_pool_exhaustion.jsonl" in names


def test_normalize_report_rejects_non_objects():
    with pytest.raises(ValueError):
        investigation_adapter.normalize_report(["not", "a", "dict"], "INC-1")


def test_evidence_budget_released_after_run(pool_dataset):
    body, inc = _investigate(pool_dataset)
    assert body["investigation"]["status"] == "completed"
    assert inc["id"] not in investigation_adapter.manager.budgets
    assert investigation_adapter.manager.budget_for(inc["id"]) is None


def test_http_mode_callback_url_uses_public_api_url(monkeypatch):
    sent = {}

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"report": {"summary": "ok"}}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json):
            sent.update(url=url, body=json)
            return FakeResponse()

    monkeypatch.setattr(settings, "investigator_url", "http://engine.test/investigate")
    monkeypatch.setattr(settings, "public_api_url", "http://sherlog.test:8010")
    monkeypatch.setattr(investigation_adapter.httpx, "AsyncClient", FakeClient)
    budget = investigation_adapter.EvidenceBudget({"evidence_requests": []})
    out = asyncio.run(investigation_adapter._call_engine("http", {"incident_id": "INC-001"}, budget))
    assert out == {"summary": "ok"}
    assert sent["url"] == "http://engine.test/investigate"
    assert sent["body"]["evidence_query_url"] == "http://sherlog.test:8010/evidence/query"


def test_successful_report_survives_running_and_failed_rerun(pool_dataset, monkeypatch):
    body, inc = _investigate(pool_dataset)
    original = body["investigation"]
    incident_id = inc["id"]
    async def fail(bundle, retrieve):
        await asyncio.sleep(0.2)
        raise RuntimeError("Provider temporarily unavailable")
    monkeypatch.setitem(sys.modules, "investigator", types.SimpleNamespace(investigate_incident=fail))
    with TestClient(main.app) as client:
        path = f"/incidents/{incident_id}"
        client.post(path + "/investigate?mode=live")
        running = client.get(path).json()
        assert running["investigating"]
        assert running["successful_investigation"]["id"] == original["id"]
        failed = _wait(client, incident_id)
        assert failed["investigation"]["status"] == "failed"
        assert failed["successful_investigation"]["report"] == original["report"]
        assert client.get("/graph", params={"incident_id": incident_id}).json()["root_cause"] == original["report"]["root_cause"]["service"]
        review = client.post(path + "/review", json={"decision": "approved", "investigation_id": original["id"]})
        assert review.status_code == 200
        assert review.json()["investigation_id"] == original["id"]
        assert client.post(path + "/review", json={"decision": "approved", "investigation_id": "invalid"}).status_code == 409
        client.post(path + "/investigate?mode=mock")
        completed = _wait(client, incident_id)
        assert completed["successful_investigation"]["id"] == completed["investigation"]["id"]
        assert completed["successful_investigation"]["id"] != original["id"]
        assert completed["reviews"][0]["investigation_id"] == original["id"]
