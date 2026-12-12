import asyncio
import json as jsonlib

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import investigator as engine
import investigation_adapter as adapter
import main
from conftest import run_dataset
from storage import get_storage
from test_demo_recording import _records
from test_investigation import _wait


def candidate(service):
    return dict(service=service, description="Possible originating failure", supporting_evidence_ids=[],
                contradictory_evidence_ids=[], missing_evidence=[])


def diagnosis(bundle, service, eid):
    return dict(incident_id=bundle["incident_id"], summary="Observed failures on the request path.",
                root_cause=dict(service=service, description="Failed operation", confidence="medium", evidence_ids=[eid]),
                hypotheses=[dict(service=service, description="Originating failure", reason="Observed failed span",
                                 status="supported", evidence_ids=[eid])],
                failure_propagation=[], recommendations=["Inspect the failing operation."], limitations=[])


@pytest.mark.parametrize("scenario", ["auth", "pool"])
def test_live_api_with_simulated_provider(monkeypatch, auth_dataset, scenario):
    run_dataset(auth_dataset if scenario == "auth" else _records(), tail=45)
    inc, = get_storage().list_incidents()
    service = "auth-service" if scenario == "auth" else "postgresql-pool"
    calls = []
    async def provider(client, url, json):
        payload = jsonlib.loads(json["contents"][0]["parts"][0]["text"])
        b = payload["bundle"]
        calls.append(payload)
        if len(calls) == 1:
            answer = dict(incident_id=b["incident_id"], observed_symptoms=["Failed requests"],
                          hypotheses=[candidate(service), candidate("gateway")],
                          retrieval_requests=[dict(service=service, type="trace", status="ERROR", reason="Find failed spans")])
        else:
            row = next(r for r in b["traces"] if service in (r["service"], r["target_service"]) and r["status"] == "ERROR")
            answer = diagnosis(b, service, row["id"])
            intermediates = ["order-service"] if scenario == "pool" else []
            answer["failure_propagation"] = [service, *intermediates, "gateway"]
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"text": jsonlib.dumps(answer)}]}}]})
    monkeypatch.setattr(httpx.AsyncClient, "post", provider)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    path = "/incidents/" + inc["id"] + "/investigate?mode=live"
    with TestClient(main.app) as client:
        assert client.post(path).status_code == 202
        assert _wait(client, inc["id"])["investigation"]["status"] == "failed"
        monkeypatch.setenv("GEMINI_API_KEY", "test-only")
        assert client.post(path).status_code == 202
        body = _wait(client, inc["id"])
    inv = body["investigation"]
    assert inv["status"] == "completed", inv["error"]
    assert len(calls) == 2 and calls[1]["retrieval"][0]["returned"] > 0
    assert inv["report"]["root_cause"]["service"] == service
    assert not body["incident"].get("investigation_error")
    assert inv["report"]["failure_propagation"][0] == service
    assert not inv["evidence_check"]["missing"]
    if scenario == "pool":
        assert any("baseline unavailable" in s for s in inv["report"]["limitations"])


def test_unsupplied_reference_and_incomplete_evidence(auth_dataset):
    run_dataset(auth_dataset)
    eid = auth_dataset[0]["id"]
    bundle = {"incident_id": "INC-test", "affected_service": "gateway", "topology": {"services": ["gateway"], "edges": []}}
    report = diagnosis(bundle, "gateway", eid)
    report["root_cause"]["evidence_ids"].extend([eid, "invented"])
    report["failure_propagation"] = ["unknown", "gateway"]
    result = engine._verify(report, bundle, {})
    assert result["root_cause"]["service"] is None
    assert result["hypotheses"][0]["status"] == "inconclusive"
    assert result["failure_propagation"] == []
    assert result["verification"]["invalid_references"] == [eid, "invented"]
    check = adapter.check_references(result, set())
    assert check["status"] == {eid: "unsupplied", "invented": "missing"}
    assert adapter.check_references(result, set(), {eid})["status"][eid] == "verified_retrieved"


def test_schema_and_service_guards():
    b = {"incident_id": "INC-test", "topology": {"services": ["gateway"]}, "affected_service": "gateway"}
    for key, value in [("status", "certain"), ("confidence", 0.99)]:
        raw = diagnosis(b, "gateway", "id")
        (raw["hypotheses"][0] if key == "status" else raw["root_cause"])[key] = value
        with pytest.raises(ValidationError):
            engine.Diagnosis.model_validate(raw)
    with pytest.raises(ValidationError):
        engine.Diagnosis.model_validate({})
    for change in [{"incident_id": "wrong"}, {"root_cause": diagnosis(b, "unknown", "id")["root_cause"]}]:
        with pytest.raises(ValueError):
            engine._verify(dict(diagnosis(b, "gateway", "id"), **change), b, {})
    query = dict(service="gateway", type="log", reason="inspect errors", level="ERROR")
    for change in [{"url": "https://example.com"}, {"type": "sql"}, {"limit": 21}]:
        with pytest.raises(ValidationError):
            engine.Query.model_validate(dict(query, **change))
    with pytest.raises(ValidationError):
        engine.Plan.model_validate(dict(incident_id="id", observed_symptoms=[], hypotheses=[candidate("gateway")],
                                        retrieval_requests=[query] * 4))


@pytest.mark.parametrize("status", [200, 401, 404, 429, 503])
def test_provider_errors_do_not_expose_response(status):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda req: httpx.Response(status, text="secret-marker"))) as client:
            client.deadline = engine.time.monotonic() + 30
            client.retries = 2
            with pytest.raises((RuntimeError, ValueError)) as error:
                await engine._generate(client, "https://example.test", "plan", {}, engine.Plan)
            assert "secret-marker" not in str(error.value)
    asyncio.run(run())

@pytest.mark.parametrize("statuses,fallback,expected", [
    ([503, 200], "", ["primary", "primary"]),
    ([429, 500, 200], "backup", ["primary", "primary", "backup"]),
    ([502, 503, 504], "", ["primary"] * 3),
    ([401], "backup", ["primary"]),
    ([400], "backup", ["primary"]),
])
def test_provider_backoff_and_fallback(monkeypatch, statuses, fallback, expected):
    import time
    calls, delays = [], []
    async def sleep(delay):
        delays.append(delay)
    monkeypatch.setattr(engine.asyncio, "sleep", sleep)
    monkeypatch.setattr(engine.random, "uniform", lambda *_: 0)
    def handler(req):
        calls.append(req.url.path.split("/")[-1].split(":")[0])
        return httpx.Response(statuses[len(calls)-1], headers={"Retry-After": "3"})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            client.deadline = time.monotonic() + 60
            client.fallback_model = fallback
            response = await engine._request(client, "https://example.test/models/primary:generateContent", {})
            assert response.status_code == statuses[-1]
    asyncio.run(run())
    assert calls == expected
    assert delays == [3] * (len(expected)-1)


def test_retry_after_exceeds_budget(monkeypatch):
    import time
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda req: httpx.Response(503, headers={"Retry-After": "120"}))) as client:
            client.deadline = time.monotonic() + 15
            await engine._request(client, "https://example.test/models/test:generateContent", {})
            assert client.provider_requests == 1
    asyncio.run(run())
