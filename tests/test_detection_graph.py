from conftest import run_dataset

import collector
import graph as graph_mod
from storage import get_storage


def test_healthy_traffic_creates_no_incident():
    from simulate import Generator

    gen = Generator("pool_exhaustion", seed=3, rps=6)
    records = []
    t = 1796738400.0
    for _ in range(120):
        records.extend(gen.tick(t, "healthy"))
        t += 1
    events = run_dataset(records)
    assert events == []
    assert get_storage().list_incidents() == []


def test_pool_exhaustion_grouped_into_one_incident_and_resolves(pool_dataset):
    events = run_dataset(pool_dataset)
    incidents = get_storage().list_incidents()
    assert len(incidents) == 1, events
    inc = incidents[0]
    assert inc["affected_service"] == "gateway"  # the user-facing symptom, not a root-cause guess
    assert {"gateway", "order-service", "postgresql-pool"} <= set(inc["affected_services"])
    assert "auth-service" not in inc["affected_services"]
    assert "user-service" not in inc["affected_services"]
    assert inc["severity"] in ("high", "critical")
    assert inc["status"] == "resolved"
    assert [e[1] for e in events] == ["created", "resolved"]
    # detection happens after the fault starts (45 s into the dataset), not before
    assert events[0][0] >= 45


def test_auth_failure_detected(auth_dataset):
    run_dataset(auth_dataset)
    (inc,) = get_storage().list_incidents()
    assert "auth-service" in inc["affected_services"]
    assert "postgresql-pool" not in inc["affected_services"]


def test_graph_static_topology_queries():
    g = graph_mod.build_graph(use_cache=False)
    assert graph_mod.downstream("gateway", g) == ["auth-service", "order-service", "postgresql-pool", "user-service"]
    assert graph_mod.upstream("postgresql-pool", g) == ["gateway", "order-service"]
    assert graph_mod.paths("gateway", "postgresql-pool", g) == [["gateway", "order-service", "postgresql-pool"]]
    assert graph_mod.depth("postgresql-pool", g) == 2


def test_graph_learns_edges_from_traces():
    collector.ingest([
        {"id": "a", "type": "trace", "service": "order-service", "trace_id": "t", "span_id": "1",
         "operation": "GET cache", "target_service": "redis", "duration_ms": 2, "status": "OK"},
        {"id": "b", "type": "trace", "service": "user-service", "trace_id": "t", "span_id": "2",
         "parent_span_id": "9", "operation": "x", "duration_ms": 2, "status": "OK"},
        {"id": "c", "type": "trace", "service": "auth-service", "trace_id": "t", "span_id": "9",
         "operation": "y", "duration_ms": 2, "status": "OK"},
    ])
    g = graph_mod.build_graph(use_cache=False)
    assert g.has_edge("order-service", "redis")
    assert g.edges["order-service", "redis"]["source"] == "observed"
    assert g.has_edge("auth-service", "user-service")
    assert "redis" in graph_mod.downstream("gateway", g)
    assert graph_mod.services_for_trace("t") == ["order-service", "redis", "user-service", "auth-service"] or \
        set(graph_mod.services_for_trace("t")) == {"order-service", "redis", "user-service", "auth-service"}


def test_graph_payload_has_no_root_cause_before_investigation(pool_dataset):
    import stats

    run_dataset(pool_dataset[: len(pool_dataset) // 2], tail=0)
    inc = get_storage().list_incidents()[0]
    end = inc["last_signal_epoch"]
    payload = graph_mod.to_frontend(stats.service_stats(end - 30, end), inc, None)
    nodes = {n["id"]: n for n in payload["nodes"]}
    assert not any(n["probable_root_cause"] for n in nodes.values())
    assert nodes["order-service"]["health"] in ("degraded", "failing")
    assert nodes["auth-service"]["health"] == "healthy"
    assert nodes["user-service"]["health"] == "healthy"
    assert nodes["gateway"]["affected"]
