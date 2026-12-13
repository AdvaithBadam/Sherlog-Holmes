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
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    run_dataset(auth_dataset if scenario == "auth" else _records(), tail=45)
    inc, = get_storage().list_incidents()
    service = "auth-service" if scenario == "auth" else "postgresql-pool"
    calls = []
    async def provider(client, url, json):
        assert url.startswith("https://generativelanguage.googleapis.com/v1beta/models/")
        assert url.endswith(":generateContent")
        assert client.headers["x-goog-api-key"] == "test-only"
        assert json["generationConfig"] == {
            "thinkingConfig": {"thinkingLevel": "LOW"},
            "responseMimeType": "application/json",
            "responseJsonSchema": (engine.Diagnosis if calls else engine.Plan).model_json_schema(),
        }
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


@pytest.mark.parametrize("status,trace_id", [("OK", "same"), ("ERROR", "different"), ("ERROR", "same")])
def test_propagation_requires_connected_failed_trace(status, trace_id):
    chain = ["db", "worker", "gateway"]
    bundle = {"incident_id": "INC-test", "affected_service": "gateway",
              "topology": {"services": chain, "edges": [["gateway", "worker"], ["worker", "db"]]}}
    records = {
        "a": dict(id="a", type="trace", service="worker", target_service="db", trace_id="same", status="ERROR"),
        "b": dict(id="b", type="trace", service="gateway", target_service="worker", trace_id=trace_id, status=status),
    }
    report = diagnosis(bundle, "db", "a")
    report["failure_propagation"] = chain
    verified = engine._verify(report, bundle, records)
    supported = status == "ERROR" and trace_id == "same"
    assert verified["failure_propagation"] == (chain if supported else [])
    assert bool(verified["verification"]["unsupported_claims"]) != supported


def test_normalize_verified_path_to_alert_and_link_only_matching_log():
    bundle = {"incident_id": "INC-test", "affected_service": "worker",
              "topology": {"services": ["db", "worker", "gateway"],
                           "edges": [["gateway", "worker"], ["worker", "db"]]}}
    records = {
        "log": dict(id="log", type="log", service="worker", trace_id="t", level="ERROR",
                    attributes={"error_type": "TimeoutError"}),
        "a": dict(id="a", type="trace", service="worker", target_service="db", trace_id="t", status="ERROR",
                  attributes={"error_type": "TimeoutError"}),
        "b": dict(id="b", type="trace", service="gateway", target_service="worker", trace_id="t", status="ERROR"),
    }
    def verify():
        report = diagnosis(bundle, "db", "log")
        report["failure_propagation"] = ["gateway", "worker", "db"]
        return engine._verify(report, bundle, records)
    result = verify()
    assert result["root_cause"]["evidence_ids"] == ["log", "a"]
    assert result["failure_propagation"] == ["db", "worker"]
    records["b"]["status"] = "OK"
    assert verify()["failure_propagation"] == []
    records["log"]["trace_id"] = "unrelated"
    assert verify()["root_cause"]["service"] is None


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

@pytest.mark.parametrize("schema,stage", [(engine.Plan, "planning"), (engine.Diagnosis, "diagnosis")])
def test_structured_provider_error_is_safe_and_actionable(schema, stage):
    def handler(req):
        assert req.extensions["timeout"]["read"] > 55
        return httpx.Response(400, json={"error": {
            "status": "INVALID_ARGUMENT",
            "message": "Invalid responseJsonSchema field. token=private-data test-only\nrequest body",
            "details": [{"debug": "private details"}],
        }})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     headers={"x-goog-api-key": "test-only"}) as client:
            client.deadline = engine.time.monotonic() + 120
            with pytest.raises(RuntimeError) as exc:
                await engine._generate(client, "https://example.test/models/model:generateContent", "", {}, schema)
            detail = str(exc.value)
            assert f"HTTP 400 ({stage}, model): INVALID_ARGUMENT Invalid responseJsonSchema field" in detail
            assert all(s not in detail for s in ("test-only", "private", "request body"))
            assert client.provider_requests == 1
    asyncio.run(run())


def test_expired_incident_cannot_be_diagnosed_from_alert_alone(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    empty = dict(logs=[], metrics=[], traces=[], comparison_traces=[])
    with pytest.raises(ValueError, match="No retained telemetry"):
        asyncio.run(engine.investigate_incident(empty, None))


def test_expired_case_is_read_only_without_losing_report(auth_dataset):
    run_dataset(auth_dataset, tail=90)
    inc, = get_storage().list_incidents()
    path = "/incidents/" + inc["id"]
    with TestClient(main.app) as client:
        assert client.get(path).json()["incident"]["telemetry_available"]
        assert client.post(path + "/investigate?mode=mock").status_code == 202
        saved = _wait(client, inc["id"])["investigation"]
        assert saved["status"] == "completed"
        get_storage().prune(now=inc["detected_epoch"] + 10**8)
        assert not client.get("/dashboard").json()["incidents"][0]["telemetry_available"]
        assert client.post(path + "/investigate?mode=live").status_code == 410
        detail = client.get(path).json()
        assert not detail["incident"]["telemetry_available"]
        assert detail["investigation"]["id"] == saved["id"]
        assert detail["successful_investigation"]["report"] == saved["report"]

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
