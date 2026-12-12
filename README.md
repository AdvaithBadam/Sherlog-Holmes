# Sherlog Holmes

**From symptoms to source.** Sherlog Holmes investigates incidents in cloud-native microservices. It collects logs, metrics and distributed traces, detects abnormal behaviour, maps service dependencies, retrieves targeted evidence and asks an AI investigation engine for the probable root cause. The dashboard then shows that diagnosis together with the evidence behind it.

CODERED'26, Track 01 (Niveus Solutions, PS02), team DoomBots.

| Part | Owner | Location |
|---|---|---|
| Core backend, detection, dependency graph, evidence retrieval, dashboard | Person 2 | `backend/` (except the Gemini engine), `frontend/`, `tools/`, `tests/` |
| Gemini investigation engine | Advaith | `backend/investigator.py` |
| Demo microservices, PostgreSQL, fault injection, traffic | Person 3 | `demo/`, `docker-compose.yml` |

The integration contracts for both teammates are in **[docs/CONTRACTS.md](docs/CONTRACTS.md)**.

---

## Windows prototype rehearsal

Use 64-bit CPython 3.13 alongside your system Python 3.14. The pinned Pydantic Core
2.27.2 has a Windows CPython 3.13 wheel. The demo image supplies its own Python 3.12.
Use Node 22 and start each terminal in the repository root.

**Backend terminal** (PowerShell). Select the installed CPython interpreter explicitly.
Enter the key at the masked prompt. The key stays in this terminal's process environment.

```powershell
$python = "$env:LOCALAPPDATA\Python\pythoncore-3.13-64\python.exe"
if (Test-Path $python) { & $python -m venv .venv } else { py -3.13 -m venv .venv }
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
$env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Gemini API key' -AsSecureString)).Password
$env:GEMINI_MODEL = 'gemini-3.8-flash'
$env:INVESTIGATION_MODE = 'live'
.\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 0.0.0.0 --port 8000
```

Use the host binding above on a trusted demo network so Docker Desktop containers can reach the receiver.
For an offline rehearsal, skip the key prompt, set `$env:INVESTIGATION_MODE = 'mock'` and start the same server.
The dashboard labels that mode as a heuristic. Changing modes in the environment requires a backend restart.

**Dashboard terminal**

```powershell
cd frontend
npm.cmd ci
npm.cmd run dev
```

Open http://localhost:3000. For the recorded demo, open **Demo controls**, choose
`demo/recordings/full_incident.jsonl`, choose **2× real time**, and start replay. After replay
finishes (about 32 seconds), select the new incident and click **Investigate**.
Check the Gemini mode label, hypotheses, propagation and individual evidence records.
The shipped recording has insufficient pre-incident request baseline for a measured change.

**Live microservices**. Use a separate run after the previous incident resolves.
The Compose default sends telemetry to `http://host.docker.internal:8000/telemetry`.
Keep `TELEMETRY_HTTP_ENABLED=true` and verify the dashboard receives live records.
In another PowerShell terminal run:

```powershell
cd demo
if (!(Test-Path .env)) { Copy-Item .env.example .env }
docker desktop start
docker compose up --build -d --wait
docker compose exec -T gateway python scripts/run_demo.py --healthy 90 --fault 24 --recovery 18
```

This CLI generates real traffic, injects the pool fault and releases held connections.
Select the new incident and investigate as above. More manual fault and traffic controls are in [the demo guide](demo/README.md).

**Provider troubleshooting**. For HTTP 400/401/403 check the key, project and model access.
For 404 select a model enabled for the project via `GEMINI_MODEL`. For 429 check the project's
quota and wait for its rate limit to clear. For a timeout, check connectivity and
`INVESTIGATION_TIMEOUT_SECONDS` (default 120). Retry from the incident panel.
Live mode surfaces provider and schema errors. The backend runs two structured reasoning stages
with at most three scoped evidence requests of twenty records each. A verified reference
confirms a supplied record exists in storage. Claim support still requires human review.

Run the backend suite from the repository root with `.\.venv\Scripts\python.exe -m pytest -q tests`.
Provider tests use simulated HTTP responses. A real provider rehearsal requires a valid key.

## macOS / Linux rehearsal

The same steps in bash or zsh. Python 3.9 or newer works with the pinned requirements; use Node 22.
Start each terminal in the repository root.

**Backend terminal.** The key is read without echoing and stays in this terminal's environment.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
printf 'Gemini API key: '; read -rs GEMINI_API_KEY; echo; export GEMINI_API_KEY
export GEMINI_MODEL=gemini-3.8-flash INVESTIGATION_MODE=live
.venv/bin/python -m uvicorn main:app --app-dir backend --host 0.0.0.0 --port 8000
```

For an offline rehearsal, skip the key line and use `export INVESTIGATION_MODE=mock`.

**Dashboard terminal**

```bash
cd frontend
npm ci
npm run dev
```

Then follow the same replay and investigation steps as above. For the live microservices:

```bash
cd demo
[ -f .env ] || cp .env.example .env
docker compose up --build -d --wait
docker compose exec -T gateway python scripts/run_demo.py --healthy 90 --fault 24 --recovery 18
```

Docker Desktop must be running first. Run the backend suite with `.venv/bin/python -m pytest -q tests`.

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

## Reliability rehearsal commands

The latest attempt remains available as `investigation`; the latest completed report is
returned separately as `successful_investigation`. The dashboard preserves that report
during running or failed retries and labels its original investigation ID and completion time.
Reviews submit the displayed investigation ID, including when a newer attempt has failed.

Gemini permits two extra HTTP attempts across both reasoning stages. Transient HTTP
429, 500, 502, 503 and 504 responses use exponential backoff with jitter and respect
Retry-After when the overall investigation deadline allows another attempt.
Set optional `GEMINI_FALLBACK_MODEL` in `backend/.env` to enable a different model
on the second retry. Verify that model in your project's model list before enabling it.
The completed report records the actual models and HTTP request count under
`report.extra.engine`; the dashboard displays the final model. Authentication and
invalid-request failures are surfaced immediately. Provider availability can still prevent a run.

From the repository root, use separate PowerShell terminals.

Backend (loads `backend/.env` containing the key and model settings):

```powershell
$env:INVESTIGATION_MODE = 'live'
.\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 0.0.0.0 --port 8000
```

Frontend:

```powershell
cd frontend
npm.cmd run dev
```

Replay and investigate (keep this terminal open for the polling loop):

```powershell
$api = 'http://localhost:8000'
Invoke-RestMethod -Method Post "$api/replay" -ContentType 'application/json' -Body '{"dataset":"demo/recordings/full_incident.jsonl","speed":2}'
do { Start-Sleep 1; $replay = Invoke-RestMethod "$api/replay/status" } while ($replay.running)
$incident = (Invoke-RestMethod "$api/incidents").incidents[0].id
Invoke-RestMethod -Method Post "$api/incidents/$incident/investigate?mode=live"
do { Start-Sleep 1; $case = Invoke-RestMethod "$api/incidents/$incident" } while ($case.investigating)
$case.investigation | Select-Object id,mode,status,duration_ms,error
```

Open http://localhost:3000 and select the same incident. Inspect hypotheses, evidence,
the actual model, limitations and the recovery status. To explicitly use the offline
heuristic, substitute `?mode=mock` in the investigation command. To make dashboard
buttons use mock mode, restart the backend with `$env:INVESTIGATION_MODE = 'mock'`.

Docker startup and continuous traffic:

```powershell
cd demo
docker desktop start
if (!(Test-Path .env)) { Copy-Item .env.example .env }
docker compose up --build -d --wait
docker compose exec -T gateway python scripts/traffic_generator.py --rate 3 --duration 180
```

After at least 90 seconds of healthy traffic, use another terminal to inject the fault:

```powershell
Invoke-RestMethod -Method Post http://localhost:8004/fault/inject
```

Wait for the new incident in the dashboard and click Investigate. Reset while traffic
continues so recovery produces fresh evidence:

```powershell
Invoke-RestMethod -Method Post http://localhost:8004/fault/reset
Invoke-RestMethod http://localhost:8004/fault/status
```

Stop the application by pressing Ctrl+C in the backend and frontend terminals.
Stop the containers while retaining their database and recordings:

```powershell
cd demo
docker compose stop
```
