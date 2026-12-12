<div align="center">

# 🔍 Sherlog Holmes

**From symptoms to source.**

AI-assisted root-cause analysis for cloud-native microservices.<br>
Sherlog Holmes watches logs, metrics and traces, spots the incident, follows the dependency graph to the evidence that matters, and asks Gemini to explain what actually broke.

CODERED'26 · Track 01 (Niveus Solutions, PS02) · Team DoomBots

</div>

![Sherlog Holmes dashboard during a live incident](docs/screenshots/dashboard.png)

---

## The problem

When a checkout page starts throwing 502s, the alert fires on the **API Gateway**, the service users talk to. The real cause is usually several hops away: a saturated database pool, an expired signing key, a slow downstream call. Engineers lose the first stretch of an outage scrolling through thousands of log lines from every service, trying to work out which red graph came first.

Sherlog Holmes does that legwork. It separates the **symptom** (where users feel it) from the **probable origin** (where it started) and shows the evidence for every step of the reasoning.

## What you see

### 1. A live view of every service

The dashboard above polls the backend every two seconds. Each service card shows its health from the last 30 seconds of telemetry: error rate, latency and, for the database, connection-pool utilization. When a detection rule trips, an incident appears on the right with its severity and the user-facing service that raised it. The charts at the bottom mark the moment of detection.

### 2. The diagnosis drawn onto the graph

![Dependency graph with the failure path highlighted](docs/screenshots/diagnosis-graph.png)

After you click **Investigate**, the probable origin is outlined in brass and the failure path is drawn as a red thread back up to the gateway. Here the pool exhausted, Order Service timed out waiting for connections, and the gateway returned 502/503s.

### 3. A root cause you can check

![Probable root cause and failure propagation](docs/screenshots/root-cause.png)

The case panel states the probable root cause, the engine's reported confidence and how many cited evidence records were verified against storage. It is always labelled **pending human review**. The propagation strip reads left to right from origin to symptom. Graph-guided retrieval sent the model **57 of 2,089 records** from the incident window, about 97% fewer tokens than dumping everything.

### 4. Hypotheses and a timeline built from telemetry

![Hypotheses considered and incident timeline](docs/screenshots/hypotheses-timeline.png)

The engine lists every hypothesis it weighed, marks each as supported, rejected or inconclusive, and links the evidence ids behind it. The timeline next to it is built straight from stored telemetry, not from the model, so you can see the order of events for yourself.

### 5. Evidence, remediation and a human decision

![Evidence board, remediation and limitations](docs/screenshots/evidence-remediation.png)

The evidence board groups cited records into logs, metrics and traces. Any id the model cites that does not exist in storage is flagged as **Unverified**. The engine suggests remediation steps and lists its own limitations. **Approve** and **Reject** only record a decision. Sherlog Holmes never executes anything.

---

## How it works

An incident flows through six stages, from raw telemetry to a reviewed diagnosis.

**1. Collect.** The demo microservices (API Gateway, Auth, User, Order and a PostgreSQL pool) send logs, metrics and OpenTelemetry-style spans to `POST /telemetry`. The collector validates and normalizes every record (field aliases, timestamps, duplicates), redacts credentials and personal data, and stores it in SQLite.

**2. Detect.** Every two seconds the detector checks a rolling 30-second window against four rules: error rate, latency, connection-pool utilization and consecutive failures. Related signals within two minutes are grouped into one incident. The affected service is the alerting service closest to the user, never a guess about the cause. The detector is never told which fault was injected.

**3. Map dependencies.** A NetworkX graph combines the known topology with edges learned from distributed traces, so the system knows that the gateway calls Order Service, which calls the database.

**4. Retrieve evidence.** Instead of sending the model everything, Sherlog Holmes walks the graph from the symptom downstream. It pulls failed traces, error logs and anomalous metrics from the services on that path, adds a little healthy context for comparison, deduplicates and compares against the pre-incident baseline. The result is a compact **evidence bundle**.

**5. Investigate.** The bundle goes to the investigation engine, which runs Gemini in two structured reasoning stages. If the model needs more, it can call `retrieve_evidence()` for up to three scoped follow-up queries (the request appears under *Additional evidence requested by the engine*). Its output is a structured report: root cause, propagation path, hypotheses, cited evidence, remediation and limitations. A transparent heuristic `mock` mode runs fully offline and is clearly labelled as such.

**6. Verify and review.** Every evidence id in the report is checked against stored telemetry. The dashboard renders the diagnosis on the graph and waits for a human to approve or reject it.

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


---

## Quick start

You need Python 3.9+ (3.13 on Windows), Node 22, and optionally Docker Desktop for the live microservices. Start each terminal in the repository root.

**Fastest path (no API key, no Docker):**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
INVESTIGATION_MODE=mock .venv/bin/python -m uvicorn main:app --app-dir backend --port 8000
```

```bash
cd frontend && npm ci && npm run dev
```

Open http://localhost:3000, click **Demo controls**, replay `demo/recordings/full_incident.jsonl` at **2× real time**, then select the incident and click **Investigate**. For the real Gemini engine, set `GEMINI_API_KEY` and `INVESTIGATION_MODE=live` before starting the backend.

### macOS / Linux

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

Then follow the replay and investigation steps from the Quick start. For the live microservices:

```bash
cd demo
[ -f .env ] || cp .env.example .env
docker compose up --build -d --wait
docker compose exec -T gateway python scripts/run_demo.py --healthy 90 --fault 24 --recovery 18
```

Docker Desktop must be running first. Run the backend suite with `.venv/bin/python -m pytest -q tests`.

### Windows (PowerShell)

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

## Configuration

Copy `.env.example` to `.env` in the repo root. The settings you'll most likely change:

| Variable | Default | Meaning |
|---|---|---|
| `INVESTIGATION_MODE` | `mock` | `mock` uses the built-in heuristic (no AI). `live` calls `backend/investigator.py`. `http` posts to `INVESTIGATOR_URL`. |
| `DEMO_CONTROL_URL` | empty | Base URL of the demo controller. Enables the demo buttons. |
| `ERROR_RATE_THRESHOLD`, `LATENCY_THRESHOLD_MS`, `POOL_UTILIZATION_THRESHOLD`, `CONSECUTIVE_FAILURES_THRESHOLD` | 0.10, 1000, 90, 5 | Detection thresholds |
| `DETECTION_WINDOW_SECONDS` | 30 | Rolling window for detection and service health |
| `INCIDENT_MERGE_SECONDS`, `RESOLVE_AFTER_SECONDS` | 120, 30 | Grouping and auto-resolution of incidents |

The dashboard always shows which modes are active: live, simulated or replayed telemetry, and mock or Gemini investigator.

---

## Reference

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
| `backend/demo_proxy.py` | Forwards demo control buttons to the demo controller |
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

---

## Team

| | Contributor | Built |
|---|---|---|
| <img src="https://github.com/AdvaithBadam.png" width="48" alt=""> | [**AdvaithBadam**](https://github.com/AdvaithBadam) | Gemini investigation engine and verifier, demo microservices, PostgreSQL pool, fault injection and traffic generation |
| <img src="https://github.com/Sushanthimself.png" width="48" alt=""> | [**Sushanthimself**](https://github.com/Sushanthimself) | Core backend (ingestion, detection, dependency graph, evidence retrieval, investigation adapter) and the dashboard |

Integration contracts between the parts live in [docs/CONTRACTS.md](docs/CONTRACTS.md).
