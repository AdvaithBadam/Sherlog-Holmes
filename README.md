# Sherlog Holmes

**From symptoms to source.** Sherlog Holmes investigates incidents in cloud-native microservices. It collects logs, metrics and distributed traces, detects abnormal behaviour, maps service dependencies, retrieves targeted evidence and asks an AI investigation engine for the probable root cause. The dashboard then shows that diagnosis together with the evidence behind it.

CODERED'26, Track 01 (Niveus Solutions, PS02), team DoomBots.

| Part | Owner | Location |
|---|---|---|
| Core backend, detection, dependency graph, evidence retrieval, dashboard | Person 2 | `backend/` (except the two files below), `frontend/`, `tools/`, `tests/` |
| Gemini investigation engine | Advaith | `backend/investigator.py`, `backend/verifier.py` |
| Demo microservices, PostgreSQL, fault injection, traffic | Person 3 | `demo/`, `docker-compose.yml` |

The integration contracts for both teammates are in **[docs/CONTRACTS.md](docs/CONTRACTS.md)**.

---

## Quick start

You need Python 3.9 or newer and Node.js 18 or newer.

### 1. Backend (FastAPI, port 8000)

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --port 8000
```

API docs: <http://localhost:8000/docs>

### 2. Frontend (Next.js, port 3000)

```bash
cd frontend
npm install
npm run dev
```

Dashboard: <http://localhost:3000>. If the backend runs elsewhere, set `NEXT_PUBLIC_API_URL` (for example in `frontend/.env.local`).

### 3. Telemetry

Pick one of these:

- **Synthetic telemetry (no Docker needed).** Healthy for 45 s, then connection-pool exhaustion, then recovery:

  ```bash
  python3 tools/simulate.py --live --scenario pool_exhaustion
  ```

  Also available: `--scenario auth_failure` (a different root cause) and `--scenario healthy`.

- **Replay a recorded dataset.** In the dashboard, open *Demo controls → Replay recorded telemetry*, or run:

  ```bash
  curl -X POST localhost:8000/replay -H 'Content-Type: application/json' -d '{"dataset":"sample_pool_exhaustion.jsonl","speed":2}'
  ```

- **Person 3's demo environment.** Point its telemetry exporter at `POST http://localhost:8000/telemetry`.

When an incident appears, select **Investigate**.

### 4. Tests

```bash
backend/.venv/bin/python -m pytest tests -q
```

---

## Configuration

Copy `.env.example` to `.env` in the repo root. The settings you'll most likely change:

| Variable | Default | Meaning |
|---|---|---|
| `INVESTIGATION_MODE` | `mock` | `mock` uses the built-in heuristic (no AI). `live` calls `backend/investigator.py`. `http` posts to `INVESTIGATOR_URL`. |
| `DEMO_CONTROL_URL` | empty | Base URL of Person 3's controller. Enables the demo buttons. |
| `ERROR_RATE_THRESHOLD`, `LATENCY_THRESHOLD_MS`, `POOL_UTILIZATION_THRESHOLD`, `CONSECUTIVE_FAILURES_THRESHOLD` | 0.10, 1000, 90, 5 | Detection thresholds |
| `DETECTION_WINDOW_SECONDS` | 30 | Rolling window for detection and service health |
| `INCIDENT_MERGE_SECONDS`, `RESOLVE_AFTER_SECONDS` | 120, 30 | Grouping and auto-resolution of incidents |

The dashboard always shows which modes are active: live, simulated or replayed telemetry, and mock or Gemini investigator.

---

## How it works

```text
demo services ──POST /telemetry──► collector ─► SQLite (data/sherlog.db)
                                     │ validate, normalize, dedupe, redact
                                     ▼
                     detector (every 2 s, rolling 30 s window)
                     error rate │ latency │ pool utilization │ consecutive failures
                                     │ groups related signals into one incident
                                     ▼
                     dependency graph (NetworkX: predefined + learned from traces)
                                     ▼
          graph-guided evidence retrieval ─► evidence bundle ─► investigation engine
          (failed traces, focus vs. healthy context,             (mock │ Gemini │ HTTP)
           dedup, baseline comparison, redaction)                     │ may call retrieve_evidence()
                                     ▲                                ▼
                                     └──── reference check ◄──── report
                                                  ▼
                       dashboard (polls /dashboard every 2 s)
```

| Module | Responsibility |
|---|---|
| `backend/collector.py` | Validates and normalizes telemetry: missing fields, aliases, timestamps, duplicates, batch limits |
| `backend/redaction.py` | Redacts credentials and personal data on ingest and again on evidence output |
| `backend/storage.py` | SQLite tables for telemetry, incidents, investigations and reviews; filtering; retention |
| `backend/stats.py` | Per-service health from spans (server spans, or callers' client spans) and metrics; chart time series |
| `backend/detector.py` | Threshold rules, incident grouping, severity, auto-resolution |
| `backend/graph.py` | Dependency graph: upstream/downstream, paths, learned edges, frontend payload |
| `backend/retrieval.py` | `retrieve_evidence(...)` and `build_evidence_bundle(incident)` |
| `backend/timeline.py` | Chronological timeline built from telemetry |
| `backend/investigation_adapter.py` | Runs the engine (mock, live or http), with timeouts, a cap on evidence requests and report normalization; checks every cited evidence id |
| `backend/mock_investigator.py` | Transparent heuristic that stands in for the AI engine (clearly labelled) |
| `backend/replay.py` | Replays JSONL datasets through the ingestion pipeline |
| `backend/demo_proxy.py` | Forwards demo control buttons to Person 3's controller |
| `tools/simulate.py` | Synthetic telemetry generator and dataset writer |

### Design rules

- **The detector only sees telemetry.** Neither the detector nor the engine is told which fault was injected.
- **The affected service is the user-facing symptom.** The incident's `affected_service` is the alerting service closest to the gateway, never a root-cause guess.
- **The root cause comes only from a completed investigation.** The graph marks a probable origin only after the investigation has completed, and the dashboard labels it *probable, pending human review*.
- **Cited evidence must exist.** An id with no matching stored telemetry record is shown as **Unverified**.
- **Approve and Reject only record a decision.** Nothing is ever executed.

### Main endpoints

| Method | Path | Purpose |
|---|---|---|
| POST | `/telemetry` | Ingest a record, a list, or `{"records": [...]}` |
| GET | `/telemetry` | Query with filters: `service`, `type`, `trace_id`, `start`, `end`, `name`, `level`, `status`, `limit` |
| GET | `/dashboard` | One call for the dashboard: overview, services, graph, incidents, modes |
| GET | `/services`, `/services/{id}` | Service health; detail with logs, traces and incidents |
| GET | `/graph`, `/graph/paths` | Dependency graph; paths between services |
| GET | `/metrics/timeseries` | Latency, error rate and pool utilization series, with incident markers |
| GET | `/incidents`, `/incidents/{id}` | Incidents; detail with investigation, evidence, timeline and reviews |
| GET | `/incidents/{id}/evidence-bundle` | The exact bundle sent to the engine |
| POST | `/incidents/{id}/investigate` | Starts an investigation (202). Returns 409 if one is already running. |
| POST | `/incidents/{id}/review` | Records an approve/reject decision |
| GET, POST | `/evidence/{id}`, `/evidence/query` | Single record; filtered retrieval for the engine |
| POST | `/replay`, `/replay/stop`; GET `/replay/status`, `/replay/datasets` | Replay |
| POST | `/demo/{start-traffic,stop-traffic,inject-fault,reset}` | Demo controller proxy |
| POST | `/admin/reset` | Clears all stored data (development only) |

---

## Sample data

| File | Contents |
|---|---|
| `data/sample_pool_exhaustion.jsonl` | About 4.5k records: healthy, then pool exhaustion, then recovery |
| `data/sample_auth_failure.jsonl` | About 4.7k records: healthy, then the auth signing key becomes unavailable, then recovery |
| `data/sample_incident.json` | An example investigation report in the expected format |

To regenerate the datasets: `python3 tools/simulate.py --scenario pool_exhaustion --out data/sample_pool_exhaustion.jsonl`.

## Status

The Status section of the latest hand-off notes covers what has been verified and what still waits on the teammates' components (the real exporter, the Gemini engine and the demo controller).
