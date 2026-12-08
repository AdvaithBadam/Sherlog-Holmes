# Demo telemetry contract

The provisional wire format is shared by the HTTP exporter and the five JSONL streams. Each HTTP request carries one UTF-8 JSON object in a `POST` with `Content-Type: application/json`. A 2xx response acknowledges the event. The ingestion URL is configurable. Evidence can arrive out of order across services and sinks.

## Record fields

| Field | Meaning |
| --- | --- |
| `id` | UUIDv4 evidence identifier, preserved across HTTP, raw streams and phase files. |
| `type` | `log`, `metric` or `trace`. |
| `timestamp` | UTC event completion or sample time, ISO 8601 with a trailing `Z` and microseconds. |
| `service` | `gateway`, `auth-service`, `user-service`, `order-service` or `postgresql-pool`. |
| `trace_id` | Shared request identifier. Periodic pool samples use JSON null. |
| `attributes` | Optional object of operation-specific fields. Receivers should tolerate additional keys. |

| Type | Additional fields |
| --- | --- |
| `log` | `level` (INFO, WARNING or ERROR), `message`, optional `attributes`. Failure evidence includes the observed exception class when available. |
| `metric` | `name`, numeric `value`, `unit`, optional `attributes`. Each HTTP metric is one observation. |
| `trace` | `span_id`, nullable `parent_span_id`, `operation`, nullable `target_service`, numeric `duration_ms`, `status` (OK or ERROR), and `attributes`. |

## Correlate a request

Join on `trace_id`, then link each `parent_span_id` to its parent's `span_id` within the trace. A caller can supply `X-Trace-ID` and `X-Parent-Span-ID` using 1–64 letters, digits, hyphens or underscores. A missing or invalid trace ID gets a fresh UUID-based ID. The HTTP response carries `X-Trace-ID`. An incoming parent can refer to a span outside the demo.

| Span owner | Operation | Parent | Evidence |
| --- | --- | --- | --- |
| gateway | `handle_request` | Incoming parent or null | Gateway response code, method, route and target. |
| gateway | `downstream_http` | Gateway request | Actual downstream status, or the transport exception class if there was no response. |
| order-service, auth-service or user-service | `handle_request` | Gateway HTTP call | Actual service response code, method and route. Direct calls can start a new root. |
| order-service | `acquire_db_connection` | Order request | Elapsed pool checkout and exception type on failure. Target is `postgresql-pool`. |
| order-service | `query_orders` | Order request | Elapsed SQL execution. The span exists only when checkout succeeds and execution starts. |

Each operation measures elapsed time with a monotonic clock. A gateway 502, downstream 503 and acquisition `TimeoutError` can therefore be separate observations in one trace. The Order Service emits the acquisition error log with the pool counts observed at failure. The pool identifier describes application-side connection capacity. PostgreSQL server availability has its own Compose health check.

## Metrics

| Producer | Name | Unit | Interpretation |
| --- | --- | --- | --- |
| HTTP service | `request_latency` | `ms` | Elapsed request handling through response creation. |
| HTTP service | `http_status_code` | `code` | Actual response status. Group by service and route to calculate error rates. |
| postgresql-pool | `active_connections` | `connections` | Current pool size minus idle connections. |
| postgresql-pool | `idle_connections` | `connections` | Open connections available for checkout. |
| postgresql-pool | `total_connections` | `connections` | Current number of open pool connections. |
| postgresql-pool | `max_connections` | `connections` | Configured pool capacity. |
| postgresql-pool | `pool_utilization` | `percent` | 100 × active / max. The same sample's four counts are in `attributes`. |

Pool samples occur about every two seconds and share the `postgresql-pool` service identifier. Correlate them with request events by timestamp. HTTP attributes include `method`, `route` and `status_code`. Gateway request attributes include `target_service` and, when a downstream response was received, `downstream_status_code`.

## Delivery and privacy

Only the three business routes generate HTTP evidence. Control calls, health polling, request bodies, query strings, user records, authorization headers and database credentials are excluded. The phase label appears in dataset filenames only. The backend can ingest the combined incident without labels or access to the control API.

Each process owns bounded disk and HTTP queues. Request handlers enqueue evidence without waiting for disk or network I/O. The file worker appends batches in a background thread. The HTTP worker reuses a client with a one-second timeout per HTTPX timeout category. After a failed attempt it drops HTTP events during a one-second cooldown and tries again with new traffic. Overflows and export failures increment per-sink counters reported to process stderr. Shutdown allows up to four seconds for queued events to drain. For offline replay, deduplicate on `id`.

`shared/telemetry.py` constructs the common envelope in `record()` and sends it in `Exporter.send_http()`. Change the former to update both formats or adapt the latter for an HTTP-only ingestion wrapper. The trace helper and request middleware live in `shared/tracing.py` and `shared/middleware.py`. Actual examples are available in [the captured incident](recordings/full_incident.jsonl).
