# Sherlog Holmes demo environment

A normal `GET /orders` traverses the gateway, checks out an asyncpg connection, and reads three seeded orders from PostgreSQL. During the demo, the Order Service reserves every connection in that same pool. The next order request waits for a connection, times out, and returns 503. The gateway observes that response and returns 502. User lookup and authentication continue to work. Reset releases the connections and the next order query succeeds.

## Run the demo on Windows 11

Docker Desktop with Linux containers and Compose v2 is the only runtime needed for the commands below. The shared application image includes Python 3.12, the traffic tools, and Pytest. For a new Windows installation, run these prerequisites in an administrator PowerShell, restarting Windows when prompted. [Windows Subsystem for Linux installation](https://learn.microsoft.com/en-us/windows/wsl/install) · [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/)

```powershell
wsl --install --no-distribution
wsl --update
winget install --exact --id Docker.DockerDesktop
```

Open Docker Desktop once to complete first-launch setup. Start in the repository root. The example password is for the local demo. Keep credentials for your own environment in the ignored `.env` file.

```powershell
cd demo
if (!(Test-Path .env)) { Copy-Item .env.example .env }
docker desktop start
docker compose config --quiet
docker compose up --build -d --wait
docker compose ps
docker compose exec -T gateway python scripts/run_demo.py
```

The runner resets the pool, sends traffic at three requests per second for 18 healthy seconds, 24 fault seconds, and 18 recovery seconds, and drains in-flight requests before each transition. It checks all three routes in every phase and prints actual status counts and mean latency. Its final cleanup attempts a reset even after an error or Ctrl+C. Run one incident at a time. To shorten the demo, set each phase duration in seconds.

```powershell
docker compose exec -T gateway python scripts/run_demo.py --healthy 5 --fault 8 --recovery 5 --rate 3
```

The final four paths printed by the runner identify the datasets for that run. The first captured run ships under `recordings/`. Later runs use a timestamped subdirectory under `recordings/runs/` when phase files already exist. Each phase uses its UTC time window, so other traffic sent to these services during that window will also appear. Running the tool inside the gateway container keeps its clock aligned with the service processes.

## Inspect services

| Service | Host URL | What to expect |
| --- | --- | --- |
| gateway | http://127.0.0.1:8001 | Routes orders, users, and auth. A downstream 5xx maps to 502. A gateway-side downstream timeout maps to 504. |
| auth-service | http://127.0.0.1:8002 | `POST /auth` returns a fictional authenticated user. |
| user-service | http://127.0.0.1:8003 | `GET /users` returns fictional sample data. |
| order-service | http://127.0.0.1:8004 | `GET /orders` executes SQL. `/fault/*` controls the local demo. |
| postgres | Compose network only | PostgreSQL 17 with a persistent named volume. |

```powershell
8001..8004 | ForEach-Object { Invoke-RestMethod "http://127.0.0.1:$_/health" }
Invoke-RestMethod http://127.0.0.1:8001/orders
Invoke-RestMethod http://127.0.0.1:8001/users
Invoke-RestMethod -Method Post http://127.0.0.1:8001/auth
docker compose exec -T postgres sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Order health returns HTTP 200 for a live process. Its `ready` field reports whether a short pool checkout and `SELECT 1` succeeded. During exhaustion it shows `live=true, ready=false`. Compose checks liveness, so the fault stays observable until reset. PostgreSQL has its own readiness check.

## Demonstrate manually

In one PowerShell in `demo/`, generate continuous traffic. Ctrl+C prints the summary and stops the generator. Add `--duration 60` for a timed run. The default order/user/auth weights are 60/20/20. There are at most 16 in-flight requests, and the summary counts skipped arrivals when all slots are in use.

```powershell
docker compose exec gateway python scripts/traffic_generator.py --rate 3 --seed 26
```

In a second PowerShell in `demo/`, run the following commands one at a time. Keep the fault active for several seconds to collect periodic pool samples. During that interval, direct orders return 503 and gateway orders return 502.

```powershell
docker compose exec -T gateway python scripts/control.py status
docker compose exec -T gateway python scripts/control.py inject
curl.exe -i http://127.0.0.1:8004/orders
curl.exe -i http://127.0.0.1:8001/orders
curl.exe -i http://127.0.0.1:8001/users
curl.exe -i -X POST http://127.0.0.1:8001/auth
docker compose exec -T gateway python scripts/control.py reset
curl.exe -i http://127.0.0.1:8001/orders
```

All published ports bind to IPv4 loopback. Keep this stack local. Its unauthenticated fault controls belong to a single Order Service process. Each worker or replica would own a separate pool and controller.

## Inspect or share the evidence

The five append-only service streams are bind-mounted to `demo/recordings/` on the host. The Order Service owns both its request stream and `postgresql-pool.jsonl`. The four phase/incident datasets contain sorted copies of the original records, including their evidence IDs. For offline development, ingest `full_incident.jsonl` once. The phase files provide separate healthy, incident, and recovery fixtures.

```powershell
Get-ChildItem .\recordings -Filter *.jsonl
Get-Content .\recordings\postgresql-pool.jsonl -Tail 5
Get-Content .\recordings\gateway.jsonl -Tail 3
$incident = Get-Content .\recordings\full_incident.jsonl | ForEach-Object { ConvertFrom-Json $_ }
$failed = $incident | Where-Object { $_.operation -eq 'acquire_db_connection' -and $_.status -eq 'ERROR' } | Select-Object -First 1
$incident | Where-Object { $_.trace_id -eq $failed.trace_id -and $_.type -eq 'trace' } | Format-Table service,operation,status,duration_ms,span_id,parent_span_id
docker compose exec -T gateway python scripts/merge_recordings.py --output recordings/merged.jsonl
```

The merge utility reads only the five service streams and replaces its named output. It sorts in memory for short demo sessions. Archive older recordings before merging a long-running session.

## Connect the monitoring backend

Configure an HTTP handler on the host that accepts one JSON object per POST and returns a 2xx status. In `.env`, set `TELEMETRY_HTTP_ENABLED=true` and set `TELEMETRY_ENDPOINT` to the receiver URL. The Docker Desktop default is `http://host.docker.internal:8000/telemetry`. Make the receiver reachable from the containers. Apply changes with `docker compose up -d --wait`. To run offline, set `TELEMETRY_HTTP_ENABLED=false` and apply the same command.

Each producer writes JSONL independently of HTTP availability. Network export is best effort. After an unavailable receiver comes back, new events resume automatically. Use the evidence ID to deduplicate offline imports against HTTP ingestion. The adapter, field definitions, timing, and parent-child conventions are described in [the telemetry contract](TELEMETRY.md).

## Configuration and service code

| Setting | Default | Purpose |
| --- | --- | --- |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | See `.env.example` | Credentials passed only to PostgreSQL and the Order Service. Compose requires a password. |
| `POOL_MIN_SIZE`, `POOL_MAX_SIZE` | 5, 5 | Initial and maximum pool size. Injection reserves the maximum. |
| `POOL_ACQUIRE_TIMEOUT` | 2 seconds | Checkout limit and overall fault reservation deadline. |
| `DOWNSTREAM_TIMEOUT` | 5 seconds | Gateway HTTPX timeout. Must exceed the checkout limit. |
| `TELEMETRY_QUEUE_SIZE` | 1024 | Capacity of each enabled sink queue per process. |
| `TELEMETRY_ENDPOINT`, `TELEMETRY_HTTP_ENABLED` | Host port 8000, enabled | HTTP receiver and export toggle. |

`services/` contains the four FastAPI entry points and the startup SQL. On startup the Order Service runs the idempotent schema and seed statements once PostgreSQL is ready. `shared/` contains configuration validation, request middleware, tracing, and export. `scripts/` contains the traffic generator, fault control, demo runner, and merge utility. `tests/` covers those paths and the saved evidence. The database pool uses asyncpg's public size and idle counters. [asyncpg pool API](https://magicstack.github.io/asyncpg/current/api/index.html#connection-pools)

## Run tests

From `demo/` with the stack up, run either command. The full suite exercises two live fault cycles and resets the pool on exit. Avoid running it alongside a demo recording. The offline tests include a real loopback HTTP receiver that becomes available partway through the exporter test.

```powershell
docker compose exec -T gateway python -m pytest -q
docker compose exec -T gateway python -m pytest -q --live
```

To run scripts and tests from the Windows host, install Python 3.12 and use a virtual environment. Host defaults point to ports 8001–8004. The application processes can continue running in Docker.

```powershell
winget install --exact --id Python.Python.3.12
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\control.py status
.\.venv\Scripts\python.exe -m pytest -q --live
```

## Stop and clean up

```powershell
docker compose down
```

This stops the sampler and preserves the PostgreSQL volume and host recordings. To explicitly discard the demo database when starting over, use `docker compose down --volumes`. To reclaim recording space, stop the stack, archive any run you need, and remove the raw streams with the following optional command. It preserves the supplied incident datasets. Remove archived run folders individually when finished with them.

```powershell
'gateway','auth-service','user-service','order-service','postgresql-pool' | ForEach-Object {
    $path = Join-Path .\recordings "$_.jsonl"
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
}
```

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Docker cannot connect to the Linux engine | Run `docker desktop start`, wait for `docker info` to show a server, then retry `docker compose up --build -d --wait`. |
| Compose asks for a password | From `demo/`, copy `.env.example` to `.env` or provide `POSTGRES_PASSWORD` in the shell. |
| A host port is already in use | Run `Get-NetTCPConnection -State Listen -LocalPort 8001,8002,8003,8004` to identify the owner. Free the port or adjust the host mapping and host-side client URLs. |
| Order Service fails to start | Check `docker compose logs --tail 50 order-service postgres`. Verify credentials and pool size bounds. An existing PostgreSQL volume retains the role, password and database from its first initialization. |
| Orders keep returning 502 | Inspect `/health` on port 8004, check `control.py status`, then run `control.py reset`. For connection or query failures, inspect the order log and the acquisition span for the returned trace ID. |
| HTTP exporter reports drops | Verify the receiver path, bind address, firewall and 2xx response. Examine `docker compose logs --tail 30 gateway order-service`. Raw JSONL is available independently. |
| A run reports missing recordings | Check the bind mount and write access, then look for JSONL drop warnings. Run the runner from the gateway container so it sees the same directory and clock. |
| Services still run old Python code | Rebuild with `docker compose up --build -d --wait`. Only the recordings directory is bind-mounted. |
