# Sherlog Holmes: integration contracts

This file covers what the core platform (Person 2) expects from, and offers to, the other two parts of the project:

- **[Telemetry contract](#1-telemetry-contract-person-3)**: what the demo environment sends (Person 3).
- **[Investigation engine contract](#2-investigation-engine-contract-advaith)**: how the Gemini engine is called and what it returns (Advaith).
- **[Demo control contract](#3-demo-control-contract-person-3)**: the optional buttons that drive the demo environment (Person 3).

Interactive API docs (Swagger) are served by the backend at `http://localhost:8000/docs`.

---

## 1. Telemetry contract (Person 3)

### Endpoint

```
POST http://localhost:8000/telemetry
Content-Type: application/json
```

The body can be:

- a single record,
- a JSON array of records (recommended: batch every 0.5–2 s, up to 5,000 per request), or
- `{"records": [...]}`.

The response always has status 200 for a well-formed batch. Each record is validated on its own, so one bad record never rejects the rest:

```json
{ "accepted": 120, "duplicates": 3, "rejected": [{ "index": 7, "id": "…", "error": "value: Field required" }] }
```

You can send an optional `X-Sherlog-Source` header (`live`, `simulator`, …) to label where the data comes from in the dashboard. It defaults to `live`.

### Record formats

These are the formats from the brief, unchanged.

```jsonc
// log
{ "id": "uuid", "type": "log", "timestamp": "2026-12-08T14:00:00Z", "service": "order-service",
  "trace_id": "request-trace-id", "level": "ERROR",
  "message": "Database connection acquisition timed out", "attributes": { "error_type": "PoolTimeout" } }

// metric
{ "id": "uuid", "type": "metric", "timestamp": "2026-12-08T14:00:00Z", "service": "postgresql-pool",
  "trace_id": null, "name": "pool_utilization", "value": 100, "unit": "percent",
  "attributes": { "active_connections": 5, "max_connections": 5 } }

// trace (one record per span)
{ "id": "uuid", "type": "trace", "timestamp": "2026-12-08T14:00:00Z", "service": "order-service",
  "trace_id": "request-trace-id", "span_id": "span-id", "parent_span_id": "parent-span-id",
  "operation": "acquire_db_connection", "target_service": "postgresql-pool",
  "duration_ms": 2000, "status": "ERROR", "attributes": { "error_type": "PoolTimeout" } }
```

Service ids: `gateway`, `auth-service`, `user-service`, `order-service`, `postgresql-pool`.

### What the platform relies on

| Need | Why | How to provide it |
|---|---|---|
| **A server span for each request a service handles**: `target_service` empty, `status` OK/ERROR, `duration_ms`, `attributes.http_status_code` | Error rate and latency per service | In the gateway, auth, user and order services, wrap each incoming request in one span |
| **A client span for each outgoing call**: `target_service` set to the callee | Dependency edges, and health of services that emit no spans (the pool) | e.g. gateway: `operation: "proxy order-service", target_service: "order-service"`; order-service: `operation: "acquire_db_connection", target_service: "postgresql-pool"` |
| **`parent_span_id` linking spans of one request** | Failed-trace trees in the evidence bundle | Propagate `trace_id` and the parent span id across HTTP calls, e.g. `traceparent` or `X-Trace-Id` / `X-Parent-Span-Id` headers |
| **`pool_utilization` metric (percent)** on `postgresql-pool`, every ~5 s | Saturation detection and the pool chart | `100 * active / max`, with `attributes.active_connections` and `attributes.max_connections` |
| ERROR/WARN logs carrying `trace_id` | Evidence and timeline | Log when a request fails, with the error type |

A span with `attributes.http_status_code >= 500` is treated as an error even if `status` says OK.

### Recommended metric names (optional but used if present)

| name | unit | meaning |
|---|---|---|
| `pool_utilization` | percent | active / max connections × 100 |
| `pool_active_connections` | connections | |
| `pool_waiting_requests` | requests | callers waiting for a connection |
| `request_latency_ms` | ms | average request latency over the emission interval |
| `http_error_rate` | percent | 5xx share over the emission interval |
| `http_request_count` | requests | requests in the interval |

Aliases such as `latency_ms`, `error_rate` and `db_pool_utilization` are mapped automatically. If a service sends no spans, these metrics are used for its health instead.

### Compatibility with the demo environment (`feature/demo-environment`)

This was checked against `demo/TELEMETRY.md` and a real recording, `demo/recordings/full_incident.jsonl`. It works as-is, with no changes needed on the demo side:

- All 2,089 records were accepted, sent one JSON object per POST as the exporter does. Ingestion took p99 7.6 ms per request, well inside the exporter's 1 s timeout. A retried record is reported as a duplicate, not stored twice.
- `request_latency` is mapped to `request_latency_ms`, `WARNING` to `WARN`, and `attributes.status_code` to `http_status_code`. The `http_status_code`, `active_connections`, `idle_connections`, `total_connections` and `max_connections` metrics are stored and searchable.
- Generic span names (`handle_request`, `downstream_http`) are shown as `METHOD /route` in the timeline.
- Result: one incident (INC-001), affecting gateway, order-service and postgresql-pool; auth and user stayed healthy. The mock investigator traced it to postgresql-pool, with propagation `postgresql-pool → order-service → gateway`. The incident auto-resolved after recovery.
- Once `demo/` is merged, the dashboard's Replay menu lists `demo/recordings/*.jsonl` too. A copy of the full recording is kept in `tests/fixtures/` as a regression test.

### Normalization and limits

- A missing `id` is replaced by a content hash, so retrying the same record is still deduplicated. A missing `timestamp` becomes the receive time. `attributes` may be omitted.
- Timestamps may be ISO-8601 (`Z` or an offset) or epoch seconds, milliseconds or nanoseconds.
- Unknown top-level fields are moved into `attributes`.
- Service aliases are mapped, for example `api-gateway` → `gateway` and `postgres` → `postgresql-pool`.
- Credentials and personal data are redacted on ingest: passwords, tokens, `Authorization` headers, DSN credentials, API keys, emails and card-like numbers.
- Telemetry older than `RETENTION_MINUTES` (60) is pruned, and storage is capped at `MAX_RECORDS` (200,000).

### Recorded datasets for replay

Save recorded telemetry as JSONL (one record per line) in `data/`. The dashboard's *Demo controls → Replay* can then play it back, or you can call `POST /replay {"dataset": "<file>.jsonl", "speed": 1}`. Timestamps are shifted to "now", so detection behaves exactly as it does live.

---

## 2. Investigation engine contract (Advaith)

### Recommended: in-process Python function

Create `backend/investigator.py` exposing:

```python
async def investigate_incident(evidence_bundle: dict, retrieve_evidence) -> dict:
    ...
```

A plain synchronous `def` also works: the backend runs it in a worker thread and passes a synchronous `retrieve_evidence`.

Enable it with `INVESTIGATION_MODE=live`. Read `GEMINI_API_KEY` from the environment inside your module; the core platform never sees it.

### `retrieve_evidence(**filters)`: request more evidence

```python
records = await retrieve_evidence(
    service="order-service",          # str or list; matches the emitting service OR a span's target_service
    type="log",                        # "log" | "metric" | "trace" (or a list)
    start="2026-12-08T14:00:00Z",      # ISO-8601 or epoch seconds
    end="2026-12-08T14:01:00Z",
    trace_id=None,
    metric_name=None,                  # e.g. "pool_utilization"
    level=None,                        # "ERROR" or "ERROR,WARN"
    status=None,                       # span status "ERROR" | "OK"
    contains=None,                     # substring search in message/payload
    limit=50,                          # capped at MAX_EVIDENCE_PER_REQUEST (100)
)
```

- Returns redacted records in the telemetry format above, oldest first. Their `id`s can be cited.
- Each investigation may make up to `MAX_EVIDENCE_REQUESTS` (10) calls. After that the function returns `[]`.
- Every call is logged and shown on the dashboard as "additional evidence requested by the engine".
- Bad filters return `[]` and never raise.

### Evidence bundle (input), `bundle_version: "1.0"`

To see a real one, open `GET /incidents/{id}/evidence-bundle` after an investigation, or add `?fresh=true` before one.

```jsonc
{
  "bundle_version": "1.0",
  "incident_id": "INC-001",
  "affected_service": "gateway",               // user-facing symptom (most upstream alerting service), NOT a root-cause guess
  "alert": "Elevated error rate on API Gateway: 17.8% of 178 requests (threshold 10.0%)",
  "severity": "critical",
  "detected_at": "…",
  "time_window":     { "start": "…", "end": "…" },
  "baseline_window": { "start": "…", "end": "…" },   // the 60 s before the incident, for comparison
  "signals": [ { "service", "rule", "description", "first_seen", "last_seen", "peak_value", "threshold", "evidence_ids" } ],
  "topology":     { "services": [...], "edges": [["gateway","order-service"], ...] },
  "dependencies": [["gateway","order-service"], ["order-service","postgresql-pool"], ...], // subgraph relevant to this incident
  "focus_services":   ["gateway", "order-service", "postgresql-pool"], // on failed traces / alerting (topology order)
  "context_services": ["auth-service", "user-service"],                // healthy neighbours, for ruling hypotheses out
  "service_health": {
    "order-service": { "role": "focus",
      "incident": { "health", "status_label", "request_count", "error_rate", "avg_latency_ms", "p95_latency_ms", "error_logs", "utilization" },
      "baseline": { … same fields … } }
  },
  "logs": [ { …log record…, "occurrences": 138, "first_seen": "…", "last_seen": "…", "duplicate_ids": ["…"] } ], // deduplicated by message template
  "metrics": [ …raw metric records: last baseline point, first threshold breach, peak, latest… ],
  "metric_summaries": [ { "service", "metric", "unit", "baseline_mean", "incident_mean", "incident_max", "last_value",
                          "threshold", "first_breach_at", "first_breach_id", "peak_id", "samples" } ],
  "traces": [ …all spans of up to 6 diverse failed traces through the affected service… ],
  "comparison_traces": [ …spans of successful traces (healthy neighbours + one pre-incident trace)… ],
  "span_summaries": [ { "service", "operation", "target_service",
                        "baseline": { "count", "errors", "avg_ms" },
                        "incident": { "count", "errors", "avg_ms", "error_rate" }, "sample_error_id" } ],
  "timeline": [ { "time", "service", "kind", "title", "detail", "evidence_id", "severity" } ],
  "notes": [ "…how to read the bundle…" ],
  "retrieval_stats": { "records_in_window", "records_included", "record_reduction_pct",
                       "approx_bundle_tokens", "approx_raw_window_tokens", "token_reduction_pct" }
}
```

Every record has a unique `id`. Cite those ids as evidence.

### Report (output)

Return a dict shaped like this. Missing fields get safe defaults, and unknown fields are kept under `extra`.

```jsonc
{
  "incident_id": "INC-001",
  "summary": "Order requests are failing due to database connection pool exhaustion.",
  "root_cause": {
    "service": "postgresql-pool",          // a service id (aliases accepted)
    "description": "Connection pool exhaustion",
    "confidence": "high",                  // high | medium | low (a 0–1 or 0–100 number is also accepted)
    "evidence_ids": ["<metric id>", "<log id>", "<span id>"]
  },
  "hypotheses": [
    { "description": "Gateway malfunction", "status": "rejected",   // supported | rejected | inconclusive
      "reason": "Requests are forwarded to the Order Service.", "evidence_ids": ["…"] }
  ],
  "failure_propagation": ["postgresql-pool", "order-service", "gateway"],  // origin first, symptom last
  "recommendations": ["Inspect unreleased database connections", "Review connection pool configuration"],
  "verification": { "valid_references": [], "invalid_references": [], "unsupported_claims": [] },
  "limitations": ["…"]
}
```

What the platform does with it:

- **Reference check.** Every `evidence_id` in `root_cause` and `hypotheses` is resolved against stored telemetry and given one status:
  - `verified`: the record exists and was in the evidence bundle.
  - `verified_retrieved`: the record exists and the engine fetched it through `retrieve_evidence` / `POST /evidence/query`.
  - `unsupplied`: the record exists, but the engine was never given it (shown as **Unverified**).
  - `missing`: no such record (shown as **Unverified**).
  In live mode, ids the engine lists in `verification.invalid_references` are also treated as unverified. Reports saved before this check show `verified_outside_bundle`.
- **Unsupported claims.** A supported hypothesis without evidence, or a root cause that cites none, is listed under *Limitations*. Your own `verification` block is shown as well.
- **Graph display.** `root_cause.service` gets the "Probable origin" ring and `failure_propagation` draws the red propagation path, but only after the investigation completes.
- **Failures.** Timeouts (`INVESTIGATION_TIMEOUT_SECONDS`, 120), exceptions and non-dict results mark the investigation as failed. The error is shown, and the user can retry.

### Alternative: separate HTTP service

Set `INVESTIGATION_MODE=http` and `INVESTIGATOR_URL=http://localhost:9000/investigate`. The backend then sends:

```
POST {INVESTIGATOR_URL}
{ "evidence_bundle": {…}, "evidence_query_url": "http://localhost:8000/evidence/query", "incident_id": "INC-001" }
```

`evidence_query_url` is built from `PUBLIC_API_URL` (default `http://localhost:8000`); set it when the engine reaches the backend at another address.

Respond with the report, either bare or as `{"report": {…}}`. To request more evidence, call:

```
POST http://localhost:8000/evidence/query
{ "incident_id": "INC-001", "service": "postgresql-pool", "type": "metric", "limit": 20 }
-> { "count": 20, "records": [...] }
```

Passing `incident_id` counts the request against that run's budget (`MAX_EVIDENCE_REQUESTS`) and logs it on the investigation; this applies only while an http-mode run is in progress. In live mode the engine uses the `retrieve_evidence` callback instead.

### Testing your module without the dashboard

```bash
cd backend && source .venv/bin/activate
python - <<'EOF'
import asyncio, json
import storage, collector, detector, retrieval
from timeutil import to_epoch
storage.set_storage(storage.Storage(":memory:"))
recs = [json.loads(l) for l in open("../data/sample_pool_exhaustion.jsonl")]
collector.ingest(recs)
t = to_epoch(recs[0]["timestamp"])
while t < to_epoch(recs[-1]["timestamp"]):
    detector.evaluate(now=t); t += 2
inc = storage.get_storage().list_incidents()[0]
bundle = retrieval.build_evidence_bundle(inc)
import investigator
async def retrieve(**f): return retrieval.retrieve_evidence(**f)
print(json.dumps(asyncio.run(investigator.investigate_incident(bundle, retrieve)), indent=2))
EOF
```

`backend/mock_investigator.py` implements the same interface and can serve as a reference.

---

## 3. Demo control contract (Person 3)

The dashboard's *Demo controls* forward to your controller. Set `DEMO_CONTROL_URL` (for example `http://localhost:7000`), and override the paths if yours differ:

| Dashboard button | Backend endpoint | Forwards to (default path) |
|---|---|---|
| Start traffic | `POST /demo/start-traffic` | `POST {DEMO_CONTROL_URL}/traffic/start` |
| Stop traffic | `POST /demo/stop-traffic` | `POST {DEMO_CONTROL_URL}/traffic/stop` |
| Inject fault | `POST /demo/inject-fault` | `POST {DEMO_CONTROL_URL}/fault/inject` |
| Reset environment | `POST /demo/reset` | `POST {DEMO_CONTROL_URL}/fault/reset` |

Any 2xx response counts as success. The response body is shown to the operator. Detection and the investigation engine never see these calls.
