import argparse
import asyncio
from datetime import UTC, datetime
import os
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx

from merge_recordings import offsets, read_records, write_records
from traffic_generator import ROUTES, generate, positive


async def run(args):
    directory = args.recordings
    starts = offsets(directory)
    windows = {}
    markers = set()
    gateway = args.gateway_url.rstrip("/")
    order = args.order_url.rstrip("/")
    async with httpx.AsyncClient(timeout=35, trust_env=False) as client:
        async def control(action):
            response = await client.post(f"{order}/fault/{action}")
            response.raise_for_status()

        for base in [gateway, order, args.user_url, args.auth_url]:
            (await client.get(base.rstrip("/") + "/health")).raise_for_status()
        try:
            await control("reset")
            for index, phase in enumerate(("healthy", "fault", "recovery")):
                if phase == "fault":
                    await control("inject")
                elif phase == "recovery":
                    await control("reset")
                begin = datetime.now(UTC)
                print(f"Generating {phase} traffic", flush=True)
                await generate(client, gateway, args.rate, getattr(args, phase), args.seed + index)
                # Last requests also act as disk-writer checkpoints on both sides of each hop.
                async def probe(method, path):
                    marker = uuid4().hex
                    response = await client.request(method, gateway + path, headers={"X-Trace-ID": marker})
                    expected = 502 if phase == "fault" and path == "/orders" else 200
                    if response.status_code != expected:
                        raise RuntimeError(f"{phase} {path}: expected {expected}, got {response.status_code}")
                    downstream = {"/orders": "order-service", "/users": "user-service", "/auth": "auth-service"}[path]
                    markers.update([(marker, "gateway"), (marker, downstream)])

                await asyncio.gather(*(probe(*route) for route in ROUTES))
                windows[phase] = begin, datetime.now(UTC)
        finally:
            await control("reset")

    deadline = monotonic() + 8
    while True:
        rows = read_records(directory, starts)
        seen = {(r["trace_id"], r["service"]) for r in rows if r["type"] == "log"}
        pool_flushed = any(r["service"] == "postgresql-pool" and
                           datetime.fromisoformat(r["timestamp"]) > windows["recovery"][1] for r in rows)
        if markers <= seen and pool_flushed:
            break
        if monotonic() >= deadline:
            raise RuntimeError("Recording checkpoints missing. Check the recordings mount and clock alignment.")
        await asyncio.sleep(0.2)

    destination = directory
    if any((directory / f"{name}.jsonl").exists() for name in (*windows, "full_incident")):
        destination = directory / "runs" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    full = []
    for phase, (begin, end) in windows.items():
        phase_rows = [r for r in rows if begin <= datetime.fromisoformat(r["timestamp"]) <= end]
        if not phase_rows:
            raise RuntimeError(f"No evidence recorded during {phase}")
        write_records(destination / f"{phase}.jsonl", phase_rows)
        full.extend(phase_rows)
    write_records(destination / "full_incident.jsonl", full)


def main():
    parser = argparse.ArgumentParser(description="Run and record a three-phase pool exhaustion incident.")
    parser.add_argument("--gateway-url", default=os.getenv("GATEWAY_URL", "http://127.0.0.1:8001"))
    parser.add_argument("--auth-url", default=os.getenv("AUTH_URL", "http://127.0.0.1:8002"))
    parser.add_argument("--user-url", default=os.getenv("USER_URL", "http://127.0.0.1:8003"))
    parser.add_argument("--order-url", default=os.getenv("ORDER_URL", "http://127.0.0.1:8004"))
    parser.add_argument("--recordings", type=Path, default=Path("recordings"))
    parser.add_argument("--healthy", type=positive, default=18)
    parser.add_argument("--fault", type=positive, default=24)
    parser.add_argument("--recovery", type=positive, default=18)
    parser.add_argument("--rate", type=positive, default=3)
    parser.add_argument("--seed", type=int, default=26)
    try:
        asyncio.run(run(parser.parse_args()))
    except KeyboardInterrupt:
        parser.exit(130, "Demo interrupted.\n")
    except (httpx.HTTPError, RuntimeError, OSError) as exc:
        parser.exit(1, f"Demo failed: {exc}\n")


if __name__ == "__main__":
    main()
