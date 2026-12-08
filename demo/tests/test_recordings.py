import json
from pathlib import Path
from uuid import UUID

from scripts.merge_recordings import read_records


def test_merge_excludes_derived_files_and_partial_lines(tmp_path):
    def row(timestamp):
        return json.dumps({"id": "e", "timestamp": f"2026-01-01T00:00:0{timestamp}Z"})
    (tmp_path / "gateway.jsonl").write_text(row(2) + "\n" + '{"unfinished":')
    (tmp_path / "user-service.jsonl").write_text(row(1) + "\n")
    (tmp_path / "full_incident.jsonl").write_text("ignore generated dataset")
    records = read_records(tmp_path)
    assert [r["timestamp"] for r in records] == ["2026-01-01T00:00:01Z", "2026-01-01T00:00:02Z"]


def test_captured_incident():
    directory = Path(__file__).resolve().parents[1] / "recordings"
    def read(name):
        return [json.loads(line) for line in (directory / f"{name}.jsonl").read_text().splitlines()]

    full = read("full_incident")
    phases = [read(name) for name in ("healthy", "fault", "recovery")]
    assert full == [r for phase in phases for r in phase]
    assert len({UUID(r["id"]) for r in full}) == len(full)
    assert [r["timestamp"] for r in full] == sorted(r["timestamp"] for r in full)
    for rows, expected in zip(phases, [200, 502, 200]):
        codes = {(r["attributes"]["route"], r["value"]) for r in rows
                 if r["service"] == "gateway" and r.get("name") == "http_status_code"}
        assert codes == {("/orders", expected), ("/auth", 200), ("/users", 200)}
        pool = [r["value"] for r in rows if r.get("name") == "pool_utilization"]
        assert pool and (all(v == 100 for v in pool) if expected == 502 else min(pool) < 100)
        traces = [r for r in rows if r["type"] == "trace"]
        ids = {(r["trace_id"], r["span_id"]) for r in traces}
        assert all(not r["parent_span_id"] or (r["trace_id"], r["parent_span_id"]) in ids for r in traces)
        assert all(r["duration_ms"] >= 0 for r in traces)
